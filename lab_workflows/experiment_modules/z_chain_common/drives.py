"""z 链家族的线圈驱动解析：X/Y/Z 物理量经 ``resolve_drive`` 按当前映射解析，再与信号源路由对齐。

DG 专有写法（任意波、burst、DC 电平回读）沿用路由代理 ``signals`` 与工作流逻辑通道 ``channels``；
本模块让驱动层决定每个物理量落在哪台设备、哪个通道，路由里该逻辑通道必须正好指向同一端点，
否则拒绝继续。驱动快照写入 ``state["drives"]``。
"""
from __future__ import annotations

from collections.abc import Mapping

from ...common import validate_safety_limit
from ...steps.coil_drive_chain import SafetyAbort
from ...steps.field_drive import (BACKEND_DG, DgChannelDrive, DriveNotConnected, FieldDrive, MfliOutputDrive,
                                  check_sine_limits, describe_endpoint, drive_limit_keys, drive_requirement_errors,
                                  endpoint_backend, mapping_entry, resolve_drive)
from .keys import RF_KEY
from .rf_phase_prep import require_finite_limit_bounds


def needs_for(requirements: Mapping[str, frozenset[str]], key: str) -> frozenset[str]:
    """取某物理量的能力需求；未声明即视为调用方遗漏，直接报错。"""
    if key not in requirements:
        raise ValueError(f"{key} 未在 drive_requirements 中声明能力")
    return frozenset(requirements[key])


def record_drives(ctx, drives: Mapping[str, FieldDrive]) -> None:
    """把驱动快照并入 ``ctx.state["drives"]``（按物理量键）。"""
    ctx.state["drives"] = {**(ctx.state.get("drives") or {}),
                           **{key: drive.snapshot() for key, drive in drives.items()}}


def bind_route_drives(ctx, signals, channels: Mapping[str, int], roles: Mapping[str, str],
                      requirements: Mapping[str, frozenset[str]]) -> dict[str, FieldDrive]:
    """按 ``roles``（逻辑通道名 → 物理量键）解析驱动，并核对路由代理的对应逻辑通道就是驱动端点。

    只复用路由已连接的设备（不新开连接）；端点不是 DG 通道、或路由指向别的设备/通道时抛 ValueError。
    返回 ``{物理量键: 驱动}`` 并写快照。
    """
    drives: dict[str, FieldDrive] = {}
    routes = signals.routes
    for role, key in roles.items():
        drive = resolve_drive(key, mapping=ctx.mapping, needs=needs_for(requirements, key),
                              devices={"signals": signals}, root=ctx.root)
        route = routes.get(channels[role])
        if (not isinstance(drive, DgChannelDrive) or route is None or route.device is not drive.device
                or int(route.actual_channel) != drive.channel):
            raise ValueError(f"{key} 驱动端点（{describe_endpoint(drive.entry)}）与信号源路由 {role} 不一致，"
                             "本实验的该物理量需要 DG 信号源通道")
        drives[key] = drive
    record_drives(ctx, drives)
    return drives


# ---- Y 射频驱动 ----------

def y_needs(demod_idx: int) -> frozenset[str]:
    """Y 的能力需求：解调索引 0 的普通正弦载波用 ``sine``，索引 3 的 MF-MOD 相干载波用 ``mfmod``。"""
    return frozenset({"sine"}) if int(demod_idx) == 0 else frozenset({"mfmod"})


def y_preflight(mapping, limits, params, demod_idx: int) -> None:
    """连接前核对 Y：当前端点具备本轮能力（``sine`` / ``mfmod``），全部限值键（映射键，MFLI 另加端口键）
    有有限上下限并覆盖 0、偏置与含 PM 边带的输出包络；DG 端点另按 Vpp 校验。不满足即 ValueError。"""
    if errors := drive_requirement_errors({RF_KEY: y_needs(demod_idx)}, mapping):
        raise ValueError("；".join(errors))
    entry = mapping_entry(mapping, RF_KEY)
    levels = (0.0, float(params.y_bias_v), *params.y_output_envelope(pm_enabled=True))
    for key in drive_limit_keys(RF_KEY, entry):
        require_finite_limit_bounds(limits, key)
        for value in levels:
            try:
                validate_safety_limit(key, value, limits)
            except ValueError as exc:
                raise ValueError(f"{key} 预检未通过：{exc}") from exc
    if endpoint_backend(entry) == BACKEND_DG:
        check_sine_limits(RF_KEY, entry, float(params.y_rf_vpp), offset_v=float(params.y_bias_v), limits=limits)


