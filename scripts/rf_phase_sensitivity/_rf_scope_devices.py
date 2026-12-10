"""rf_phase_sensitivity 各 _studies 脚本共用的王湾泵浦与 GS200 主磁场连接/写入原语。"""
from __future__ import annotations
import time
from typing import Any, Callable
from signal_generator import DG900Instrument
from lab_workflows.common import load_safety_limits, validate_safety_limit
from lab_workflows.devices import create_signal_generator
from lab_workflows.experiment_modules.z_chain_common.keys import MAIN_FIELD_KEY
from lab_workflows.instrument_config import load_device_definitions
from lab_workflows.steps.coil_drive_chain import SafetyAbort
from _rf_scope_shared import PUMP_CHANNEL, PUMP_DEVICE_ID, PUMP_RESOURCE


def _resolve_pump_config(ctx: Any) -> dict[str, Any]:
    mapped = ctx.mapping.get("Pump_modulation")
    if isinstance(mapped, dict) and mapped.get("resource") == PUMP_RESOURCE:
        ch = int(mapped.get("channel", PUMP_CHANNEL))
        if ch != PUMP_CHANNEL:
            raise SafetyAbort(f"Pump_modulation 当前映射在 CH{ch}，与目标 CH{PUMP_CHANNEL} 不一致")
        return {**mapped, "channel": PUMP_CHANNEL, "mapping_key": "Pump_modulation"}
    library = load_device_definitions(ctx.root)
    defn = library.get(PUMP_DEVICE_ID)
    if defn is None:
        raise SafetyAbort(f"设备库缺少 {PUMP_DEVICE_ID}（王湾pump {PUMP_RESOURCE}）")
    if defn.instrument != "signal_generator" or defn.resource != PUMP_RESOURCE:
        raise SafetyAbort(f"{PUMP_DEVICE_ID} 资源或类型与 {PUMP_RESOURCE} 不符：{defn}")
    return {**defn.to_config(), "channel": PUMP_CHANNEL, "mapping_key": "Pump_modulation"}


def _connect_or_reuse_pump(ctx: Any) -> DG900Instrument | Any:
    pump_cfg = _resolve_pump_config(ctx)
    signals = ctx.devices.get("signals")
    if signals is not None:
        for route in signals.routes.values():
            if getattr(route.device, "resource_string", None) == PUMP_RESOURCE:
                if route.actual_channel == PUMP_CHANNEL:
                    raise SafetyAbort(
                        f"{PUMP_RESOURCE} CH{PUMP_CHANNEL} 已在本实验信号路径中占用，拒绝重复控制"
                    )
                return route.device
    device = ctx.device_session.connect(
        "pump",
        f"pump://{PUMP_RESOURCE}",
        lambda: create_signal_generator(pump_cfg, channel=PUMP_CHANNEL, apply_load_policy=False),
    )
    if not isinstance(device, DG900Instrument):
        raise SafetyAbort(f"王湾pump 驱动类型异常：{type(device).__name__}")
    return device


def _pump_readback_message(actual: bool, enabled: bool) -> str:
    return (f"王湾pump ({PUMP_RESOURCE}) CH{PUMP_CHANNEL} 回读为 {'ON' if actual else 'OFF'}，"
            f"与目标 {'ON' if enabled else 'OFF'} 不符")


def switch_pump_output(
    pump_dev: Any,
    enabled: bool,
    *,
    wait_complete: bool,
    retry_errors: tuple[type[BaseException], ...],
    mismatch: Callable[[bool, bool], str] = _pump_readback_message,
    retry_failure: Callable[[BaseException | None], BaseException] | None = None,
    continue_on_reconnect_error: bool = False,
) -> bool:
    """切换王湾泵浦 CH1 并回读；VISA 超时按固定次数断开重连重试。

    wait_complete 决定切换后是否等操作完成并查错误队列；retry_errors 决定哪些异常参与重连重试
    （SafetyAbort 等安全异常可按调用方口径直接上抛）；continue_on_reconnect_error 为真时
    重连失败记入 last_exc 后继续下一轮，否则按 retry_errors 处理。
    """
    last_exc: BaseException | None = None
    can_reconnect = callable(getattr(pump_dev, "disconnect", None)) and callable(getattr(pump_dev, "connect", None))
    for attempt in range(3):
        if attempt > 0:
            print(f"[警告] 王湾pump CH{PUMP_CHANNEL} VISA 超时/异常，断开重连重试（{attempt}/2）：{last_exc}", flush=True)
            try:
                pump_dev.disconnect()
            except Exception:
                pass
            time.sleep(0.3)
        try:
            if attempt > 0:
                try:
                    pump_dev.connect()
                except Exception as exc:
                    if not continue_on_reconnect_error:
                        raise
                    last_exc = exc if isinstance(exc, retry_errors) else last_exc
                    continue
            pump_dev.set_output(bool(enabled), channel=PUMP_CHANNEL)
            if wait_complete:
                pump_dev.wait_for_operation_complete()
                pump_dev.raise_for_errors()
            actual = bool(pump_dev.get_output(channel=PUMP_CHANNEL))
            if actual is not bool(enabled):
                raise SafetyAbort(mismatch(actual, enabled))
            return actual
        except retry_errors as exc:
            last_exc = exc
            if attempt == 2 or not can_reconnect:
                raise
    if retry_failure is not None:
        raise retry_failure(last_exc)
    raise AssertionError("unreachable")


def _set_main_field_ma(ctx: Any, target_ma: float) -> dict[str, Any]:
    """只改 GS200 输出电流并回读；不改写 ctx.main_field_state，收尾仍恢复运行前原状态。"""
    limits = load_safety_limits(ctx.root)
    target_ma = float(target_ma)
    validate_safety_limit(MAIN_FIELD_KEY, target_ma, limits)
    gs200 = ctx.devices["gs200"]
    target_a = target_ma / 1000.0
    cur_a = float(gs200.get_current())
    on_now = bool(gs200.get_output())
    if target_ma == 0.0:
        if on_now:
            gs200.set_output(False)
        if gs200.get_output():
            raise SafetyAbort("GS200 主磁场未回读为 OFF")
        return dict(output_on=False, current_ma=0.0)
    if not (on_now and abs(cur_a - target_a) <= 1e-6):
        limit_a = float(limits[MAIN_FIELD_KEY]["max"]) / 1000.0
        gs200.set_output(False)
        gs200.set_source_function("CURRent")
        if float(gs200.get_current_limit()) < abs(target_a):
            gs200.set_current_limit(limit_a)
        if float(gs200.get_current_range()) < abs(target_a):
            gs200.set_current_range(max(0.01, abs(target_a)))
        gs200.set_current(target_a)
        gs200.set_output(True)
    actual_a = float(gs200.get_current())
    actual_on = bool(gs200.get_output())
    if not actual_on or abs(actual_a - target_a) > max(1e-6, abs(target_a) * 0.01):
        raise SafetyAbort(
            f"GS200 主磁场回读不符：设定 {target_ma:g} mA，回读 {actual_a * 1000.0:g} mA（output={actual_on}）"
        )
    return dict(output_on=actual_on, current_ma=float(actual_a * 1000.0))
