"""把没有片段的接线清单（v3 或无片段的 v4）拆出共用片段，写成 v4。

拆分规则：同一条连线或设置出现在哪些目标里，构成它的「共用签名」；只出现在一个目标里的
条目留在该目标独有部分。共用签名相同的条目再按信号用途（``SUBSYSTEMS`` 关键字表）分成
片段；某组条目有四分之三以上属于同一用途时整组成为一个片段，单独一条的组不拆出片段。
迁移前后每个目标展开后的连线与设置必须逐条相同，否则不写出任何文件。

默认只写 ``--output`` 与 ``--report``，不触碰 ``params/wiring.yaml``；``--apply`` 经
``save_wiring`` 校验后落盘，原文件字节先备份到 ``--output`` 同目录。
"""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import re
import sys

import yaml

from lab_workflows.device_ports import DevicePortsStorageError, read_device_ports
from lab_workflows.wiring import (
    WiringBody, WiringDocument, WiringLink, WiringPlan, WiringResponse, WiringSetting, WiringStorageError,
    WiringTarget, read_wiring, save_wiring,
)

# 信号用途关键字表：按顺序取第一条命中的用途；连线看标签，设置看设置项与器件名。
SUBSYSTEMS: list[tuple[str, str]] = [
    ("时钟分配", r"10 MHz|时钟"),
    ("主磁场", r"主磁场"),
    ("触发与时序", r"触发|同步|Time_sequence|门控"),
    ("小场线圈", r"[XYZ] 磁场"),
    ("光功率", r"光功率|载波|AOM|Noise Eater"),
    ("温控", r"Temp|加热|温控"),
    ("主探测", r"PDB|探测|解调|回采|Demod|AuxOut"),
    ("线圈驱动台", r"驱动|功放|线圈|电流|返回地|采样|探头"),
]
OTHER = "其他"
MAJORITY = 0.75

Item = WiringLink | WiringSetting


class MigrationError(RuntimeError):
    """无法无损拆分；不得写出半成品。"""


def subsystem(item: Item) -> str:
    text = item.label if isinstance(item, WiringLink) else f"{item.item} {item.device}"
    return next((name for name, pattern in SUBSYSTEMS if re.search(pattern, text)), OTHER)


def _key(item: Item) -> tuple:
    if isinstance(item, WiringLink):
        return ("link", item.key())
    return ("setting", item.device, item.item, item.value)


def _signatures(targets: dict[str, WiringTarget]) -> dict[tuple, tuple[Item, frozenset[str]]]:
    found: dict[tuple, tuple[Item, set[str]]] = {}
    for target_id, target in targets.items():
        for item in [*target.links, *target.settings]:
            found.setdefault(_key(item), (item, set()))[1].add(target_id)
    return {key: (item, frozenset(users)) for key, (item, users) in found.items()}


def _split(document: WiringDocument) -> tuple[dict[str, WiringPlan], dict[str, list[str]], dict[str, set[tuple]]]:
    """返回片段、各目标使用的片段名、各片段条目键。"""
    groups: dict[frozenset[str], list[Item]] = {}
    for item, users in _signatures(document.targets).values():
        if len(users) > 1:
            groups.setdefault(users, []).append(item)
    order = {name: index for index, (name, _) in enumerate([*SUBSYSTEMS, (OTHER, "")])}
    proposals: list[tuple[str, frozenset[str], list[Item]]] = []
    for users, items in groups.items():
        if len(items) < 2:
            continue
        counts = Counter(subsystem(item) for item in items)
        name, count = counts.most_common(1)[0]
        if count / len(items) >= MAJORITY:
            proposals.append((name, users, items))
            continue
        for name in counts:
            proposals.append((name, users, [item for item in items if subsystem(item) == name]))
    proposals.sort(key=lambda entry: (order[entry[0]], -len(entry[1]), sorted(entry[1])))
    taken = Counter(name for name, _, _ in proposals)
    fragments: dict[str, WiringPlan] = {}
    keys: dict[str, set[tuple]] = {}
    use: dict[str, list[str]] = {target_id: [] for target_id in document.targets}
    for name, users, items in proposals:
        # 同一用途出现在不同共用签名里时，用使用它的实验区分名字，审阅时再改成好记的名字。
        label = name if taken[name] == 1 else f"{name}（{'、'.join(sorted(users))}）"
        fragments[label] = WiringPlan(
            links=[item for item in items if isinstance(item, WiringLink)],
            settings=[item for item in items if isinstance(item, WiringSetting)],
        )
        keys[label] = {_key(item) for item in items}
        for target_id in document.targets:
            if target_id in users:
                use[target_id].append(label)
    return fragments, use, keys


def _same(a: WiringPlan, b: WiringPlan) -> bool:
    return Counter(map(_key, [*a.links, *a.settings])) == Counter(map(_key, [*b.links, *b.settings]))


