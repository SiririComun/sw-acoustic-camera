#!/usr/bin/env python3
"""Operate the PL acoustic camera indefinitely, without recording a measurement.

Run on LaZ2 with the PYNQ virtual environment as root. ``on`` starts one
background session; ``status`` and ``off`` contact it through a local socket.
"""

import argparse
from collections import deque
import fcntl
import json
import math
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import time
import traceback

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pynq_acoustic_camera.continuous_capture import ContinuousPcmCapture
from pynq_acoustic_camera.pl_fixed_tone import PLFixedToneTracker
from pynq_acoustic_camera.pl_live_monitor import PLLiveMonitor
from pynq_acoustic_camera.pl_video_marker import PLVideoMarkerPair
from pynq_acoustic_camera.pixel_calibration import PixelCalibration
from pynq_acoustic_camera.single_tone import StreamingSingleToneDetector, ToneDetectorConfig
from tools.phase11_live_camera import bind_video_output

SOCKET = Path('/run/acoustic-aoa-live.sock')
LOCK = Path('/run/acoustic-aoa-live.lock')
LOG = Path('/run/acoustic-aoa-live.log')


def window_frequency(result, tolerance_hz=6.0):
    """Return a tone supported by at least three current microphone channels."""
    frequencies = [channel['estimated_frequency_hz']
                   for channel in result['channels']
                   if channel['candidate'] and
                   math.isfinite(channel['estimated_frequency_hz'])]
    groups = [[frequency for frequency in frequencies
               if abs(frequency - anchor) <= tolerance_hz]
              for anchor in frequencies]
    group = max(groups, key=len, default=[])
    return float(np.median(group)) if len(group) >= 3 else None


def recent_stable_frequency(observations, now, *, pulsed):
    """Use only recent, mutually consistent tone estimates for a PL retune."""
    values = [frequency for observed, frequency in observations
              if now - observed <= 0.75][-6:]
    if len(values) < (2 if pulsed else 4):
        return None
    median = float(np.median(values))
    if max(abs(frequency - median) for frequency in values) > 10.0:
        return None
    return median


def request(action, timeout=5.0):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(timeout)
        client.connect(str(SOCKET))
        client.sendall((action + '\n').encode('ascii'))
        data = b''
        while b'\n' not in data:
            block = client.recv(4096)
            if not block:
                raise RuntimeError('AoA service closed the control connection')
            data += block
            if len(data) > 65536:
                raise RuntimeError('AoA status exceeded 64 KiB')
    return json.loads(data.split(b'\n', 1)[0])


