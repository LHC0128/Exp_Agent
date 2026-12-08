"""实验接线清单：手工维护的当前接线、具名片段与各实验目标接线，以及差异与链路文本。

接线只记录「哪两个具名端口相连」和「哪些具名设置取什么值」。器件端口来自
``params/device_ports.yaml`` 的端口档案；未建档的器件在 ``objects`` 里声明一次。
片段是可复用的一组连线与设置（一个子系统），实验目标按顺序使用若干片段，再加本实验
独有的连线与设置；展开后与当前接线比较。v3 文件按无片段读取，保存时写为 v4。
本模块不连接仪器，记录也不代表硬件实际状态。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import tempfile
import threading
from typing import Callable, Literal, Mapping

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
    """没有端口档案的器件：端口与可设置项在此声明一次。"""

    name: NonEmptyString
    ports: list[NonEmptyString] = Field(default_factory=list)
    settings: list[WiringSettingSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_object(self) -> WiringObject:
        if len(self.ports) != len(set(self.ports)):
            raise ValueError("同一器件的端口名不得重复")
        names = [setting.name for setting in self.settings]
        if len(names) != len(set(names)):
            raise ValueError("同一器件的设置项名不得重复")
        return self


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
    current: WiringPlan
    targets: dict[NonEmptyString, WiringPlan] = Field(default_factory=dict)


class WiringDocument(_WiringModel):
    schema_version: Literal[4]
    objects: list[WiringObject] = Field(default_factory=list)
    fragments: dict[NonEmptyString, WiringPlan] = Field(default_factory=dict)
    current: WiringPlan
    targets: dict[NonEmptyString, WiringTarget] = Field(default_factory=dict)


class WiringBody(_WiringModel):
    """保存请求：整份清单加基础修订；schema_version 由服务端固定写 4。"""

    base_revision: NonEmptyString
    schema_version: Literal[4] | None = None
    objects: list[WiringObject] = Field(default_factory=list)
    fragments: dict[NonEmptyString, WiringPlan] = Field(default_factory=dict)
    current: WiringPlan
    targets: dict[NonEmptyString, WiringTarget] = Field(default_factory=dict)


class WiringResponse(WiringDocument):
    """清单本身加每个目标展开后的完整接线；展开结果供比较与画布显示，不写回文件。"""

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
    current: WiringPlan
    targets: dict[NonEmptyString, WiringPlan] = Field(default_factory=dict)


class WiringSettingChange(_WiringModel):
    device: NonEmptyString
    item: NonEmptyString
    current_value: str | None
    target_value: str | None


class WiringDiffBody(_WiringModel):
    """比较请求：两份接线与未建档器件由调用方给出；服务端只读端口档案来给清单分组。"""

    current: WiringPlan
    target: WiringPlan
    objects: list[WiringObject] = Field(default_factory=list)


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
    return _CatalogDevice(obj.name, tuple(obj.ports), lookup, {}, settings)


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
    for obj in objects:
        if obj.name in catalog:
            issues.append(f"器件名「{obj.name}」与端口档案或已有器件重名，无法按名字引用。")
            continue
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
        return WiringDocument(schema_version=4, current=WiringPlan()), hashlib.sha256(b"").hexdigest()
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
    current, current_issues = _resolve_plan(document.current, catalog, "当前接线")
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
    content = yaml.safe_dump(document.model_dump(mode="json"), allow_unicode=True, sort_keys=False).encode("utf-8")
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
