"""按实验 ID 打印目标接线链路文本；加 ``--diff`` 时同时给出相对当前接线、按仪器分组的拆接设清单。"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from lab_workflows.wiring import (
    WiringStorageError, compare_wiring, describe_chain, read_wiring, render_checklist,
)


def main(argv: list[str] | None = None) -> int:
    # 链路文本含中文与箭头符号；重定向到管道时按 UTF-8 输出，避免本地代码页无法编码。
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="打印实验目标接线链路")
    parser.add_argument("experiment_id", nargs="?", help="实验稳定 ID；省略时列出已有目标")
    parser.add_argument("--root", default=".", help="仓库根目录")
    parser.add_argument("--diff", action="store_true", help="同时给出相对当前接线、按仪器分组的拆接设清单")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    try:
        document = read_wiring(root)
    except WiringStorageError as exc:
        print(f"接线清单读取失败：{exc}", file=sys.stderr)
        return 1
    for issue in document.issues:
        print(f"提示：{issue}", file=sys.stderr)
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
        print(render_checklist(compare_wiring(root, document.objects, document.current, target)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
