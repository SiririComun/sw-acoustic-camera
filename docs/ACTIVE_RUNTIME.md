# Active software runtime map

This document follows the current source tree. It describes software entry
points and dependencies; it does not claim that a particular bitstream has
received new physical acceptance.

## Bounded camera session

`tools/phase11_live_camera.py` is the bounded capture and display entry point.
It takes an explicit `--bit` and `--output`, captures PDM-derived PCM through
the PL DMA, and runs the camera/HDMI path. Its default `--aoa-backend ps`
calculates AoA in software. Selecting `--aoa-backend pl` and
`--marker-backend pl` uses the PL PDoA/TDoA tracker and its independent HDMI
markers. The PL mode can control the buzzer with `--buzzer-mode off`, `pulsed`
or `continuous`; pixel calibration is also applied through the PL monitor.

Main dependencies:

- `pynq_acoustic_camera/continuous_capture.py` manages continuous PCM DMA and
  depends on the shared `RawCaptureError` from `raw_capture.py`.
- `pdm_control.py` provides PDM clock control used by capture setup.
- `pl_fixed_tone.py`, `pl_live_monitor.py` and `pl_video_marker.py` configure
  and read the tracker, map estimates to pixels and control the video marker.
- `pixel_calibration.py` loads optional pixel calibration.
- `tools/phase6_video_perf.py` provides the camera/HDMI video helpers imported
  by the live entry points; the phase-numbered name does not make it obsolete.
- The corresponding overlay must expose the PCM capture/DMA, tracker, buzzer,
  marker and video IP expected by the runtime.

## Continuous live service

`tools/aoa_live.py` provides the `on`, `status` and `off` service commands. The
service uses `ContinuousPcmCapture`, `PLFixedToneTracker`, `PLLiveMonitor`,
`PLVideoMarkerPair`, `PixelCalibration` and the video helper above. It renders
camera video with separate PDoA and TDoA markers and may drive the PL buzzer in
off, pulsed or continuous mode.

With `--auto-frequency`, `StreamingSingleToneDetector` estimates the source
frequency from current PCM windows. The service periodically reviews stable
estimates and reconfigures the PL tracker, so the detector's reported
frequency must continue to represent measured audio. The fixed-tone behavior
in `single_tone.py` is part of this interaction and is kept as implemented in
the current feature work.

## Shared and alternate paths

- `raw_capture.py` remains a shared compatibility layer: continuous capture
  raises its `RawCaptureError` base type, and historical raw-capture tools
  still import it.
- `pdm_control.py` remains in use to start and monitor the PDM clock.
- `phase11_live_camera.py` retains the PS AoA backend as an alternate
  computation path; the PL path is not a reason to remove it.
- `buzzer_pulse.py` and `pulsed_tdoa.py` expose the pulsed-source API described
  in `phase11-pulsed-tdoa.md`. Phase-12 live and diagnostic tools also consume
  continuous capture and video helpers; keep those entry points and their
  documentation available.
- The XADC release loader and packaged notebook/data resources remain part of
  the public distribution. They are outside the current four-microphone
  runtime but retain API and wheel compatibility obligations.

The package initializer uses lazy imports for its public API. Loader classes
and `install_notebooks` remain exported by the same names and in the same
`__all__`; delaying them avoids importing distribution support code during a
basic package import.