def resolve_y_drive(ctx, needs: frozenset[str]) -> FieldDrive:
    """读出锁相连上之后解析 Y：DG 复用已连信号源、MFLI 复用读出锁相，结果存 ``ctx.devices["drives"]``。"""
    drive = resolve_drive(RF_KEY, mapping=ctx.mapping, needs=needs, session=ctx.device_session,
                          devices=ctx.devices, root=ctx.root)
    ctx.devices.setdefault("drives", {})[RF_KEY] = drive
    record_drives(ctx, {RF_KEY: drive})
    return drive


def y_drive(ctx) -> FieldDrive:
    """本轮已解析的 Y 驱动；缺失说明没有走过 A02 连接。"""
    drive = (ctx.devices.get("drives") or {}).get(RF_KEY)
    if drive is None:
        raise SafetyAbort("缺少本轮 Y 驱动；请从 A02 开始整链执行")
    return drive


def y_safety_key(drive: FieldDrive) -> str:
    """收尾回读与载波会话记录用的限值键：MFLI 取端口键（沿用历史 ``<设备库ID>_signal_output_0``），DG 取映射键。"""
    return drive.limit_keys[-1]


def _mod_readback(drive: MfliOutputDrive) -> dict[str, int]:
    mod = f"/{drive.device_id}/mods/0/"
    return {field: int(drive.device.get_int(mod + node)) for field, node in (
        ("mod_output", "output"), ("sideband0_enable", "sidebands/0/enable"),
        ("sideband1_enable", "sidebands/1/enable"))}


def y_shutdown(ctx, *, mfmod: bool) -> None:
    """Y 安全收尾：``drive.safe_off()`` 关输出并归零，记录按历史键名写入 ``state["shutdown_readbacks"]``。

    驱动未解析时按已连设备补建（只查不连）；Y 所在设备未连接则无需收尾。``mfmod`` 为真时另回读
    MF-MOD 输出与上下边带开关并要求为 0。
    """
    drive = (ctx.devices.get("drives") or {}).get(RF_KEY)
    if drive is None:
        try:
            # 收尾只需关断，按 dc 解析即可（两种后端都具备），不因能力不足而跳过归零。
            drive = resolve_drive(RF_KEY, mapping=ctx.mapping, needs={"dc"}, devices=ctx.devices, root=ctx.root)
        except DriveNotConnected:
            return
    if not mfmod:
        ctx.carrier = None  # 基础载波收尾沿用原行为：清掉会话，之后必须从 A02 重新开始
    key = y_safety_key(drive)
    mfli = isinstance(drive, MfliOutputDrive)
    record: dict = {"channel": drive.output_index if mfli else drive.channel}
    ctx.state.setdefault("shutdown_readbacks", {})[key] = record
    errors: list[str] = []
    try:
        drive.safe_off()
    except Exception as exc:  # noqa: BLE001 - 收尾错误汇总后以 SafetyAbort 上抛
        errors.append(str(exc))
    got = dict(drive.last_readback)
    if mfli:
        record.update(offset_commanded_v=got.get("offset_commanded_v"), output=got.get("output"),
                      offset_v=got.get("offset_v"))
        if mfmod:
            record["mod_enable"] = got.get("mod_enable")
            try:
                extra = _mod_readback(drive)
                record.update(extra)
                errors.extend(f"{field} 回读不符: {value!r}" for field, value in extra.items() if value != 0)
            except Exception as exc:  # noqa: BLE001 - 同上
                errors.append(f"MF-MOD 回读异常: {exc}")
            record["carrier_amplitude_vpk"] = got.get("mod_carrier_vpk")
        else:
            record.update(carrier_enable=got.get("enable_1"), carrier_amplitude_vpk=got.get("amplitude_1_vpk"))
    else:
        record.update({k: v for k, v in got.items() if k != "errors"})
    ctx.state.setdefault("drives", {})[RF_KEY] = drive.snapshot()
    if errors:
        record["errors"] = errors
        ctx.outputs["Y 射频"] = ("回读为 ON，需现场检查" if record.get("output") is True
                                 else "收尾未确认，需现场检查")
        raise SafetyAbort(f"{key} 收尾未通过：{'；'.join(errors)}")
    ctx.outputs["Y 射频"] = ("OFF，MFLI Out1 偏置与载波幅值已归零" if mfli
                             else f"OFF，DG CH{drive.channel} DC 0 V 并关闭输出")
