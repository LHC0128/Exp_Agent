"""按实验 ID 打印目标接线链路文本；加 ``--diff`` 时同时给出相对当前接线、按仪器分组的拆接设清单（只比较目标涉及的端口）。

``--standard`` 合并全部片段打印标准接线与冲突；``--ports`` 把标准接线按仪器列成 markdown 端口表。只读，不写文件。
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from lab_workflows.wiring import (
    WiringResponse, WiringStorageError, build_standard_plan, compare_target_wiring, describe_chain, port_table,
    read_wiring, render_checklist, render_port_table, wiring_catalog,
)


def _show_standard(document: WiringResponse) -> int:
    plan, conflicts = build_standard_plan(document)
    print(f"合并片段：{'、'.join(document.fragments) or '无'}")
    print(describe_chain(plan, title="标准接线"))
    print()
    print(f"冲突 {len(conflicts)} 项：" if conflicts else "冲突：无")
    for conflict in conflicts:
        print(f"  {conflict.text()}")
    return 0


def _show_ports(root: Path, document: WiringResponse) -> int:
    plan, conflicts = build_standard_plan(document)
    catalog, _ = wiring_catalog(root, document.objects)
    print(render_port_table(port_table(plan, catalog)), end="")
    if conflicts:
        print()
        print("## 冲突（待裁决）")
        print()
        for conflict in conflicts:
            print(f"- {conflict.text()}")
    return 0


def main(argv: list[str] | None = None) -> int:
    # 链路文本含中文与箭头符号；重定向到管道时按 UTF-8 输出，避免本地代码页无法编码。
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="打印实验目标接线链路、标准接线与端口表")
    parser.add_argument("experiment_id", nargs="?", help="实验稳定 ID；省略时列出已有目标")
    parser.add_argument("--root", default=".", help="仓库根目录")
    parser.add_argument("--diff", action="store_true", help="同时给出相对当前接线、按仪器分组的拆接设清单")
    standard = parser.add_mutually_exclusive_group()
    standard.add_argument("--standard", action="store_true", help="合并全部片段，打印标准接线与冲突")
    standard.add_argument("--ports", action="store_true", help="把标准接线按仪器打印成 markdown 端口表")
    args = parser.parse_args(argv)
    if (args.standard or args.ports) and (args.experiment_id is not None or args.diff):
        parser.error("--standard、--ports 不与实验 ID 或 --diff 同用")
    root = Path(args.root).resolve()
    try:
        document = read_wiring(root)
    except WiringStorageError as exc:
        print(f"接线清单读取失败：{exc}", file=sys.stderr)
        return 1
    for issue in document.issues:
        print(f"提示：{issue}", file=sys.stderr)
    if args.standard:
        return _show_standard(document)
    if args.ports:
        return _show_ports(root, document)
    if args.experiment_id is None:
        print(f"已有目标：{'、'.join(sorted(document.targets)) or '无'}")
        return 0
    target = document.expanded.get(args.experiment_id)
    if target is None:
        print(f"实验 {args.experiment_id} 没有目标接线。已有目标：{'、'.join(sorted(document.targets)) or '无'}", file=sys.stderr)
        return 1
    use = document.targets[args.experiment_id].use
    print(f"使用片段：{'、'.join(use) if use else '无'}")
    print(describe_chain(target, title=args.experiment_id))
    if args.diff:
        print()
        print(render_checklist(compare_target_wiring(
            root, document.objects, document.current, target, document.fragments.values())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
