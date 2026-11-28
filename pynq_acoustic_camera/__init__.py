"""Acoustic camera distribution. Importing this package does not program hardware."""
from importlib import import_module

__version__ = '0.1.0rc3'

# Scientific routines and the explicitly opted-in XADC driver are retained from
# the source project, without importing PYNQ/scientific/UI stacks on basic import.
_LAZY = {
    name: '.kinematics' for name in (
        'KinematicAnalytics', 'MultiSourceTracker', 'AcousticProfile',
        'DistanceEstimator', 'AcousticCalibrationProtocol',
        'MultipathCalibrationProtocol', 'DirectPulseCalibrationProtocol',
        'AngleOfArrivalEstimator', 'DifferentialDopplerTracker', 'TimeOfArrivalEstimator')
}
_LAZY.update({name: '.raw_capture' for name in ('AcousticArray', 'RawCaptureResult', 'RawCaptureError')})
_LAZY.update({name: '.pcm_capture' for name in ('AcousticArray', 'CaptureResult', 'CaptureError')})
_LAZY.update({name: '.continuous_capture' for name in (
    'ContinuousPcmCapture', 'ContinuousPcmPacket', 'ContinuousCaptureResult',
    'ContinuousCaptureError')})
_LAZY.update({name: '.single_tone' for name in (
    'ToneDetectorConfig', 'StreamingSingleToneDetector', 'SingleToneEventTracker')})
_LAZY.update({name: '.single_source_aoa' for name in (
    'AoAConfig', 'SingleSourceAoAEstimator')})
_LAZY.update({'SingleSourcePcmPipeline': '.single_source_pipeline'})
_LAZY.update({'HardwareTrigger': '.hw_trigger', 'MicrophoneArrayOverlay': '.array',
              'KinematicsDashboard': '.kinematics_dashboard',
              'PdmCandidate': '.pdm_candidate',
              'PdmCandidateLoader': '.pdm_candidate',
              'PdmCandidateIntegrityError': '.pdm_candidate',
              'PdmClockControl': '.pdm_control', 'PdmIdentity': '.pdm_control',
              'PdmInterfaceError': '.pdm_control', 'PdmIdentityError': '.pdm_control'})
_LAZY.update({'BuzzerPulse': '.buzzer_pulse',
              'PulsedTdoAAoAEstimator': '.pulsed_tdoa',
              'PulseToAConfig': '.pulsed_tdoa'})
_LAZY.update({name: '.loader' for name in (
    'HardwareLoader', 'HardwareConfigError', 'HardwareIntegrityError',
    'HardwareDownloadError')})
_LAZY['install_notebooks'] = '.notebooks'


def __getattr__(name):
    if name not in _LAZY:
        raise AttributeError(name)
    value = getattr(import_module(_LAZY[name], __name__), name)
    globals()[name] = value
    return value


_DISTRIBUTION_API = ('HardwareLoader', 'HardwareConfigError', 'HardwareIntegrityError',
                     'HardwareDownloadError', 'install_notebooks')
__all__ = list(_DISTRIBUTION_API) + [name for name in _LAZY if name not in _DISTRIBUTION_API]
