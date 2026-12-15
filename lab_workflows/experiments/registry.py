"""正式 Python 实验的统一注册表。"""

from __future__ import annotations

# <registry:imports>
from ..experiment_modules.bell_bloom_z_field_calibration.definition import (
    DEFINITION as BELL_BLOOM_Z_FIELD_CALIBRATION_DEFINITION,
)
from ..experiment_modules.detection_chain_frequency_response.definition import (
    DEFINITION as DETECTION_CHAIN_FREQUENCY_RESPONSE_DEFINITION,
)
from ..experiment_modules.scope_capture.definition import DEFINITION as SCOPE_CAPTURE_DEFINITION
from ..experiment_modules.static_sensitivity.definition import (
    DEFINITION as STATIC_SENSITIVITY_DEFINITION,
)
from ..experiment_modules.mx_y_rf_sensitivity.definition import (
    DEFINITION as MX_Y_RF_SENSITIVITY_DEFINITION,
)
from ..experiment_modules.mx_y_rf_frequency_response.definition import (
    DEFINITION as MX_Y_RF_FREQUENCY_RESPONSE_DEFINITION,
)
from ..experiment_modules.mx_y_optimal_control_rf_frequency_response.definition import (
    DEFINITION as MX_Y_OPTIMAL_CONTROL_RF_FREQUENCY_RESPONSE_DEFINITION,
)
from ..experiment_modules.mx_z_optimal_control_rf_sensitivity.definition import (
    DEFINITION as MX_Z_OPTIMAL_CONTROL_RF_SENSITIVITY_DEFINITION,
)
from ..experiment_modules.coil_drive_characterization.definition import (
    DEFINITION as COIL_DRIVE_CHARACTERIZATION_DEFINITION,
)
from ..experiment_modules.mx_y_rf_power_optimization.definition import (
    DEFINITION as MX_Y_RF_POWER_OPTIMIZATION_DEFINITION,
)
from ..experiment_modules.mx_y_rf_probe_detuning_optimization.definition import (
    DEFINITION as MX_Y_RF_PROBE_DETUNING_OPTIMIZATION_DEFINITION,
)
from ..experiment_modules.mx_main_field_calibration.definition import (
    DEFINITION as MX_MAIN_FIELD_CALIBRATION_DEFINITION,
)
from ..experiment_modules.mx_main_field_scope_noise_spectrum.definition import (
    DEFINITION as MX_MAIN_FIELD_SCOPE_NOISE_SPECTRUM_DEFINITION,
)
from ..experiment_modules.mx_z_field_calibration.definition import (
    DEFINITION as MX_Z_FIELD_CALIBRATION_DEFINITION,
)
from ..experiment_modules.noise_spectrum_xy.definition import (
    DEFINITION as NOISE_SPECTRUM_XY_DEFINITION,
)
from ..experiment_modules.noise_spectrum_xy_known_noise.definition import (
    DEFINITION as NOISE_SPECTRUM_XY_KNOWN_NOISE_DEFINITION,
)
from ..experiment_modules.noise_spectrum_xy_probe_am.definition import (
    DEFINITION as NOISE_SPECTRUM_XY_PROBE_AM_DEFINITION,
)
from ..experiment_modules.noise_spectrum_xy_demod3_r.definition import (
    DEFINITION as NOISE_SPECTRUM_XY_DEMOD3_R_DEFINITION,
)
from ..experiment_modules.photon_shot_noise.definition import (
    DEFINITION as PHOTON_SHOT_NOISE_DEFINITION,
)
from ..experiment_modules.projection_noise.definition import (
    DEFINITION as PROJECTION_NOISE_DEFINITION,
)
from ..experiment_modules.rf_sensitivity_direct_aw.definition import (
    DEFINITION as RF_SENSITIVITY_DIRECT_AW_DEFINITION,
)
from ..experiment_modules.rf_sensitivity_aw_known_noise.definition import (
    DEFINITION as RF_KNOWN_NOISE_DEFINITION,
)
from ..experiment_modules.rf_control_scale_sensitivity.definition import (
    DEFINITION as RF_CONTROL_SCALE_DEFINITION,
)
from ..experiment_modules.rf_sensitivity_direct_aw_frequency.definition import (
    DEFINITION as RF_DIRECT_AW_FREQUENCY_DEFINITION,
)
from ..experiment_modules.rf_sensitivity_constxy_frequency.definition import (
    DEFINITION as RF_CONSTXY_FREQUENCY_DEFINITION,
)
from ..experiment_modules.z_field_bandwidth.definition import (
    DEFINITION as Z_FIELD_BANDWIDTH_DEFINITION,
)
from ..experiment_modules.bb_duty_scan_burst.definition import (
    DEFINITION as BB_DUTY_SCAN_BURST_DEFINITION,
)
from ..experiment_modules.bb_power_scan_burst.definition import (
    DEFINITION as BB_POWER_SCAN_BURST_DEFINITION,
)
from ..experiment_modules.t1_calibration.definition import DEFINITION as T1_CALIBRATION_DEFINITION
from ..experiment_modules.t2_calibration.definition import DEFINITION as T2_CALIBRATION_DEFINITION
from ..experiment_modules.xy_direct_aw_dc_calibration.definition import (
    DEFINITION as XY_DIRECT_AW_DC_DEFINITION,
)
from ..experiment_modules.coil_constant_calibration.definition import (
    DEFINITION as COIL_CONSTANT_CALIBRATION_DEFINITION,
)
from ..experiment_modules.z_chain_stability.definition import (
    DEFINITION as Z_CHAIN_STABILITY_DEFINITION,
)
from ..experiment_modules.pi_pulse_calibration.definition import (
    DEFINITION as PI_PULSE_CALIBRATION_DEFINITION,
)
from ..experiment_modules.pi_width_scan.definition import DEFINITION as PI_WIDTH_SCAN_DEFINITION
from ..experiment_modules.bperp_null.definition import DEFINITION as BPERP_NULL_DEFINITION
from ..experiment_modules.rf_phase_response.definition import (
    DEFINITION as RF_PHASE_RESPONSE_DEFINITION,
)
from ..experiment_modules.rf_phase_sensitivity.definition import (
    DEFINITION as RF_PHASE_SENSITIVITY_DEFINITION,
)
from ..experiment_modules.mx_standard_rf_phase_sensitivity.definition import (
    DEFINITION as MX_STANDARD_RF_PHASE_SENSITIVITY_DEFINITION,
)
from ..experiment_modules.mx_sine_control_rf_phase_sensitivity.definition import (
    DEFINITION as MX_SINE_CONTROL_RF_PHASE_SENSITIVITY_DEFINITION,
)
from ..experiment_modules.rf_phase_sensitivity_main_field_scan.definition import (
    DEFINITION as RF_PHASE_SENSITIVITY_MAIN_FIELD_SCAN_DEFINITION,
)
from ..experiment_modules.mx_sine_control_field_optimization.definition import (
    DEFINITION as MX_SINE_CONTROL_FIELD_OPTIMIZATION_DEFINITION,
)
from ..experiment_modules.mx_rf_amplitude_sensitivity_scan.definition import (
    DEFINITION as MX_RF_AMPLITUDE_SENSITIVITY_SCAN_DEFINITION,
)
# </registry:imports>