def migrate(document: WiringResponse) -> WiringBody:
    if document.fragments:
        raise MigrationError("清单已经有片段，不再自动拆分；请在 GUI 或 YAML 里手工调整")
    fragments, use, keys = _split(document)
    targets: dict[str, WiringTarget] = {}
    for target_id, target in document.targets.items():
        moved = set().union(*(keys[name] for name in use[target_id])) if use[target_id] else set()
        targets[target_id] = WiringTarget(
            use=use[target_id],
            links=[item for item in target.links if _key(item) not in moved],
            settings=[item for item in target.settings if _key(item) not in moved],
        )
    body = WiringBody(
        base_revision=document.revision, schema_version=4, objects=document.objects,
        fragments=fragments, current=document.current, targets=targets,
    )
    for target_id, target in targets.items():
        parts = [fragments[name] for name in target.use]
        expanded = WiringPlan(
            links=[link for part in parts for link in part.links] + target.links,
            settings=[setting for part in parts for setting in part.settings] + target.settings,
        )
        if not _same(expanded, document.expanded[target_id]):
            raise MigrationError(f"目标 {target_id} 拆分后展开结果与原清单不一致")
    return body


def _mode_without_link(root: Path, document: WiringResponse) -> list[str]:
    """目标里给端口选了模式、却没有任何连线接到该端口：多半是漏记连线或多余设置。"""
    try:
        ports = {(profile.name, f"{port.group} / {port.name}" if port.group.strip() else port.name)
                 for profile in read_device_ports(root).devices for port in profile.ports}
    except DevicePortsStorageError:
        return []
    found: list[str] = []
    for target_id, plan in document.expanded.items():
        linked = {(end.device, end.port) for link in plan.links for end in (link.a, link.b)}
        found.extend(
            f"目标 {target_id}：{setting.text()}，但该端口没有连线"
            for setting in plan.settings
            if (setting.device, setting.item) in ports and (setting.device, setting.item) not in linked
        )
    return found


def report(body: WiringBody, notes: list[str]) -> str:
    lines = ["# 接线清单拆分片段", "", "## 片段"]
    users = {name: [key for key, target in body.targets.items() if name in target.use] for name in body.fragments}
    for name, plan in body.fragments.items():
        lines.append(f"### {name}（{len(plan.links)} 条连线，{len(plan.settings)} 项设置；使用者：{'、'.join(users[name])}）")
        lines.extend(f"- {link.text()}" for link in plan.links)
        lines.extend(f"- 设 {setting.text()}" for setting in plan.settings)
    lines.extend(["", "## 各目标"])
    for key, target in body.targets.items():
        lines.append(f"### {key}")
        lines.append(f"- 使用片段：{'、'.join(target.use) or '无'}")
        lines.extend(f"- 独有：{link.text()}" for link in target.links)
        lines.extend(f"- 独有设置：{setting.text()}" for setting in target.settings)
    lines.extend(["", "## 待核对"])
    lines.extend(f"- {note}" for note in notes) if notes else lines.append("- 无")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="把无片段的接线清单拆出共用片段，写成 v4")
    parser.add_argument("--root", default=".", help="仓库根目录")
    parser.add_argument("--output", default=".cache/wiring-v4/wiring.yaml", help="拆分结果输出路径")
    parser.add_argument("--report", default=".cache/wiring-v4/report.md", help="拆分报告输出路径")
    parser.add_argument("--apply", action="store_true", help="经校验后写入 params/wiring.yaml，原文件备份到输出目录")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    try:
        document = read_wiring(root)
        if document.issues:
            raise MigrationError("清单存在未解决的问题，先修正再拆分：" + "；".join(document.issues))
        body = migrate(document)
    except (MigrationError, WiringStorageError) as exc:
        print(f"拆分失败：{exc}", file=sys.stderr)
        return 1
    output = (root / args.output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    data = body.model_dump(mode="json", exclude={"base_revision"})
    # 按字节写入 LF，与 save_wiring 的落盘方式一致。
    output.write_bytes(yaml.safe_dump(data, allow_unicode=True, sort_keys=False).encode("utf-8"))
    report_path = (root / args.report).resolve()
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_bytes(report(body, _mode_without_link(root, document)).encode("utf-8"))
    print(f"拆分结果 {output}\n报告 {report_path}")
    if args.apply:
        source = root / "params" / "wiring.yaml"
        backup = output.with_name("wiring.yaml.before-v4.bak")
        backup.write_bytes(source.read_bytes())
        try:
            save_wiring(root, body)
        except (WiringStorageError, RuntimeError) as exc:
            print(f"写入失败，未修改 {source}：{exc}", file=sys.stderr)
            return 1
        print(f"已写入 {source}，原文件备份 {backup}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