class Session:
    def __init__(self, args):
        self.args = args
        self.stop = threading.Event()
        self.pcm_ready = threading.Event()
        self.data_lock = threading.Lock()
        self.tracker_lock = threading.RLock()
        self.data = {
            'state': 'starting', 'pid': os.getpid(), 'buzzer': args.buzzer,
            'frequency_mode': 'auto' if args.auto_frequency else 'fixed',
            'band_hz': list(args.band) if args.auto_frequency else None,
            'frequency_hz': None, 'tracker_active': False,
            'tone_present': False if args.auto_frequency else None,
            'detected_frequency_hz': None,
            'frequency_refresh_seconds': (args.frequency_refresh_seconds
                                          if args.auto_frequency else None),
            'frequency_checks': 0, 'frequency_candidate_hz': None,
            'frequency_retunes': 0,
            'pdoa_valid': False, 'tdoa_valid': False, 'pdoa_pixel': None,
            'tdoa_pixel': None, 'pcm_packets': 0, 'video_frames': 0,
            'error': None,
        }
        self.tracker = None
        self.monitor = None
        self.capture = None
        self.worker = None
        self.marker = None
        self.camera = None
        self.hdmi = None

    def update(self, **values):
        with self.data_lock:
            self.data.update(values)

    def status(self):
        with self.data_lock:
            return dict(self.data)

    def configure_tracker(self, frequency, *, tone_present=True):
        args = self.args
        with self.tracker_lock:
            if self.monitor is not None:
                self.monitor.reset_results()
            self.tracker.configure(
                frequency, baseline_x_mm=args.baseline_x_mm,
                baseline_y_mm=args.baseline_y_mm,
                width=args.width, height=args.height,
                hfov_deg=args.hfov_deg, vfov_deg=args.vfov_deg,
                axis_sign_x=args.axis_sign_x, axis_sign_y=args.axis_sign_y,
                toa_threshold=args.toa_threshold,
                min_iq_magnitude=args.iq_min_magnitude,
                toa_timeout_ms=args.toa_timeout_ms,
                tdoa_hold_ms=args.tdoa_hold_ms)
        self.update(frequency_hz=round(float(frequency), 1), tracker_active=True,
                    tone_present=tone_present if args.auto_frequency else None,
                    detected_frequency_hz=(round(float(frequency), 1)
                                           if args.auto_frequency and tone_present else None),
                    pdoa_valid=False, tdoa_valid=False,
                    pdoa_pixel=None, tdoa_pixel=None)

    def capture_loop(self, overlay):
        capture = None
        try:
            capture = ContinuousPcmCapture.from_overlay(overlay, memory_port='HP2')
            self.capture = capture
            pulsed_auto = self.args.auto_frequency and self.args.buzzer == 'pulsed'
            detector = (StreamingSingleToneDetector(ToneDetectorConfig(
                f_min_hz=self.args.band[0], f_max_hz=self.args.band[1],
                system_enter_windows=1 if pulsed_auto else 4,
                min_prominence_db=18.0 if pulsed_auto else 15.0,
                min_tone_level_dbfs=-65.0 if pulsed_auto else -120.0))
                if self.args.auto_frequency else None)
            recent_frequencies = deque(maxlen=128)
            last_frequency_review = time.monotonic()
            capture.enable_clock(timeout=5.0)
            capture.wait_filter_ready(timeout=8.0)
            capture.start(source='microphones', frames_per_descriptor=4096,
                          slot_count=64, timeout=5.0)
            self.pcm_ready.set()
            while not self.stop.is_set():
                packet = capture.read_packet(timeout=1.0)
                if detector is not None:
                    for result in detector.process_block(packet.samples):
                        observed = time.monotonic()
                        frequency = window_frequency(result)
                        if frequency is not None:
                            recent_frequencies.append((observed, frequency))
                        event = result['system']['event']
                        if event is None:
                            continue
                        if event['type'] == 'start':
                            if not self.status()['tracker_active']:
                                self.configure_tracker(event['frequency_hz'])
                                last_frequency_review = observed
                            else:
                                self.update(tone_present=True)
                        elif event['type'] == 'end' and not pulsed_auto:
                            with self.tracker_lock:
                                self.tracker.disable()
                                self.monitor.reset_results()
                            self.update(tone_present=False, tracker_active=False,
                                        frequency_hz=None,
                                        detected_frequency_hz=None,
                                        pdoa_valid=False, tdoa_valid=False,
                                        pdoa_pixel=None, tdoa_pixel=None)
                        # In pulsed mode, a normal gap does not mean the
                        # acoustic source has been disconnected. The periodic
                        # review uses recent PCM to decide signal presence.
                    now = time.monotonic()
                    if now - last_frequency_review >= self.args.frequency_refresh_seconds:
                        candidate = recent_stable_frequency(
                            recent_frequencies, now, pulsed=pulsed_auto)
                        last_frequency_review = now
                        with self.data_lock:
                            self.data['frequency_checks'] += 1
                            self.data['frequency_candidate_hz'] = (
                                round(candidate, 1) if candidate is not None else None)
                            self.data['detected_frequency_hz'] = (
                                round(candidate, 1) if candidate is not None else None)
                            self.data['tone_present'] = candidate is not None
                        current = self.status()['frequency_hz']
                        if (candidate is not None and current is not None and
                                self.status()['tracker_active'] and
                                round(candidate, 1) != current):
                            with self.tracker_lock:
                                changed = self.tracker.retune_frequency(candidate)
                            if changed:
                                with self.data_lock:
                                    self.data['frequency_hz'] = round(candidate, 1)
                                    self.data['frequency_retunes'] += 1
                with self.data_lock:
                    self.data['pcm_packets'] += 1
        except BaseException as error:
            if not self.stop.is_set():
                self.update(error='PCM: {}: {}'.format(type(error).__name__, error))
                self.stop.set()
        finally:
            if capture is not None:
                try:
                    if capture._state == 'running':
                        capture.stop(timeout=5.0)
                except Exception as error:
                    self.update(error='PCM stop: {}'.format(error))
                try:
                    if capture._state != 'running':
                        capture.disable_clock()
                except Exception as error:
                    self.update(error='PCM clock: {}'.format(error))

    def draw_hud(self, frame, cv2, status):
        cx, cy = self.args.width // 2, self.args.height // 2
        cv2.line(frame, (cx - 12, cy), (cx + 12, cy), (255, 255, 255), 1)
        cv2.line(frame, (cx, cy - 12), (cx, cy + 12), (255, 255, 255), 1)
        pl_frequency = ('{:.1f} Hz'.format(status['frequency_hz'])
                        if status['frequency_hz'] is not None else '--')
        if status['frequency_mode'] == 'auto':
            measured = ('{:.1f} Hz'.format(status['detected_frequency_hz'])
                        if status['detected_frequency_hz'] is not None else 'sin tono')
            lines = [
                'AoA EN VIVO  |  buzzer: {}'.format(self.args.buzzer),
                'Audio: {}  |  PL: {}'.format(measured, pl_frequency),
                'Revision: {:.1f}s  |  hechas: {}  |  ajustes: {}'.format(
                    status['frequency_refresh_seconds'], status['frequency_checks'],
                    status['frequency_retunes']),
            ]
        else:
            lines = ['AoA EN VIVO  |  buzzer: {}'.format(self.args.buzzer),
                     'PL: {}'.format(pl_frequency)]
        lines.append('PDoA rojo: {}  |  TDoA cian: {}'.format(
                'valido' if status['pdoa_valid'] else '--',
                'valido' if status['tdoa_valid'] else '--'))
        for index, line in enumerate(lines):
            y = 24 + index * 22
            cv2.putText(frame, line, (9, y), cv2.FONT_HERSHEY_SIMPLEX,
                        0.48, (0, 0, 0), 3, cv2.LINE_AA)
            cv2.putText(frame, line, (9, y), cv2.FONT_HERSHEY_SIMPLEX,
                        0.48, (255, 255, 255), 1, cv2.LINE_AA)

    def run(self):
        args = self.args
        import phase6_video_perf as video
        video.use_legacy_metadata_parser()
        from pynq import Overlay
        from pynq.lib.video import VideoMode
        from pynq.pl_server.device import Device

        overlay = Overlay(str(args.bit), download=True, device=Device.active_device)
        if not overlay.is_loaded():
            raise RuntimeError('BIT/HWH did not load')
        self.tracker = PLFixedToneTracker.from_overlay(overlay)
        if not self.tracker.read_markers()['pdoa_result_sequence_available']:
            raise RuntimeError('AOA3 BIT/HWH is required for coherent PDoA results')
        gpio = getattr(overlay.video, 'acoustic_marker_gpio', None)
        if gpio is None:
            raise RuntimeError('BIT/HWH lacks dual video marker GPIO')
        self.marker = PLVideoMarkerPair(gpio, radius_px=args.marker_radius_px)
        calibration = (PixelCalibration(args.pixel_calibration, args.width, args.height)
                       if args.pixel_calibration else None)
        if not args.auto_frequency:
            self.configure_tracker(args.frequency_hz)
        else:
            self.tracker.disable()

        self.camera = video.cv2.VideoCapture(args.camera_node, video.cv2.CAP_V4L2)
        if not self.camera.isOpened():
            raise RuntimeError('C920 could not open')
        self.camera.set(video.cv2.CAP_PROP_FOURCC,
                        video.cv2.VideoWriter_fourcc(*'MJPG'))
        self.camera.set(video.cv2.CAP_PROP_FRAME_WIDTH, args.width)
        self.camera.set(video.cv2.CAP_PROP_FRAME_HEIGHT, args.height)
        self.camera.set(video.cv2.CAP_PROP_FPS, args.camera_fps)
        self.hdmi = bind_video_output(overlay)
        self.hdmi.cacheable_frames = False
        self.hdmi.configure(VideoMode(args.width, args.height, 24, args.hdmi_fps))
        self.hdmi.start()

        self.monitor = PLLiveMonitor(
            self.tracker, overlay, None, buzzer_mode=args.buzzer,
            poll_ms=args.pl_poll_ms, pulse_width_ms=args.pulse_width_ms,
            pulse_interval_ms=args.pulse_interval_ms,
            pulse_first_delay_ms=args.pulse_first_delay_ms,
            pixel_calibration=calibration, tracker_lock=self.tracker_lock)
        self.monitor.start()
        self.worker = threading.Thread(target=self.capture_loop, args=(overlay,),
                                       name='aoa-live-pcm', daemon=True)
        self.worker.start()
        if not self.pcm_ready.wait(timeout=15.0) or self.stop.is_set():
            raise RuntimeError(self.status()['error'] or 'PCM capture did not start')
        self.update(state='running')
        bad_frames = 0
        while not self.stop.is_set():
            ok, frame = self.camera.read()
            if not ok or frame is None or frame.shape[:2] != (args.height, args.width):
                bad_frames += 1
                if bad_frames >= 5:
                    raise RuntimeError('C920 returned five invalid frames')
                continue
            bad_frames = 0
            result = self.monitor.snapshot()
            status = self.status()
            active = status['tracker_active'] and (
                status['tone_present'] is not False)
            pdoa = (result['pdoa_pixel'] if active and result is not None
                    and result['pdoa_valid'] else None)
            tdoa = (result['tdoa_pixel'] if active and result is not None
                    and result['tdoa_valid'] else None)
            self.marker.set_pixels(pdoa, tdoa)
            self.update(pdoa_valid=pdoa is not None, tdoa_valid=tdoa is not None,
                        pdoa_pixel=list(pdoa) if pdoa is not None else None,
                        tdoa_pixel=list(tdoa) if tdoa is not None else None)
            self.draw_hud(frame, video.cv2, self.status())
            out = self.hdmi.newframe()
            np.asarray(out)[...] = frame
            self.hdmi.writeframe(out)
            with self.data_lock:
                self.data['video_frames'] += 1
            # Leave CPU time for the control socket and PCM worker on Zynq.
            self.stop.wait(0.005)

    def cleanup(self):
        self.stop.set()
        self.update(state='stopping')
        if self.monitor is not None:
            try:
                self.monitor.stop()  # aborts any active buzzer pulse
            except Exception as error:
                self.update(error='PL monitor stop: {}'.format(error))
        if self.worker is not None:
            self.worker.join(timeout=12.0)
            if self.worker.is_alive():
                self.update(error='PCM worker did not stop')
        if self.marker is not None:
            self.marker.set_pixels(None, None)
        if self.tracker is not None:
            self.tracker.disable()
        if self.camera is not None:
            self.camera.release()
        if self.hdmi is not None:
            self.hdmi.close()
        self.update(state='stopped')