from .contracts import ExperimentDefinition
from .archived import ARCHIVED_EXPERIMENTS, load_archived_experiment


# <registry:definitions>
_DEFINITIONS = [
    BELL_BLOOM_Z_FIELD_CALIBRATION_DEFINITION,  # bell-bloom-z-field-calibration
    DETECTION_CHAIN_FREQUENCY_RESPONSE_DEFINITION,  # detection-chain-frequency-response
    SCOPE_CAPTURE_DEFINITION,  # scope-capture
    STATIC_SENSITIVITY_DEFINITION,  # static-sensitivity
    MX_Y_RF_SENSITIVITY_DEFINITION,  # mx-y-rf-sensitivity
    MX_Y_RF_FREQUENCY_RESPONSE_DEFINITION,  # mx-y-rf-frequency-response
    MX_Y_OPTIMAL_CONTROL_RF_FREQUENCY_RESPONSE_DEFINITION,  # mx-y-optimal-control-rf-frequency-response
    MX_Z_OPTIMAL_CONTROL_RF_SENSITIVITY_DEFINITION,  # mx-z-optimal-control-rf-sensitivity
    COIL_DRIVE_CHARACTERIZATION_DEFINITION,  # coil-drive-characterization
    MX_Y_RF_POWER_OPTIMIZATION_DEFINITION,  # mx-y-rf-power-optimization
    MX_Y_RF_PROBE_DETUNING_OPTIMIZATION_DEFINITION,  # mx-y-rf-probe-detuning-optimization
    MX_MAIN_FIELD_CALIBRATION_DEFINITION,  # mx-main-field-calibration
    MX_MAIN_FIELD_SCOPE_NOISE_SPECTRUM_DEFINITION,  # mx-main-field-scope-noise-spectrum
    MX_Z_FIELD_CALIBRATION_DEFINITION,  # mx-z-field-calibration
    NOISE_SPECTRUM_XY_DEFINITION,  # noise-spectrum-xy
    NOISE_SPECTRUM_XY_KNOWN_NOISE_DEFINITION,  # noise-spectrum-xy-known-noise
    NOISE_SPECTRUM_XY_PROBE_AM_DEFINITION,  # noise-spectrum-xy-uncontrolled-probe-am
    NOISE_SPECTRUM_XY_DEMOD3_R_DEFINITION,  # noise-spectrum-xy-demod3-r
    PHOTON_SHOT_NOISE_DEFINITION,  # photon-shot-noise
    PROJECTION_NOISE_DEFINITION,  # projection-noise
    RF_SENSITIVITY_DIRECT_AW_DEFINITION,  # rf-sensitivity-aw
    RF_KNOWN_NOISE_DEFINITION,  # rf-sensitivity-aw-known-noise
    RF_CONTROL_SCALE_DEFINITION,  # rf-control-scale-sensitivity
    RF_DIRECT_AW_FREQUENCY_DEFINITION,  # rf-sensitivity-direct-aw-frequency
    RF_CONSTXY_FREQUENCY_DEFINITION,  # rf-sensitivity-constxy-frequency
    Z_FIELD_BANDWIDTH_DEFINITION,  # z-field-bandwidth
    BB_DUTY_SCAN_BURST_DEFINITION,  # bb-duty-scan-burst
    BB_POWER_SCAN_BURST_DEFINITION,  # bb-power-scan-burst
    T1_CALIBRATION_DEFINITION,  # t1-calibration
    T2_CALIBRATION_DEFINITION,  # t2-calibration
    XY_DIRECT_AW_DC_DEFINITION,  # xy-direct-aw-dc-calibration
    COIL_CONSTANT_CALIBRATION_DEFINITION,  # coil-constant-calibration
    Z_CHAIN_STABILITY_DEFINITION,  # z-chain-stability
    PI_PULSE_CALIBRATION_DEFINITION,  # pi-pulse-calibration
    PI_WIDTH_SCAN_DEFINITION,  # pi-width-scan
    BPERP_NULL_DEFINITION,  # bperp-null
    RF_PHASE_RESPONSE_DEFINITION,  # rf-phase-response
    RF_PHASE_SENSITIVITY_DEFINITION,  # rf-phase-sensitivity
    MX_STANDARD_RF_PHASE_SENSITIVITY_DEFINITION,  # mx-standard-rf-phase-sensitivity
    MX_SINE_CONTROL_RF_PHASE_SENSITIVITY_DEFINITION,  # mx-sine-control-rf-phase-sensitivity
    RF_PHASE_SENSITIVITY_MAIN_FIELD_SCAN_DEFINITION,  # rf-phase-sensitivity-main-field-scan
    MX_SINE_CONTROL_FIELD_OPTIMIZATION_DEFINITION,  # mx-sine-control-field-optimization
    MX_RF_AMPLITUDE_SENSITIVITY_SCAN_DEFINITION,  # mx-rf-amplitude-sensitivity-scan
]
# </registry:definitions>

_REGISTRY = {definition.id: definition for definition in _DEFINITIONS}
if len(_REGISTRY) != len(_DEFINITIONS):
    raise RuntimeError("实验注册表中存在重复 ID")


def list_experiments(*, include_archived: bool = False) -> list[ExperimentDefinition]:
    """默认返回在维护的正式实验；目录可附加不加载实现的归档卡片。"""
    return [*_DEFINITIONS, *ARCHIVED_EXPERIMENTS.values()] if include_archived else list(_DEFINITIONS)


def get_experiment(experiment_id: str) -> ExperimentDefinition:
    """按稳定 ID 获取实验定义。"""
    try:
        return _REGISTRY[experiment_id]
    except KeyError as exc:
        if experiment_id in ARCHIVED_EXPERIMENTS:
            return load_archived_experiment(experiment_id)
        raise KeyError(f"未知实验: {experiment_id}") from exc
