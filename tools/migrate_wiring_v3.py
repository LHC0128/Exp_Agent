"""把 v1/v2 整图快照接线文件迁移为 v3 具名连线清单。

默认只把结果写到 ``--output``，不触碰 ``params/wiring.yaml``；``--apply`` 才落盘并
保留 ``wiring.yaml.v2.bak``。迁移只做结构转换，不推断器件身份：同一器件在不同目标
图里用了不同名字时保持原样，并在报告里列出疑似重复的名字供人工合并。
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

import yaml

from lab_workflows.device_ports import DevicePortProfile, read_device_ports
from lab_workflows.wiring import (
    WiringDocument, WiringEndpoint, WiringLink, WiringObject, WiringPlan, WiringSetting, WiringSettingSpec,
)


class MigrationError(RuntimeError):
    """源文件无法无损转换为 v3；不得写出半成品。"""


def _port_label(group: str, name: str) -> str:
    return f"{group} / {name}" if str(group).strip() else name


def _profile_index(profiles: list[DevicePortProfile]) -> tuple[dict[str, DevicePortProfile], dict[str, DevicePortProfile]]:
    by_library = {profile.device_library_id: profile for profile in profiles if profile.device_library_id}
    by_id = {profile.id: profile for profile in profiles}
    return by_library, by_id


def _node_ports(node: dict) -> dict[str, str]:
    """端口 ID 到规范标签；内部端口单独收集。"""
    return {port["id"]: _port_label(port.get("group", ""), port["name"]) for port in node["device"]["ports"]}


def _node_internal(node: dict) -> dict[str, str]:
    return {port["id"]: port["name"] for port in node.get("internal_ports") or []}


def _node_settings(node: dict) -> list[WiringSetting]:
    device = node["device"]["name"]
    ports = {port["id"]: port for port in node["device"]["ports"]}
    settings: list[WiringSetting] = []
    for port_id, port in ports.items():
        mode_id = port.get("selected_mode")
        if mode_id is None:
            continue
        mode = next((item for item in port.get("modes") or [] if item["id"] == mode_id), None)
        if mode is None:
            raise MigrationError(f"器件「{device}」端口「{port['name']}」的已选模式 {mode_id} 不在模式列表中")
        settings.append(WiringSetting(device=device, item=_port_label(port.get("group", ""), port["name"]), value=mode["name"]))
    for setting in node.get("settings") or []:
        value = setting.get("value")
        if value is None:
            continue
        option = next((item for item in setting["options"] if item["value"] == value), None)
        if option is None:
            raise MigrationError(f"器件「{device}」设置「{setting['name']}」的取值 {value} 不在选项中")
        settings.append(WiringSetting(device=device, item=setting["name"], value=option["label"]))
    return settings


def _object_from_node(node: dict) -> WiringObject:
    device = node["device"]
    ports = list(_node_ports(node).values()) + list(_node_internal(node).values())
    specs = [
        WiringSettingSpec(name=setting["name"], options=[option["label"] for option in setting["options"]])
        for setting in node.get("settings") or []
    ]
    return WiringObject(name=device["name"], ports=ports, settings=specs)


def _merge_object(existing: WiringObject, incoming: WiringObject) -> WiringObject:
    ports = list(dict.fromkeys([*existing.ports, *incoming.ports]))
    specs = {spec.name: spec for spec in existing.settings}
    for spec in incoming.settings:
        known = specs.get(spec.name)
        specs[spec.name] = spec if known is None else WiringSettingSpec(
            name=spec.name, options=list(dict.fromkeys([*known.options, *spec.options])),
        )
    return WiringObject(name=existing.name, ports=ports, settings=list(specs.values()))


def _convert_graph(
    graph: dict, by_library: dict[str, DevicePortProfile], by_id: dict[str, DevicePortProfile],
    objects: dict[str, WiringObject], where: str,
) -> WiringPlan:
    nodes = {node["device"]["id"]: node for node in graph["nodes"]}
    labels: dict[str, dict[str, str]] = {}
    for device_id, node in nodes.items():
        device = node["device"]
        profile = by_library.get(device.get("device_library_id")) or by_id.get(device["id"])
        if profile is not None and _node_internal(node):
            raise MigrationError(f"{where}：器件「{device['name']}」有端口档案却带内部端口，无法无损转换")
        if profile is None:
            obj = _object_from_node(node)
            objects[obj.name] = obj if obj.name not in objects else _merge_object(objects[obj.name], obj)
            labels[device_id] = {**_node_ports(node), **_node_internal(node)}
            continue
        profile_labels = {_port_label(port.group, port.name) for port in profile.ports}
        node_labels = _node_ports(node)
        missing = sorted(set(node_labels.values()) - profile_labels)
        if missing:
            raise MigrationError(f"{where}：器件「{device['name']}」的端口 {'、'.join(missing)} 不在端口档案中")
        labels[device_id] = node_labels
        if profile.name != device["name"]:
            raise MigrationError(f"{where}：器件「{device['name']}」与端口档案名称「{profile.name}」不一致")
    links: list[WiringLink] = []
    for edge in graph["edges"]:
        source, target = edge["source"], edge["target"]
        kind = "internal" if edge["signal_type"] == "internal" else "cable"
        try:
            a = WiringEndpoint(device=nodes[source["device_id"]]["device"]["name"], port=labels[source["device_id"]][source["port_id"]])
            b = WiringEndpoint(device=nodes[target["device_id"]]["device"]["name"], port=labels[target["device_id"]][target["port_id"]])
        except KeyError as exc:
            raise MigrationError(f"{where}：连线 {edge['id']} 引用了不存在的端口 {exc}") from exc
        cable = edge.get("cable_id") or edge.get("connector")
        links.append(WiringLink(
            a=a, b=b, kind=kind, label=edge.get("label", ""),
            cable=cable if kind == "cable" else None, note=edge.get("note"),
        ))
    settings = [setting for node in graph["nodes"] for setting in _node_settings(node)]
    return WiringPlan(links=links, settings=settings)


def _v2_keys(graph: dict, by_library: dict[str, DevicePortProfile], by_id: dict[str, DevicePortProfile]) -> set:
    """源图的连线集合，端口统一成「器件名 + 规范标签」后用于等价核对。"""
    nodes = {node["device"]["id"]: node for node in graph["nodes"]}
    keys = set()
    for edge in graph["edges"]:
        ends = []
        for endpoint in (edge["source"], edge["target"]):
            node = nodes[endpoint["device_id"]]
            profile = by_library.get(node["device"].get("device_library_id")) or by_id.get(node["device"]["id"])
            if profile is None:
                port_id = endpoint["port_id"]
                port = next((item for item in node["device"]["ports"] if item["id"] == port_id), None)
                label = _port_label(port.get("group", ""), port["name"]) if port else next(
                    item["name"] for item in node.get("internal_ports") or [] if item["id"] == port_id)
            else:
                port = next(item for item in node["device"]["ports"] if item["id"] == endpoint["port_id"])
                label = _port_label(port.get("group", ""), port["name"])
            ends.append((node["device"]["name"], label))
        keys.add((edge["signal_type"] == "internal", frozenset(ends)))
    return keys


def _v3_keys(plan: WiringPlan) -> set:
    return {(link.kind == "internal", frozenset({(link.a.device, link.a.port), (link.b.device, link.b.port)}))
            for link in plan.links}


def _suspected_duplicates(names: list[str]) -> list[tuple[str, str]]:
    ordered = sorted(names)
    return [(short, long) for short in ordered for long in ordered
            if short != long and long.startswith(short)]


def migrate(source: Path, root: Path) -> tuple[WiringDocument, str]:
    data = yaml.safe_load(source.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise MigrationError("源接线文件必须是 YAML 映射")
    version = data.get("schema_version")
    if version not in (1, 2):
        raise MigrationError(f"只支持 v1/v2 接线文件，当前 schema_version={version!r}")
    by_library, by_id = _profile_index(read_device_ports(root).devices)
    objects: dict[str, WiringObject] = {}
    targets = {
        key: _convert_graph(graph, by_library, by_id, objects, f"目标 {key}")
        for key, graph in (data.get("targets") or {}).items()
    }
    for key, plan in targets.items():
        expected = _v2_keys(data["targets"][key], by_library, by_id)
        if expected != _v3_keys(plan):
            raise MigrationError(f"目标 {key} 迁移后连线集合与源文件不一致，已中止")
    sites = data.get("sites") if version == 2 else {"default": data.get("site")}
    filled = {key: graph for key, graph in (sites or {}).items() if graph and (graph.get("nodes") or graph.get("edges"))}
    if len(filled) > 1:
        raise MigrationError(f"多个装置有现场图（{'、'.join(sorted(filled))}），v3 只保留一份当前接线，请先人工合并")
    current = _convert_graph(next(iter(filled.values())), by_library, by_id, objects, "当前接线") if filled else WiringPlan()
    document = WiringDocument(
        schema_version=3, objects=list(objects.values()), current=current, targets=targets,
    )
    return document, _report(document, filled)


def _report(document: WiringDocument, filled: dict) -> str:
    lines = ["# 接线清单 v3 迁移报告", ""]
    lines.append(f"- 未建档器件（objects）：{len(document.objects)} 个")
    lines.append(f"- 当前接线：{len(document.current.links)} 条连线，{len(document.current.settings)} 项设置"
                 + ("（源文件现场图为空，需手工维护）" if not filled else ""))
    lines.append("")
    lines.append("## 各实验目标")
    for key, plan in document.targets.items():
        cables = sum(1 for link in plan.links if link.kind == "cable")
        internal = len(plan.links) - cables
        lines.append(f"- `{key}`：{cables} 条线缆，{internal} 条内部信号，{len(plan.settings)} 项设置")
    lines.append("")
    lines.append("## 未建档器件")
    for obj in document.objects:
        settings = "；".join(f"{spec.name}（{'/'.join(spec.options)}）" for spec in obj.settings)
        lines.append(f"- {obj.name}：端口 {'、'.join(obj.ports) or '无'}" + (f"；设置 {settings}" if settings else ""))
    duplicates = _suspected_duplicates([obj.name for obj in document.objects])
    lines.append("")
    lines.append("## 疑似同一器件的不同名字（未自动合并）")
    lines.extend(f"- 「{short}」 / 「{long}」" for short, long in duplicates) if duplicates else lines.append("- 无")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="把 v1/v2 接线文件迁移为 v3 具名连线清单")
    parser.add_argument("--root", default=".", help="仓库根目录，用于读取端口档案")
    parser.add_argument("--source", default="params/wiring.yaml", help="源接线文件")
    parser.add_argument("--output", default=".cache/wiring-v3/wiring.yaml", help="迁移结果输出路径")
    parser.add_argument("--report", default=".cache/wiring-v3/report.md", help="迁移报告输出路径")
    parser.add_argument("--apply", action="store_true", help="直接写入 --source，并保留 .v2.bak 备份")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    source = (root / args.source).resolve()
    try:
        document, report = migrate(source, root)
    except (MigrationError, OSError, yaml.YAMLError, ValueError, KeyError) as exc:
        print(f"迁移失败：{exc}", file=sys.stderr)
        return 1
    content = yaml.safe_dump(document.model_dump(mode="json"), allow_unicode=True, sort_keys=False)
    # 按字节写入 LF，与 save_wiring 的落盘方式一致，避免 Windows 文本模式改写换行。
    payload = content.encode("utf-8")
    if args.apply:
        backup = source.with_name(f"{source.name}.v2.bak")
        if not backup.exists():
            backup.write_bytes(source.read_bytes())
        source.write_bytes(payload)
        print(f"已写入 {source}，备份 {backup}")
    else:
        output = (root / args.output).resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(payload)
        print(f"已写入 {output}（未修改 {source}）")
    report_path = (root / args.report).resolve()
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report, encoding="utf-8")
    print(f"报告 {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
