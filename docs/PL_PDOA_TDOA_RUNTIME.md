# Running the PL PDoA/TDoA camera path

`PLFixedToneTracker` writes runtime parameters into `acoustic_pcm_iq_tracker`
through AXI-Lite. The tracker performs I/Q correlation, phase extraction,
per-channel pulse-window detection, bounded PCM correlation for TDoA, direction projection and
pixel-coordinate calculation in PL. Python does not estimate a frequency
spectrum or AoA in this mode; it drains DMA packets, reads the result registers
and forwards PL pixel coordinates to the HDMI marker GPIO.

The tracker configuration can be changed without rebuilding the bitstream by
calling `configure()` with the new frequency, thresholds, integration window,
baseline and projection. The helper disables the trackers while it writes the
register set, clears the event state, then enables the selected pipelines.
The R14 sweep showed the horizontal display direction reversed: the new default
`--axis-sign-x -1` changes both estimator coefficients. The new RTL subtracts
the vertical direction when converting it to screen `y`; the matching default
`--axis-sign-y -1` therefore gives positive direction for an upward source
while retaining the observed vertical screen order. These are
empirical settings for the present wiring and angle convention, not proof of
the provisional PCM channel map. Both signs are recorded with each run and
can be overridden after checking the physical map.

PL projection now uses focal-length approximations from `--hfov-deg` and
`--vfov-deg` instead of half the image width and height. At 640x480 with
70°x50° FOV, the scales change from (320,240) to approximately (457,515)
pixels per direction unit. The PL still computes a linear projection in
direction sine; it does not divide by depth as a pinhole camera would. FOV,
camera rotation, lens distortion and lens-to-array offset must be measured
before treating marker pixels as a calibrated overlay.

The new `AOA2` source adds signed Q16 direction-bias registers at E4–F0 and
rejects a TDoA event if the two correlations for either axis disagree by more
than one PCM frame. Biases default to zero; use the four `--*-bias-*-q16`
options only after measuring a repeatable on-axis error for each estimator.
One Q16 unit is 1/65536 of a direction unit. The updated driver requires a new
BIT/HWH because the vertical pixel convention also changed. The R14 bitstream
lacks these registers and the pair-consistency gate.
The zero offsets and transverse leakage in R14 have not been attributed
uniquely to wiring, geometry, electronics or reflections.
Use `set_modes()` to switch PDoA/TDoA on or off without changing other values.
`read_results()` includes direction Q16 values, four pulse-relative envelope
crossing offsets (diagnostic only), correlation-based TDoA deltas and the
PL-computed screen points. When the `TDO1` map is present, it also records
the four pair lags and correlation quality flag. The correlation candidate requires a new BIT/HWH;
R13 still uses the faulty threshold crossing times as delays.

The live HDMI runner can use the PL estimator and either or both markers:

```bash
python3 tools/phase11_live_camera.py \
  --bit /path/to/base.bit \
  --output /path/to/new-run-directory \
  --duration-seconds 30 \
  --aoa-backend pl \
  --marker-backend pl \
  --frequency-hz 2540 \
  --markers both \
  --baseline-x-mm 50 \
  --baseline-y-mm 50
```

`--markers` accepts `none`, `pdoa`, `tdoa` or `both`. PDoA is red and TDoA is
cyan. An invalid TDoA result hides cyan. R11 PCM captures measured
the active buzzer at 2533–2544 Hz, so this test setup uses 2540 Hz for the
tracker reference and geometry scale. Recheck the peak in the saved PCM if the
buzzer or sample clock changes. PDoA's minimum I/Q magnitude defaults to 25000;
this improves four-channel support in the weak −30° captures while keeping the
quality gate enabled. The `--toa-threshold` option controls the per-channel
envelope gate used to locate an active PCM window; it is not a delay threshold.
The effective gate margin is `max(1500, register/32)` derivative-envelope
counts. `PLFixedToneTracker` also accepts a separate register value per channel.
The correlation search spans −8…+8 PCM frames for the current 50 mm setup.
The camera preview must use the
same width and height as its projection configuration.

The HDMI screenshot files exported by this runner are copies of the PS
framebuffer before the PL overlay. The JSON result records the PL coordinates
sent to both marker channels. A live monitor check is required to confirm the
actual HDMI glow. The map, 50 mm geometry, thresholds and camera projection
remain provisional until measured and calibrated.

## Source changes after the AOA2 PCM replay

The six-position PCM replay showed that `pulse.fire(wait=True)` in the camera
read path caused logged pulse results to come mostly from about 20 ms after
electrical onset. The live runner now offers integrated, nonblocking buzzer
control and a separate 1 ms PL result monitor:

```bash
python3 tools/phase11_live_camera.py \
  --bit /path/to/base.bit --output /path/to/new-run-directory \
  --duration-seconds 10 --aoa-backend pl --marker-backend pl \
  --buzzer-mode pulsed --pulse-width-ms 20 --pulse-interval-ms 250 \
  --pulse-sample-start-ms 5 --pulse-sample-end-ms 15
```

The monitor writes every observed PL result to `pl_windows.jsonl`, including
software observation time, pulse number, pulse age, raw PL coordinates and
periodic detailed registers. `buzzer_pulses.jsonl` brackets each nonblocking
start command with monotonic timestamps and records the FCLK3 start tick.
The capture worker saves ordered four-channel PCM in `pcm-int32le.raw`, with
`pcm_format.json` and `pcm-packets.jsonl`; the packet observer also keeps the
completed descriptors drained during stop. These files replace the temporary
campaign wrapper's recording function.
The HDMI PDoA marker holds the median of valid samples in the selected pulse
age interval until the next pulse. This selection reduces timing bias but is
not a physical angle calibration. `--buzzer-mode continuous` rearms bounded
one-second PL pulses; `off` leaves the buzzer untouched. Do not combine the
integrated modes with the old evidence-only wrapper that also fires the buzzer.

The driver retries MMIO snapshots when a result changes during a read. The
AOA3 completed PDoA result sequence at `0xF8` and identifier at `0xFC` are
present in the source set and generated BIT/HWH pair
`phase16-aoa3-result-sequence-timingfix-20261127T` recorded in the workspace.
Its 20 source hashes match the feature HW worktree. In the HW integration worktree,
19 files still match byte for byte; `src/con/pynq_z2_pcm.xdc` has a later
comment-only correction and unchanged XDC commands. The
continuous `tools/aoa_live.py` service requires this AOA3 map for coherent PDoA
results. The bounded runner retains compatibility with older AOA2 bitstreams;
their I/Q sequence may briefly precede the projected pixel and cannot provide
an exact pixel-to-sequence match.

An optional measured affine correction can be supplied with
`--pixel-calibration calibration.json`. `tools/fit_pl_pixel_calibration.py`
accepts a CSV with `estimator,raw_x,raw_y,target_x,target_y`, requiring at
least six noncollinear points spanning both image axes per estimator. Fit
separate files for each assembly orientation and acoustic mode. The raw PL
coordinates remain in `pl_windows.jsonl`; the corrected coordinates are
recorded in video frame metadata. The current three positions per orientation
do not support this 2-D fit, so no correction is enabled by default.

No source change alone establishes the physical microphone order, actual
baselines, camera-array offset, or reflected-path contribution. The existing
integer-lag TDoA estimator still requires a suitable broadband stimulus and
physical validation before its absolute pixel accuracy can be claimed.
