"""一次完整工作点：逐点切场，保持同一载波直到所有噪声段采毕。"""

from copy import deepcopy
from functools import partial

from lockin_amplifier import daq  # noqa: F401  共享 DAQ 假机注入入口

from ...experiment_runtime import check_cancelled
from ...steps.coil_drive_chain import SafetyAbort
from ..z_chain_common import basic_carrier, mx_acquisition, mx_phase, mx_prep, mx_tangent_selection
from ..z_chain_common import mx_phase_sensitivity_acquisition as shared
from ..z_chain_common.mx_carrier import CARRIER_PHASE_TOLERANCE_DEG
from ..z_chain_common.prep import phase_drift_deg
from . import preparation, run_format
from .adaptive import locate


class _PointContext:
    """参数局限于单点，设备状态和主场快照始终由外层会话持有。"""

    def __init__(self, session, point):
        self.session = session
        self.params = session.params.for_point(point)
        self.tags = dict(index=point.index, prefix=point.prefix, mode=point.mode, repeat=point.repeat,
                         current_ma=point.current_ma, vpp=point.vpp)

    def __getattr__(self, key):
        return getattr(self.session, key)

    @property
    def carrier(self):
        return self.session.carrier

    @carrier.setter
    def carrier(self, value):
        self.session.carrier = value

    @property
    def main_field_state(self):
        return self.session.main_field_state

    @main_field_state.setter
    def main_field_state(self, value):
        self.session.main_field_state = value


def lockin_readback(ctx, *, dynamic=False):
    state = mx_acquisition.lockin_readback(ctx, dynamic=dynamic, readout_osc_idx=ctx.params.readout_osc_idx)
    if dynamic and state["stream_rate_sa_s"] <= 2 * max(ctx.params.floor_max_hz, ctx.params.band_max_hz):
        raise SafetyAbort("实际宽带采样率不足以覆盖分析频带")
    return state


def _daq(ctx, duration_s, lockin, *, requested_rate):
    return mx_acquisition.daq_frame(ctx, duration_s, lockin, requested_rate=requested_rate)


def _read_point(ctx, label, duration_s, lockin, *, dynamic=False, source_mode="unmodulated", **record):
    return mx_acquisition.read_point(
        ctx, label, duration_s, lockin, frame=mx_acquisition.xy_frame, dynamic=dynamic,
        source_mode=source_mode, record_dynamic=True, save_frame=run_format.write_frame,
        write_temperature=mx_prep.write_temperature, wait=preparation.wait, readback=lockin_readback,
        read_daq=_daq, quality=partial(mx_phase.frame_quality, dynamic=dynamic), **ctx.tags, **record)


def _verify_working(ctx):
    actual = basic_carrier.BasicCarrier(ctx).verify(output=True)["command_deg"]
    target = ctx.state["working_point"]["command_deg"]
    if not phase_drift_deg(actual, target) <= CARRIER_PHASE_TOLERANCE_DEG:
        raise SafetyAbort("噪声工作点与载波相位回读不一致")
    preparation.verify_z(ctx)


def _unsupported(*args, **kwargs):
    raise SafetyAbort("双构型仅支持固定带宽，无调制边带")


def _adaptive(ctx, hooks, prefix):
    center = ctx.state["phase_diagram"]["coarse_candidate"]["command_deg"]
    lockin = hooks.readback(ctx)
    labels, offsets = [], []

    def sample(offset):
        check_cancelled()
        label = f"{prefix}_fine_{len(labels):02d}"
        hooks.set_phase(ctx, (center + offset) % 360)
        labels.append(label)
        offsets.append(offset)
        return hooks.read_point(ctx, label, ctx.params.point_duration_s, lockin,
                                source_mode="sine", offset_deg=offset)

    method = "adaptive-v2"
    point, grid, _ = locate(center, sample, method=method)
    check_cancelled()
    hooks.set_phase(ctx, point["command_deg"])
    ctx.state["working_point"] = point
    ctx.state["fine_scan"] = dict(method=method, labels=labels, offsets_deg=offsets,
                                  final_offsets_deg=grid.tolist(), **point)
    ctx.save()


def acquire_point(ctx, point) -> dict:
    """每个点的原始帧和标定信息独立；异常由工作流统一执行 park。"""
    local = _PointContext(ctx, point)
    check_cancelled()
    ctx.active = True
    preparation.prepare_point(local)
    spec = shared.AcquisitionSpec(
        label_prefix=point.prefix, source_unpulsed=point.mode, source_pm="unsupported",
        source_unmodulated=point.mode, fine_span_deg=15.0, fine_step_deg=0.5,
        tangent_coarse=mx_tangent_selection.coarse_candidate,
        tangent_fine=partial(mx_tangent_selection.select_tangent, fixed_center=point.mode == "standard"))
    hooks = shared.AcquisitionHooks(
        readback=lockin_readback, set_phase=lambda c, phase: basic_carrier.BasicCarrier(c).set_phase(phase),
        read_point=_read_point, wait=preparation.wait, configure_dynamic_lockin=preparation.configure_dynamic_lockin,
        begin_pm=_unsupported, set_pm_frequency=_unsupported, stop_pm=_unsupported,
        verify_carrier=lambda c, **kw: basic_carrier.BasicCarrier(c).verify(**kw), verify_working=_verify_working)
    shared.acquire_phase_diagram(local, spec, hooks)
    preparation.verify_z(local)
    if point.mode == "sine":
        _adaptive(local, hooks, point.prefix)
    else:
        shared.acquire_working_point(local, spec, hooks)
    shared.acquire_frequency_response(local, spec, hooks)
    shared.acquire_noise(local, spec, hooks)
    preparation.isolate(local)
    check_cancelled()
    keys = ("phase_diagram", "fine_scan", "working_point", "noise", "z_control", "main_field",
            "lockin", "dynamic_lockin", "transfer_skip", "carrier")
    return local.tags | {key: deepcopy(ctx.state[key]) for key in keys}
