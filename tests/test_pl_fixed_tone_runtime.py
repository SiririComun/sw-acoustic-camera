import unittest

from pynq_acoustic_camera.pl_fixed_tone import PLFixedToneTracker
from pynq_acoustic_camera.pl_video_marker import PLVideoMarkerPair


class FakeMmio:
    def __init__(self):
        self.registers = {}
        self.writes = []

    def write(self, offset, value):
        self.registers[offset] = value & 0xFFFFFFFF
        self.writes.append((offset, value & 0xFFFFFFFF))

    def read(self, offset):
        return self.registers.get(offset, 0)


class FakeChannel:
    def __init__(self):
        self.direction = None
        self.value = None

    def setdirection(self, direction):
        self.direction = direction

    def write(self, value):
        self.value = value


class FakeGpio:
    def __init__(self):
        self.channel1 = FakeChannel()
        self.channel2 = FakeChannel()


class PLRuntimeTests(unittest.TestCase):
    def test_ps_programs_runtime_parameters_used_by_pl(self):
        mmio = FakeMmio()
        tracker = PLFixedToneTracker(mmio)
        increment = tracker.configure(1550.0, window_frames=128,
                                      baseline_x_mm=50.0, baseline_y_mm=40.0,
                                      toa_threshold=(10000, 20000, 30000, 40000))
        self.assertEqual(mmio.read(tracker.PHASE_INCREMENT), increment)
        self.assertEqual(mmio.read(tracker.WINDOW_FRAMES), 128)
        self.assertEqual([mmio.read(a) for a in tracker.TOA_THRESHOLDS],
                         [10000, 20000, 30000, 40000])
        self.assertAlmostEqual(mmio.read(tracker.PDOA_SCALE_X_Q16),
                               round(343.2 / (2 * 3.141592653589793 * 1550 * 0.05) * 65536))
        self.assertEqual(mmio.read(tracker.CTRL), 0xD)
        self.assertEqual(tracker.config['pdoa_enabled'], True)
        self.assertEqual(tracker.config['tdoa_enabled'], True)

    def test_readback_is_pl_pixel_output_and_marker_visibility_is_independent(self):
        mmio = FakeMmio()
        tracker = PLFixedToneTracker(mmio)
        mmio.registers[tracker.PDOA_STATUS] = 1
        mmio.registers[tracker.PDOA_PIXEL] = (240 << 10) | 420
        mmio.registers[tracker.TDOA_STATUS] = 1
        mmio.registers[tracker.TDOA_PIXEL] = (240 << 10) | 310
        markers = tracker.read_markers()
        self.assertEqual(markers['pdoa_pixel'], (420, 240))
        self.assertEqual(markers['tdoa_pixel'], (310, 240))

        gpio = FakeGpio()
        pair = PLVideoMarkerPair(gpio, radius_px=18)
        words = pair.set_pixels(markers['pdoa_pixel'], markers['tdoa_pixel'],
                                show_pdoa=True, show_tdoa=False)
        self.assertNotEqual(words[0], 0)
        self.assertEqual(words[1], 0)
        self.assertEqual(gpio.channel1.direction, 'out')
        self.assertEqual(gpio.channel2.direction, 'out')
        pair.set_pixels(markers['pdoa_pixel'], markers['tdoa_pixel'],
                         show_pdoa=False, show_tdoa=True)
        self.assertEqual(gpio.channel1.value, 0)
        self.assertNotEqual(gpio.channel2.value, 0)


if __name__ == '__main__':
    unittest.main()
