"""Mx 正弦控制射频相位灵敏度的四段采集：整周相位扫描、工作点细扫、基带频响与无调制噪声。

每帧顺序固定：确认锁相配置未变 → 关温控 → SYSTEM_SETTLE_S 稳定 → DAQ 采到内存 →
恢复温控（5 V DC + ON）→ 等恢复滞后 → 写盘。帧体检在写盘前完成，含 100 Hz 以上单音
（宽带档忽略 5 kHz 载波泄漏的已知寄生频点）或标准差过大的帧直接抛错，不落盘。

测量链与标准 Mx 完全一致，差别只在 Z 通道始终写连续正弦控制场（A02 已写入并回读）。
A05 起把所选解调器 切到高带宽档；未跳过时再开启 MF-MOD 2° 峰值相干边带 PM 按频率表逐点扫频，
SKIP_FREQUENCY_RESPONSE 为真时不开边带、不扫频，但仍把所选解调器 切到宽带档供 A06 用。
A06 保持宽带档分段采集无调制噪声。A03–A06 的通用编排已迁到
z_chain_common.mx_phase_sensitivity_acquisition；本模块保留硬件回调、帧标签前缀 mx_sine、
激励模式常量、公开函数名与既有 monkeypatch 点（acquisition.daq、acquisition.run_format
与各 acquire_* 函数），行为、帧元数据、错误文案与状态键不变。
"""

from __future__ import annotations

from dataclasses import replace

from ...steps.coil_drive_chain import SafetyAbort
from ..z_chain_common import sine_control
from ..z_chain_common.mx_carrier import CARRIER_PHASE_TOLERANCE_DEG
from ..z_chain_common.prep import phase_drift_deg

from lockin_amplifier import daq  # noqa: F401  历史测试与脚本按 acquisition.daq 替换 DAQ 读取

from ..z_chain_common import mx_acquisition, mx_phase_sensitivity_acquisition as shared
from . import preparation, run_format, tangent_selection
from .analysis_steps import frame_quality
from .models import FINE_SPAN_DEG, FINE_STEP_DEG

# 加载到帧元数据里的激励模式：A03/A04 连续无调制载波，A05 相干边带 PM，A06 无调制载波。
SOURCE_UNPULSED = "mx_sine_control_unpulsed"
SOURCE_PM = "mx_sine_control_pm_sideband"
SOURCE_UNMODULATED = "mx_sine_control_unmodulated"

SPEC = shared.AcquisitionSpec(
    label_prefix="mx_sine", source_unpulsed=SOURCE_UNPULSED, source_pm=SOURCE_PM,
    source_unmodulated=SOURCE_UNMODULATED, fine_span_deg=FINE_SPAN_DEG,
    fine_step_deg=FINE_STEP_DEG)


def lockin_readback(ctx, *, dynamic: bool = False) -> dict:
    """回读参考、滤波与传输，确认原子读出锁定在所选解调器与振荡器。

    dynamic 为真时按 A05/A06 的宽带档核对时间常数，并要求传输率不低于最高调相频率的 10 倍；
    A02–A04 仍按窄带静态读出核对。
    """
    return mx_acquisition.lockin_readback(ctx, dynamic=dynamic, readout_osc_idx=ctx.params.readout_osc_idx)


def _daq(ctx, duration_s: float, lockin: dict, *, requested_rate: float):
    """连续流采一帧同步 X/Y；短帧、丢样、配置改变或无真实时间戳都拒绝。"""
    return mx_acquisition.daq_frame(ctx, duration_s, lockin, requested_rate=requested_rate)


def _save_frame(root, label: str, kind: str, metadata: dict, **arrays):
    """把本实验的 run_format 写盘适配成共享采集的 save_frame 回调。"""
    return run_format.write_frame(root, label, kind, metadata, **arrays)


