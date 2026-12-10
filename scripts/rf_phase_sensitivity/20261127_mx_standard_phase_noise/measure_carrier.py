"""measure 的阶段子模块：MFLI 载波相位链路的安全校验与改写（拆分自 measure.py）。"""
from __future__ import annotations
import math
from pathlib import Path
from typing import Any
from lab_workflows.common import load_safety_limits, validate_safety_limit
from lab_workflows.experiment_modules.rf_phase_sensitivity import preparation
from lab_workflows.experiment_modules.z_chain_common import prep as z_prep
from lab_workflows.experiment_modules.z_chain_common import rf_phase
from lab_workflows.experiment_modules.z_chain_common.params import amplifier_enabled
from lab_workflows.experiment_runtime import check_cancelled
from lab_workflows.steps.coil_drive_chain import SafetyAbort
from measure_common import StudyContext


def _safety_envelope(params) -> tuple[float, float]:
    return params.y_output_envelope(pm_enabled=False)


def _carrier_sigout(dev: str, node: str) -> str:
    return f"/{dev}/sigouts/0/{node}"


def _carrier_mod(dev: str, node: str) -> str:
    return f"/{dev}/mods/{rf_phase.MOD_IDX}/{node}"


def _carrier_safety(params, mapping: dict, root: Path) -> str:
    """按 Signal Output 1 安全限值校验零、偏置与调相包络，返回限值键名。"""
    check_cancelled()
    limits = load_safety_limits(root)
    key = rf_phase.mfli_sigout_safety_key(mapping)
    y_bias_v = float(params.y_bias_v)
    y_min, y_max = _safety_envelope(params)
    for value in (0.0, y_bias_v, float(y_min), float(y_max)):
        validate_safety_limit(key, value, limits)
    return key


def _carrier_verify(ctx: StudyContext, layout: dict[str, Any], *, output: bool) -> dict[str, Any]:
    """回读载波、外时钟、量程、偏置与读出参考；边带只要求关闭，不校其振荡器分配。"""
    device = ctx.devices["hf2"]
    dev, p = device.device_id, ctx.params
    device.sync()
    got = dict(
        extclk=bool(device.get_extclk()),
        output=bool(device.get_int(_carrier_sigout(dev, "on"))),
        range_v=float(device.get_double(_carrier_sigout(dev, "range"))),
        offset_v=float(device.get_double(_carrier_sigout(dev, "offset"))),
        add_enabled=bool(device.get_int(_carrier_sigout(dev, "add"))),
        mod_enable=bool(device.get_int(_carrier_mod(dev, "enable"))),
        mode=int(device.get_int(_carrier_mod(dev, "mode"))),
        freqdevenable=int(device.get_int(_carrier_mod(dev, "freqdevenable"))),
        mod_output=int(device.get_int(_carrier_mod(dev, "output"))),
        carrier_enable=bool(device.get_int(_carrier_mod(dev, "carrier/enable"))),
        carrier_osc=int(device.get_int(_carrier_mod(dev, "carrier/oscselect"))),
        carrier_hz=float(device.get_double(f"{device.osc_path(layout['carrier_osc_idx'])}/freq")),
        carrier_vpk=float(device.get_double(_carrier_mod(dev, "carrier/amplitude"))),
        command_deg=float(device.get_double(_carrier_mod(dev, "carrier/phaseshift"))),
        sideband0_enable=bool(device.get_int(_carrier_mod(dev, "sidebands/0/enable"))),
        sideband1_enable=bool(device.get_int(_carrier_mod(dev, "sidebands/1/enable"))),
        readout_osc_hz=float(device.get_double(f"{device.osc_path(layout['readout_osc_idx'])}/freq")),
    )
    envelope = _safety_envelope(p)
    valid = (
        got["extclk"]
        and got["output"] is output
        and not got["add_enabled"]
        and got["range_v"] >= max(abs(value) for value in envelope) - 1e-9
        and math.isclose(got["offset_v"], p.y_bias_v, abs_tol=1e-4)
        and got["mod_enable"]
        and got["mode"] == 1
        and got["freqdevenable"] == 0
        and got["mod_output"] == 1
        and got["carrier_enable"]
        and got["carrier_osc"] == layout["carrier_osc_idx"]
        and math.isclose(got["carrier_hz"], p.y_rf_freq_hz, rel_tol=1e-6)
        and math.isclose(got["carrier_vpk"], p.y_carrier_vpk, abs_tol=1e-5)
        and abs(((got["command_deg"] - layout["command_deg"] + 180.0) % 360.0) - 180.0) <= 0.02
        and not got["sideband0_enable"]
        and not got["sideband1_enable"]
        and math.isclose(got["readout_osc_hz"], p.y_rf_freq_hz, rel_tol=1e-6)
    )
    if not valid:
        raise SafetyAbort(f"MFLI 标准 Mx 载波回读不符：{got}")
    return got


