"""Independent, time-stamped PL result sampling for the live camera."""

from datetime import datetime, timezone
from contextlib import ExitStack
import json
from pathlib import Path
import statistics
import threading
import time

from .buzzer_pulse import BuzzerPulse


class PLLiveMonitor:
    """Poll PL independently of camera FPS and optionally drive the buzzer.

    Pulsed PDoA display uses valid windows in a specified age interval. Every
    observed result is also saved when an output directory is provided,
    including results outside that interval.
    The timestamps are software observations, not sample-exact PL timestamps.
    """

    def __init__(self, tracker, overlay, output, *, buzzer_mode='off',
                 poll_ms=1.0, pulse_interval_ms=250.0,
                 pulse_first_delay_ms=750.0, pulse_width_ms=20.0,
                 pulse_sample_start_ms=5.0, pulse_sample_end_ms=15.0,
                 pixel_calibration=None, tracker_lock=None):
        if buzzer_mode not in ('off', 'pulsed', 'continuous'):
            raise ValueError('Invalid buzzer mode')
        if not 0.25 <= poll_ms <= 20.0:
            raise ValueError('PL poll interval must be 0.25..20 ms')
        if (buzzer_mode == 'pulsed' and not
                0 <= pulse_sample_start_ms < pulse_sample_end_ms <= pulse_width_ms):
            raise ValueError('Selected PDoA window must be inside the pulse')
        if buzzer_mode == 'pulsed' and pulse_interval_ms <= pulse_width_ms + 10.0:
            raise ValueError('Pulse interval must exceed pulse width by at least 10 ms')
        self.tracker = tracker
        self.output = Path(output) if output is not None else None
        self.tracker_lock = tracker_lock or threading.RLock()
        self.mode = buzzer_mode
        self.poll_s = poll_ms / 1000.0
        self.interval_s = pulse_interval_ms / 1000.0
        self.first_delay_s = pulse_first_delay_ms / 1000.0
        self.width_ms = 1000.0 if buzzer_mode == 'continuous' else pulse_width_ms
        self.select_start_ms = pulse_sample_start_ms
        self.select_end_ms = pulse_sample_end_ms
        self.pixel_calibration = pixel_calibration
        self.buzzer = BuzzerPulse.from_overlay(overlay) if buzzer_mode != 'off' else None
        if self.buzzer is not None:
            self.buzzer.configure_ms(self.width_ms)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._error = None
        self._latest = None
        self._selected = []
        self._pulse_index = 0
        self._pulse_start = None
        self._sample_count = 0
        self._valid_count = 0
        self._last_ids = None
        self._epoch = 0

    def reset_results(self):
        """Discard observations when the tracker is disabled or retuned."""
        with self._lock:
            self._epoch += 1
            self._latest = None
            self._selected = []
            self._last_ids = None

    def start(self):
        if self._thread is not None:
            raise RuntimeError('PL monitor already started')
        self._thread = threading.Thread(target=self._run, name='pl-result-monitor', daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            if self._thread.is_alive():
                raise RuntimeError('PL monitor did not stop')
        if self._error is not None:
            raise RuntimeError('PL monitor failed: ' + self._error)

    def snapshot(self):
        with self._lock:
            if self._error is not None:
                raise RuntimeError('PL monitor failed: ' + self._error)
            latest = dict(self._latest) if self._latest is not None else None
            selected = list(self._selected)
            pulse_index = self._pulse_index
            count = self._sample_count
            valid_count = self._valid_count
        if latest is None:
            return None
        if self.mode == 'pulsed':
            pdoa_pixel = (tuple(int(round(statistics.median(sample[axis]
                            for sample in selected))) for axis in (0, 1))
                          if selected else None)
            latest['pdoa_pixel'] = pdoa_pixel
            latest['pdoa_valid'] = pdoa_pixel is not None
            latest['pdoa_selected_window_count'] = len(selected)
        for estimator in ('pdoa', 'tdoa'):
            key = estimator + '_pixel'
            latest[estimator + '_raw_pixel'] = latest[key]
            if self.pixel_calibration is not None and latest[estimator + '_valid']:
                latest[key] = self.pixel_calibration.apply(estimator, latest[key])
                latest[estimator + '_valid'] = latest[key] is not None
        latest['pulse_index'] = pulse_index
        latest['pl_sample_count'] = count
        latest['pl_valid_window_count'] = valid_count
        return latest

    def _run(self):
        next_pulse = time.monotonic() + self.first_delay_s
        try:
            with ExitStack() as files:
                windows = (files.enter_context((self.output / 'pl_windows.jsonl').open(
                    'a', encoding='utf-8')) if self.output is not None else None)
                pulses = (files.enter_context((self.output / 'buzzer_pulses.jsonl').open(
                    'a', encoding='utf-8')) if self.output is not None and
                          self.buzzer is not None else None)
                try:
                    while not self._stop.is_set():
                        now = time.monotonic()
                        if self.buzzer is not None and now >= next_pulse:
                            status = self.buzzer.status
                            if status['error']:
                                raise RuntimeError('PL buzzer reported an error')
                            if not status['active']:
                                command_before = time.monotonic()
                                tick = self.buzzer.fire(wait=False)
                                command_after = time.monotonic()
                                with self._lock:
                                    self._pulse_index += 1
                                    self._pulse_start = command_after
                                    self._selected = []
                                    index = self._pulse_index
                                if pulses is not None:
                                    pulses.write(json.dumps({
                                        'type': 'pl_buzzer_pulse', 'mode': self.mode,
                                        'index': index, 'utc': datetime.now(timezone.utc).isoformat(),
                                        'monotonic_before_s': command_before,
                                        'monotonic_after_s': command_after,
                                        'fclk3_start_tick': tick,
                                        'width_cycles': self.buzzer.width_cycles,
                                        'width_ms': self.width_ms,
                                    }) + '\n')
                                    pulses.flush()
                                if self.mode == 'pulsed':
                                    next_pulse += self.interval_s
                                    if next_pulse <= command_after:
                                        next_pulse = command_after + self.interval_s
                            elif self.mode == 'pulsed':
                                next_pulse = now + self.interval_s
                        with self._lock:
                            epoch = self._epoch
                        try:
                            with self.tracker_lock:
                                markers = self.tracker.read_markers()
                        except RuntimeError as error:
                            # A single rapidly changing register snapshot is
                            # transient; the next poll can read the next result.
                            if 'changed during five consecutive' not in str(error):
                                raise
                            self._stop.wait(self.poll_s)
                            continue
                        observed = time.monotonic()
                        ids = (markers['pdoa_sequence'], markers['tdoa_event_count'])
                        with self._lock:
                            if epoch != self._epoch:
                                continue
                        if ids != self._last_ids:
                            with self._lock:
                                pulse_index = self._pulse_index
                                pulse_start = self._pulse_start
                            age_ms = ((observed - pulse_start) * 1000.0
                                      if pulse_start is not None else None)
                            event = {
                                'type': 'pl_aoa_result',
                                'utc': datetime.now(timezone.utc).isoformat(),
                                'observed_monotonic_s': observed,
                                'pulse_index': pulse_index if pulse_start is not None else None,
                                'pulse_age_ms': age_ms,
                                **markers,
                            }
                            if (not (self.mode == 'pulsed' and age_ms is not None
                                     and 0 <= age_ms < 30.0) and
                                    (ids[1] != (self._last_ids[1] if self._last_ids else None)
                                     or self._sample_count % 16 == 0)):
                                try:
                                    with self.tracker_lock:
                                        detail = self.tracker.read_results()
                                except RuntimeError as error:
                                    if 'changed during five consecutive' not in str(error):
                                        raise
                                else:
                                    if (detail['pdoa_sequence'], detail['tdoa_event_count']) == ids:
                                        detail.pop('config', None)
                                        event['detail'] = detail
                            if windows is not None:
                                windows.write(json.dumps(event, allow_nan=False) + '\n')
                                windows.flush()
                            with self._lock:
                                if epoch != self._epoch:
                                    continue
                                self._last_ids = ids
                                self._latest = event
                                self._sample_count += 1
                                self._valid_count += int(markers['pdoa_valid'])
                                if (self.mode == 'pulsed' and age_ms is not None and
                                        self.select_start_ms <= age_ms < self.select_end_ms and
                                        markers['pdoa_valid']):
                                    self._selected.append(markers['pdoa_pixel'])
                        elif self._latest is not None:
                            # TDoA validity can expire without a new event ID.
                            with self._lock:
                                if epoch != self._epoch:
                                    continue
                                self._latest['tdoa_valid'] = markers['tdoa_valid']
                                self._latest['tdoa_pixel'] = markers['tdoa_pixel']
                                if self.mode != 'pulsed':
                                    self._latest['pdoa_valid'] = markers['pdoa_valid']
                                    self._latest['pdoa_pixel'] = markers['pdoa_pixel']
                        self._stop.wait(self.poll_s)
                finally:
                    if self.buzzer is not None:
                        if self.buzzer.status['active']:
                            self.buzzer.abort()
        except BaseException as error:
            with self._lock:
                self._error = '{}: {}'.format(type(error).__name__, error)