def _xy(ctx, label: str, duration_s: float, *, lockin=None, dynamic: bool = False, **record) -> complex:
    """仪器设置在关温控前，缓冲数据仅在开温控后保存；返回该帧直流相量。"""
    return mx_acquisition.xy_frame(
        ctx, label, duration_s, lockin=lockin, dynamic=dynamic, record_dynamic=True,
        save_frame=_save_frame, write_temperature=preparation.write_temperature,
        wait=preparation.wait, readback=lockin_readback, read_daq=_daq,
        quality=lambda name, x_v, y_v, rate_sa_s: frame_quality(name, x_v, y_v, rate_sa_s, dynamic=dynamic),
        **record)


def _read_point(ctx, label: str, duration_s: float, lockin: dict, *, dynamic: bool = False,
                source_mode: str = SOURCE_UNPULSED, **record) -> complex:
    """采一段 XY 并返回其直流相量；温控窗口、写盘与前后回读一致性由 _xy 保证。"""
    return mx_acquisition.read_point(ctx, label, duration_s, lockin, frame=_xy, dynamic=dynamic,
                                     source_mode=source_mode, **record)


TANGENT_SPEC = replace(SPEC, fine_span_deg=15.0, fine_step_deg=0.5,
                       tangent_coarse=tangent_selection.coarse_candidate,
                       tangent_fine=tangent_selection.select_tangent)


def _verify_working(ctx) -> None:
    """只读核验，不以重写工作点掩盖载波漂移，不重启 Z 正弦。"""
    target = ctx.state["working_point"]["command_deg"]
    actual = preparation.carrier_verify(ctx, output=True)["command_deg"]
    if not phase_drift_deg(actual, target) <= CARRIER_PHASE_TOLERANCE_DEG:
        raise SafetyAbort("切向工作点与载波相位回读不一致")
    device, channel = preparation._route(ctx, "z")
    sine_control.verify(device, channel, frequency_hz=ctx.params.y_rf_freq_hz,
                        vpp=ctx.params.z_ctrl_sine_vpp, output=True)


def _hooks(ctx) -> shared.AcquisitionHooks:
    """按当前模块属性构造共享编排的回调；替换 preparation/run_format 函数时立即生效。"""
    return shared.AcquisitionHooks(
        readback=lockin_readback, set_phase=preparation.carrier_set_phase, read_point=_read_point,
        wait=preparation.wait, configure_dynamic_lockin=preparation.configure_dynamic_lockin,
        begin_pm=preparation.carrier_begin_pm, set_pm_frequency=preparation.carrier_set_pm_frequency,
        stop_pm=preparation.carrier_stop_pm, verify_carrier=preparation.carrier_verify,
        verify_working=_verify_working if ctx.params.tangent_mode else None)


def wait_for_stable(ctx, phase_deg: float, lockin: dict) -> dict:
    """等原子响应建立：相邻两次直流相量差小于阈值才开扫；超时也继续，但记进状态。"""
    return shared.wait_for_stable(ctx, SPEC, _hooks(ctx), phase_deg, lockin)


def acquire_phase_diagram(ctx) -> dict:
    """A03：整周相位扫描（预热丢弃 + N 点 + 末尾回采首点）与圆拟合。"""
    return shared.acquire_phase_diagram(ctx, TANGENT_SPEC if ctx.params.tangent_mode else SPEC, _hooks(ctx))


def acquire_working_point(ctx) -> dict:
    """A04：在工作点附近细扫，用实测相位角回归 |dY/dphi| 并与圆模型互校，定最终工作点。"""
    return shared.acquire_working_point(ctx, TANGENT_SPEC if ctx.params.tangent_mode else SPEC, _hooks(ctx))


def acquire_frequency_response(ctx) -> list[dict]:
    """A05：切宽带档、开启 2° 峰值相干边带 PM，按频率表逐点采集 XY 并登记频响行。"""
    return shared.acquire_frequency_response(ctx, TANGENT_SPEC if ctx.params.tangent_mode else SPEC, _hooks(ctx))


def acquire_noise(ctx) -> dict:
    """A06：关闭调相边带、保持宽带档，按独立温控窗口分段采集无调制噪声。"""
    return shared.acquire_noise(ctx, TANGENT_SPEC if ctx.params.tangent_mode else SPEC, _hooks(ctx))
