"""双构型共用预检与连接；切换场之前先隔离激励，最后恢复首次主场快照。"""

from ...common import load_safety_limits
from ...experiment_runtime import check_cancelled
from ...steps.coil_drive_chain import SafetyAbort
from ..z_chain_common import basic_carrier, mx_prep, sine_control
from ..z_chain_common.keys import MAIN_FIELD_KEY, SOURCE_KEY, TEMP_SWITCH_KEY, TRIGGER_KEY, X_KEY
from ..z_chain_common.drives import y_needs, y_preflight
from ..z_chain_common.rf_phase import select_mfli_output_range
from . import run_format


def preflight(params, root):
    """接线、输入输出上下限和所有计划点在连接之前整体验证。"""
    if errors := params.validate(root):
        raise ValueError("；".join(errors))
    if params.demod_idx != 0 or params.set_tec_target:
        raise ValueError("双构型仅用基础解调，不允许设置 TEC")
    mapping = mx_prep.validate_mapping(root, run_format.REQUIRED_MAPPING_KEYS, demod_idx=0)
    limits = load_safety_limits(root)
    mx_prep.validate_limit_bounds(limits, (*mx_prep.DG_ROLES, MAIN_FIELD_KEY))
    mx_prep.validate_levels(limits, TEMP_SWITCH_KEY, (0.0, mx_prep.TEMP_SWITCH_ON_V))
    mx_prep.validate_levels(limits, TRIGGER_KEY, (0.0, mx_prep.TRIGGER_OFFSET_V - mx_prep.TRIGGER_VPP / 2,
                                                 mx_prep.TRIGGER_OFFSET_V + mx_prep.TRIGGER_VPP / 2))
    mx_prep.validate_levels(limits, X_KEY, (0.0, params.x_bias_v))
    mx_prep.validate_levels(limits, SOURCE_KEY, (0.0,))
    for point in params.plan():
        p = params.for_point(point)
        # 每点幅度不同：逐点按 Y 当前映射端点核对 sine 能力与全部限值键。
        y_preflight(mapping, limits, p, 0)
        select_mfli_output_range(p)
        mx_prep.validate_levels(limits, MAIN_FIELD_KEY, (point.current_ma,))
        if point.mode == "sine":
            mx_prep.validate_levels(limits, SOURCE_KEY, sine_control.sine_levels(p.z_ctrl_sine_vpp))
    return params, mapping


def _connect_devices(ctx):
    mx_prep.connect_devices(ctx, experiment_id=run_format.EXPERIMENT_ID)


clocks = mx_prep.clocks
wait = mx_prep.wait


def connect_and_synchronize(ctx):
    mx_prep.connect_and_synchronize(ctx, connect_devices=_connect_devices, clocks=clocks,
                                    drive_requirements=run_format.DRIVE_REQUIREMENTS, y_needs=y_needs(0))


def _verify_off(device, channel):
    state = dict(output=device.get_output(channel=channel), burst=device.get_burst_state(channel=channel),
                 modulation=device.get_mod_state(channel=channel), sync=device.get_sync_state(channel=channel))
    if any(state.values()):
        raise SafetyAbort(f"Z 通道未完全关闭：{state}")
    return state


def isolate(ctx):
    """换点和切换主场前确认 Z 与 Y 已关闭。异常交给外层完整安全收尾。"""
    limits = load_safety_limits(ctx.root)
    mx_prep.require_finite_limit_bounds(limits, SOURCE_KEY)
    mx_prep.validate_levels(limits, SOURCE_KEY, (0.0,))
    device, channel = mx_prep.route(ctx, "z")
    sine_control.disable(device, channel)
    _verify_off(device, channel)
    ctx.outputs["Z 通道"] = "OFF（已回读）"
    mx_prep.shutdown_carrier(ctx)


def verify_z(ctx) -> dict:
    p = ctx.params
    device, channel = mx_prep.route(ctx, "z")
    if p.mode == "standard":
        return _verify_off(device, channel)
    return sine_control.verify(device, channel, frequency_hz=p.y_rf_freq_hz,
                               vpp=p.z_ctrl_sine_vpp, output=True)


def configure_dynamic_lockin(ctx, *, phase_deg):
    p = ctx.params
    return mx_prep.configure_readout_demodulator(
        ctx, rate_sa_s=p.demod_dynamic_rate_sa_s, time_constant_s=p.demod_dynamic_tc_s, phase_deg=phase_deg,
        state_key="dynamic_lockin", actual_rate_key="demod1_dynamic_Sa_s", configure_input=False,
        stage_tag="宽带噪声", readout_osc_idx=p.readout_osc_idx, frequency_hz=p.y_rf_freq_hz)


def prepare_point(ctx):
    check_cancelled()
    ctx.active = True
    p = ctx.params
    if p.mode not in ("standard", "sine") or p.demod_idx != 0 or not p.skip_frequency_response:
        raise ValueError("构型或载波路径无效")
    isolate(ctx)
    mx_prep.configure_temperature(ctx)
    mx_prep.configure_x_bias(ctx)
    mx_prep.configure_trigger(ctx, announce=True)
    mx_prep.set_main_field(ctx, p.main_field_current_ma, reuse_snapshot=True)
    ctx.outputs["主磁场"] = f"GS200 {p.main_field_current_ma:+.5f} mA（已回读）"
    check_cancelled()
    if p.mode == "sine":
        limits = load_safety_limits(ctx.root)
        mx_prep.require_finite_limit_bounds(limits, SOURCE_KEY)
        mx_prep.validate_levels(limits, SOURCE_KEY, sine_control.sine_levels(p.z_ctrl_sine_vpp))
        device, channel = mx_prep.route(ctx, "z")
        sine_control.configure(device, channel, frequency_hz=p.y_rf_freq_hz, vpp=p.z_ctrl_sine_vpp)
        ctx.outputs["Z 通道"] = f"正弦 {p.y_rf_freq_hz:g} Hz，{p.z_ctrl_sine_vpp:g} Vpp（已回读）"
    ctx.state["z_control"] = dict(mode=p.mode, readback=verify_z(ctx))
    mx_prep.configure_readout_demodulator(
        ctx, rate_sa_s=p.demod_rate_sa_s, time_constant_s=p.demod_tc_s, phase_deg=0.0,
        state_key="lockin", actual_rate_key="demod1_Sa_s", configure_input=True,
        stage_tag="相图与标定", readout_osc_idx=p.readout_osc_idx, frequency_hz=p.y_rf_freq_hz)
    basic_carrier.BasicCarrier(ctx).begin()
    check_cancelled()


def park(ctx) -> list[str]:
    return mx_prep.park(ctx, close_z_sine=True)
