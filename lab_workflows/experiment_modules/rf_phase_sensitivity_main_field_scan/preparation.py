"""主场扫描的预检、整轮硬件会话准备与安全恢复；设备与步骤全部复用单点实验。"""
from __future__ import annotations

from ...common import load_safety_limits, validate_safety_limit
from ..rf_phase_sensitivity import preparation as point_preparation
from ..z_chain_common import prep
from ..z_chain_common.keys import MAIN_FIELD_KEY
from . import run_format

REQUIRED_MAPPING_KEYS = run_format.REQUIRED_MAPPING_KEYS


def preflight(params, root):
    """用电流列表首点做单点实验的全量预检，再逐点校验主场电流安全限值。"""
    if errors := params.validate(root):
        raise ValueError("；".join(errors))
    currents = params.main_field_currents_ma
    _, mapping = point_preparation.preflight(params.point_params(currents[0]), root)
    limits = load_safety_limits(root)
    for value in currents:
        validate_safety_limit(MAIN_FIELD_KEY, float(value), limits)
    return params, mapping


def connect_and_synchronize(ctx):
    """连接全部设备并严格回读公共参考时钟；整轮只做一次，点与点之间不重连。"""
    return point_preparation.connect_and_synchronize(ctx)


def prepare(ctx):
    """整轮唯一一次硬件会话准备：温控、Z/X/共同触发、MFLI 载波与主场首点电流。"""
    return point_preparation.prepare_measurement(
        ctx, main_field_current_ma=ctx.params.main_field_currents_ma[0])


def set_main_field(ctx, current_ma):
    """按限值把 GS200 写到该点电流并回读（0 mA 也保持输出开启）；不动整轮的运行前快照。"""
    value_ma = float(current_ma)
    readback_ma = prep.write_main_field_current(ctx, value_ma)
    ctx.state["main_field"] = {"requested_ma": value_ma, "readback_ma": readback_ma, "output_on": True}
    ctx.outputs["主磁场"] = f"ON {value_ma:+.3f} mA（已回读，点内测量中）"
    return readback_ma


def park(ctx, *, hold_main_field_ma=None):
    """安全恢复；给定工作点时把主场停在该电流而不是恢复运行前状态。"""
    return point_preparation.park(ctx, hold_main_field_ma=hold_main_field_ma)
