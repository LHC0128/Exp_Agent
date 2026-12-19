"""装置拓扑：把物理量映射、线圈台账与当前接线拼成每个物理量的一条链，并核对三份记录是否一致。

链路（以 Y 为例）::

    物理量 Y_magnetic_field → 线圈 hh-y / cos-y（params/coils.yaml）
      ← 回路 y-dg-20261218（串联电阻） ← 驱动端点 DG4000 王湾xy CH2（params/mapping.yaml）
      ⇐ 接线端口「王湾xy / ch2 / CH2 Output」在 current 中的连线（params/wiring.yaml）

本模块只读这几份记录与端口档案，不连接仪器、不写文件。三份文件照旧各自编辑，这里只做拼接、核对与展示。

对应规则
- **端点 → 接线端口**：先按设备库 ID 找器件，端口档案的 ``device_library_id`` 优先，其次是接线对象的
  可选字段 ``device_id``；再按端点类型取端口：DG 通道 ``channel/N`` 取「chN / CHN Output」；锁相信号输出
  ``signal_output/i`` 取 HF2 的「signal_output_{i+1} / Output」或 MFLI 的「Signal Output / V」（仅 i=0）；
  标了线圈但没有端点的条目（如 GS200 电流源）取该器件唯一的输出端口（端口档案方向为 out；接线对象只有
  一个端口时取它）。
  解调器、激光通道等端点不对应接线端口。找不到器件或端口记为 ``unprofiled``。
- **线圈 → 接线对象**：映射 ``coil`` 的每个线圈 ID 对应若干接线对象名：台账里的 label 与 aliases；主磁场
  线圈（ID ``main``）对应「Z 主磁场线圈」；其余线圈按 axis 对应「X/Y/Z 小场线圈」与「X/Y/Z 方向线圈」
  （台账说明这两个是对该轴通道上所接线圈的统称）。候选列表取并集。
- **沿接线找线圈**：从驱动端口沿 current 的线缆走，途经只有两个端口的未建档器件（阻尼电阻、采样电阻等）
  时从它的另一端口继续，到达上面的线圈对象即算接上；内部信号不算连线。

接线核对状态
- ``consistent``：接线记录里驱动端口能沿接线到达线圈对象（未标线圈的物理量：端口有连线）。
- ``mismatch``：标了线圈，但接线记录里驱动端口没有连到该线圈。
- ``unwired``：未标线圈的物理量，接线记录里驱动端口没有连线。
- ``unprofiled``：端点无法对应到接线端口（无端口档案、端点类型不对应端口或接线清单不可读）。

``params/wiring.yaml`` 与 ``params/mapping.yaml`` 成对，只记录使用这份映射的装置。当前装置用别的映射文件时不核对接线：
各物理量记为 ``unprofiled``，``wiring_note`` 说明原因，运行前不提醒。

光路
- ``beam_geometry``：装置登记里的当前光路，没登记时为 None。实验在 definition.py 里用同名字段声明需要的光路，
  两边都有且不同时，运行前提醒。

供装置图使用的补充信息
- ``coils``：台账里的全部线圈及画法 ``shape``，标出接着（connected）、候选（candidate）或没接（idle），
  附 research/current.yaml 里挂在该线圈上的标定参数。
- ``timing``：驱动通道的触发与参考时钟来源，取自接线记录中同一通道的输入口与参考时钟口。

接线与光路的核对结果只作提醒，不影响实验能否运行：能否运行由映射预检（物理量是否映射、驱动能力是否满足）决定。
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable, Mapping
import os
from pathlib import Path
from threading import RLock
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
import yaml

from .coil_registry import applicability, entry_coil_fields, load_coil_registry, mapping_connections
from .instrument_config import ENDPOINT_FIELDS, MAPPING_KEY_ALIASES, load_device_definitions, resolve_mapping
from .setups import BEAM_GEOMETRY_LABELS, BeamGeometry, DEFAULT_MAPPING_FILE, effective_setup, load_setup_registry
from .wiring import WiringEndpoint, WiringPlan, WiringStorageError, read_wiring, wiring_catalog

WiringStatus = Literal["consistent", "mismatch", "unwired", "unprofiled"]
CoilState = Literal["connected", "candidate", "idle"]
MAIN_COIL_ID = "main"
MAIN_COIL_OBJECT = "Z 主磁场线圈"
SMALL_COIL_OBJECTS = ("{axis} 小场线圈", "{axis} 方向线圈")
# 可在装置拓扑页换端口的仪器类型 → 输出端点类型；TEC 等其他仪器也用 channel 端点，不在此列。
PORT_KINDS = {"signal_generator": "channel", "lockin_amplifier": "signal_output"}
# 沿接线穿过串联器件的最多次数，防止在环路里打转。
_MAX_PASS_THROUGH = 4
_Port = tuple[str, str]


class _TopologyModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TopologyEndpoint(_TopologyModel):
    kind: str
    index: int


class TopologyCoil(_TopologyModel):
    """映射 coil 引用的一个线圈；台账里没有该 ID 时只给 id，registered 为 False。"""

    id: str
    registered: bool
    label: str | None = None
    axis: str | None = None
    resistance_ohm: float | None = None


class TopologySeriesElement(_TopologyModel):
    name: str
    ohm: float | None = None


class TopologyLoop(_TopologyModel):
    """驱动回路；series_ohm 只在全部串联元件阻值都已登记时给出。"""

    id: str
    registered: bool
    label: str | None = None
    status: str | None = None
    since: str | None = None
    note: str | None = None
    series: list[TopologySeriesElement] = Field(default_factory=list)
    series_ohm: float | None = None


class TopologyWiring(_TopologyModel):
    """驱动端口在当前接线中的核对结果。

    - ``port``：端点对应的接线端口；``unprofiled`` 时为 None。
    - ``expected``：期望到达的接线对象（线圈对象名）；未标线圈的物理量为空。
    - ``path``：current 中从驱动端口到线圈对象的通路（不含起点）。
    - ``peers``：驱动端口在 current 中的直接对端。
    - ``coil_sources``：current 中驱动期望线圈对象的端口（排除档案方向为输入的端口），用于提示「线圈接在别处」。
    """

    status: WiringStatus
    reason: str
    port: WiringEndpoint | None = None
    expected: list[str] = Field(default_factory=list)
    path: list[WiringEndpoint] = Field(default_factory=list)
    peers: list[WiringEndpoint] = Field(default_factory=list)
    coil_sources: list[WiringEndpoint] = Field(default_factory=list)


class TopologyFeed(_TopologyModel):
    """送进驱动通道的一路触发或参考时钟；``key`` 是来源端口对应的映射键，没有映射时为 None。"""

    input: str
    source: WiringEndpoint
    key: str | None = None


class TopologyTiming(_TopologyModel):
    trigger: list[TopologyFeed] = Field(default_factory=list)
    clock: TopologyFeed | None = None


class CoilParameter(_TopologyModel):
    """research/current.yaml 里挂在该线圈上的一条参数；回路已改等不适用情形写在 reason。"""

    id: str
    quantity: str
    value: float
    uncertainty: float | None = None
    unit: str
    date: str | None = None
    status: str
    applicable: bool
    reason: str | None = None


class CoilDesign(_TopologyModel):
    value: float
    unit: str
    note: str | None = None


class CoilInventoryItem(_TopologyModel):
    """台账里的一个线圈；``driven_by`` 是把它标为当前或候选线圈的映射键，``wires`` 是余弦绕组的导线根数。"""

    id: str
    label: str
    axis: str
    shape: str | None = None
    turns: int | list[int] | None = None
    wires: int | None = None
    resistance_ohm: float | None = None
    design_K: CoilDesign | None = None
    description: str
    state: CoilState
    driven_by: list[str] = Field(default_factory=list)
    parameters: list[CoilParameter] = Field(default_factory=list)


class TopologyQuantity(_TopologyModel):
    """一个物理量（映射键本名）的链；capabilities 只对磁场驱动键给出（按 CAPABILITY_ORDER 排列）。

    ``short_text`` 是图上用的短名（如「王湾z CH1」）；``endpoint_text`` 仍是带设备库 ID 的完整写法。
    """

    key: str
    label: str
    aliases: list[str] = Field(default_factory=list)
    instrument: str
    device_id: str | None = None
    device_label: str | None = None
    model: str | None = None
    endpoint: TopologyEndpoint | None = None
    endpoint_text: str
    short_text: str
    backend: str | None = None
    capabilities: list[str] | None = None
    coils: list[TopologyCoil] = Field(default_factory=list)
    coil_confirmed: bool | None = None
    loop: TopologyLoop | None = None
    timing: TopologyTiming = Field(default_factory=TopologyTiming)
    wiring: TopologyWiring


class SetupTopology(_TopologyModel):
    """``wiring_note`` 非空表示接线记录写的是别的装置，本装置不核对接线，各物理量记为 unprofiled。"""

    setup_id: str | None = None
    setup_label: str | None = None
    beam_geometry: BeamGeometry | None = None
    wiring_revision: str | None = None
    wiring_note: str | None = None
    issues: list[str] = Field(default_factory=list)
    quantities: list[TopologyQuantity] = Field(default_factory=list)
    coils: list[CoilInventoryItem] = Field(default_factory=list)

    def quantity(self, key: str) -> TopologyQuantity | None:
        canonical = MAPPING_KEY_ALIASES.get(key, key)
        return next((item for item in self.quantities if item.key == canonical), None)


class DriveGap(_TopologyModel):
    """实验对一个驱动键声明的能力与当前端点能力的差。"""

    key: str
    needs: list[str]
    have: list[str]
    missing: list[str]


class ExperimentRunnability(_TopologyModel):
    """按当前映射，实验能否运行；errors 非空即不能跑，每条写明缺什么与改法；warnings 为光路与接线提醒。

    ``beam_geometry`` 是实验需要的光路，None 表示不挑光路或还没确认。
    """

    id: str
    title: str
    runnable: bool
    keys: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    drives: list[DriveGap] = Field(default_factory=list)
    beam_geometry: BeamGeometry | None = None


class SetupTopologyReport(SetupTopology):
    """拓扑加各在用实验的可运行性，供 GUI、lab_client 与 MCP 一次取全。"""

    capability_labels: dict[str, str] = Field(default_factory=dict)
    experiments: list[ExperimentRunnability] = Field(default_factory=list)


class SetupTopologyError(RuntimeError):
    """映射或设备库无法解析，拼不出拓扑。"""


# ---------------------------------------------------------------- 端点、线圈与接线对应


def _endpoint(entry: Mapping[str, Any]) -> TopologyEndpoint | None:
    for kind, field_name in ENDPOINT_FIELDS.items():
        if entry.get(field_name) is not None:
            return TopologyEndpoint(kind=kind, index=int(entry[field_name]))
    return None


def endpoint_port_names(endpoint: TopologyEndpoint | None) -> tuple[str, ...]:
    """端点在端口档案里的候选端口写法；空元组表示该端点类型不对应接线端口（无端点另行处理）。"""
    if endpoint is None:
        return ()
    if endpoint.kind == "channel":
        return (f"ch{endpoint.index} / CH{endpoint.index} Output",)
    if endpoint.kind == "signal_output":
        names = [f"signal_output_{endpoint.index + 1} / Output"]
        if endpoint.index == 0:
            names.append("Signal Output / V")
        return tuple(names)
    return ()


def coil_object_names(ids: Iterable[str], coils: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """线圈 ID 对应的接线对象名（规则见模块说明）；台账没有的 ID 不贡献名字。"""
    names: list[str] = []
    for coil_id in ids:
        entry = coils.get(coil_id)
        if entry is None:
            continue
        candidates = [str(entry.get("label") or ""), *(str(item) for item in entry.get("aliases") or [])]
        if coil_id == MAIN_COIL_ID:
            candidates.append(MAIN_COIL_OBJECT)
        elif entry.get("axis"):
            axis = str(entry["axis"]).upper()
            candidates.extend(template.format(axis=axis) for template in SMALL_COIL_OBJECTS)
        for name in candidates:
            if name and name not in names:
                names.append(name)
    return names


def _sole_output_port(device: Any) -> str | None:
    if device.instrument:
        outputs = [port for port in device.ports if device.directions.get(port) == "out"]
    else:
        outputs = list(device.ports)
    return outputs[0] if len(outputs) == 1 else None


class _WiringIndex:
    """当前接线的端口图：线缆连线加「两端口未建档器件」的穿通边。"""

    def __init__(self, current: WiringPlan, catalog: Mapping[str, Any]) -> None:
        self.catalog = catalog
        self.peers: dict[_Port, list[_Port]] = {}
        for link in current.links:
            if link.kind != "cable":
                continue
            a, b = (link.a.device, link.a.port), (link.b.device, link.b.port)
            self.peers.setdefault(a, []).append(b)
            self.peers.setdefault(b, []).append(a)

    def _through(self, port: _Port) -> _Port | None:
        device = self.catalog.get(port[0])
        if device is None or device.instrument or len(device.ports) != 2:
            return None
        return (port[0], next(other for other in device.ports if other != port[1]))

    def trace(self, start: _Port, targets: set[str]) -> list[_Port] | None:
        """从 start 沿接线到达 targets 中任一器件的最短通路（不含起点）；到不了返回 None。"""
        queue: deque[tuple[_Port, list[_Port], int]] = deque([(start, [], 0)])
        seen = {start}
        while queue:
            port, path, hops = queue.popleft()
            for peer in self.peers.get(port, []):
                if peer in seen:
                    continue
                seen.add(peer)
                if peer[0] in targets:
                    return [*path, peer]
                through = self._through(peer)
                if through is not None and through not in seen and hops < _MAX_PASS_THROUGH:
                    seen.add(through)
                    queue.append((through, [*path, peer, through], hops + 1))
                    # 串联器件的入口端口也可能另接别处（如采样点接示波器），一并展开。
                    queue.append((peer, [*path, peer], hops + 1))
        return None

    def sources(self, targets: set[str]) -> list[_Port]:
        """驱动 targets 器件的端口：从线圈对象各端口反向走到的非穿通端口，去掉档案方向为输入的端口。"""
        starts = [(name, port) for name in targets if name in self.catalog for port in self.catalog[name].ports]
        found: list[_Port] = []
        seen = set(starts)
        queue = deque((port, 0) for port in starts)
        while queue:
            port, hops = queue.popleft()
            for peer in self.peers.get(port, []):
                if peer in seen or peer[0] in targets:
                    continue
                seen.add(peer)
                through = self._through(peer)
                if through is not None:
                    if hops < _MAX_PASS_THROUGH:
                        queue.append((peer, hops + 1))
                        if through not in seen:
                            seen.add(through)
                            queue.append((through, hops + 1))
                    continue
                device = self.catalog.get(peer[0])
                if device is not None and device.directions.get(peer[1]) == "in":
                    continue
                found.append(peer)
        return found


def _endpoint_model(port: _Port) -> WiringEndpoint:
    return WiringEndpoint(device=port[0], port=port[1])


def _port_text(port: _Port | WiringEndpoint) -> str:
    device, name = (port.device, port.port) if isinstance(port, WiringEndpoint) else port
    return f"{device} / {name}"


# ---------------------------------------------------------------- 拼链


def _coils(fields: tuple[tuple[str, ...], str | None] | None, registry: Mapping[str, Any] | None,
           ) -> tuple[list[TopologyCoil], bool | None, TopologyLoop | None]:
    if fields is None:
        return [], None, None
    ids, loop_id = fields
    coils = (registry or {}).get("coils", {})
    loops = (registry or {}).get("loops", {})
    result = []
    for coil_id in ids:
        entry = coils.get(coil_id)
        result.append(TopologyCoil(id=coil_id, registered=False) if entry is None else TopologyCoil(
            id=coil_id, registered=True, label=entry.get("label"), axis=entry.get("axis"),
            resistance_ohm=entry.get("resistance_ohm"),
        ))
    loop = None
    if loop_id is not None:
        entry = loops.get(loop_id)
        if entry is None:
            loop = TopologyLoop(id=loop_id, registered=False)
        else:
            series = [TopologySeriesElement(name=item["name"], ohm=item.get("ohm")) for item in entry.get("series", [])]
            known = [item.ohm for item in series]
            loop = TopologyLoop(
                id=loop_id, registered=True, label=entry.get("label"), status=entry.get("status"),
                since=entry.get("since"), note=entry.get("note"), series=series,
                series_ohm=float(sum(known)) if series and all(value is not None for value in known) else None,
            )
    return result, len(ids) == 1, loop


def _locate_port(
    entry: Mapping[str, Any], endpoint: TopologyEndpoint | None, catalog: Mapping[str, Any],
    devices_by_id: Mapping[str, str], *, drives_coil: bool,
) -> tuple[_Port | None, str]:
    """端点对应的接线端口；找不到时返回 None 与原因。"""
    library_id = str(entry.get("device_library_id") or "")
    if endpoint is not None and not endpoint_port_names(endpoint):
        return None, f"端点 {endpoint.kind}/{endpoint.index} 不对应接线端口"
    if endpoint is None and not drives_coil:
        return None, "条目没有端点，不对应接线端口"
    name = devices_by_id.get(library_id)
    if name is None:
        return None, f"设备库 ID {library_id or '（未填）'} 没有端口档案，接线对象也未标注该 device_id"
    device = catalog[name]
    if endpoint is None:
        port = _sole_output_port(device)
        if port is None:
            return None, f"「{name}」没有唯一的输出端口，无法确定无端点条目的接线端口"
        return (name, port), ""
    for candidate in endpoint_port_names(endpoint):
        port = device.lookup.get(candidate)
        if port is not None:
            return (name, port), ""
    return None, f"「{name}」没有端点 {endpoint.kind}/{endpoint.index} 对应的端口（{'、'.join(endpoint_port_names(endpoint))}）"


def _wiring_check(
    port: _Port | None, unprofiled_reason: str, expected: list[str], index: _WiringIndex | None,
) -> TopologyWiring:
    if port is None or index is None:
        return TopologyWiring(status="unprofiled", reason=unprofiled_reason, expected=expected)
    peers = [_endpoint_model(item) for item in index.peers.get(port, [])]
    targets = set(expected)
    path = index.trace(port, targets) if targets else None
    sources = [_endpoint_model(item) for item in index.sources(targets)] if targets else []
    matches = path is not None if targets else bool(peers)
    here = _port_text(port)
    if matches:
        found = f"{here} 经 {' → '.join(_port_text(item) for item in path)}" if path else f"{here} 有连线"
    else:
        # expected 含线圈的各种叫法，只写接线记录里有的对象。
        names = [name for name in expected if name in index.catalog] or expected
        found = f"{here} 没有接到{'、'.join(names)}" if targets else f"{here} 没有连线"
        elsewhere = [_port_text(item) for item in sources if (item.device, item.port) != port]
        if elsewhere:
            found += f"；接线记录中线圈接在 {'、'.join(elsewhere)}"
    return TopologyWiring(
        status="consistent" if matches else "mismatch" if targets else "unwired", reason=found, port=_endpoint_model(port), expected=expected,
        path=[_endpoint_model(item) for item in path or []], peers=peers, coil_sources=sources,
    )


def _short_text(device_name: str | None, entry: Mapping[str, Any], device_label: str | None,
                endpoint: TopologyEndpoint | None) -> str:
    """图上的短名：接线记录里的器件名（没有时用设备库标签的括号前部分）加通道。"""
    name = device_name or (device_label or str(entry.get("model") or entry.get("instrument") or "")).split("（", 1)[0]
    if endpoint is None:
        return name
    suffix = {"channel": f"CH{endpoint.index}", "signal_output": f"输出 {endpoint.index + 1}",
              "demod": f"Demod {endpoint.index + 1}", "laser_channel": f"Laser {endpoint.index}"}
    return f"{name} {suffix.get(endpoint.kind, f'{endpoint.kind} {endpoint.index}')}"


def _timing(port: _Port | None, index: _WiringIndex | None, key_by_port: Mapping[_Port, str]) -> TopologyTiming:
    """驱动端口所在通道的触发输入与器件参考时钟输入在接线记录中的来源。"""
    if port is None or index is None or port[0] not in index.catalog:
        return TopologyTiming()
    device = index.catalog[port[0]]
    group = port[1].split(" / ", 1)[0] if " / " in port[1] else None
    timing = TopologyTiming()
    for name in device.ports:
        if name == port[1]:
            continue
        is_clock = name.startswith("参考时钟 / ")
        same_channel = group is not None and group.startswith("ch") and name.startswith(f"{group} / ")
        if not (is_clock or same_channel) or device.directions.get(name) == "out" or name.endswith(" Out"):
            continue
        for source in index.peers.get((port[0], name), []):
            feed = TopologyFeed(input=name, source=_endpoint_model(source), key=key_by_port.get(source))
            if is_clock:
                timing.clock = timing.clock or feed
            else:
                timing.trigger.append(feed)
    return timing


def _coil_parameters(root: Path, connections: Mapping[str, Mapping[str, Any]]) -> dict[str, list[CoilParameter]]:
    """research/current.yaml 中挂了线圈的参数，按线圈 ID 分组；文件不存在时为空。"""
    path = root / "research" / "current.yaml"
    if not path.is_file():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    result: dict[str, list[CoilParameter]] = {}
    for item in data.get("parameters") or []:
        fields = entry_coil_fields(item, f"参数 {item.get('id')}")
        if fields is None:
            continue
        ids, loop = fields
        applicable, reason = applicability(item["coil"], loop, connections)
        parameter = CoilParameter(
            id=item["id"], quantity=item["quantity"], value=item["value"], uncertainty=item.get("uncertainty"),
            unit=item["unit"], date=str(item["date"]) if item.get("date") else None, status=item["status"],
            applicable=applicable, reason=reason,
        )
        for coil_id in ids:
            result.setdefault(coil_id, []).append(parameter)
    return result


def _coil_inventory(root: Path, registry: Mapping[str, Any] | None, mapping: Mapping[str, Any],
                    issues: list[str]) -> list[CoilInventoryItem]:
    if registry is None:
        return []
    connections = mapping_connections(mapping)
    try:
        parameters = _coil_parameters(root, connections)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError) as exc:
        parameters = {}
        issues.append(f"research/current.yaml 读取失败，线圈标定值不显示：{exc}")
    result = []
    for coil_id, entry in registry["coils"].items():
        users = {key: item for key, item in connections.items()
                 if coil_id in ([item["coil"]] if isinstance(item["coil"], str) else item["coil"])}
        state: CoilState = "idle" if not users else (
            "connected" if any(item["confirmed"] for item in users.values()) else "candidate")
        design = entry.get("design_K")
        # 台账只写一个象限的导线角度，镜像到四个象限。
        wires = 4 * len((entry.get("geometry") or {}).get("wire_angles_deg") or [])
        result.append(CoilInventoryItem(
            id=coil_id, label=entry["label"], axis=entry["axis"], shape=entry.get("shape"), turns=entry.get("turns"), wires=wires or None,
            resistance_ohm=entry.get("resistance_ohm"), description=entry["description"], state=state,
            design_K=CoilDesign(value=design["value"], unit=design["unit"], note=design.get("note")) if design else None,
            driven_by=list(dict.fromkeys(MAPPING_KEY_ALIASES.get(key, key) for key in users)), parameters=parameters.get(coil_id, []),
        ))
    return result


def resolve_topology(root: str | Path, *, drive_keys: Iterable[str] = ()) -> SetupTopology:
    """把映射、线圈台账与当前接线拼成每个物理量（映射键本名，别名不单列）的链。

    ``drive_keys`` 额外列出要给出能力的映射键（实验声明了驱动能力的键）；标了线圈的键总给出能力。
    映射或设备库无法解析时抛 :class:`SetupTopologyError`；台账、接线或端口档案读取失败只记进 ``issues``，
    相应部分降级（线圈未登记、接线记为 unprofiled）。
    """
    from .steps.field_drive import CAPABILITY_ORDER, describe_endpoint, endpoint_backend, endpoint_capabilities

    root = Path(root)
    try:
        mapping = resolve_mapping(root)
        devices = load_device_definitions(root)
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
        raise SetupTopologyError(f"设备映射或设备库无法解析：{exc}") from exc
    topology = SetupTopology()
    try:
        setup = effective_setup(root)
        topology.setup_id, topology.setup_label, topology.beam_geometry = setup.id, setup.label, setup.beam_geometry
        if setup.mapping_file != DEFAULT_MAPPING_FILE:
            # params/wiring.yaml 与 params/mapping.yaml 成对，只记录用这份映射的装置。
            owner = next((item.label for item in load_setup_registry(root).setups.values()
                          if item.mapping_file == DEFAULT_MAPPING_FILE), "别的装置")
            topology.wiring_note = f"接线记录写的是「{owner}」，「{setup.label}」没有接线记录，不核对接线"
    except (OSError, ValueError) as exc:
        topology.issues.append(f"装置登记不可用：{exc}")
    try:
        registry = load_coil_registry(root)
    except (OSError, ValueError) as exc:
        registry = None
        topology.issues.append(f"线圈台账不可用，线圈与回路按未登记显示：{exc}")
    index: _WiringIndex | None = None
    catalog: Mapping[str, Any] = {}
    wiring_error = ""
    try:
        document = read_wiring(root)
    except WiringStorageError as exc:
        wiring_error = f"接线清单读取失败：{' '.join(str(exc).split())}"
        topology.issues.append(wiring_error)
    else:
        catalog, catalog_issues = wiring_catalog(root, document.objects)
        topology.issues.extend(catalog_issues)
        if topology.wiring_note is None:
            topology.wiring_revision = document.revision
            index = _WiringIndex(document.current, catalog)
    devices_by_id: dict[str, str] = {}
    for name, device in catalog.items():
        if device.device_id is not None:
            devices_by_id.setdefault(device.device_id, name)
    extra = {MAPPING_KEY_ALIASES.get(key, key) for key in drive_keys}
    coils = (registry or {}).get("coils", {})
    topology.coils = _coil_inventory(root, registry, mapping, topology.issues)
    ports: dict[str, _Port | None] = {}

    for raw_key in mapping:
        key = MAPPING_KEY_ALIASES.get(raw_key, raw_key)
        if raw_key != key and key in mapping:
            continue
        entry = mapping[raw_key]
        endpoint = _endpoint(entry)
        fields = entry_coil_fields(entry, f"映射 {key}")
        coil_refs, coil_confirmed, loop = _coils(fields, registry)
        expected = coil_object_names(fields[0], coils) if fields else []
        if wiring_error:
            port, why = None, wiring_error
        else:
            port, why = _locate_port(entry, endpoint, catalog, devices_by_id, drives_coil=fields is not None)
            why = topology.wiring_note or why
        ports[key] = port
        library_id = entry.get("device_library_id")
        device = devices.get(str(library_id)) if library_id else None
        capabilities = None
        if fields is not None or key in extra:
            available = endpoint_capabilities(entry)
            capabilities = [name for name in CAPABILITY_ORDER if name in available]
        topology.quantities.append(TopologyQuantity(
            key=key, label=str(entry.get("label") or key),
            aliases=[alias for alias, canonical in MAPPING_KEY_ALIASES.items() if canonical == key],
            instrument=str(entry.get("instrument") or ""), device_id=str(library_id) if library_id else None,
            device_label=device.label if device else None, model=str(entry.get("model") or "") or None,
            endpoint=endpoint, endpoint_text=describe_endpoint(entry), backend=endpoint_backend(entry),
            short_text=_short_text(devices_by_id.get(str(library_id)), entry, device.label if device else None, endpoint),
            capabilities=capabilities, coils=coil_refs, coil_confirmed=coil_confirmed, loop=loop,
            wiring=_wiring_check(port, why, expected, index),
        ))
    key_by_port = {port: key for key, port in ports.items() if port is not None}
    for quantity in topology.quantities:
        quantity.timing = _timing(ports.get(quantity.key), index, key_by_port)
    return topology


# ---------------------------------------------------------------- 预检钩子与实验可运行性


def _experiment_keys(definition: Any) -> list[str]:
    keys: list[str] = []
    for key in (*definition.required_mapping_keys, *definition.effective_drive_requirements()):
        canonical = MAPPING_KEY_ALIASES.get(key, key)
        if canonical not in keys:
            keys.append(canonical)
    return keys


def wiring_reminders(definition: Any, topology: SetupTopology) -> list[str]:
    """实验用到的磁场驱动键（标了线圈或声明了驱动能力的键）里，接线记录与映射对不上或无法核对的提醒。

    对不上的每键一条，无法核对的按原因合并。未映射的键由映射预检报告，这里跳过；接线记录不属于当前装置时没有提醒。
    """
    if topology.wiring_note is not None:
        return []
    drives = set(definition.effective_drive_requirements())
    reminders: list[str] = []
    unchecked: dict[str, list[str]] = {}
    for key in _experiment_keys(definition):
        quantity = topology.quantity(key)
        if quantity is None or not (quantity.coils or key in drives):
            continue
        status = quantity.wiring.status
        if status in {"mismatch", "unwired"}:
            where = ("在装置拓扑页该物理量的「换端口」里更新记录" if status == "mismatch" and reassignable(quantity)
                     else "在 params/wiring.yaml 的 current 里更新记录")
            reminders.append(f"{key} 接线记录与映射不一致：{quantity.wiring.reason}；请核对实际接线，{where}")
        elif status == "unprofiled":
            unchecked.setdefault(quantity.wiring.reason, []).append(key)
    return reminders + [f"{'、'.join(keys)} 未核对接线：{reason}" for reason, keys in unchecked.items()]


def beam_reminders(definition: Any, topology: SetupTopology) -> list[str]:
    """实验需要的光路与装置登记的当前光路不同时的提醒；任一边没有登记时不提醒。"""
    needed, current = definition.beam_geometry, topology.beam_geometry
    if needed is None or current is None or needed == current:
        return []
    return [f"这个实验要 {BEAM_GEOMETRY_LABELS[needed]}，「{topology.setup_label}」登记的是 {BEAM_GEOMETRY_LABELS[current]}；"
            "请先改光路，改完在装置拓扑页 Pump 光的详情里更新登记"]


def run_reminders(definition: Any, topology: SetupTopology) -> list[str]:
    """运行前的全部提醒：光路在前，接线在后。"""
    return beam_reminders(definition, topology) + wiring_reminders(definition, topology)


def reassignable(quantity: TopologyQuantity) -> bool:
    """该物理量能否在「换端口」里改：由信号源通道或锁相信号输出驱动。"""
    return quantity.endpoint is not None and PORT_KINDS.get(quantity.instrument) == quantity.endpoint.kind


_ERRORS_CACHE: dict[tuple[Any, ...], tuple[str, ...]] = {}
_ERRORS_LOCK = RLock()


def _mtime(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def _mapping_files_key(root: Path) -> tuple[Any, ...]:
    params = root / "params"
    try:
        from .setups import effective_mapping_path

        effective = effective_mapping_path(root)
        active: Any = os.path.normcase(str(effective))
    except (OSError, ValueError):
        effective, active = params / "mapping.yaml", _mtime(params / "setups.yaml")
    # 装置登记只经「用哪份映射」影响结果；改名称、光路不让缓存作废。
    return (os.path.normcase(str(root.resolve())), active, *(
        _mtime(path) for path in (params / "devices.yaml", params / "mapping.yaml", effective)))


def cached_mapping_errors(root: str | Path) -> Callable[[Any], list[str]]:
    """``ExperimentDefinition._mapping_errors()`` 按映射文件 mtime 缓存；每个实验首次约 70 ms。

    该预检按当前工作目录定位项目根，GUI 与 CLI 都在仓库根运行，与 ``root`` 一致。
    """
    files = _mapping_files_key(Path(root))

    def errors(definition: Any) -> list[str]:
        key = (*files, definition.id)
        with _ERRORS_LOCK:
            cached = _ERRORS_CACHE.get(key)
        if cached is None:
            cached = tuple(definition._mapping_errors())
            with _ERRORS_LOCK:
                if len(_ERRORS_CACHE) > 2000:
                    _ERRORS_CACHE.clear()
                _ERRORS_CACHE[key] = cached
        return list(cached)

    return errors


def experiment_runnability(
    topology: SetupTopology, definitions: Iterable[Any], *, mapping_errors: Callable[[Any], list[str]],
) -> list[ExperimentRunnability]:
    """各实验按当前映射能否运行（映射预检，含驱动能力核对），附光路与接线提醒；不读实验参数、不连接仪器。"""
    from .steps.field_drive import CAPABILITY_ORDER

    result: list[ExperimentRunnability] = []
    for definition in definitions:
        errors = list(mapping_errors(definition))
        drives = []
        for key, needs in definition.effective_drive_requirements().items():
            quantity = topology.quantity(key)
            have = set(quantity.capabilities or []) if quantity is not None else set()
            drives.append(DriveGap(
                key=key, needs=[name for name in CAPABILITY_ORDER if name in needs],
                have=[name for name in CAPABILITY_ORDER if name in have],
                missing=[name for name in CAPABILITY_ORDER if name in needs - have],
            ))
        result.append(ExperimentRunnability(
            id=definition.id, title=definition.title, runnable=not errors, keys=_experiment_keys(definition),
            errors=errors, warnings=run_reminders(definition, topology), drives=drives,
            beam_geometry=definition.beam_geometry,
        ))
    return result


def setup_topology_report(
    root: str | Path, definitions: Iterable[Any] | None = None, *,
    mapping_errors: Callable[[Any], list[str]] | None = None,
) -> SetupTopologyReport:
    """拓扑加各在用实验（默认注册表 ``list_experiments()``）的可运行性。"""
    from .steps.field_drive import CAPABILITY_LABELS, CAPABILITY_ORDER

    if definitions is None:
        from .experiments import list_experiments

        definitions = list_experiments()
    definitions = list(definitions)
    drive_keys = {key for definition in definitions for key in definition.effective_drive_requirements()}
    topology = resolve_topology(root, drive_keys=drive_keys)
    experiments = experiment_runnability(
        topology, definitions, mapping_errors=mapping_errors or cached_mapping_errors(Path(root)))
    return SetupTopologyReport(
        **topology.model_dump(), experiments=experiments,
        capability_labels={name: CAPABILITY_LABELS[name] for name in CAPABILITY_ORDER},
    )