def control_server(listener, session):
    listener.settimeout(0.5)
    while not session.stop.is_set():
        try:
            connection, _ = listener.accept()
        except socket.timeout:
            continue
        try:
            with connection:
                connection.settimeout(5.0)
                command = connection.recv(64).decode('ascii', 'replace').strip()
                if command == 'off':
                    session.stop.set()
                    response = {'state': 'stopping', 'pid': os.getpid()}
                elif command == 'status':
                    response = session.status()
                else:
                    response = {'error': 'Use status or off'}
                connection.sendall((json.dumps(response) + '\n').encode('utf-8'))
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            # A caller can time out while overlay/video work holds the GIL.
            # One disconnected client must never disable status/off.
            continue


def stop_from_pid_file():
    """Fallback for a failed control thread; signal only this service."""
    try:
        pid = int(LOCK.read_text(encoding='ascii').strip())
        argv = Path('/proc/{}/cmdline'.format(pid)).read_bytes().split(b'\0')
    except (OSError, ValueError):
        return False
    if (len(argv) < 3 or argv[1].decode('utf-8', 'replace') != str(Path(__file__).resolve())
            or argv[2] != b'serve'):
        return False
    os.kill(pid, signal.SIGTERM)
    return True


def serve(args):
    lock_fd = os.open(str(LOCK), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError('AoA service is already running') from error
        os.ftruncate(lock_fd, 0)
        os.write(lock_fd, str(os.getpid()).encode('ascii'))
        try:
            SOCKET.unlink()
        except FileNotFoundError:
            pass
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(SOCKET))
        os.chmod(SOCKET, 0o600)
        listener.listen(4)
        session = Session(args)
        thread = threading.Thread(target=control_server, args=(listener, session),
                                  name='aoa-live-control', daemon=True)
        thread.start()
        signal.signal(signal.SIGTERM, lambda *_: session.stop.set())
        signal.signal(signal.SIGINT, lambda *_: session.stop.set())
        try:
            session.run()
        except BaseException as error:
            session.update(state='error', error='{}: {}'.format(type(error).__name__, error))
            traceback.print_exc()
            raise
        finally:
            session.cleanup()
            thread.join(timeout=2.0)
            listener.close()
            SOCKET.unlink(missing_ok=True)
    finally:
        os.close(lock_fd)


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    for name in ('on', 'serve'):
        s = sub.add_parser(name)
        s.add_argument('--bit', type=Path, required=True)
        s.add_argument('--buzzer', choices=('off', 'pulsed', 'continuous'), default='off')
        frequency = s.add_mutually_exclusive_group()
        frequency.add_argument('--frequency-hz', type=float, default=2540.0)
        frequency.add_argument('--auto-frequency', action='store_true')
        s.add_argument('--band', nargs=2, type=float, metavar=('MIN_HZ', 'MAX_HZ'),
                       default=(1000.0, 3000.0))
        s.add_argument('--frequency-refresh-seconds', type=float,
                       help='Auto mode: review recent tone frequency at this interval (default: 2 s)')
        s.add_argument('--width', type=int, default=640)
        s.add_argument('--height', type=int, default=480)
        s.add_argument('--camera-node', type=int, default=0)
        s.add_argument('--camera-fps', type=float, default=30.0)
        s.add_argument('--hdmi-fps', type=float, default=60.0)
        s.add_argument('--hfov-deg', type=float, default=70.0)
        s.add_argument('--vfov-deg', type=float, default=50.0)
        s.add_argument('--baseline-x-mm', type=float, default=50.0)
        s.add_argument('--baseline-y-mm', type=float, default=50.0)
        s.add_argument('--axis-sign-x', type=int, choices=(-1, 1), default=-1)
        s.add_argument('--axis-sign-y', type=int, choices=(-1, 1), default=-1)
        s.add_argument('--toa-threshold', type=int, default=50000)
        s.add_argument('--iq-min-magnitude', type=int, default=25000)
        s.add_argument('--toa-timeout-ms', type=float, default=500.0)
        s.add_argument('--tdoa-hold-ms', type=float, default=100.0)
        s.add_argument('--marker-radius-px', type=int, default=18)
        s.add_argument('--pl-poll-ms', type=float, default=1.0)
        s.add_argument('--pulse-width-ms', type=float, default=20.0)
        s.add_argument('--pulse-interval-ms', type=float, default=250.0)
        s.add_argument('--pulse-first-delay-ms', type=float, default=750.0)
        s.add_argument('--pixel-calibration', type=Path)
    sub.add_parser('status')
    sub.add_parser('off')
    return p


