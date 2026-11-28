"""Fixed-frequency PCM correlation and fast square-array AoA for Phase 11 PL."""
import math
import time

import numpy as np


_PAIRS = ((0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 3))
_SIGNED24_FULL_SCALE = float(1 << 23)


class PLFixedToneTracker:
    """Configure the PL PDoA/TDoA tracker and read its projected results.

    All AoA signal processing stays in PL. The PS programs runtime parameters,
    starts/stops the trackers, and reads pixel coordinates for the video GPIO.
    """

    CTRL = 0x00
    PHASE_INCREMENT = 0x04
    STATUS = 0x08
    WINDOW_FRAMES = 0x0C
    IQ_BASE = 0x10
    IQ_WORDS = 8
    TOA_THRESHOLDS = (0x54, 0x58, 0x5C, 0x60)
    MIN_IQ_MAGNITUDE = 0x64
    TOA_TIMEOUT_FRAMES = 0x68
    PDOA_SCALE_X_Q16 = 0x6C
    PDOA_SCALE_Y_Q16 = 0x70
    TDOA_SCALE_X_Q16 = 0x74
    TDOA_SCALE_Y_Q16 = 0x78
    PIXEL_CENTER_X = 0x7C
    PIXEL_CENTER_Y = 0x80
    PIXELS_PER_SINE_X = 0x84
    PIXELS_PER_SINE_Y = 0x88
    PDOA_STATUS = 0x8C
    PDOA_DIRECTION_X_Q16 = 0x90
    PDOA_DIRECTION_Y_Q16 = 0x94
    PDOA_PIXEL = 0x98
    TDOA_STATUS = 0x9C
    TDOA_DIRECTION_X_Q16 = 0xA0
    TDOA_DIRECTION_Y_Q16 = 0xA4
    TDOA_PIXEL = 0xA8
    TOA_ARRIVALS = (0xAC, 0xB0, 0xB4, 0xB8)
    TDOA_DELTA_X_FRAMES = 0xBC
    TDOA_DELTA_Y_FRAMES = 0xC0
    TDOA_EVENT_COUNT = 0xC4
    TDOA_HOLD_FRAMES = 0xC8
    TDOA_PAIR_LAGS = (0xCC, 0xD0, 0xD4, 0xD8)
    TDOA_CORRELATION_QUALITY = 0xDC
    TDOA_CORRELATION_ID = 0xE0
    PDOA_BIAS_X_Q16 = 0xE4
    PDOA_BIAS_Y_Q16 = 0xE8
    TDOA_BIAS_X_Q16 = 0xEC
    TDOA_BIAS_Y_Q16 = 0xF0
    AOA2_ID = 0xF4
    PDOA_RESULT_SEQUENCE = 0xF8
    AOA3_ID = 0xFC
    CLOCK_HZ = 48_000
    DEFAULT_RADIUS_PX = 18

    def __init__(self, mmio):
        if not callable(getattr(mmio, 'read', None)) or not callable(getattr(mmio, 'write', None)):
            raise TypeError('mmio must provide read(offset) and write(offset, value)')
        self._mmio = mmio
        self._has_correlation = None
        self._has_result_sequence = None

    @classmethod
    def from_overlay(cls, overlay):
        """Attach to an already loaded Phase 11 overlay; never loads a BIT."""
        if not callable(getattr(overlay, 'is_loaded', None)) or not overlay.is_loaded():
            raise RuntimeError('The fixed-tone overlay must already be loaded')
        try:
            ip = overlay.ip_dict['acoustic_pcm_iq_tracker']
        except (AttributeError, KeyError) as error:
            raise RuntimeError('Overlay HWH does not expose acoustic_pcm_iq_tracker') from error
        from pynq import MMIO
        return cls(MMIO(int(ip['phys_addr']), int(ip['addr_range'])))

    @staticmethod
    def phase_increment(frequency_hz, sample_rate_hz=CLOCK_HZ):
        if (isinstance(frequency_hz, bool) or not isinstance(frequency_hz, (int, float))
                or not math.isfinite(frequency_hz) or not 1000.0 <= frequency_hz <= 3000.0):
            raise ValueError('frequency_hz must be finite and within 1000..3000 Hz')
        if (isinstance(sample_rate_hz, bool) or not isinstance(sample_rate_hz, (int, float))
                or not math.isfinite(sample_rate_hz) or sample_rate_hz <= 6000.0):
            raise ValueError('sample_rate_hz must be finite and greater than 6000 Hz')
        return int(round(float(frequency_hz) / float(sample_rate_hz) * (1 << 32))) & 0xFFFFFFFF

    def configure(self, frequency_hz, sample_rate_hz=CLOCK_HZ, *,
                  baseline_x_mm=50.0, baseline_y_mm=50.0,
                  speed_of_sound_m_s=343.2, width=640, height=480,
                  hfov_deg=70.0, vfov_deg=50.0,
                  axis_sign_x=-1, axis_sign_y=-1,
                  pdoa_bias_x_q16=0, pdoa_bias_y_q16=0,
                  tdoa_bias_x_q16=0, tdoa_bias_y_q16=0,
                  window_frames=128, toa_threshold=50000,
                  min_iq_magnitude=25000, toa_timeout_ms=500.0,
                  tdoa_hold_ms=100.0, pdoa=True, tdoa=True):
        """Write parameters to PL, clear state, and start selected pipelines.

        Geometry calibration can be updated by calling this again; the tracker
        is stopped while all registers are rewritten, so a measurement never
        uses a partially updated parameter set.
        """
        increment = self.phase_increment(frequency_hz, sample_rate_hz)
        if not (0 < baseline_x_mm <= 500 and 0 < baseline_y_mm <= 500):
            raise ValueError('baselines must be in 0..500 mm')
        if not math.isfinite(speed_of_sound_m_s) or not 250 <= speed_of_sound_m_s <= 400:
            raise ValueError('speed_of_sound_m_s must be finite and within 250..400 m/s')
        if type(width) is not int or not 16 <= width <= 1024:
            raise ValueError('width must be an integer in 16..1024 pixels')
        if type(height) is not int or not 16 <= height <= 1024:
            raise ValueError('height must be an integer in 16..1024 pixels')
        if (not math.isfinite(hfov_deg) or not 1 < hfov_deg < 170 or
                not math.isfinite(vfov_deg) or not 1 < vfov_deg < 170):
            raise ValueError('camera FOV must be finite and within 1..170 degrees')
        if axis_sign_x not in (-1, 1) or axis_sign_y not in (-1, 1):
            raise ValueError('axis signs must be -1 or +1')
        biases = (pdoa_bias_x_q16, pdoa_bias_y_q16,
                  tdoa_bias_x_q16, tdoa_bias_y_q16)
        if any(type(value) is not int or abs(value) > 65536 for value in biases):
            raise ValueError('direction biases must be integer Q16 values within -65536..65536')
        if type(window_frames) is not int or not 16 <= window_frames <= 2048:
            raise ValueError('window_frames must be an integer in 16..2048')
        if (type(toa_threshold) is int):
            thresholds = (toa_threshold,) * 4
        else:
            thresholds = tuple(toa_threshold)
        if len(thresholds) != 4 or any(type(v) is not int or not 0 <= v < (1 << 24)
                                       for v in thresholds):
            raise ValueError('toa_threshold must be 0..2^24-1 or four such values')
        if type(min_iq_magnitude) is not int or not 0 <= min_iq_magnitude < (1 << 32):
            raise ValueError('min_iq_magnitude must be an unsigned 32-bit integer')
        if not math.isfinite(toa_timeout_ms) or toa_timeout_ms <= 0:
            raise ValueError('toa_timeout_ms must be positive')
        if not math.isfinite(tdoa_hold_ms) or tdoa_hold_ms < 0:
            raise ValueError('tdoa_hold_ms must be non-negative')

        base_x = baseline_x_mm / 1000.0
        base_y = baseline_y_mm / 1000.0
        pdoa_x = axis_sign_x * int(round(speed_of_sound_m_s /
                           (2.0 * math.pi * frequency_hz * base_x) * 65536.0))
        pdoa_y = axis_sign_y * int(round(speed_of_sound_m_s /
                           (2.0 * math.pi * frequency_hz * base_y) * 65536.0))
        tdoa_x = axis_sign_x * int(round(speed_of_sound_m_s / (sample_rate_hz * base_x) * 65536.0))
        tdoa_y = axis_sign_y * int(round(speed_of_sound_m_s / (sample_rate_hz * base_y) * 65536.0))
        focal_x = int(round(width / (2.0 * math.tan(math.radians(hfov_deg) / 2.0))))
        focal_y = int(round(height / (2.0 * math.tan(math.radians(vfov_deg) / 2.0))))
        if not 1 <= focal_x <= 1023 or not 1 <= focal_y <= 1023:
            raise ValueError('camera FOV needs a projection scale outside the 10-bit PL register')
        toa_timeout_frames = int(round(toa_timeout_ms * sample_rate_hz / 1000.0))
        tdoa_hold_frames = int(round(tdoa_hold_ms * sample_rate_hz / 1000.0))
        if any(not 0 < abs(value) < (1 << 31) for value in
               (pdoa_x, pdoa_y, tdoa_x, tdoa_y)) or not 0 < toa_timeout_frames < (1 << 31):
            raise ValueError('geometry/frequency coefficients do not fit PL register ranges')
        if not 0 <= tdoa_hold_frames < (1 << 32):
            raise ValueError('tdoa_hold_ms exceeds the PL timer range')

        try:
            aoa2_available = int(self._mmio.read(self.AOA2_ID)) == 0x414F4132
        except (OSError, RuntimeError, ValueError):
            aoa2_available = False
        if not aoa2_available:
            raise RuntimeError('corrected vertical projection requires an AOA2 BIT/HWH')

        self._mmio.write(self.CTRL, 0)
        self._mmio.write(self.PHASE_INCREMENT, increment)
        self._mmio.write(self.WINDOW_FRAMES, window_frames)
        for address, threshold in zip(self.TOA_THRESHOLDS, thresholds):
            self._mmio.write(address, threshold)
        self._mmio.write(self.MIN_IQ_MAGNITUDE, min_iq_magnitude)
        self._mmio.write(self.TOA_TIMEOUT_FRAMES, toa_timeout_frames)
        self._mmio.write(self.PDOA_SCALE_X_Q16, pdoa_x & 0xFFFFFFFF)
        self._mmio.write(self.PDOA_SCALE_Y_Q16, pdoa_y & 0xFFFFFFFF)
        self._mmio.write(self.TDOA_SCALE_X_Q16, tdoa_x & 0xFFFFFFFF)
        self._mmio.write(self.TDOA_SCALE_Y_Q16, tdoa_y & 0xFFFFFFFF)
        self._mmio.write(self.PIXEL_CENTER_X, width // 2)
        self._mmio.write(self.PIXEL_CENTER_Y, height // 2)
        self._mmio.write(self.PIXELS_PER_SINE_X, focal_x)
        self._mmio.write(self.PIXELS_PER_SINE_Y, focal_y)
        for address, bias in zip((self.PDOA_BIAS_X_Q16, self.PDOA_BIAS_Y_Q16,
                                  self.TDOA_BIAS_X_Q16, self.TDOA_BIAS_Y_Q16), biases):
            self._mmio.write(address, bias & 0xFFFFFFFF)
        self._mmio.write(self.TDOA_HOLD_FRAMES, tdoa_hold_frames)
        self._mmio.write(self.CTRL, 0x2)  # clear while disabled
        control = 0x1 | (0x4 if pdoa else 0) | (0x8 if tdoa else 0)
        self._mmio.write(self.CTRL, control)
        self._frequency_hz = float(frequency_hz)
        self._sample_rate_hz = float(sample_rate_hz)
        self._config = {
            'frequency_hz': self._frequency_hz,
            'sample_rate_hz': self._sample_rate_hz,
            'baseline_x_mm': float(baseline_x_mm),
            'baseline_y_mm': float(baseline_y_mm),
            'speed_of_sound_m_s': float(speed_of_sound_m_s),
            'window_frames': window_frames,
            'toa_threshold_per_channel': list(thresholds),
            'min_iq_magnitude': min_iq_magnitude,
            'toa_timeout_ms': float(toa_timeout_ms),
            'tdoa_hold_ms': float(tdoa_hold_ms),
            'pdoa_enabled': bool(pdoa), 'tdoa_enabled': bool(tdoa),
            'pixel_center': [width // 2, height // 2],
            'pixels_per_direction_unit': [focal_x, focal_y],
            'camera_fov_deg': [float(hfov_deg), float(vfov_deg)],
            'axis_sign': [axis_sign_x, axis_sign_y],
            'direction_bias_q16': {'pdoa_x': pdoa_bias_x_q16,
                                   'pdoa_y': pdoa_bias_y_q16,
                                   'tdoa_x': tdoa_bias_x_q16,
                                   'tdoa_y': tdoa_bias_y_q16},
            'aoa2_available': aoa2_available,
            'scale_q16': {'pdoa_x': pdoa_x, 'pdoa_y': pdoa_y,
                          'tdoa_x': tdoa_x, 'tdoa_y': tdoa_y},
        }
        return increment

    def set_modes(self, *, enabled=True, pdoa=True, tdoa=True, clear=False):
        """Toggle live PL estimators without changing any other parameter."""
        control = ((1 if enabled else 0) | (4 if pdoa else 0) |
                   (8 if tdoa else 0) | (2 if clear else 0))
        self._mmio.write(self.CTRL, control)

    def retune_frequency(self, frequency_hz):
        """Update the PDoA reference and scale without clearing TDoA state.

        PDoA is paused for two I/Q windows so no result mixes old and new
        reference frequencies. The TDoA event detector remains enabled.
        Return whether the hardware register values changed.
        """
        if self.config is None:
            raise RuntimeError('Configure the PL tracker before retuning')
        increment = self.phase_increment(frequency_hz)
        config = self._config
        scale_x = config['axis_sign'][0] * int(round(
            config['speed_of_sound_m_s'] /
            (2.0 * math.pi * frequency_hz * config['baseline_x_mm'] / 1000.0)
            * 65536.0))
        scale_y = config['axis_sign'][1] * int(round(
            config['speed_of_sound_m_s'] /
            (2.0 * math.pi * frequency_hz * config['baseline_y_mm'] / 1000.0)
            * 65536.0))
        if any(not 0 < abs(scale) < (1 << 31) for scale in (scale_x, scale_y)):
            raise ValueError('Retuned PDoA scale is outside the PL register range')
        if (increment == self.phase_increment(self._frequency_hz) and
                scale_x == config['scale_q16']['pdoa_x'] and
                scale_y == config['scale_q16']['pdoa_y']):
            return False
        self.set_modes(enabled=True, pdoa=False,
                       tdoa=config['tdoa_enabled'])
        try:
            self._mmio.write(self.PHASE_INCREMENT, increment)
            self._mmio.write(self.PDOA_SCALE_X_Q16, scale_x & 0xFFFFFFFF)
            self._mmio.write(self.PDOA_SCALE_Y_Q16, scale_y & 0xFFFFFFFF)
            if (self._mmio.read(self.PHASE_INCREMENT) != increment or
                    self._mmio.read(self.PDOA_SCALE_X_Q16) != (scale_x & 0xFFFFFFFF) or
                    self._mmio.read(self.PDOA_SCALE_Y_Q16) != (scale_y & 0xFFFFFFFF)):
                raise RuntimeError('PL frequency retune register readback failed')
            time.sleep((2 * config['window_frames'] + 1) / self.CLOCK_HZ)
        except BaseException:
            self.disable()
            raise
        self.set_modes(enabled=True, pdoa=config['pdoa_enabled'],
                       tdoa=config['tdoa_enabled'])
        self._frequency_hz = float(frequency_hz)
        config['frequency_hz'] = self._frequency_hz
        config['scale_q16']['pdoa_x'] = scale_x
        config['scale_q16']['pdoa_y'] = scale_y
        return True

    def disable(self):
        self._mmio.write(self.CTRL, 0)

    @property
    def config(self):
        return dict(self._config) if hasattr(self, '_config') else None

    @property
    def window_frames(self):
        return int(self._mmio.read(self.WINDOW_FRAMES))

    @property
    def status_word(self):
        return int(self._mmio.read(self.STATUS))

    @property
    def sequence(self):
        return (self.status_word >> 8) & 0xFFFFFF

    def read_iq(self):
        """Return four signed I/Q words in unchanged PCM channel order."""
        words = [int(self._mmio.read(self.IQ_BASE + 4 * index))
                 for index in range(self.IQ_WORDS)]
        signed = [value - (1 << 32) if value & (1 << 31) else value for value in words]
        return np.asarray(signed, dtype=np.int64).reshape(4, 2)

    @staticmethod
    def _signed32(value):
        value = int(value) & 0xFFFFFFFF
        return value - (1 << 32) if value & (1 << 31) else value

    @staticmethod
    def _pixel(value):
        value = int(value)
        return value & 0x3FF, (value >> 10) & 0x3FF

    def _result_sequence_available(self):
        if self._has_result_sequence is None:
            try:
                self._has_result_sequence = int(self._mmio.read(self.AOA3_ID)) == 0x414F4133
            except (OSError, RuntimeError, ValueError):
                self._has_result_sequence = False
        return self._has_result_sequence

    def _read_result_ids(self):
        # AOA3 reports the sequence of the *completed* PDoA projection.
        # Older bitstreams expose only the I/Q window sequence, which may run
        # briefly ahead of the projected pixel.
        pdoa = (int(self._mmio.read(self.PDOA_RESULT_SEQUENCE)) & 0xFFFFFF
                if self._result_sequence_available() else self.sequence)
        return pdoa, int(self._mmio.read(self.TDOA_EVENT_COUNT))

    def read_markers(self):
        """Read one coherent pair of PL results, retrying concurrent updates."""
        for _ in range(5):
            before = self._read_result_ids()
            pdoa_status = int(self._mmio.read(self.PDOA_STATUS))
            pdoa_pixel = self._pixel(self._mmio.read(self.PDOA_PIXEL))
            tdoa_status = int(self._mmio.read(self.TDOA_STATUS))
            tdoa_pixel = self._pixel(self._mmio.read(self.TDOA_PIXEL))
            after = self._read_result_ids()
            if before == after:
                return {
                    'pdoa_valid': bool(pdoa_status & 1),
                    'pdoa_pixel': pdoa_pixel,
                    'pdoa_sequence': after[0],
                    'tdoa_valid': bool(tdoa_status & 1),
                    'tdoa_pixel': tdoa_pixel,
                    'tdoa_event_count': after[1],
                    'pdoa_result_sequence_available': self._result_sequence_available(),
                }
        raise RuntimeError('PL results changed during five consecutive marker reads')

    def read_results(self):
        """Read detailed PL registers without mixing consecutive results."""
        for _ in range(5):
            markers = self.read_markers()
            result = {
                **markers,
                'pdoa_direction_q16': [
                    self._signed32(self._mmio.read(self.PDOA_DIRECTION_X_Q16)),
                    self._signed32(self._mmio.read(self.PDOA_DIRECTION_Y_Q16))],
                'tdoa_direction_q16': [
                    self._signed32(self._mmio.read(self.TDOA_DIRECTION_X_Q16)),
                    self._signed32(self._mmio.read(self.TDOA_DIRECTION_Y_Q16))],
                'toa_offsets_frames': [int(self._mmio.read(address))
                                       for address in self.TOA_ARRIVALS],
                'tdoa_delta_frames': [
                    self._signed32(self._mmio.read(self.TDOA_DELTA_X_FRAMES)),
                    self._signed32(self._mmio.read(self.TDOA_DELTA_Y_FRAMES))],
                'config': self.config,
            }
            if self._has_correlation is None:
                try:
                    self._has_correlation = (
                        int(self._mmio.read(self.TDOA_CORRELATION_ID)) == 0x54444F31)
                except (OSError, RuntimeError, ValueError):
                    self._has_correlation = False
            if self._has_correlation:
                result['tdoa_pair_lags_frames'] = [
                    self._signed32(self._mmio.read(address))
                    for address in self.TDOA_PAIR_LAGS]
                result['tdoa_correlation_quality'] = bool(
                    self._mmio.read(self.TDOA_CORRELATION_QUALITY) & 1)
            after = self.read_markers()
            if (markers['pdoa_sequence'] == after['pdoa_sequence'] and
                    markers['tdoa_event_count'] == after['tdoa_event_count']):
                return result
        raise RuntimeError('PL results changed during five consecutive detail reads')


def estimate_dominant_frequency(samples, sample_rate_hz, *, minimum_hz=2200.0,
                                maximum_hz=2800.0, minimum_level_dbfs=-80.0,
                                minimum_prominence_db=10.0):
    """Estimate the common tone once from signed-24 PCM, usually during pulse 1."""
    values = np.asarray(samples)
    if (values.dtype != np.dtype('int32') or values.ndim != 2
            or values.shape[1] != 4 or len(values) < 1024):
        raise ValueError('Expected at least 1024 signed-24 int32 PCM frames (N,4)')
    if np.any(values < -(1 << 23)) or np.any(values >= (1 << 23)):
        raise ValueError('PCM values are not sign-extended signed24')
    if (not math.isfinite(sample_rate_hz) or sample_rate_hz <= 6000
            or not 0 < minimum_hz < maximum_hz < sample_rate_hz / 2):
        raise ValueError('Sample rate or calibration band is invalid')

    x = values.astype(np.float64)
    x -= np.mean(x, axis=0, keepdims=True)
    window = np.hanning(len(x))
    spectrum = np.abs(np.fft.rfft(x * window[:, None], axis=0))
    frequencies = np.fft.rfftfreq(len(x), 1.0 / sample_rate_hz)
    band = np.flatnonzero((frequencies >= minimum_hz) & (frequencies <= maximum_hz))
    if len(band) < 5:
        raise ValueError('Calibration window has insufficient frequency resolution')
    power = np.mean(spectrum[band] ** 2, axis=1)
    local_index = int(np.argmax(power))
    index = int(band[local_index])
    if local_index in (0, len(band) - 1) or index <= 0 or index >= len(frequencies) - 1:
        raise RuntimeError('Dominant peak lies at the edge of the allowed calibration band')

    log_power = np.log(np.maximum(power, np.finfo(float).tiny))
    left, center, right = log_power[local_index - 1:local_index + 2]
    denominator = left - 2.0 * center + right
    offset = 0.0 if abs(denominator) < 1e-15 else 0.5 * (left - right) / denominator
    frequency_hz = float((index + offset) * sample_rate_hz / len(x))

    exclusion = np.abs(frequencies[band] - frequencies[index]) >= 3.0 * sample_rate_hz / len(x)
    floor_power = float(np.median(power[exclusion])) if np.any(exclusion) else 0.0
    peak_power = float(power[local_index])
    prominence_db = 10.0 * math.log10(max(peak_power, 1e-30) / max(floor_power, 1e-30))

    coherent_gain = float(np.sum(window))
    amplitudes = 2.0 * spectrum[index] / max(coherent_gain, 1.0)
    levels_dbfs = 20.0 * np.log10(np.maximum(
        amplitudes / math.sqrt(2.0) / _SIGNED24_FULL_SCALE, 1e-15))
    supporting = int(np.count_nonzero(levels_dbfs >= minimum_level_dbfs))
    if supporting < 3 or prominence_db < minimum_prominence_db:
        raise RuntimeError('Startup pulse did not establish a common tone in three channels: '
                           'support={}, prominence={:.1f} dB'.format(supporting, prominence_db))
    return {
        'frequency_hz': frequency_hz,
        'sample_rate_hz': float(sample_rate_hz),
        'supporting_channels': supporting,
        'level_dbfs_by_channel': levels_dbfs.tolist(),
        'prominence_db': prominence_db,
        'window_frames': len(x),
        'method': 'one Hann-windowed four-channel FFT at startup; fixed frequency thereafter',
        'search_band_hz': [float(minimum_hz), float(maximum_hz)],
    }


def _wrap_phase(value):
    return math.atan2(math.sin(value), math.cos(value))


def _circular_mean(values):
    return math.atan2(sum(math.sin(value) for value in values),
                      sum(math.cos(value) for value in values))


def estimate_square_array_aoa(iq, frequency_hz, *, sample_rate_hz=48_000.0,
                              positions_m=((-0.025, 0.025, 0.0),
                                           (0.025, 0.025, 0.0),
                                           (0.025, -0.025, 0.0),
                                           (-0.025, -0.025, 0.0)),
                              pcm_channels_by_port=(0, 1, 2, 3),
                              speed_of_sound_m_s=343.2,
                              min_iq_magnitude=150_000.0,
                              max_phase_residual_rad=0.25):
    """Compute a fast provisional bearing from PL I/Q and all six pair phases.

    Side pairs provide the two direction cosines for the reported square array;
    opposite sides are averaged circularly and both diagonals check the fit.
    PCM data and channel order are never modified.
    """
    values = np.asarray(iq)
    positions = np.asarray(positions_m, dtype=np.float64)
    if values.shape != (4, 2) or not np.issubdtype(values.dtype, np.number):
        raise ValueError('iq must be a numeric (4,2) array in PCM channel order')
    if positions.shape != (4, 3) or not np.isfinite(positions).all():
        raise ValueError('positions_m must contain four finite three-dimensional ports')
    if (tuple(sorted(pcm_channels_by_port)) != (0, 1, 2, 3)
            or len(pcm_channels_by_port) != 4):
        raise ValueError('pcm_channels_by_port must map ports to PCM channels 0,1,2,3')
    if (not math.isfinite(frequency_hz) or not 1000 <= frequency_hz <= 3000
            or not math.isfinite(speed_of_sound_m_s) or speed_of_sound_m_s <= 0):
        raise ValueError('Frequency and speed of sound are invalid')

    channels = np.asarray(pcm_channels_by_port, dtype=np.int64)
    phasors = values[:, 0].astype(np.float64) + 1j * values[:, 1].astype(np.float64)
    port_phasors = phasors[channels]
    magnitudes = np.abs(port_phasors)
    supported = magnitudes >= min_iq_magnitude
    result = {
        'status': None, 'direction': None, 'azimuth_deg': None,
        'elevation_deg': None, 'frequency_hz': float(frequency_hz),
        'sample_rate_hz': float(sample_rate_hz),
        'geometry_provenance': 'reported_provisional',
        'pcm_channels_by_port': [int(channel) for channel in channels],
        'iq_magnitude_by_port': magnitudes.tolist(),
        'supported_by_port': supported.tolist(), 'pair_phases_rad': [],
        'phase_fit_rms_rad': None,
    }
    if not np.any(supported):
        result['status'] = 'NO_TONE'
        return result
    if not np.all(supported):
        result['status'] = 'INSUFFICIENT_CHANNELS'
        return result

    observed = {}
    for i, j in _PAIRS:
        observed[(i, j)] = _wrap_phase(np.angle(port_phasors[j] * np.conj(port_phasors[i])))

    # Preserve the documented Mic1..Mic4 map and 50 mm square orientation.
    top = positions[1] - positions[0]
    bottom = positions[2] - positions[3]
    left = positions[3] - positions[0]
    right = positions[2] - positions[1]
    side_x = 0.5 * (np.linalg.norm(top[:2]) + np.linalg.norm(bottom[:2]))
    side_y = 0.5 * (np.linalg.norm(left[:2]) + np.linalg.norm(right[:2]))
    if (side_x <= 0 or side_y <= 0
            or abs(top[1]) > 1e-6 or abs(bottom[1]) > 1e-6
            or abs(left[0]) > 1e-6 or abs(right[0]) > 1e-6
            or top[0] <= 0 or bottom[0] <= 0 or left[1] >= 0 or right[1] >= 0):
        result['status'] = 'INVALID_GEOMETRY'
        return result

    phase_x = _circular_mean([observed[(0, 1)], _wrap_phase(-observed[(2, 3)])])
    phase_y = _circular_mean([_wrap_phase(-observed[(0, 3)]),
                              _wrap_phase(-observed[(1, 2)])])
    wave_number = 2.0 * math.pi * frequency_hz / speed_of_sound_m_s
    ux = phase_x / (wave_number * side_x)
    uy = phase_y / (wave_number * side_y)
    if ux * ux + uy * uy > 1.0 + 1e-9:
        result['status'] = 'INCONSISTENT_PAIRS'
        return result
    uz = math.sqrt(max(0.0, 1.0 - ux * ux - uy * uy))
    direction = np.asarray((ux, uy, uz))
    residuals = []
    for (i, j), phase in observed.items():
        predicted = wave_number * float(np.dot(positions[j] - positions[i], direction))
        residual = _wrap_phase(phase - predicted)
        residuals.append(residual)
        result['pair_phases_rad'].append({
            'ports': [i + 1, j + 1],
            'pcm_channels': [int(channels[i]), int(channels[j])],
            'observed_rad': phase,
            'predicted_rad': _wrap_phase(predicted),
            'residual_rad': residual,
        })
    fit_rms = math.sqrt(float(np.mean(np.square(residuals))))
    result['phase_fit_rms_rad'] = fit_rms
    if fit_rms > max_phase_residual_rad:
        result['status'] = 'INCONSISTENT_PAIRS'
        return result
    result['status'] = 'VALID_PROVISIONAL'
    result['direction'] = direction.tolist()
    result['azimuth_deg'] = math.degrees(math.atan2(ux, uz))
    result['elevation_deg'] = math.degrees(math.atan2(uy, math.hypot(ux, uz)))
    return result
