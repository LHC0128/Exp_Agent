"""GUI 使用的信号发生器、电流源、激光器、示波器与控制目标通用读写服务。

实现按设备与职责拆到子模块；本模块保持原有公开导入路径，
``from lab_workflows.instrument_control import X`` 与
``import lab_workflows.instrument_control as m; m.X`` 均继续可用。
"""

from __future__ import annotations

from .base import ControlRevisionConflict, _canonical_shape, _connect, _optional_query
from ..devices import SIGNAL_GENERATOR_DRIVERS
from .generator import (
    _apply_basic_waveform,
    _apply_burst,
    _apply_modulation,
    _read_burst,
    _read_generator_channel,
    _read_modulation,
)
from .current_source import (
    _6221_duration_state,
    _6221_mapping_key,
    _apply_6221_dc_connected,
    _apply_6221_waveform_connected,
    _finite_6221,
    _finite_float,
    _gs200_mapping_key,
    _gs200_safety_rule,
    _normalize_6221_waveform,
    _raise_after_6221_error,
    _raise_after_gs200_error,
    _read_6221_state,
    _read_gs200_state,
)
from .laser import (
    _LASER_SAFETY_OPTIONS,
    _apply_laser_scan_targets,
    _finite_laser_float,
    _laser_envelope_is_valid,
    _laser_identity,
    _laser_safety_rules,
    _normalize_laser_settings,
    _raise_laser_state_unknown,
    _read_dlc_pro_state,
    _validate_emission_preconditions,
    _validate_laser_envelope,
    _validate_laser_targets,
)
from .lockin import _read_hf2_state
from .scope import _read_scope_state
from .tec import _read_tec_state
from .read import _read_target_connected, read_device
from .apply import (
    _VPP_AMPLITUDE_LIMIT_KEYS,
    _apply_generator_connected,
    _generator_amplitude_vpp,
    _validate_generator_output,
    apply_current_source,
    apply_generator_channel,
    apply_laser_emission,
    apply_laser_settings,
    apply_scope,
)
from .targets import (
    _CONTROL_TYPES,
    _control_response,
    _resolve_control_target,
    _shared_aliases,
    _short_device_resource,
    _target_record,
    apply_control_target_current_source,
    apply_control_target_emission,
    apply_control_target_generator,
    apply_control_target_laser,
    apply_control_target_lockin,
    apply_control_target_scope,
    apply_control_target_tec,
    capture_control_target_lockin,
    list_control_targets,
    read_control_target,
    read_control_targets,
)