def validate(args):
    if os.geteuid() != 0 or sys.prefix != '/usr/local/share/pynq-venv':
        raise RuntimeError('Run as root with /usr/local/share/pynq-venv/bin/python3')
    if args.command not in ('on', 'serve'):
        return
    if not args.bit.is_file() or not args.bit.with_suffix('.hwh').is_file():
        raise FileNotFoundError('A matching BIT/HWH pair is required')
    if args.auto_frequency:
        if not all(math.isfinite(x) for x in args.band) or not 1000 <= args.band[0] < args.band[1] <= 3000:
            raise ValueError('Automatic band must be within 1000..3000 Hz')
        StreamingSingleToneDetector(ToneDetectorConfig(
            f_min_hz=args.band[0], f_max_hz=args.band[1]))
        if args.frequency_refresh_seconds is None:
            args.frequency_refresh_seconds = 2.0
        if (not math.isfinite(args.frequency_refresh_seconds) or
                not 0.25 <= args.frequency_refresh_seconds <= 3600.0):
            raise ValueError('Frequency refresh interval must be 0.25..3600 seconds')
    elif not math.isfinite(args.frequency_hz) or not 1000 <= args.frequency_hz <= 3000:
        raise ValueError('Fixed frequency must be within 1000..3000 Hz')
    elif args.frequency_refresh_seconds is not None:
        raise ValueError('--frequency-refresh-seconds requires --auto-frequency')
    if args.width <= 0 or args.height <= 0 or args.camera_fps <= 0 or args.hdmi_fps <= 0:
        raise ValueError('Video size and rates must be positive')
    if args.pixel_calibration and not args.pixel_calibration.is_file():
        raise FileNotFoundError(args.pixel_calibration)
    if args.buzzer == 'pulsed' and not 0 < args.pulse_width_ms < args.pulse_interval_ms - 10:
        raise ValueError('Pulse width must leave at least 10 ms before the next pulse')
    if not 0.25 <= args.pl_poll_ms <= 20:
        raise ValueError('PL polling interval must be 0.25..20 ms')


