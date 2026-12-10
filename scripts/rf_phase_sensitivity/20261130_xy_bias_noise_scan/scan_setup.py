"""scan 的阶段子模块：14 个偏置条件的定义、X/Y 偏置写入与干跑计划（拆分自 scan.py）。"""
from __future__ import annotations
import argparse
from typing import Any
from hardware_gate import runtime_root
from lab_workflows.common import load_mapping, load_safety_limits, validate_safety_limit
from lab_workflows.experiment_modules.rf_phase_sensitivity import preparation
from lab_workflows.experiment_modules.z_chain_common.keys import X_KEY
from lab_workflows.steps.coil_drive_chain import SafetyAbort, sleep
import noise_breakdown_6states as nb
from scan_common import BIAS_GRID_MV, CORNER_BIASES_MV, StudyContext


def _conditions() -> list[dict[str, Any]]:
    """14 个偏置条件：基线、单轴扫描、四角与末点复测。"""
    items: list[dict[str, Any]] = [
        dict(label="baseline", group="baseline", x_mv=0.0, y_mv=0.0),
        dict(label="baseline_repeat", group="baseline", x_mv=0.0, y_mv=0.0),
    ]
    for mv in BIAS_GRID_MV:
        if mv != 0.0:
            items.append(dict(label=f"x_{mv:+.0f}".replace("+", "p").replace("-", "m"),
                              group="x_sweep", x_mv=mv, y_mv=0.0))
    for mv in BIAS_GRID_MV:
        if mv != 0.0:
            items.append(dict(label=f"y_{mv:+.0f}".replace("+", "p").replace("-", "m"),
                              group="y_sweep", x_mv=0.0, y_mv=mv))
    for x_mv, y_mv in CORNER_BIASES_MV:
        items.append(dict(label=f"xy_{x_mv:+.0f}_{y_mv:+.0f}".replace("+", "p").replace("-", "m"),
                          group="corners", x_mv=x_mv, y_mv=y_mv))
    # 末点复测放在最后，和首点一起用于判断慢漂移。
    ordered = [items[0], *items[2:], items[1]]
    return ordered


def _set_x_bias(ctx: StudyContext, volts: float) -> dict[str, Any]:
    """写 X 通道 DC 静态偏置；先关输出再改 DC 电平（DG4162 在 DC 下忽略 offset 写入）。"""
    limits = load_safety_limits(ctx.root)
    validate_safety_limit(X_KEY, 0.0, limits)
    if volts:
        validate_safety_limit(X_KEY, float(volts), limits)
    device, channel = preparation._route(ctx, "x")
    device.set_burst_state(False, channel=channel)
    device.set_mod_state(False, channel=channel)
    device.set_output(False, channel=channel)
    device.wait_for_operation_complete()
    if preparation.dg_output(device, channel):
        raise SafetyAbort("X 偏置未回读为 OFF，拒绝改写 DC 电平")
    preparation._dc_level(device, channel, float(volts))
    output_on = abs(float(volts)) > 0.0
    device.set_output(output_on, channel=channel)
    device.wait_for_operation_complete()
    device.raise_for_errors()
    actual_on = bool(preparation.dg_output(device, channel))
    readback = float(device.get_dc_voltage(channel=channel))
    shape = device.get_shape(channel=channel).strip().upper()
    if shape != "DC" or actual_on is not output_on or abs(readback - float(volts)) > 1e-4:
        raise SafetyAbort(
            f"X 偏置回读不符：目标 {float(volts):+.4f} V，回读 {readback:+.4f} V，"
            f"output={actual_on}，shape={shape}"
        )
    return dict(x_bias_v=float(readback), output_on=actual_on, channel=int(channel), shape=shape)


def _set_y_bias(ctx: StudyContext, carrier: Any, volts: float) -> dict[str, Any]:
    """写 MFLI Out1 的 DC offset 作为 Y 方向静态偏置，并按偏置后的包络复核安全限值。"""
    limits = load_safety_limits(ctx.root)
    key = preparation.mfli_sigout_safety_key(ctx.mapping)
    p = ctx.params
    half_span = float(p.y_carrier_vpk) * (1.0 + float(p.y_pm_depth_rad))
    for value in (0.0, float(volts), float(volts) - half_span, float(volts) + half_span):
        validate_safety_limit(key, value, limits)
    mfli = carrier.device
    dev = mfli.device_id
    if not bool(int(mfli.get_int(f"/{dev}/sigouts/0/on"))):
        raise SafetyAbort("写 Y 偏置前 MFLI Out1 未回读为 ON")
    mfli.set_double(f"/{dev}/sigouts/0/offset", float(volts))
    mfli.sync()
    readback = float(mfli.get_double(f"/{dev}/sigouts/0/offset"))
    if abs(readback - float(volts)) > 1e-4 or not bool(int(mfli.get_int(f"/{dev}/sigouts/0/on"))):
        raise SafetyAbort(
            f"Y 偏置回读不符：目标 {float(volts):+.4f} V，回读 {readback:+.4f} V"
        )
    return dict(y_bias_v=float(readback), output_on=True)


def _apply_condition(ctx: StudyContext, carrier: Any, cond: dict[str, Any], settle_s: float) -> dict[str, Any]:
    x_readback = _set_x_bias(ctx, cond["x_mv"] / 1000.0)
    y_readback = _set_y_bias(ctx, carrier, cond["y_mv"] / 1000.0)
    if settle_s > 0:
        sleep(settle_s)
    x_verify = _set_x_bias(ctx, cond["x_mv"] / 1000.0)
    y_verify = _set_y_bias(ctx, carrier, cond["y_mv"] / 1000.0)
    return dict(x=x_readback, y=y_readback, x_verify=x_verify, y_verify=y_verify)


def _dry_run(args: argparse.Namespace) -> int:
    root = runtime_root()
    params = nb._load_params(root, args)
    limits = load_safety_limits(root)
    for cond in _conditions():
        validate_safety_limit(X_KEY, cond["x_mv"] / 1000.0, limits)
        key = preparation.mfli_sigout_safety_key(load_mapping(root))
        half_span = params.y_carrier_vpk * (1.0 + params.y_pm_depth_rad)
        for value in (0.0, cond["y_mv"] / 1000.0, cond["y_mv"] / 1000.0 - half_span,
                      cond["y_mv"] / 1000.0 + half_span):
            validate_safety_limit(key, value, limits)
    print(f"[dry-run] 运行目录：{root}")
    print(f"[dry-run] 工作点：全开态（Pump ON + Y 射频 {params.y_rf_vpp:g} Vpp + Z 脉冲 "
          f"{params.z_pulse_width_us:g} us {params.z_pulse_vpp:g} Vpp），"
          f"主磁场 {params.main_field_current_ma:g} mA")
    print(f"[dry-run] 条件数 {len(_conditions())}：{', '.join(c['label'] for c in _conditions())}")
    print(f"[dry-run] 每条件 {args.n_avg} 段 × {args.duration:g} s（关温控期间采集），"
          f"恢复温控后等 {args.temp_lag:g} s")
    return 0
