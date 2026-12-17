"""ruff 最小规则集的只减不增基线：按「文件 × 规则」计数，新增违规即失败。

规则集与排除项在 pyproject.toml 的 [tool.ruff]；存量违规记在 tools/ruff_baseline.json。

    agent_exp_env\\Scripts\\python.exe -m tools.ruff_ratchet            # 检查，有新增违规时非零退出
    agent_exp_env\\Scripts\\python.exe -m tools.ruff_ratchet --update   # 修掉违规后收紧基线，拒绝放宽
    agent_exp_env\\Scripts\\python.exe -m tools.ruff_ratchet --rebuild  # 改规则集或升级 ruff 后重建，需人工审查 diff
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "tools" / "ruff_baseline.json"
TARGETS = ("src", "lab_workflows", "experiments", "GUI/backend", "tools", "scripts")

Counts = dict[str, dict[str, int]]


def ruff_version() -> str:
    result = subprocess.run([sys.executable, "-m", "ruff", "--version"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", check=True)
    return result.stdout.split()[-1]


def current_counts(root: Path = ROOT) -> Counts:
    """按 pyproject 配置运行 ruff，返回 {相对路径: {规则: 次数}}。"""
    result = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--exit-zero", "--output-format", "json", *TARGETS],
        cwd=root, capture_output=True, text=True, encoding="utf-8", check=True)
    counts: Counts = {}
    for item in json.loads(result.stdout):
        path = Path(item["filename"]).resolve().relative_to(root.resolve()).as_posix()
        rules = counts.setdefault(path, {})
        rules[item["code"]] = rules.get(item["code"], 0) + 1
    return counts


def compare(baseline: Counts, current: Counts) -> tuple[list[str], list[str]]:
    """返回 (新增, 减少)，每项形如 `路径 规则 基线→当前`。"""
    added, reduced = [], []
    for path in sorted(set(baseline) | set(current)):
        before, after = baseline.get(path, {}), current.get(path, {})
        for code in sorted(set(before) | set(after)):
            old, new = before.get(code, 0), after.get(code, 0)
            if new > old:
                added.append(f"{path} {code} {old}→{new}")
            elif new < old:
                reduced.append(f"{path} {code} {old}→{new}")
    return added, reduced


def load_baseline(path: Path | None = None) -> dict:
    return json.loads((path or BASELINE).read_text(encoding="utf-8"))


def write_baseline(counts: Counts, version: str, path: Path | None = None) -> None:
    payload = {"ruff": version,
               "counts": {file: dict(sorted(rules.items())) for file, rules in sorted(counts.items())}}
    (path or BASELINE).write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--update", action="store_true", help="收紧基线到当前计数；有新增时拒绝")
    mode.add_argument("--rebuild", action="store_true", help="按当前计数重建基线（改规则或升级 ruff 后）")
    args = parser.parse_args(argv)
    version, current = ruff_version(), current_counts()
    if args.rebuild:
        write_baseline(current, version)
        print(f"已重建 {BASELINE.relative_to(ROOT)}（ruff {version}），提交前审查 diff")
        return 0
    baseline = load_baseline()
    if baseline["ruff"] != version:
        print(f"基线由 ruff {baseline['ruff']} 生成，当前为 {version}；规则可能变化，"
              "确认后运行 python -m tools.ruff_ratchet --rebuild", file=sys.stderr)
        return 1
    added, reduced = compare(baseline["counts"], current)
    if added:
        print("新增 ruff 违规（规则见 pyproject.toml [tool.ruff.lint]）：", file=sys.stderr)
        for entry in added:
            print(f"  {entry}", file=sys.stderr)
        print("修掉后重跑；运行 ruff check <文件> 查看具体行。", file=sys.stderr)
        return 1
    if args.update:
        write_baseline(current, version)
        print(f"基线已收紧 {len(reduced)} 项")
    elif reduced:
        print(f"已修掉 {len(reduced)} 项存量违规，运行 python -m tools.ruff_ratchet --update 收紧基线")
    else:
        print("ruff 违规与基线一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
