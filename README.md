# PYNQ acoustic camera — software

Software workspace for the acoustic camera on **PYNQ-Z2**.
Distribution: `pynq-acoustic-camera`; import: `pynq_acoustic_camera`.

## Current camera runtime

The active software paths and their source dependencies are mapped in
[`docs/ACTIVE_RUNTIME.md`](docs/ACTIVE_RUNTIME.md).

- [`tools/phase11_live_camera.py`](tools/phase11_live_camera.py) runs a bounded
  camera session. It captures PCM audio, drives the camera/HDMI display and can
  calculate AoA on the PS or use the PL PDoA/TDoA tracker. The PL path also
  supports HDMI markers and scheduled buzzer operation.
- [`tools/aoa_live.py`](tools/aoa_live.py) runs the continuous live service. It
  uses PCM capture and the PL tracker, supports fixed or automatically detected
  tone frequency, and can control the buzzer and HDMI display.
- [`docs/PL_PDOA_TDOA_RUNTIME.md`](docs/PL_PDOA_TDOA_RUNTIME.md) and
  [`docs/AOA_LIVE_CONTROL.md`](docs/AOA_LIVE_CONTROL.md) describe the PL and
  continuous operation paths. [`docs/phase11-pulsed-tdoa.md`](docs/phase11-pulsed-tdoa.md)
  documents the pulsed-source API and its current experimental scope.

The runtime map describes code paths and dependencies; it does not claim new
physical acceptance of an AOA3 camera build. Historical measurements and build
records remain in their original evidence directories and phase documents.

## Distribution compatibility

The Python package keeps its existing public loader, notebook, analytics,
capture and candidate APIs. The XADC release loader and packaged notebook/data
resources remain part of the public distribution; they are not the active
four-microphone camera runtime. Importing the package does not program hardware.
The PCM continuous-capture layer still uses the shared raw-capture error type.

See [distribution and API](docs/SOFTWARE_DISTRIBUTION.md) for packaging details
and [local verification](docs/VERIFYING_DISTRIBUTION.md) for its recorded
verification history. Python >=3.9 is required.

## Historical project context

The earlier two-channel XADC reference and phase-2 PDM clock-control acceptance
are historical milestones, not evidence for current PDoA/TDoA camera operation.
Recorded PDM board evidence and the Vivado PDF are under
`evidence/phase-02-closure/` in the common workspace; the acceptance lock is in
`context/integration-lock.json`.

The original analytics and XADC routines are retained under the new namespace.
See [the original README](docs/LEGACY_SOUND_LOCALIZER.md); old test names and
historical context describe the source project and do not establish
acoustic-camera results. The legacy driver is explicitly opted into and is not
a four-microphone driver.
