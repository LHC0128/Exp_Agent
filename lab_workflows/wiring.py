"""实验接线清单：手工维护的当前接线、具名片段与各实验目标接线，以及差异与链路文本。

接线只记录「哪两个具名端口相连」和「哪些具名设置取什么值」。器件端口来自
``params/device_ports.yaml`` 的端口档案；未建档的器件在 ``objects`` 里声明一次。
片段是可复用的一组连线与设置（一个子系统），实验目标按顺序使用若干片段，再加本实验
独有的连线与设置；展开后与当前接线比较。v3 文件按无片段读取，保存时写为 v4。
全部片段合并去重得到「标准接线」，可按仪器列成端口表。当前接线的 ``confirmed_on`` 是早先
人工确认的日期，只为读写旧清单与历史运行保留，不参与核对。
本模块不连接仪器，记录也不代表硬件实际状态。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
import hashlib
import os
from pathlib import Path
import re
import tempfile
import threading
from typing import Callable, Iterable, Literal, Mapping

from pydantic import (
    BaseModel, ConfigDict, Field, ValidationError, field_validator, model_serializer, model_validator,
)
import yaml

from lab_workflows.device_ports import (
    DevicePortProfile, DevicePortsStorageError, NonEmptyString, read_device_ports,
)
from lab_workflows.instrument_config import RevisionConflict


class _WiringModel(BaseModel):
    """接线清单的每层边界均拒绝额外字段和隐式类型转换。"""

    model_config = ConfigDict(extra="forbid", strict=True, revalidate_instances="always")


class WiringEndpoint(_WiringModel):
    device: NonEmptyString
    port: NonEmptyString


class WiringLink(_WiringModel):
    """一根线缆或一条器件内部信号；两端等价，不记录方向。"""

    a: WiringEndpoint
    b: WiringEndpoint
    kind: Literal["cable", "internal"] = "cable"
    label: str = ""
    cable: NonEmptyString | None = None
    note: NonEmptyString | None = None

    @field_validator("cable", "note", mode="before")
    @classmethod
    def normalize_text(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip() or None
        return value

    @model_validator(mode="after")
    def validate_link(self) -> WiringLink:
        if (self.a.device, self.a.port) == (self.b.device, self.b.port):
            raise ValueError("同一端口不能连到自身")
        if self.kind == "internal" and (self.a.device != self.b.device or self.cable is not None):
            raise ValueError("内部信号必须连接同一器件的两个端口，且不填写线缆")
        return self

    @model_serializer(mode="wrap")
    def omit_empty_fields(self, handler: Callable[[WiringLink], dict[str, object]]) -> dict[str, object]:
        """未填写的线缆、备注和空标签不写入 YAML 或 API，保持手改清单干净。"""
        data = handler(self)
        # 保留端点模型，让序列化 schema 仍引用 WiringEndpoint 而不是退化为任意映射。
        data["a"] = self.a
        data["b"] = self.b
        return {key: value for key, value in data.items() if value not in (None, "")}

    def key(self) -> tuple[str, frozenset[tuple[str, str]]]:
        return self.kind, frozenset({(self.a.device, self.a.port), (self.b.device, self.b.port)})

    def text(self) -> str:
        arrow = "→" if self.kind == "internal" else "↔"
        suffix = "".join(f" · {part}" for part in (self.label, self.cable, self.note) if part)
        return f"{self.a.device} / {self.a.port} {arrow} {self.b.device} / {self.b.port}{suffix}"


class WiringSettingSpec(_WiringModel):
    """未建档器件上需要人工设置的项目及其可选值。"""

    name: NonEmptyString
    options: list[NonEmptyString] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_options(self) -> WiringSettingSpec:
        if len(self.options) != len(set(self.options)):
            raise ValueError("设置项的选项不得重复")
        return self


class WiringObject(_WiringModel):
    """没有端口档案的器件：端口与可设置项在此声明一次。

    ``device_id`` 可选，填设备库 ID（如 ``mfli_dev30661``），让映射端点能落到这个对象的端口上；
    未填写时不写入 YAML 或 API，旧文件读写形状不变。
    """

    name: NonEmptyString
    ports: list[NonEmptyString] = Field(default_factory=list)
    settings: list[WiringSettingSpec] = Field(default_factory=list)
    device_id: NonEmptyString | None = None

    @model_validator(mode="after")
    def validate_object(self) -> WiringObject:
        if len(self.ports) != len(set(self.ports)):
            raise ValueError("同一器件的端口名不得重复")
        names = [setting.name for setting in self.settings]
        if len(names) != len(set(names)):
            raise ValueError("同一器件的设置项名不得重复")
        return self

    @model_serializer(mode="wrap")
    def omit_empty_device_id(self, handler: Callable[[WiringObject], dict[str, object]]) -> dict[str, object]:
        data = handler(self)
        if self.device_id is None:
            data.pop("device_id", None)
        return data


class WiringSetting(_WiringModel):
    """一项人工设置：端口模式或器件设置项的取值。"""

    device: NonEmptyString
    item: NonEmptyString
    value: NonEmptyString

    def text(self) -> str:
        return f"{self.device} / {self.item} = {self.value}"


class WiringPlan(_WiringModel):
    """一份接线：连线加设置。当前接线与每个实验目标同构。"""

    links: list[WiringLink] = Field(default_factory=list)
    settings: list[WiringSetting] = Field(default_factory=list)


class WiringCurrent(WiringPlan):
    """当前接线：连线与设置。``confirmed_on`` 是早期人工确认流程的日期，只为兼容旧记录保留读取。"""

    confirmed_on: str | None = None

    @field_validator("confirmed_on", mode="before")
    @classmethod
    def accept_yaml_date(cls, value: object) -> object:
        # 手改 YAML 时不加引号的日期会被读成 date 对象，按 ISO 文本收下。
        if isinstance(value, date) and not isinstance(value, datetime):
            return value.isoformat()
        return value

    @field_validator("confirmed_on")
    @classmethod
    def validate_date(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError("confirmed_on 必须是 YYYY-MM-DD 日期或 null")
        date.fromisoformat(value)
        return value

    @model_serializer(mode="wrap")
    def omit_unconfirmed(self, handler: Callable[[WiringCurrent], dict[str, object]]) -> dict[str, object]:
        """未确认时 API 与运行快照不输出该字段，保持原有形状；写文件时由 _write_document 显式写出。"""
        data = handler(self)
        if self.confirmed_on is None:
            data.pop("confirmed_on", None)
        return data


class WiringTarget(_WiringModel):
    """实验目标：按顺序使用的片段，加本实验独有的连线与设置。"""

    use: list[NonEmptyString] = Field(default_factory=list)
    links: list[WiringLink] = Field(default_factory=list)
    settings: list[WiringSetting] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_use(self) -> WiringTarget:
        if len(self.use) != len(set(self.use)):
            raise ValueError("同一目标不得重复使用片段")
        return self

    def own(self) -> WiringPlan:
        return WiringPlan(links=self.links, settings=self.settings)


class WiringFlatDocument(_WiringModel):
    """扁平接线：v3 文件与运行快照的结构，每个目标直接列出全部连线与设置。"""

    schema_version: Literal[3]
    objects: list[WiringObject] = Field(default_factory=list)
    current: WiringCurrent
    targets: dict[NonEmptyString, WiringPlan] = Field(default_factory=dict)


class WiringDocument(_WiringModel):
    schema_version: Literal[4]
    objects: list[WiringObject] = Field(default_factory=list)
    fragments: dict[NonEmptyString, WiringPlan] = Field(default_factory=dict)
    current: WiringCurrent
    targets: dict[NonEmptyString, WiringTarget] = Field(default_factory=dict)


class WiringBody(_WiringModel):
    """保存请求：整份清单加基础修订；schema_version 由服务端固定写 4。

    ``current`` 不带 ``confirmed_on`` 时，连线与设置和已存一致则沿用已存确认日期，否则视为未确认。
    """

    base_revision: NonEmptyString
    schema_version: Literal[4] | None = None
    objects: list[WiringObject] = Field(default_factory=list)
    fragments: dict[NonEmptyString, WiringPlan] = Field(default_factory=dict)
    current: WiringCurrent
    targets: dict[NonEmptyString, WiringTarget] = Field(default_factory=dict)


class WiringResponse(WiringDocument):
    """清单本身加每个目标展开后的完整接线；展开结果供比较与接线清单使用，不写回文件。"""

    revision: NonEmptyString
    issues: list[str] = Field(default_factory=list)
    expanded: dict[NonEmptyString, WiringPlan] = Field(default_factory=dict)


class WiringRevision(_WiringModel):
    revision: NonEmptyString


class WiringSnapshot(_WiringModel):
    """运行记录用的只读接线快照：目标为展开后的扁平接线，结构与 v3 相同；清单与修订来自同一次加锁读取。"""

    schema_version: Literal[3] = 3
    revision: NonEmptyString
    objects: list[WiringObject] = Field(default_factory=list)
    current: WiringCurrent
    targets: dict[NonEmptyString, WiringPlan] = Field(default_factory=dict)


class WiringSettingChange(_WiringModel):
    device: NonEmptyString
    item: NonEmptyString
    current_value: str | None
    target_value: str | None


class WiringDiffBody(_WiringModel):
    """比较请求：两份接线与未建档器件由调用方给出；服务端只读端口档案来给清单分组。

    ``scope="target"`` 时只比较目标涉及的端口（见 :func:`target_scope`），``fragments`` 用来识别分配支路；
    默认 ``full`` 按完整接线比较。
    """

    current: WiringPlan
    target: WiringPlan
    objects: list[WiringObject] = Field(default_factory=list)
    scope: Literal["full", "target"] = "full"
    fragments: dict[NonEmptyString, WiringPlan] = Field(default_factory=dict)


class WiringDiff(_WiringModel):
    """当前接线与目标接线的差异；internal 只列出变化，不进入拆接清单。"""
    remove: list[WiringLink] = Field(default_factory=list)
    add: list[WiringLink] = Field(default_factory=list)
    keep: list[WiringLink] = Field(default_factory=list)
    internal_remove: list[WiringLink] = Field(default_factory=list)
    internal_add: list[WiringLink] = Field(default_factory=list)
    settings: list[WiringSettingChange] = Field(default_factory=list)


class WiringChecklistItem(_WiringModel):
    """清单中的一步：拆一根线、接一根线或改一项设置；id 由动作与内容确定，供勾选记忆。"""

    id: NonEmptyString
    action: Literal["remove", "add", "set"]
    text: NonEmptyString
    link: WiringLink | None = None
    setting: WiringSetting | None = None


class WiringChecklistGroup(_WiringModel):
    """同一台仪器或器件上要做的步骤。"""

    device: NonEmptyString
    items: list[WiringChecklistItem] = Field(default_factory=list)


class WiringChecklist(_WiringModel):
    """按仪器分组的拆接设清单；内部信号不涉及插拔，不进清单。"""

    groups: list[WiringChecklistGroup] = Field(default_factory=list)


class WiringComparison(_WiringModel):
    """一次比较的两种视图：逐条差异与按仪器分组的清单。"""

    diff: WiringDiff
    checklist: WiringChecklist


class WiringPeerSource(_WiringModel):
    """冲突端口的一个对端及给出这条连线的片段。"""

    peer: WiringEndpoint
    fragments: list[NonEmptyString]


class WiringPortConflict(_WiringModel):
    """同一端口在不同片段里连到不同对端，且没有一个片段同时给出全部对端。"""

    kind: Literal["port"] = "port"
    port: WiringEndpoint
    peers: list[WiringPeerSource]

    def text(self) -> str:
        peers = "；".join(f"{item.peer.device} / {item.peer.port}（{'、'.join(item.fragments)}）" for item in self.peers)
        return f"端口 {self.port.device} / {self.port.port} 在不同片段连到不同对端：{peers}"


class WiringValueSource(_WiringModel):
    """冲突设置的一个取值及给出该取值的片段。"""

    value: NonEmptyString
    fragments: list[NonEmptyString]


class WiringSettingConflict(_WiringModel):
    """同一设置项在不同片段里取值不同。"""

    kind: Literal["setting"] = "setting"
    device: NonEmptyString
    item: NonEmptyString
    values: list[WiringValueSource]

    def text(self) -> str:
        values = "；".join(f"{item.value}（{'、'.join(item.fragments)}）" for item in self.values)
        return f"设置 {self.device} / {self.item} 在不同片段取值不同：{values}"


WiringConflict = WiringPortConflict | WiringSettingConflict


class WiringPortRow(_WiringModel):
    """端口表的一行：仪器端口及其对端；peer 为 None 表示该端口在这份接线里未接。"""

    port: NonEmptyString
    peer: WiringEndpoint | None = None
    label: str = ""
    cable: NonEmptyString | None = None
    note: NonEmptyString | None = None


class WiringPortGroup(_WiringModel):
    """一台仪器的全部端口（含未接端口）与该仪器上的设置。"""

    device: NonEmptyString
    rows: list[WiringPortRow] = Field(default_factory=list)
    settings: list[WiringSetting] = Field(default_factory=list)


class WiringPortTable(_WiringModel):
    """按仪器分组的端口表；两端都不是仪器的连线、非仪器设置与内部信号各单列。"""

    instruments: list[WiringPortGroup] = Field(default_factory=list)
    others: list[WiringLink] = Field(default_factory=list)
    other_settings: list[WiringSetting] = Field(default_factory=list)
    internal: list[WiringLink] = Field(default_factory=list)


class WiringStorageError(RuntimeError):
    """接线清单读取、版本或写入失败；不能解释为空清单或覆盖坏文件。"""


_WIRING_LOCK = threading.Lock()


@dataclass(frozen=True)
class _CatalogDevice:
    name: str
    ports: tuple[str, ...]
    lookup: Mapping[str, str]
    modes: Mapping[str, tuple[str, ...]]
    settings: Mapping[str, tuple[str, ...]]
    # 仅端口档案里的仪器有方向；switchable 端口的方向由所选模式决定。
    instrument: bool = False
    directions: Mapping[str, str | None] = field(default_factory=dict)
    mode_directions: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    # 关联的设备库 ID：端口档案取 device_library_id，未建档器件取对象的 device_id。
    device_id: str | None = None


def _port_label(group: str, name: str) -> str:
    return f"{group} / {name}" if group.strip() else name


def _profile_device(profile: DevicePortProfile) -> _CatalogDevice:
    labels = [_port_label(port.group, port.name) for port in profile.ports]
    counts = {port.name: sum(1 for other in profile.ports if other.name == port.name) for port in profile.ports}
    lookup = {label: label for label in labels}
    for port, label in zip(profile.ports, labels):
        # 端口名在器件内唯一时才接受简写，避免歧义写法被静默接受。
        if counts[port.name] == 1:
            lookup.setdefault(port.name, label)
    modes = {label: tuple(mode.name for mode in port.modes)
             for port, label in zip(profile.ports, labels) if port.modes}
    directions = {label: port.direction for port, label in zip(profile.ports, labels)}
    mode_directions = {label: {mode.name: mode.direction for mode in port.modes}
                       for port, label in zip(profile.ports, labels) if port.modes}
    return _CatalogDevice(
        profile.name, tuple(labels), lookup, modes, {},
        instrument=True, directions=directions, mode_directions=mode_directions,
        device_id=profile.device_library_id,
    )


def _object_device(obj: WiringObject) -> _CatalogDevice:
    lookup = {port: port for port in obj.ports}
    for port in obj.ports:
        if " / " not in port:
            continue
        bare = port.split(" / ", 1)[1]
        # 与端口档案一致：去掉分组前缀的简写在器件内唯一时才接受。
        if sum(1 for other in obj.ports if other.endswith(f" / {bare}")) == 1:
            lookup.setdefault(bare, port)
    settings = {setting.name: tuple(setting.options) for setting in obj.settings}
    return _CatalogDevice(obj.name, tuple(obj.ports), lookup, {}, settings, device_id=obj.device_id)


def _build_catalog(
    profiles: list[DevicePortProfile], objects: list[WiringObject],
) -> tuple[dict[str, _CatalogDevice], list[str]]:
    catalog: dict[str, _CatalogDevice] = {}
    issues: list[str] = []
    for profile in profiles:
        device = _profile_device(profile)
        if device.name in catalog:
            issues.append(f"器件名「{device.name}」在端口档案中重复，无法按名字引用。")
            continue
        catalog[device.name] = device
    linked = {device.device_id: device.name for device in catalog.values() if device.device_id is not None}
    for obj in objects:
        if obj.name in catalog:
            issues.append(f"器件名「{obj.name}」与端口档案或已有器件重名，无法按名字引用。")
            continue
        if obj.device_id is not None:
            # 一个设备库 ID 只能落到一个器件上，否则映射端点对应哪组端口有歧义。
            owner = linked.get(obj.device_id)
            if owner is not None:
                issues.append(f"器件「{obj.name}」的 device_id {obj.device_id} 已由「{owner}」关联，无法确定映射端点。")
            else:
                linked[obj.device_id] = obj.name
        catalog[obj.name] = _object_device(obj)
    return catalog, issues


def _resolve_endpoint(
    endpoint: WiringEndpoint, catalog: Mapping[str, _CatalogDevice], where: str, issues: list[str],
) -> WiringEndpoint:
    device = catalog.get(endpoint.device)
    if device is None:
        issues.append(f"{where}：未找到器件「{endpoint.device}」。")
        return endpoint
    port = device.lookup.get(endpoint.port)
    if port is None:
        issues.append(f"{where}：器件「{endpoint.device}」没有端口「{endpoint.port}」。")
        return endpoint
    return WiringEndpoint(device=endpoint.device, port=port)


def _resolve_setting(
    setting: WiringSetting, catalog: Mapping[str, _CatalogDevice], where: str, issues: list[str],
) -> WiringSetting:
    device = catalog.get(setting.device)
    if device is None:
        issues.append(f"{where}：未找到器件「{setting.device}」。")
        return setting
    port = device.lookup.get(setting.item)
    if port is not None:
        modes = device.modes.get(port)
        if modes is None:
            issues.append(f"{where}：器件「{setting.device}」的端口「{port}」没有可选模式。")
            return setting
        if setting.value not in modes:
            issues.append(f"{where}：端口「{setting.device} / {port}」没有模式「{setting.value}」，可选：{'、'.join(modes)}。")
        return WiringSetting(device=setting.device, item=port, value=setting.value)
    options = device.settings.get(setting.item)
    if options is None:
        issues.append(f"{where}：器件「{setting.device}」没有端口或设置项「{setting.item}」。")
        return setting
    if setting.value not in options:
        issues.append(f"{where}：设置项「{setting.device} / {setting.item}」没有取值「{setting.value}」，可选：{'、'.join(options)}。")
    return setting


def _duplicate_issues(plan: WiringPlan, where: str) -> list[str]:
    issues: list[str] = []
    seen: set[tuple[str, frozenset[tuple[str, str]]]] = set()
    for link in plan.links:
        if link.key() in seen:
            issues.append(f"{where}：连线重复：{link.text()}。")
        seen.add(link.key())
    seen_settings: set[tuple[str, str]] = set()
    for setting in plan.settings:
        key = (setting.device, setting.item)
        if key in seen_settings:
            issues.append(f"{where}：设置重复：{setting.device} / {setting.item}。")
        seen_settings.add(key)
    return issues


def _resolve_plan(
    plan: WiringPlan, catalog: Mapping[str, _CatalogDevice], where: str,
) -> tuple[WiringPlan, list[str]]:
    """把端口与设置项改写成规范写法，并报告无法解析的条目；不检查重复。"""
    issues: list[str] = []
    links = [link.model_copy(update={
        "a": _resolve_endpoint(link.a, catalog, where, issues),
        "b": _resolve_endpoint(link.b, catalog, where, issues),
    }) for link in plan.links]
    settings = [_resolve_setting(setting, catalog, where, issues) for setting in plan.settings]
    try:
        return WiringPlan(links=links, settings=settings), issues
    except ValidationError as exc:
        issues.append(f"{where}：端口写法解析后产生非法连线：{exc}")
        return plan, issues


def _expand(fragments: Mapping[str, WiringPlan], target: WiringTarget) -> WiringPlan:
    """按 use 顺序拼接片段，再接本实验独有的部分；缺失的片段跳过（由调用方报告）。"""
    parts = [fragments[name] for name in target.use if name in fragments]
    return WiringPlan(
        links=[link for part in parts for link in part.links] + list(target.links),
        settings=[setting for part in parts for setting in part.settings] + list(target.settings),
    )


def _from_flat(document: WiringFlatDocument) -> WiringDocument:
    """v3 扁平清单按无片段的 v4 读取；每个目标的连线与设置都算本实验独有。"""
    return WiringDocument(
        schema_version=4, objects=document.objects, current=document.current,
        targets={key: WiringTarget(links=plan.links, settings=plan.settings) for key, plan in document.targets.items()},
    )


def _read_document(path: Path) -> tuple[WiringDocument, str]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return WiringDocument(schema_version=4, current=WiringCurrent()), hashlib.sha256(b"").hexdigest()
    except OSError as exc:
        raise WiringStorageError(f"接线清单读取失败：{exc}") from exc
    try:
        data = yaml.safe_load(raw.decode("utf-8"))
        if isinstance(data, dict) and data.get("schema_version") == 3:
            document = _from_flat(WiringFlatDocument.model_validate(data))
        else:
            document = WiringDocument.model_validate(data)
    except (UnicodeError, yaml.YAMLError, ValidationError, AttributeError, TypeError) as exc:
        raise WiringStorageError(f"接线清单损坏或结构非法：{exc}") from exc
    return document, hashlib.sha256(raw).hexdigest()


def _catalog(root: Path, objects: list[WiringObject]) -> tuple[dict[str, _CatalogDevice], list[str]]:
    """端口档案不可用时降级为只有 objects，并给出提示，不让接线页整体不可用。"""
    try:
        profiles = read_device_ports(root).devices
    except DevicePortsStorageError as exc:
        return _build_catalog([], objects)[0], [f"端口档案不可用，未核对仪器端口：{exc}"]
    return _build_catalog(profiles, objects)


def _resolve_document(
    document: WiringDocument, root: Path,
) -> tuple[WiringDocument, dict[str, WiringPlan], list[str]]:
    """规范化各部分并展开全部目标；重复只在展开后的目标与未被使用的片段里检查一次。"""
    catalog, issues = _catalog(root, document.objects)
    plan, current_issues = _resolve_plan(document.current, catalog, "当前接线")
    current = WiringCurrent(links=plan.links, settings=plan.settings, confirmed_on=document.current.confirmed_on)
    current_issues.extend(_duplicate_issues(current, "当前接线"))
    fragments: dict[str, WiringPlan] = {}
    for name, plan in document.fragments.items():
        fragments[name], found = _resolve_plan(plan, catalog, f"片段 {name}")
        issues.extend(found)
    used = {name for target in document.targets.values() for name in target.use}
    for name, plan in fragments.items():
        if name not in used:
            issues.extend(_duplicate_issues(plan, f"片段 {name}"))
    targets: dict[str, WiringTarget] = {}
    expanded: dict[str, WiringPlan] = {}
    for key, target in document.targets.items():
        own, found = _resolve_plan(target.own(), catalog, f"目标 {key}")
        issues.extend(found)
        issues.extend(f"目标 {key}：使用的片段「{name}」不存在。" for name in target.use if name not in fragments)
        targets[key] = WiringTarget(use=target.use, links=own.links, settings=own.settings)
        expanded[key] = _expand(fragments, targets[key])
        issues.extend(_duplicate_issues(expanded[key], f"目标 {key}（展开）"))
    resolved = WiringDocument(
        schema_version=4, objects=document.objects, fragments=fragments, current=current, targets=targets,
    )
    return resolved, expanded, [*issues, *current_issues]


def _response(
    document: WiringDocument, expanded: dict[str, WiringPlan], *, revision: str, issues: list[str],
) -> WiringResponse:
    return WiringResponse(
        schema_version=4, objects=document.objects, fragments=document.fragments, current=document.current,
        targets=document.targets, revision=revision, issues=issues, expanded=expanded,
    )


def read_wiring(root: str | Path) -> WiringResponse:
    """只读解析当前接线与全部目标；不创建文件或锁文件。"""
    root = Path(root)
    with _WIRING_LOCK:
        document, revision = _read_document(root / "params" / "wiring.yaml")
        resolved, expanded, issues = _resolve_document(document, root)
        return _response(resolved, expanded, revision=revision, issues=issues)


def read_wiring_revision(root: str | Path) -> WiringRevision:
    """只读文件修订；不解析器件，也不计算提示。"""
    with _WIRING_LOCK:
        return WiringRevision(revision=_read_document(Path(root) / "params" / "wiring.yaml")[1])


def read_wiring_snapshot(root: str | Path) -> WiringSnapshot:
    """只读记录快照：清单与修订在同一次加锁读取中产生。"""
    root = Path(root)
    with _WIRING_LOCK:
        document, revision = _read_document(root / "params" / "wiring.yaml")
        resolved, expanded, _ = _resolve_document(document, root)
        return WiringSnapshot(revision=revision, objects=resolved.objects, current=resolved.current, targets=expanded)


def _write_document(path: Path, document: WiringDocument, expected_revision: str) -> bytes:
    data = document.model_dump(mode="json")
    # 确认日期总在 current 开头显式写出，没有时为 null。
    data["current"] = {"confirmed_on": document.current.confirmed_on, **data["current"]}
    content = yaml.safe_dump(data, allow_unicode=True, sort_keys=False).encode("utf-8")
    temporary: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="wb", prefix=f".{path.name}.", suffix=".tmp", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            latest = path.read_bytes()
        except FileNotFoundError:
            latest = b""
        if hashlib.sha256(latest).hexdigest() != expected_revision:
            raise RevisionConflict("接线清单在保存期间变化，请重新加载后保存")
        os.replace(temporary, path)
    except (RevisionConflict, OSError, UnicodeError, yaml.YAMLError) as exc:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        error = RevisionConflict if isinstance(exc, RevisionConflict) else WiringStorageError
        raise error(str(exc) if isinstance(exc, RevisionConflict) else f"接线清单写入失败：{exc}") from exc
    return content


def _carry_confirmation(stored: WiringPlan, confirmed_on: str | None, requested: WiringCurrent) -> WiringCurrent:
    """请求没写确认日期时：连线与设置和已存相同（不计顺序与标签）则沿用，改过即视为未确认。"""
    diff = diff_wiring(stored, requested)
    unchanged = not (diff.remove or diff.add or diff.internal_remove or diff.internal_add or diff.settings)
    return requested.model_copy(update={"confirmed_on": confirmed_on if unchanged else None})


def save_wiring(root: str | Path, body: WiringBody | Mapping[str, object]) -> WiringResponse:
    """整份替换接线清单；存在未解析的器件、端口或设置时拒绝写入。"""
    request = WiringBody.model_validate(body)
    root = Path(root)
    path = root / "params" / "wiring.yaml"
    with _WIRING_LOCK:
        document, revision = _read_document(path)
        if revision != request.base_revision:
            raise RevisionConflict("接线清单已被其他编辑更新，请重新加载后保存")
        requested = WiringDocument(
            schema_version=4, objects=request.objects, fragments=request.fragments,
            current=request.current, targets=request.targets,
        )
        resolved, expanded, issues = _resolve_document(requested, root)
        if issues:
            raise WiringStorageError("接线清单存在未解决的问题，未保存：" + "；".join(issues))
        if "confirmed_on" not in request.current.model_fields_set:
            stored, _ = _resolve_plan(document.current, _catalog(root, document.objects)[0], "当前接线")
            resolved = resolved.model_copy(update={"current": _carry_confirmation(
                stored, document.current.confirmed_on, resolved.current)})
        content = _write_document(path, resolved, revision)
        return _response(resolved, expanded, revision=hashlib.sha256(content).hexdigest(), issues=[])


def diff_wiring(current: WiringPlan, target: WiringPlan) -> WiringDiff:
    """只比较传入的两份接线；不读写磁盘，不依赖器件档案。"""
    current_links = {link.key(): link for link in current.links}
    target_links = {link.key(): link for link in target.links}

    def ordered(source: Mapping[tuple[str, frozenset[tuple[str, str]]], WiringLink],
                keys: set, kind: str) -> list[WiringLink]:
        return [source[key] for key in sorted(keys, key=lambda item: (item[0], sorted(item[1]))) if key[0] == kind]

    added = set(target_links) - set(current_links)
    removed = set(current_links) - set(target_links)
    diff = WiringDiff()
    diff.keep = ordered(target_links, set(current_links) & set(target_links), "cable")
    diff.remove = ordered(current_links, removed, "cable")
    diff.add = ordered(target_links, added, "cable")
    diff.internal_remove = ordered(current_links, removed, "internal")
    diff.internal_add = ordered(target_links, added, "internal")
    current_settings = {(setting.device, setting.item): setting.value for setting in current.settings}
    target_settings = {(setting.device, setting.item): setting.value for setting in target.settings}
    for key in dict.fromkeys([*target_settings, *current_settings]):
        if current_settings.get(key) != target_settings.get(key):
            diff.settings.append(WiringSettingChange(
                device=key[0], item=key[1],
                current_value=current_settings.get(key), target_value=target_settings.get(key),
            ))
    return diff


_Port = tuple[str, str]


def _peer_map(plan: WiringPlan) -> dict[_Port, set[_Port]]:
    peers: dict[_Port, set[_Port]] = {}
    for link in plan.links:
        a, b = (link.a.device, link.a.port), (link.b.device, link.b.port)
        peers.setdefault(a, set()).add(b)
        peers.setdefault(b, set()).add(a)
    return peers


def target_scope(current: WiringPlan, target: WiringPlan, *, fragments: Iterable[WiringPlan] = ()) -> WiringPlan:
    """当前接线里与目标相关的部分；实验目标常只用几个片段，与它无关的连线不进入比较。

    - 连线：至少一端是目标里出现的端口才保留。例外是分配支路：某个片段让该端口同时连到
      这一路对端与目标要求的全部对端（如 10 MHz 分配、共同外触发），说明这一路只是同一分配的
      其他支路，不要求拆除。
    - 设置：只保留目标给出的设置项。
    """
    target_peers = _peer_map(target)
    distributions = [_peer_map(fragment) for fragment in fragments]

    def branch(port: _Port, other: _Port) -> bool:
        wanted = target_peers[port] | {other}
        return any(wanted <= peers.get(port, set()) for peers in distributions)

    links: list[WiringLink] = []
    for link in current.links:
        a, b = (link.a.device, link.a.port), (link.b.device, link.b.port)
        if a in target_peers and b in target_peers:
            links.append(link)
        elif a in target_peers or b in target_peers:
            port, other = (a, b) if a in target_peers else (b, a)
            if not branch(port, other):
                links.append(link)
    items = {(setting.device, setting.item) for setting in target.settings}
    settings = [setting for setting in current.settings if (setting.device, setting.item) in items]
    return WiringPlan(links=links, settings=settings)


def describe_chain(plan: WiringPlan, *, title: str) -> str:
    """按连线标签分组的链路文本，供人和 agent 直接阅读。"""
    cables = [link for link in plan.links if link.kind == "cable"]
    internal = [link for link in plan.links if link.kind == "internal"]
    lines = [f"{title}：{len(cables)} 条连线，{len(plan.settings)} 项设置"]
    groups: dict[str, list[WiringLink]] = {}
    for link in cables:
        groups.setdefault(link.label or "未标注", []).append(link)
    for label in sorted(groups):
        lines.append(f"[{label}]")
        lines.extend(f"  {link.text()}" for link in sorted(groups[label], key=lambda item: item.text()))
    if plan.settings:
        lines.append("[设置]")
        lines.extend(f"  {setting.text()}" for setting in sorted(plan.settings, key=lambda item: item.text()))
    if internal:
        lines.append("[内部信号（非线缆）]")
        lines.extend(f"  {link.text()}" for link in sorted(internal, key=lambda item: item.text()))
    return "\n".join(lines)


_ACTION_TEXT = {"remove": "拆", "add": "接", "set": "设"}
_ACTION_ORDER = {"remove": 0, "add": 1, "set": 2}


def _item_id(*parts: str) -> str:
    return hashlib.sha256("\u0000".join(parts).encode("utf-8")).hexdigest()[:12]


def _link_item(
    action: Literal["remove", "add"], link: WiringLink, plan: WiringPlan, catalog: Mapping[str, _CatalogDevice],
) -> tuple[str, WiringChecklistItem]:
    """连线挂在仪器一侧：只有一端是建档仪器时取该端；否则输出端优先，仍分不出时取 a 端。"""
    modes = {(setting.device, setting.item): setting.value for setting in plan.settings}

    def direction(endpoint: WiringEndpoint) -> str | None:
        device = catalog.get(endpoint.device)
        if device is None:
            return None
        value = device.directions.get(endpoint.port)
        if value == "switchable":
            return device.mode_directions.get(endpoint.port, {}).get(modes.get((endpoint.device, endpoint.port), ""))
        return value

    def instrument(endpoint: WiringEndpoint) -> bool:
        device = catalog.get(endpoint.device)
        return device is not None and device.instrument

    anchor, peer = link.a, link.b
    if instrument(link.a) != instrument(link.b):
        if instrument(link.b):
            anchor, peer = link.b, link.a
    elif direction(link.b) == "out" and direction(link.a) != "out":
        anchor, peer = link.b, link.a
    extras = [link.label, f"线缆 {link.cable}" if link.cable else "", link.note or ""]
    suffix = "".join(f" · {part}" for part in extras if part)
    text = f"{_ACTION_TEXT[action]} {anchor.port} ↔ {peer.device} / {peer.port}{suffix}"
    ends = sorted([f"{link.a.device}/{link.a.port}", f"{link.b.device}/{link.b.port}"])
    return anchor.device, WiringChecklistItem(id=_item_id(action, *ends), action=action, text=text, link=link)


def _build_checklist(
    diff: WiringDiff, current: WiringPlan, target: WiringPlan, catalog: Mapping[str, _CatalogDevice],
) -> WiringChecklist:
    grouped: dict[str, list[WiringChecklistItem]] = {}
    for link in diff.remove:
        device, item = _link_item("remove", link, current, catalog)
        grouped.setdefault(device, []).append(item)
    for link in diff.add:
        device, item = _link_item("add", link, target, catalog)
        grouped.setdefault(device, []).append(item)
    for change in diff.settings:
        # 目标未要求的设置不需要动手，不进清单。
        if change.target_value is None:
            continue
        setting = WiringSetting(device=change.device, item=change.item, value=change.target_value)
        text = f"设 {change.item}：{change.current_value or '未记录'} → {change.target_value}"
        grouped.setdefault(change.device, []).append(WiringChecklistItem(
            id=_item_id("set", change.device, change.item, change.target_value),
            action="set", text=text, setting=setting,
        ))
    order = {name: index for index, name in enumerate(catalog)}
    devices = sorted(grouped, key=lambda name: (order.get(name, len(order)), name))
    return WiringChecklist(groups=[
        WiringChecklistGroup(device=name, items=sorted(
            grouped[name], key=lambda item: (_ACTION_ORDER[item.action], item.text)))
        for name in devices
    ])


def compare_wiring(
    root: str | Path, objects: list[WiringObject], current: WiringPlan, target: WiringPlan,
) -> WiringComparison:
    """比较两份接线并给出按仪器分组的清单；端口档案不可用时清单仍按 a 端分组。"""
    diff = diff_wiring(current, target)
    catalog, _ = _catalog(Path(root), objects)
    return WiringComparison(diff=diff, checklist=_build_checklist(diff, current, target, catalog))


def compare_target_wiring(
    root: str | Path, objects: list[WiringObject], current: WiringPlan, target: WiringPlan,
    fragments: Iterable[WiringPlan],
) -> WiringComparison:
    """实验目标与当前接线比较：只比较目标涉及的端口（:func:`target_scope`），返回形状同 :func:`compare_wiring`。"""
    diff = diff_wiring(target_scope(current, target, fragments=fragments), target)
    catalog, _ = _catalog(Path(root), objects)
    # 拆线项挂在哪一侧要看端口模式，按完整当前接线判定。
    return WiringComparison(diff=diff, checklist=_build_checklist(diff, current, target, catalog))


def render_checklist(comparison: WiringComparison) -> str:
    """清单文本：按仪器列出拆 / 接 / 设，末尾附内部信号变化与保持不变的连线数。"""
    diff = comparison.diff
    counts = {action: sum(item.action == action for group in comparison.checklist.groups for item in group.items)
              for action in _ACTION_TEXT}
    lines = [f"拆 {counts['remove']} · 接 {counts['add']} · 设 {counts['set']}；保持不变 {len(diff.keep)} 条连线"]
    if not comparison.checklist.groups:
        lines.append("  当前接线已满足目标，无需改动")
    for group in comparison.checklist.groups:
        lines.append(f"[{group.device}]")
        lines.extend(f"  □ {item.text}" for item in group.items)
    if diff.internal_remove or diff.internal_add:
        lines.append("[内部信号变化（不涉及插拔）]")
        lines.extend(f"  移除 {link.text()}" for link in diff.internal_remove)
        lines.extend(f"  新增 {link.text()}" for link in diff.internal_add)
    return "\n".join(lines)


def build_standard_plan(document: WiringDocument) -> tuple[WiringPlan, list[WiringConflict]]:
    """按片段顺序合并全部片段并去重，得到标准接线；传入已解析（端口为规范写法）的清单。

    同一端口有多个对端时，只要有一个片段同时给出全部对端（如 10 MHz 分配、共同外触发）就是扇出，
    否则记为冲突；同一设置项取值不同也记为冲突。冲突不替用户挑选：各方连线与取值都留在结果里，
    该结果只供展示，不应写入当前接线。重复连线保留首次出现的标签、线缆与备注。
    """
    links: dict[tuple[str, frozenset[tuple[str, str]]], WiringLink] = {}
    peers: dict[tuple[str, str], dict[tuple[str, str], list[str]]] = {}
    settings: dict[tuple[str, str, str], WiringSetting] = {}
    values: dict[tuple[str, str], dict[str, list[str]]] = {}
    for name, fragment in document.fragments.items():
        for link in fragment.links:
            links.setdefault(link.key(), link)
            for end, other in ((link.a, link.b), (link.b, link.a)):
                sources = peers.setdefault((end.device, end.port), {}).setdefault((other.device, other.port), [])
                if name not in sources:
                    sources.append(name)
        for setting in fragment.settings:
            settings.setdefault((setting.device, setting.item, setting.value), setting)
            sources = values.setdefault((setting.device, setting.item), {}).setdefault(setting.value, [])
            if name not in sources:
                sources.append(name)
    conflicts: list[WiringConflict] = []
    for (device, port), by_peer in peers.items():
        if len(by_peer) > 1 and not set.intersection(*(set(names) for names in by_peer.values())):
            conflicts.append(WiringPortConflict(
                port=WiringEndpoint(device=device, port=port),
                peers=[WiringPeerSource(peer=WiringEndpoint(device=peer[0], port=peer[1]), fragments=names)
                       for peer, names in by_peer.items()],
            ))
    for (device, item), by_value in values.items():
        if len(by_value) > 1:
            conflicts.append(WiringSettingConflict(
                device=device, item=item,
                values=[WiringValueSource(value=value, fragments=names) for value, names in by_value.items()],
            ))
    return WiringPlan(links=list(links.values()), settings=list(settings.values())), conflicts


def wiring_catalog(root: str | Path, objects: list[WiringObject]) -> tuple[dict[str, _CatalogDevice], list[str]]:
    """端口档案加未建档器件的目录；端口档案不可用时只含 objects，并给出提示。"""
    return _catalog(Path(root), objects)


def port_table(plan: WiringPlan, catalog: Mapping[str, _CatalogDevice]) -> WiringPortTable:
    """按仪器列出「端口 → 对端」；仪器指端口档案里建档的器件，按目录顺序排列。

    出现在这份接线里的仪器连同未接端口一起列出，便于对照背板逐口核对；两端都是仪器的连线在两台仪器下
    各列一次。两端都不是仪器的连线与非仪器设置单列，内部信号不是线缆，另列。
    """
    def instrument(name: str) -> bool:
        device = catalog.get(name)
        return device is not None and device.instrument

    rows: dict[str, list[WiringPortRow]] = {}
    settings: dict[str, list[WiringSetting]] = {}
    table = WiringPortTable()
    for link in plan.links:
        if link.kind == "internal":
            table.internal.append(link)
            continue
        ends = [(end, peer) for end, peer in ((link.a, link.b), (link.b, link.a)) if instrument(end.device)]
        if not ends:
            table.others.append(link)
        for end, peer in ends:
            rows.setdefault(end.device, []).append(WiringPortRow(
                port=end.port, peer=peer, label=link.label, cable=link.cable, note=link.note))
    for setting in plan.settings:
        if instrument(setting.device):
            settings.setdefault(setting.device, []).append(setting)
        else:
            table.other_settings.append(setting)
    for name, device in catalog.items():
        if name not in rows and name not in settings:
            continue
        connected = rows.get(name, [])
        used = {row.port for row in connected}
        order = {port: index for index, port in enumerate(device.ports)}
        group_rows = connected + [WiringPortRow(port=port) for port in device.ports if port not in used]
        group_rows.sort(key=lambda row: (
            order.get(row.port, len(order)), row.port, f"{row.peer.device} / {row.peer.port}" if row.peer else ""))
        table.instruments.append(WiringPortGroup(
            device=name, rows=group_rows, settings=sorted(settings.get(name, []), key=lambda item: item.item)))
    table.others.sort(key=lambda item: item.text())
    table.other_settings.sort(key=lambda item: item.text())
    table.internal.sort(key=lambda item: item.text())
    return table


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def _extras(label: str, cable: str | None, note: str | None) -> str:
    return " · ".join(part for part in (label, f"线缆 {cable}" if cable else "", note or "") if part)


def render_port_table(table: WiringPortTable) -> str:
    """markdown 端口表：每台仪器一节「端口 | 对端设备 · 端口 | 说明 | 核对」，再列非仪器连线与内部信号。"""
    lines: list[str] = []
    for group in table.instruments:
        lines += [f"## {group.device}", "", "| 端口 | 对端设备 · 端口 | 说明 | 核对 |", "| --- | --- | --- | --- |"]
        for row in group.rows:
            peer = f"{row.peer.device} · {row.peer.port}" if row.peer else "—（未接）"
            lines.append(f"| {_cell(row.port)} | {_cell(peer)} | {_cell(_extras(row.label, row.cable, row.note))} | □ |")
        if group.settings:
            lines += ["", "设置："]
            lines.extend(f"- □ {setting.item} = {setting.value}" for setting in group.settings)
        lines.append("")
    if table.others or table.other_settings:
        lines += ["## 非仪器对象（无端口档案的器件）之间的连线", ""]
        if table.others:
            lines += ["| 端 A | 端 B | 说明 | 核对 |", "| --- | --- | --- | --- |"]
            lines.extend(
                f"| {_cell(f'{link.a.device} · {link.a.port}')} | {_cell(f'{link.b.device} · {link.b.port}')} "
                f"| {_cell(_extras(link.label, link.cable, link.note))} | □ |"
                for link in table.others
            )
        if table.other_settings:
            lines += ["", "设置："]
            lines.extend(f"- □ {setting.text()}" for setting in table.other_settings)
        lines.append("")
    if table.internal:
        lines += ["## 内部信号（器件内部路由，不对照背板）", ""]
        lines.extend(f"- {link.text()}" for link in table.internal)
        lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"
