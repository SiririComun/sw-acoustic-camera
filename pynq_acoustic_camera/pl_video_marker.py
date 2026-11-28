"""Control the Phase 11 PL marker through its one-word AXI GPIO register."""


class PLVideoMarker:
    """Pack one projected marker into the PL video overlay configuration.

    Bit layout matches ``acoustic_video_marker.vhd``:
    enable[31], radius[25:20], y[19:10], x[9:0].
    """

    def __init__(self, gpio, radius_px=6):
        if type(radius_px) is not int or not 0 <= radius_px <= 63:
            raise ValueError('radius_px must be an integer in 0..63')
        self._channel = gpio.channel1
        self._radius = radius_px
        self._last_word = None
        self._channel.setdirection('out')
        self.set_pixel(None)

    def set_pixel(self, pixel):
        """Enable the point at ``(x, y)`` or disable it with ``None``."""
        if pixel is None:
            word = 0
        else:
            if (len(pixel) != 2 or any(type(value) is not int for value in pixel)
                    or any(value < 0 or value > 1023 for value in pixel)):
                raise ValueError('pixel must contain two integer coordinates in 0..1023')
            x, y = pixel
            word = (1 << 31) | (self._radius << 20) | (y << 10) | x
        if word != self._last_word:
            self._channel.write(word, 0xFFFFFFFF)
            self._last_word = word
        return word


class PLVideoMarkerPair:
    """Route two independently enabled PL estimates to the HDMI glow overlay.

    AXI GPIO channel 1 carries the red PDoA marker and channel 2 carries the
    cyan TDoA marker. The PS only forwards PL-computed pixel coordinates and
    applies the user's visibility selection.
    """

    def __init__(self, gpio, radius_px=18):
        if type(radius_px) is not int or not 0 <= radius_px <= 63:
            raise ValueError('radius_px must be an integer in 0..63')
        channel1 = getattr(gpio, 'channel1', None)
        channel2 = getattr(gpio, 'channel2', None)
        if channel1 is None or channel2 is None:
            raise RuntimeError('The overlay must expose dual-channel acoustic_marker_gpio')
        self._channels = (channel1, channel2)
        self._radius = radius_px
        self._last_words = (None, None)
        for channel in self._channels:
            channel.setdirection('out')
        self.set_pixels(None, None)

    def _pack(self, pixel, enabled):
        if not enabled or pixel is None:
            return 0
        if (len(pixel) != 2 or any(type(value) is not int for value in pixel)
                or any(value < 0 or value > 1023 for value in pixel)):
            raise ValueError('pixel must contain two integer coordinates in 0..1023')
        x, y = pixel
        return (1 << 31) | (self._radius << 20) | (y << 10) | x

    def set_pixels(self, pdoa_pixel, tdoa_pixel, *, show_pdoa=True, show_tdoa=True):
        """Set either marker independently; ``None`` or false hides it."""
        words = (self._pack(pdoa_pixel, bool(show_pdoa)),
                 self._pack(tdoa_pixel, bool(show_tdoa)))
        for index, (channel, word) in enumerate(zip(self._channels, words)):
            if word != self._last_words[index]:
                channel.write(word, 0xFFFFFFFF)
        self._last_words = words
        return words