def main(argv=None):
    command_line = list(sys.argv[1:] if argv is None else argv)
    args = parser().parse_args(command_line)
    validate(args)
    if args.command in ('status', 'off'):
        try:
            answer = request(args.command)
        except (OSError, RuntimeError) as error:
            if args.command != 'off' or not stop_from_pid_file():
                raise SystemExit('AoA service is not reachable: {}'.format(error))
            answer = {'state': 'stopping', 'via': 'SIGTERM fallback'}
        print(json.dumps(answer, indent=2, ensure_ascii=False))
        if args.command == 'off':
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                if not SOCKET.exists():
                    return
                time.sleep(0.2)
            raise RuntimeError('AoA service did not stop; see {}'.format(LOG))
        return
    if args.command == 'serve':
        serve(args)
        return
    try:
        answer = request('status', timeout=0.3)
    except (OSError, RuntimeError):
        pass
    else:
        raise RuntimeError('AoA service is already running: {}'.format(answer))
    with LOG.open('w', encoding='utf-8') as log:
        child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()),
                                  'serve', *command_line[1:]], stdout=log,
                                 stderr=subprocess.STDOUT, start_new_session=True)
    deadline = time.monotonic() + 90.0
    while time.monotonic() < deadline:
        if child.poll() is not None:
            raise RuntimeError('AoA service exited; see {}'.format(LOG))
        try:
            answer = request('status', timeout=2.0)
        except (OSError, RuntimeError):
            time.sleep(0.2)
            continue
        if answer['state'] == 'running':
            print(json.dumps(answer, indent=2, ensure_ascii=False))
            return
        time.sleep(0.2)
    raise RuntimeError('AoA service did not become ready; see {}'.format(LOG))


if __name__ == '__main__':
    main()
