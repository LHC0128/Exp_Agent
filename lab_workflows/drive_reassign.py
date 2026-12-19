"""换端口：把一个物理量的驱动端口、线圈与回路一起改掉，同时更新三份记录。

- ``params/mapping.yaml``：条目的 instrument/device_id/endpoint/coil/loop，经 ``save_physical_mappings`` 保存；
- ``params/coils.yaml``：登记了新回路时，在 ``loops`` 末尾按文本追加一条，原有注释与换行不变；
- ``params/wiring.yaml``：``current`` 里旧输出端口的线缆移到新端口，新端口原有的线缆移除；各实验目标接线（片段与
  目标）里这根线也换到新端口，否则「接线清单」会让人把线接回旧端口。

接线记录与映射不一致时，端口、线圈、回路都不改也可以保存：按映射把线圈的线移到或补到驱动端口上。接线记录只属于使用
``params/mapping.yaml`` 的装置，其他装置换端口只改映射与台账。

只改记录，不连接仪器，不改安全限值；实际拔插由人按预览里的清单完成。

写入规则
- 先在内存里拼出三份拟写入内容并全部校验，再落盘。映射的线圈与回路引用按拟写入的台账校验。
- 落盘顺序为台账 → 映射 → 接线：映射保存时会按磁盘台账复核引用，新回路须先在台账里；接线保存是单次原子
  替换，放在最后，失败时只需把前两个文件恢复成原字节。
- 锁的获取顺序为 ``_CONFIG_LOCK``（全程持有）→ 跨进程配置锁（逐次写入时短暂持有）→ 接线锁（``save_wiring``
  内部）。跨进程锁不可重入，``save_physical_mappings`` 自己会取，这里不在其外层持有。
- 三份文件各带修订号，任一过期即抛 :class:`RevisionConflict`，不写任何文件。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import datetime as dt
import hashlib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
import yaml

from .coil_registry import (
    _validate_loop, coil_registry_path, entry_coil_fields, load_coil_registry, mapping_connections, unknown_references,
)
from .common import atomic_write
from .experiments.requirements import MAPPING_INSTRUMENTS
from .instrument_config import (
    _CONFIG_LOCK, _LOCKIN_SIGNAL_OUTPUTS, MAPPING_KEY_ALIASES, DeviceDefinition, Endpoint, RevisionConflict,
    SignalGeneratorCapabilities, _binding_marker, _device_channels, _endpoint_fields, _process_config_lock,
    _revision, _validate_configuration, load_device_document, load_mapping_document,
    physical_mapping_path, save_physical_mappings,
)
from .setup_topology import (
    PORT_KINDS, SetupTopology, TopologyEndpoint, TopologyQuantity, TopologySeriesElement, _coils, _experiment_keys, _locate_port,
    _short_text, _timing, _wiring_check, _WiringIndex, coil_object_names, experiment_runnability, resolve_topology,
)
from .steps.field_drive import CAPABILITY_LABELS, CAPABILITY_ORDER, endpoint_capabilities
from .wiring import (
    WiringBody, WiringCurrent, WiringDocument, WiringEndpoint, WiringLink, WiringPlan, WiringResponse,
    WiringStorageError, WiringTarget, _resolve_document, read_wiring, save_wiring, wiring_catalog,
)

_Port = tuple[str, str]
EDIT_WIRING = "请编辑 params/wiring.yaml 的 current，再用 python tools/wiring_show.py 检查"
MAPPING_PAGE = "「设备配置 → 物理量映射」"


class DriveReassignError(RuntimeError):
    """配置读不出来，或写入失败后有文件未能恢复。"""


class UnknownDrive(LookupError):
    """当前装置的映射里没有这个物理量。"""


class DriveNotReassignable(ValueError):
    """该物理量不由信号源通道或锁相信号输出驱动，不在这里换端口。"""


class DriveChangeRejected(ValueError):
    """改动未通过校验；``errors`` 为逐条原因，没有写任何文件。"""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("；".join(errors))
        self.errors = errors


class _DriveModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DriveEndpoint(_DriveModel):
    kind: Literal["channel", "signal_output"]
    index: int


class DriveOccupant(_DriveModel):
    key: str
    label: str


class DrivePortOption(_DriveModel):
    """设备库里的一个输出端口；``occupied_by`` 是映射到它的其他物理量，``capabilities`` 为空表示驱动层不支持。"""

    device_id: str
    device_label: str
    short_text: str
    endpoint: DriveEndpoint
    capabilities: list[str] = Field(default_factory=list)
    occupied_by: list[DriveOccupant] = Field(default_factory=list)
    current: bool = False


class DriveCoilOption(_DriveModel):
    id: str
    label: str
    current: bool = False


class DriveLoopOption(_DriveModel):
    id: str
    label: str
    series: list[TopologySeriesElement] = Field(default_factory=list)
    series_ohm: float | None = None
    current: bool = False


class DriveBinding(_DriveModel):
    """当前设置；``coils`` 多于一个表示线圈尚未确认，只有候选。"""

    device_id: str
    short_text: str
    endpoint: DriveEndpoint
    coils: list[str] = Field(default_factory=list)
    loop: str | None = None


class DriveOptions(_DriveModel):
    key: str
    label: str
    current: DriveBinding
    ports: list[DrivePortOption] = Field(default_factory=list)
    coils: list[DriveCoilOption] = Field(default_factory=list)
    loops: list[DriveLoopOption] = Field(default_factory=list)
    capability_labels: dict[str, str] = Field(default_factory=dict)
    wiring_mismatch: str | None = Field(
        default=None, description="接线记录与映射不一致的原因；非空时不改端口也可以保存，按映射更新接线记录")
    setup_id: str | None
    mapping_revision: str
    wiring_revision: str
    coils_revision: str


class NewLoopElement(_DriveModel):
    """串联元件；``ohm`` 为 None 表示阻值未知。"""

    name: str
    ohm: int | float | None = None


class NewDriveLoop(_DriveModel):
    """新回路，按用户口述登记（status=recalled），``note`` 写明来源。"""

    label: str
    series: list[NewLoopElement] = Field(default_factory=list)
    note: str


class DriveChange(_DriveModel):
    """换端口请求。标了线圈的物理量必须给 ``coil``；``loop`` 与 ``new_loop`` 至多给一个，都不给表示不标回路。

    ``setup_id`` 与三个修订号照抄可选项；期间切换了装置或记录被改过即拒绝。
    """

    device_id: str
    endpoint: DriveEndpoint
    coil: str | None = None
    loop: str | None = None
    new_loop: NewDriveLoop | None = None
    setup_id: str | None
    mapping_revision: str
    wiring_revision: str
    coils_revision: str


class DriveExperiment(_DriveModel):
    id: str
    title: str


class DriveChangePreview(_DriveModel):
    """改动内容。``errors`` 非空时不能保存，其余各项为空；``warnings`` 只提醒，不阻止保存。

    ``experiments_gain``/``experiments_lose`` 只按本物理量的驱动能力比较：换过去后变为满足或不再满足的实验。
    """

    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    changes: list[str] = Field(default_factory=list)
    unplug: list[str] = Field(default_factory=list)
    plug: list[str] = Field(default_factory=list)
    experiments_gain: list[DriveExperiment] = Field(default_factory=list)
    experiments_lose: list[DriveExperiment] = Field(default_factory=list)


# ---------------------------------------------------------------- 读取当前状态


@dataclass(frozen=True)
class _State:
    """同一次读取得到的三份记录与设备库。"""

    root: Path
    key: str
    entry_name: str
    devices_document: dict[str, Any]
    devices: dict[str, DeviceDefinition]
    mapping: dict[str, Any]
    mapping_revision: str
    registry: dict[str, dict[str, Any]]
    coils_raw: bytes
    wiring: WiringResponse
    catalog: Mapping[str, Any]
    topology: SetupTopology
    quantity: TopologyQuantity

    @property
    def entry(self) -> dict[str, Any]:
        return self.mapping["mapping"][self.entry_name]

    @property
    def endpoint(self) -> DriveEndpoint:
        return DriveEndpoint.model_validate(self.entry["endpoint"])

    @property
    def coil_ids(self) -> list[str]:
        fields = entry_coil_fields(self.entry, f"映射 {self.key}")
        return list(fields[0]) if fields else []

    @property
    def coils_revision(self) -> str:
        return hashlib.sha256(self.coils_raw).hexdigest()

    @property
    def names_by_device(self) -> dict[str, str]:
        names: dict[str, str] = {}
        for name, device in self.catalog.items():
            if device.device_id is not None:
                names.setdefault(device.device_id, name)
        return names


def _load(root: Path, key: str) -> _State:
    key = MAPPING_KEY_ALIASES.get(key, key)
    try:
        path = coil_registry_path(root)
        coils_raw = path.read_bytes() if path.is_file() else b""
        registry = load_coil_registry(root) or {"coils": {}, "loops": {}}
        devices_document = load_device_document(root)
        mapping = load_mapping_document(root)
        wiring = read_wiring(root)
        topology = resolve_topology(root, drive_keys=(key,))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, yaml.YAMLError) as exc:
        raise DriveReassignError(f"配置读取失败：{exc}") from exc
    names = [key, *(alias for alias, canonical in MAPPING_KEY_ALIASES.items() if canonical == key)]
    entry_name = next((name for name in names if name in mapping["mapping"]), None)
    quantity = topology.quantity(key)
    if entry_name is None or quantity is None:
        raise UnknownDrive(f"当前装置的映射里没有物理量 {key}")
    entry = mapping["mapping"][entry_name]
    devices = {device_id: DeviceDefinition.from_item(device_id, item)
               for device_id, item in devices_document["devices"].items()}
    device = devices.get(str(entry.get("device_id") or ""))
    kind = PORT_KINDS.get(device.instrument) if device is not None else None
    if kind is None or (entry.get("endpoint") or {}).get("kind") != kind:
        raise DriveNotReassignable(
            f"{quantity.label}（{key}）接在 {quantity.endpoint_text}，不是信号源通道或锁相信号输出；"
            f"请到{MAPPING_PAGE}修改")
    return _State(
        root=root, key=key, entry_name=entry_name, devices_document=devices_document, devices=devices, mapping=mapping,
        mapping_revision=_revision(mapping), registry=registry, coils_raw=coils_raw, wiring=wiring,
        catalog=wiring_catalog(root, wiring.objects)[0], topology=topology, quantity=quantity,
    )


def _device_ports(device: DeviceDefinition) -> list[DriveEndpoint]:
    if device.instrument == "signal_generator":
        channels = _device_channels(device) or SignalGeneratorCapabilities().channels
        return [DriveEndpoint(kind="channel", index=index) for index in sorted(channels)]
    if device.instrument == "lockin_amplifier":
        return [DriveEndpoint(kind="signal_output", index=index)
                for index in range(_LOCKIN_SIGNAL_OUTPUTS.get(device.model.upper(), 0))]
    return []


def _port_entry(device: DeviceDefinition, endpoint: DriveEndpoint) -> dict[str, Any]:
    """端口按解析后映射条目的字段写法表示，供能力与短名判定复用。"""
    return {"instrument": device.instrument, "model": device.model, "device_library_id": device.device_id,
            "capabilities": device.capabilities, **_endpoint_fields(Endpoint(endpoint.kind, endpoint.index))}


def _capabilities(entry: Mapping[str, Any]) -> list[str]:
    available = endpoint_capabilities(entry)
    return [name for name in CAPABILITY_ORDER if name in available]


def _port_text(state: _State, device: DeviceDefinition, endpoint: DriveEndpoint) -> str:
    return _short_text(state.names_by_device.get(device.device_id), _port_entry(device, endpoint), device.label,
                       TopologyEndpoint(kind=endpoint.kind, index=endpoint.index))


def _occupants(state: _State, device_id: str, endpoint: DriveEndpoint) -> list[DriveOccupant]:
    found: dict[str, DriveOccupant] = {}
    for name, entry in state.mapping["mapping"].items():
        key = str(MAPPING_KEY_ALIASES.get(name, name))
        if key != state.key and _binding_marker(entry) == (device_id, endpoint.kind, endpoint.index):
            found.setdefault(key, DriveOccupant(key=key, label=str(entry.get("label") or key)))
    return list(found.values())


def _coil_options(state: _State) -> list[DriveCoilOption]:
    """与当前线圈同轴的台账线圈；没标线圈的物理量不在这里加标注。"""
    current = set(state.coil_ids)
    coils = state.registry["coils"]
    axes = {coils[coil_id]["axis"] for coil_id in current if coil_id in coils}
    return [DriveCoilOption(id=coil_id, label=entry["label"], current=coil_id in current)
            for coil_id, entry in coils.items() if entry["axis"] in axes]


def drive_options(root: str | Path, key: str) -> DriveOptions:
    """换端口对话框的可选项与三份记录的修订号；只读。"""
    state = _load(Path(root), key)
    entry = state.entry
    ports = []
    for device in state.devices.values():
        for endpoint in _device_ports(device):
            ports.append(DrivePortOption(
                device_id=device.device_id, device_label=device.label, endpoint=endpoint,
                short_text=_port_text(state, device, endpoint), capabilities=_capabilities(_port_entry(device, endpoint)),
                occupied_by=_occupants(state, device.device_id, endpoint),
                current=(device.device_id, endpoint) == (entry["device_id"], state.endpoint),
            ))
    loops = []
    for loop_id in state.registry["loops"] if state.coil_ids else ():
        loop = _coils(((), loop_id), state.registry)[2]
        assert loop is not None
        loops.append(DriveLoopOption(
            id=loop_id, label=loop.label or loop_id, series=loop.series, series_ohm=loop.series_ohm,
            current=loop_id == entry.get("loop")))
    return DriveOptions(
        key=state.key, label=state.quantity.label, ports=ports, coils=_coil_options(state), loops=loops,
        current=DriveBinding(device_id=entry["device_id"], short_text=state.quantity.short_text, endpoint=state.endpoint,
                             coils=state.coil_ids, loop=entry.get("loop")),
        capability_labels={name: CAPABILITY_LABELS[name] for name in CAPABILITY_ORDER},
        wiring_mismatch=state.quantity.wiring.reason if state.quantity.wiring.status == "mismatch" else None,
        setup_id=state.topology.setup_id, mapping_revision=state.mapping_revision, wiring_revision=state.wiring.revision,
        coils_revision=state.coils_revision,
    )


# ---------------------------------------------------------------- 新回路


def _loop_entry(loop: NewDriveLoop) -> dict[str, Any]:
    return {"label": loop.label.strip(), "series": [{"name": item.name.strip(), "ohm": item.ohm} for item in loop.series],
            "status": "recalled", "since": dt.date.today(), "note": loop.note.strip()}


def _loop_id(state: _State, device: DeviceDefinition, coil_id: str) -> str:
    source = "dg" if device.instrument == "signal_generator" else device.model.lower()
    base = f"{state.registry['coils'][coil_id]['axis']}-{source}-{dt.date.today():%Y%m%d}"
    loops, name, number = state.registry["loops"], base, 2
    while name in loops:
        name, number = f"{base}-{number}", number + 1
    return name


def append_loop(raw: bytes, loop_id: str, entry: Mapping[str, Any]) -> bytes:
    """在 coils.yaml 原文的 loops 末尾插入一条，其余字节不变；解析结果与「原内容加这一条」不符时抛 ValueError。"""
    text = raw.decode("utf-8")
    document = yaml.compose(text, Loader=yaml.SafeLoader)
    loops = next((value for key, value in document.value if key.value == "loops"), None)
    if not isinstance(loops, yaml.MappingNode) or loops.flow_style or not loops.value:
        raise ValueError("params/coils.yaml 的 loops 不是逐条缩进的写法，无法保留注释追加，请先手工登记回路")
    last: yaml.Node = loops
    while isinstance(last, yaml.CollectionNode) and not last.flow_style:
        last = last.value[-1][1] if isinstance(last, yaml.MappingNode) else last.value[-1]
    # 块标量的结束位置已在下一行行首；其余写法取所在行的行尾，同行注释留在原处。
    position = last.end_mark.index
    if last.end_mark.column:
        position = text.find("\n", position) + 1 or len(text)
    eol = "\r\n" if "\r\n" in text else "\n"
    indent = " " * loops.start_mark.column
    block = yaml.safe_dump({loop_id: dict(entry)}, allow_unicode=True, sort_keys=False, width=float("inf"))
    inserted = "".join(f"{indent}{line}{eol}" for line in block.split("\n")[:-1])
    if not text[:position].endswith("\n"):
        inserted = eol + inserted
    result = text[:position] + inserted + text[position:]
    expected = yaml.safe_load(text)
    expected["loops"][loop_id] = dict(entry)
    if yaml.safe_load(result) != expected:
        raise ValueError("在 params/coils.yaml 追加回路后解析结果不符，请先手工登记回路")
    return result.encode("utf-8")


# ---------------------------------------------------------------- 接线


def _link_ports(link: WiringLink) -> tuple[_Port, _Port]:
    return (link.a.device, link.a.port), (link.b.device, link.b.port)


def _far_end(link: WiringLink, port: _Port) -> _Port:
    a, b = _link_ports(link)
    return b if a == port else a


def _moved(link: WiringLink, old: _Port, new: _Port) -> WiringLink:
    """把连线的 ``old`` 一端改到 ``new``，其余内容不变。"""
    side = "a" if _link_ports(link)[0] == old else "b"
    return link.model_copy(update={side: WiringEndpoint(device=new[0], port=new[1])})


def _move_cables(
    links: list[WiringLink], old: _Port | None, new: _Port,
) -> tuple[list[WiringLink], list[WiringLink], list[WiringLink]]:
    """旧端口的线缆移到新端口，新端口原有的线缆移除；返回新连线表、要拆的与要接的。"""
    cables = [link for link in links if link.kind == "cable"]
    on_new = {link.key() for link in cables if new in _link_ports(link)}
    on_old = {link.key() for link in cables if old is not None and old in _link_ports(link)}
    arriving = {link.key(): _moved(link, old, new) for link in cables if old is not None and link.key() in on_old - on_new}
    # 新端口上已有同一对端的线缆时，那根线原地不动，不列进拆接清单。
    kept = on_new & {link.key() for link in arriving.values()}
    result: list[WiringLink] = []
    unplug: list[WiringLink] = []
    plug: list[WiringLink] = []
    for link in links:
        if link.key() in kept or link.key() not in on_old | on_new:
            result.append(link)
            continue
        unplug.append(link)
        replacement = arriving.get(link.key())
        if replacement is not None and replacement.key() not in kept:
            result.append(replacement)
            plug.append(replacement)
    return result, unplug, plug


def _connect_coil(
    state: _State, links: list[WiringLink], port: _Port, expected: list[str],
) -> tuple[list[WiringLink], list[WiringLink], list[WiringLink]] | None:
    """驱动端口到不了线圈时补正记录；返回新连线表、要拆的与要接的，判断不了该动哪根线时返回 None。

    线圈接在唯一一个别的端口上，且那个端口不归其他物理量用，就把那根线移过来；线圈哪里都没接就补一根直连线。
    """
    targets = set(expected)
    used = {(item.wiring.port.device, item.wiring.port.port) for item in state.topology.quantities
            if item.key != state.key and item.wiring.port is not None}
    index = _WiringIndex(WiringPlan(links=links), state.catalog)
    sources = index.sources(targets)
    if not sources:
        ends = [(name, end) for name in expected if name in state.catalog for end in state.catalog[name].ports]
        if len(ends) != 1 or index.peers.get(ends[0]):
            return None
        link = WiringLink(a=WiringEndpoint(device=port[0], port=port[1]),
                          b=WiringEndpoint(device=ends[0][0], port=ends[0][1]))
        return [*links, link], [], [link]
    path = index.trace(sources[0], targets) if len(set(sources)) == 1 and sources[0] not in used else None
    if path is None:
        return None
    old = next(link for link in links if link.kind == "cable" and {*_link_ports(link)} == {sources[0], path[0]})
    new = _moved(old, sources[0], port)
    return [new if link is old else link for link in links], [old], [new]


def _follow_targets(
    state: _State, olds: set[_Port], new: _Port, ends: set[_Port],
) -> tuple[dict[str, WiringPlan], dict[str, WiringTarget], list[str], list[str]]:
    """目标接线里从 ``olds`` 到 ``ends`` 的线缆改从 ``new`` 出；返回片段、目标、受影响的目标 ID 与提醒。"""
    changed = False

    def follow(links: list[WiringLink]) -> list[WiringLink]:
        nonlocal changed
        result, seen = [], {link.key() for link in links}
        for link in links:
            old = next((end for end in _link_ports(link) if end in olds), None)
            if link.kind == "cable" and old is not None and _far_end(link, old) in ends:
                changed, link = True, _moved(link, old, new)
                if link.key() in seen:
                    continue
                seen.add(link.key())
            result.append(link)
        return result

    document = state.wiring
    fragments = {name: plan.model_copy(update={"links": follow(plan.links)}) for name, plan in document.fragments.items()}
    targets = {name: target.model_copy(update={"links": follow(target.links)}) for name, target in document.targets.items()}
    if not changed:
        return document.fragments, document.targets, [], []
    expanded = _resolve_document(WiringDocument(
        schema_version=4, objects=document.objects, fragments=fragments, current=document.current, targets=targets,
    ), state.root)[1]
    keys = [key for key, plan in expanded.items() if plan != document.expanded.get(key)]
    warnings = []
    for key in keys:
        others = {_far_end(link, new) for link in expanded[key].links
                  if link.kind == "cable" and new in _link_ports(link)} - ends
        if others:
            names = "、".join(sorted(f"{device} / {name}" for device, name in others))
            warnings.append(f"实验 {key} 的目标接线里，新端口原来还接着 {names}，请核对 params/wiring.yaml")
    return fragments, targets, keys, warnings


# ---------------------------------------------------------------- 影响的实验


def _usable_experiments(state: _State, entry: Mapping[str, Any], definitions: list[Any]) -> dict[str, str]:
    """只看本物理量，``entry`` 这个端点能满足的实验。

    声明了驱动能力的实验按 ``experiment_runnability`` 的能力差判定；未声明的沿用预检规则，只认规定的仪器类型
    （磁场与光控各键为信号源）。
    """
    quantities = [item.model_copy(update={"capabilities": _capabilities(entry)}) if item.key == state.key else item
                  for item in state.topology.quantities]
    expected = MAPPING_INSTRUMENTS.get(state.key, "signal_generator")

    def undeclared(definition: Any) -> list[str]:
        if state.key in definition.effective_drive_requirements() or entry["instrument"] == expected:
            return []
        return [f"{state.key} 需要 {expected}"]

    result = experiment_runnability(
        state.topology.model_copy(update={"quantities": quantities}), definitions, mapping_errors=undeclared)
    return {item.id: item.title for item in result
            if item.runnable and not any(gap.missing for gap in item.drives if gap.key == state.key)}


def _experiment_changes(
    state: _State, device: DeviceDefinition, endpoint: DriveEndpoint,
) -> tuple[list[DriveExperiment], list[DriveExperiment]]:
    """换到 ``endpoint`` 后新满足的与不再满足的实验。"""
    from .experiments import list_experiments

    definitions = [item for item in list_experiments() if state.key in _experiment_keys(item)]
    before = _usable_experiments(state, _port_entry(state.devices[state.entry["device_id"]], state.endpoint), definitions)
    after = _usable_experiments(state, _port_entry(device, endpoint), definitions)
    return ([DriveExperiment(id=key, title=title) for key, title in after.items() if key not in before],
            [DriveExperiment(id=key, title=title) for key, title in before.items() if key not in after])


# ---------------------------------------------------------------- 拼出改动


@dataclass(frozen=True)
class _Plan:
    """预览加拟写入内容；``coils`` 为（原字节，新字节），各项为 None 表示该文件不改。"""

    preview: DriveChangePreview
    mapping: dict[str, Any] | None
    mapping_revision: str
    coils: tuple[bytes, bytes] | None = None
    wiring: WiringBody | None = None


def _check_revisions(state: _State, change: DriveChange) -> None:
    for name, stored, given in (
        ("物理量映射", state.mapping_revision, change.mapping_revision),
        ("接线清单", state.wiring.revision, change.wiring_revision),
        ("线圈台账", state.coils_revision, change.coils_revision),
    ):
        if stored != given:
            raise RevisionConflict(f"{name}已被其他操作修改，请重新打开换端口对话框")
    if state.topology.setup_id != change.setup_id:
        raise RevisionConflict(f"当前装置已切换为「{state.topology.setup_label}」，请重新打开换端口对话框")


def _selection_errors(state: _State, change: DriveChange) -> list[str]:
    errors = []
    device = state.devices.get(change.device_id)
    if device is None or change.endpoint not in _device_ports(device):
        errors.append(f"设备库里没有端口 {change.device_id} {change.endpoint.kind}/{change.endpoint.index}")
    elif _port_changed(state, change) and (occupants := _occupants(state, change.device_id, change.endpoint)):
        names = "、".join(f"{item.label}（{item.key}）" for item in occupants)
        errors.append(f"{_port_text(state, device, change.endpoint)} 已被 {names} 占用；请先给占用者换端口，或到{MAPPING_PAGE}调整")
    if not state.coil_ids:
        if change.coil is not None or change.loop is not None or change.new_loop is not None:
            errors.append("该物理量没有标线圈，不能在这里填线圈或回路")
    elif change.coil is None:
        errors.append("请选定所接的线圈")
    elif change.coil not in [item.id for item in _coil_options(state)]:
        errors.append(f"线圈 {change.coil} 不在可选范围，只能选与当前线圈同轴的台账线圈")
    if change.loop is not None and change.new_loop is not None:
        errors.append("已有回路与新回路只能选一个")
    elif change.loop is not None and change.loop not in state.registry["loops"]:
        errors.append(f"台账里没有回路 {change.loop}")
    return errors


def _port_changed(state: _State, change: DriveChange) -> bool:
    return (change.device_id, change.endpoint) != (state.entry["device_id"], state.endpoint)


def _proposed_mapping(state: _State, change: DriveChange, loop_id: str | None) -> dict[str, Any]:
    entry = {**state.entry, "instrument": state.devices[change.device_id].instrument, "device_id": change.device_id,
             "endpoint": change.endpoint.model_dump()}
    if change.coil is not None:
        entry["coil"] = change.coil
        entry.pop("loop", None)
        if loop_id is not None:
            entry["loop"] = loop_id
    return {**state.mapping, "mapping": {**state.mapping["mapping"], state.entry_name: entry}}


@dataclass(frozen=True)
class _WiringChange:
    """接线记录的改动；``body`` 为 None 表示不用保存。"""

    body: WiringBody | None = None
    unplug: list[WiringLink] = field(default_factory=list)
    plug: list[WiringLink] = field(default_factory=list)
    changes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _wiring_change(state: _State, change: DriveChange, expected: list[str]) -> _WiringChange:
    """把旧端口的线缆移到新端口，目标接线跟着改，再核对保存后的状态；驱动端口到不了线圈时按映射补正。

    新端口没有档案或整份清单校验不过时抛 ValueError。
    """
    if state.topology.wiring_note is not None:
        return _WiringChange(warnings=[f"{state.topology.wiring_note}；这次只改映射"])
    current = state.wiring.current
    entry = _port_entry(state.devices[change.device_id], change.endpoint)
    new_port, why = _locate_port(entry, TopologyEndpoint(**change.endpoint.model_dump()), state.catalog,
                                 state.names_by_device, drives_coil=bool(expected))
    port_changed = _port_changed(state, change)
    if new_port is None:
        if port_changed:
            raise ValueError(f"接线记录无法同步：{why}；请先在「设备端口建档」页登记新端口")
        return _WiringChange()
    changes: list[str] = []
    warnings: list[str] = []
    links, unplug, plug = list(current.links), [], []
    at = state.quantity.wiring.port
    old_port = (at.device, at.port) if at is not None else None
    olds = {old_port} if old_port is not None else set()
    index = _WiringIndex(current, state.catalog)
    ends = {(name, end) for name in expected if name in state.catalog for end in state.catalog[name].ports}
    if port_changed:
        path = index.trace(new_port, set(expected))
        if path is not None and (old_port is None or index.trace(old_port, set(expected)) is None):
            # 接线记录先于映射改好的情形：新端口上的线就是要用的线，移除会丢掉正确记录。
            warnings.append(f"接线记录里新端口已经接到{path[-1][0]}，原端口没有接到，当前接线不改")
            ends.add(path[0])
        else:
            links, unplug, plug = _move_cables(links, old_port, new_port)
        warnings.extend(_left_behind(state, index, new_port))
    check = _wiring_check(new_port, why, expected, _WiringIndex(WiringPlan(links=links), state.catalog))
    if check.status == "mismatch" and (fixed := _connect_coil(state, links, new_port, expected)) is not None:
        links, removed, added = fixed
        unplug, plug = [*unplug, *removed], [*plug, *added]
        olds |= {end for link in removed for end in _link_ports(link)} - {_far_end(link, new_port) for link in added}
        changes.append(f"接线记录按映射补正：{'、'.join(link.text() for link in added)}")
        warnings.append(f"接线记录原来与映射不一致（{check.reason}），保存前请核对实物接线")
        check = _wiring_check(new_port, why, expected, _WiringIndex(WiringPlan(links=links), state.catalog))
    if check.status in ("mismatch", "unwired") and (port_changed or check.status == "mismatch"):
        warnings.append(f"保存后接线记录仍对不上：{check.reason}；{EDIT_WIRING}")
    if notes := [link.note for link in plug if link.note]:
        warnings.append(f"连线备注随线缆照搬，请核对是否仍适用：{'；'.join(notes)}")
    ends |= {_far_end(link, new_port) for link in plug}
    fragments, targets, followed, notices = _follow_targets(state, olds - {new_port}, new_port, ends)
    if followed:
        from .experiments import list_experiments

        titles = {item.id: item.title for item in list_experiments()}
        changes.append(f"实验目标接线跟着改到新端口：{'、'.join(titles.get(key, key) for key in followed)}")
    warnings.extend(notices)
    if not (unplug or plug or fragments is not state.wiring.fragments):
        return _WiringChange(warnings=warnings)
    # 不带 confirmed_on，当前接线有改动时由 save_wiring 清掉对应旧接线的确认日期。
    body = WiringBody(
        base_revision=state.wiring.revision, objects=state.wiring.objects, fragments=fragments,
        current=WiringCurrent(links=links, settings=current.settings), targets=targets)
    _, _, issues = _resolve_document(WiringDocument(
        schema_version=4, objects=body.objects, fragments=body.fragments, current=body.current, targets=body.targets,
    ), state.root)
    if issues:
        raise ValueError("接线清单存在未解决的问题，不能同步：" + "；".join(issues))
    return _WiringChange(body, unplug, plug, changes, warnings)


def _left_behind(state: _State, index: _WiringIndex, new_port: tuple[str, str]) -> list[str]:
    """原通道的触发、调制输入另有线缆，不随输出线移动；新通道没有同一来源时提醒。"""
    key_by_port = {(item.wiring.port.device, item.wiring.port.port): item.key
                   for item in state.topology.quantities if item.wiring.port is not None}
    present = [feed.source for feed in _timing(new_port, index, key_by_port).trigger]
    return [f"原通道的 {feed.input} 仍接着 {feed.key or f'{feed.source.device} / {feed.source.port}'}，不随输出线移动；"
            "需要外触发或外调制的实验请另行改接并更新接线记录"
            for feed in state.quantity.timing.trigger if feed.source not in present]


def _label(entries: Mapping[str, Mapping[str, Any]], name: str) -> str:
    """台账条目的名称；映射引用了台账没有的 ID 时给 ID。"""
    return entries[name]["label"] if name in entries else name


def _describe(preview: DriveChangePreview, state: _State, change: DriveChange, loop_id: str | None,
              registry: Mapping[str, Any], connections: Mapping[str, Mapping[str, Any]]) -> None:
    """把端口、线圈、回路的改动写成文字，并补上线圈端的拆接与需要人工核对的提醒。"""
    device = state.devices[change.device_id]
    port_changed = _port_changed(state, change)
    if port_changed:
        preview.changes.append(f"驱动端口：{state.quantity.short_text} → {_port_text(state, device, change.endpoint)}")
    if change.coil is not None and state.coil_ids != [change.coil]:
        old = "、".join(_label(registry["coils"], coil_id) for coil_id in state.coil_ids)
        new = _label(registry["coils"], change.coil)
        if len(state.coil_ids) == 1:
            # 接线记录用「X 小场线圈」统称同轴线圈，线圈端的改接不体现在连线里，单列出来。
            preview.changes.append(f"线圈：{old} → {new}")
            preview.unplug.append(f"线圈端：拆下 {old}")
            preview.plug.append(f"线圈端：接上 {new}")
        else:
            preview.changes.append(f"线圈：候选 {old}，确认为 {new}")
        shared = [key for key, connection in connections.items()
                  if MAPPING_KEY_ALIASES.get(key, key) != state.key and connection["coil"] == change.coil]
        if shared:
            preview.warnings.append(f"{new} 同时标在 {'、'.join(shared)} 上；两路输出不能并接到同一线圈，请核对")
    loops, old_loop = registry["loops"], state.entry.get("loop")
    if loop_id != old_loop:
        before, after = (_label(loops, name) if name else "未标" for name in (old_loop, loop_id))
        preview.changes.append(f"回路：{before} → {after}")
    elif loop_id is not None and port_changed and device.instrument != state.quantity.instrument:
        preview.warnings.append(
            "信号源类型变了而回路没改；源阻抗或串联电阻不同时请选对应回路，否则挂在该回路上的标定值仍按适用处理")
    if change.new_loop is not None and loop_id is not None:
        series = " + ".join(f"{item['name']} {'阻值未知' if item['ohm'] is None else str(item['ohm']) + ' Ω'}"
                            for item in loops[loop_id]["series"])
        preview.changes.append(f"线圈台账新增回路 {loop_id}：{series or '无串联元件'}")
    if port_changed and state.entry.get("description"):
        preview.warnings.append(f"映射说明文字不会自动改，请核对：{state.entry['description']}")


def _plan(root: Path, key: str, change: DriveChange) -> _Plan:
    state = _load(root, key)
    _check_revisions(state, change)

    def rejected(*errors: str) -> _Plan:
        return _Plan(DriveChangePreview(errors=list(errors)), None, state.mapping_revision)

    if errors := _selection_errors(state, change):
        return rejected(*errors)
    device = state.devices[change.device_id]
    registry, coils, loop_id = state.registry, None, change.loop
    if change.new_loop is not None and change.coil is not None:
        loop_id, entry = _loop_id(state, device, change.coil), _loop_entry(change.new_loop)
        try:
            registry = {**registry, "loops": {**registry["loops"], loop_id: _validate_loop(loop_id, entry)}}
            coils = (state.coils_raw, append_loop(state.coils_raw, loop_id, entry))
        except ValueError as exc:
            return rejected(f"新回路：{exc}")
    selected = [change.coil] if change.coil is not None else []
    unchanged = not _port_changed(state, change) and (selected, loop_id) == (state.coil_ids, state.entry.get("loop"))
    if unchanged and state.quantity.wiring.status != "mismatch":
        return rejected("与当前设置相同，没有要保存的改动")
    mapping = _proposed_mapping(state, change, loop_id)
    try:
        _validate_configuration(state.devices_document, mapping)
    except ValueError as exc:
        return rejected(f"{exc}；需要一起改动多个物理量时，请到{MAPPING_PAGE}修改")
    connections = mapping_connections(mapping["mapping"])
    if errors := unknown_references(connections, registry):
        return rejected(*errors)
    try:
        wiring = _wiring_change(state, change, coil_object_names(selected, registry["coils"]))
    except ValueError as exc:
        return rejected(str(exc))
    if unchanged and wiring.body is None:
        return rejected(f"接线记录与映射不一致，但判断不了该改哪根线：{state.quantity.wiring.reason}；{EDIT_WIRING}")
    preview = DriveChangePreview(
        warnings=wiring.warnings, unplug=[link.text() for link in wiring.unplug], plug=[link.text() for link in wiring.plug])
    _describe(preview, state, change, loop_id, registry, connections)
    preview.changes.extend(wiring.changes)
    preview.experiments_gain, preview.experiments_lose = _experiment_changes(state, device, change.endpoint)
    return _Plan(preview, None if unchanged else mapping, state.mapping_revision, coils, wiring.body)


def preview_drive_change(root: str | Path, key: str, change: DriveChange) -> DriveChangePreview:
    """按拟写入的三份记录校验并列出改动；不写文件。修订过期抛 :class:`RevisionConflict`。"""
    return _plan(Path(root), key, change).preview


# ---------------------------------------------------------------- 写入


def _restore(root: Path, written: list[tuple[Path, bytes, bytes]]) -> None:
    """把已写的文件恢复成原字节；文件已被别的进程再次改动时不覆盖，抛错列出。"""
    stuck = []
    with _process_config_lock(root):
        for path, before, after in reversed(written):
            try:
                if path.read_bytes() != after:
                    stuck.append(f"{path.name}（已被其他操作再次修改）")
                    continue
                atomic_write(path, before)
            except OSError as exc:
                stuck.append(f"{path.name}（{exc}）")
    if stuck:
        raise DriveReassignError(f"换端口中途失败，以下文件未能恢复，请用 git 核对：{'、'.join(stuck)}")


def _commit(root: Path, plan: _Plan) -> None:
    written: list[tuple[Path, bytes, bytes]] = []
    try:
        if plan.coils is not None:
            before, after = plan.coils
            path = coil_registry_path(root)
            with _process_config_lock(root):
                if path.read_bytes() != before:
                    raise RevisionConflict("线圈台账已被其他操作修改，请重新打开换端口对话框")
                atomic_write(path, after)
            written.append((path, before, after))
        if plan.mapping is not None:
            path = physical_mapping_path(root)
            before = path.read_bytes()
            save_physical_mappings(
                plan.mapping["mapping"], plan.mapping["constraints"], base_revision=plan.mapping_revision, root=root)
            written.append((path, before, path.read_bytes()))
        if plan.wiring is not None:
            save_wiring(root, plan.wiring)
    except Exception:
        _restore(root, written)
        raise


def apply_drive_change(root: str | Path, key: str, change: DriveChange) -> DriveChangePreview:
    """校验后写入三份记录，返回与预览相同的内容；失败时三个文件保持原字节。"""
    root = Path(root)
    with _CONFIG_LOCK:
        plan = _plan(root, key, change)
        if plan.preview.errors:
            raise DriveChangeRejected(plan.preview.errors)
        try:
            _commit(root, plan)
        except (OSError, WiringStorageError) as exc:
            raise DriveReassignError(f"保存失败，已恢复原文件：{exc}") from exc
    return plan.preview