def _carrier_begin(ctx: StudyContext) -> dict[str, Any]:
    """写 Out1 与 MF-MOD 载波节点（不启用 PM 边带），回读确认后返回载波会话状态。"""
    p = ctx.params
    device = ctx.devices["hf2"]
    dev = device.device_id
    safety_key = _carrier_safety(p, ctx.mapping, ctx.root)
    if int(device.get_int(_carrier_sigout(dev, "add"))) != 0:
        raise SafetyAbort("MFLI Signal Output 1 开启了外部 Add 叠加，无法确保总电压安全")
    carrier_osc_idx, _, readout_osc_idx = rf_phase.oscillator_layout(ctx)
    device.set_int(_carrier_sigout(dev, "on"), 0)
    device.set_int(_carrier_mod(dev, "enable"), 0)
    device.set_double(_carrier_sigout(dev, "range"), rf_phase.select_mfli_output_range(p))
    device.set_double(_carrier_sigout(dev, "offset"), float(p.y_bias_v))
    device.set_int(_carrier_mod(dev, "mode"), 1)
    device.set_int(_carrier_mod(dev, "freqdevenable"), 0)
    device.set_int(_carrier_mod(dev, "carrier/oscselect"), carrier_osc_idx)
    device.set_double(f"{device.osc_path(carrier_osc_idx)}/freq", float(p.y_rf_freq_hz))
    device.set_double(f"{device.osc_path(readout_osc_idx)}/freq", float(p.y_rf_freq_hz))
    device.set_double(_carrier_mod(dev, "carrier/amplitude"), float(p.y_carrier_vpk))
    device.set_double(_carrier_mod(dev, "carrier/phaseshift"), 0.0)
    device.set_int(_carrier_mod(dev, "carrier/enable"), 1)
    device.set_int(_carrier_mod(dev, "sidebands/0/enable"), 0)
    device.set_int(_carrier_mod(dev, "sidebands/1/enable"), 0)
    device.set_int(_carrier_mod(dev, "output"), 1)
    device.set_int(_carrier_mod(dev, "enable"), 1)
    device.set_int(_carrier_sigout(dev, "on"), 1)
    layout = dict(carrier_osc_idx=carrier_osc_idx, readout_osc_idx=readout_osc_idx,
                  command_deg=0.0, safety_key=safety_key)
    _carrier_verify(ctx, layout, output=True)
    ctx.outputs["Y 射频"] = (f"MFLI Out1 连续载波（标准 Mx，无 PM 边带），"
                             f"{p.y_carrier_vpk:g} Vpk，偏置 {p.y_bias_v:+g} V，指令相位 0°")
    return layout


def _carrier_set_phase(ctx: StudyContext, layout: dict[str, Any], phase_deg: float) -> float:
    device = ctx.devices["hf2"]
    _carrier_safety(ctx.params, ctx.mapping, ctx.root)
    layout["command_deg"] = float(phase_deg) % 360.0
    device.set_double(_carrier_mod(device.device_id, "carrier/phaseshift"), layout["command_deg"])
    _carrier_verify(ctx, layout, output=True)
    ctx.outputs["Y 射频"] = (f"MFLI Out1 连续载波（标准 Mx，无 PM 边带），"
                             f"指令相位 {layout['command_deg']:g}°")
    return layout["command_deg"]


def _prepare_standard_chain(ctx: StudyContext) -> dict[str, Any]:
    """镜像 preparation.prepare_measurement 的公共步骤，但不启用 PM 边带、也不准备 Z 脉冲。"""
    preparation.apply_oscillator_layout(ctx)
    preparation._verify_generators(ctx)
    check_cancelled()
    ctx.active = True
    if amplifier_enabled(ctx.params):
        z_prep.set_amp_output(ctx, False)
    preparation._prepare_temperature(ctx)
    z_prep.configure_chain(ctx)
    z_prep.configure_main_field(ctx, ctx.params.main_field_current_ma)
    preparation._configure_lockin(ctx)
    preparation._configure_x_bias(ctx)
    preparation._prepare_trigger(ctx)
    carrier = _carrier_begin(ctx)
    check_cancelled()
    return carrier
