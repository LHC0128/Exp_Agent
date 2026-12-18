"""pyright 类型错误的只减不增基线：按「文件 × 规则」计数，新增错误即失败。

检查范围与严格度在 pyproject.toml 的 [tool.pyright]；存量错误记在 tools/pyright_baseline.json。
全仓分析约 1–2.5 分钟，不进固定快检 tools.check；改共享接口或收尾时单独运行。

    agent_exp_env\\Scripts\\python.exe -m tools.pyright_ratchet            # 检查，有新增错误时非零退出
    agent_exp_env\\Scripts\\python.exe -m tools.pyright_ratchet --update   # 修掉错误后收紧基线，拒绝放宽
    agent_exp_env\\Scripts\\python.exe -m tools.pyright_ratchet --rebuild  # 改配置或升级 pyright 后重建，需人工审查 diff
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "tools" / "pyright_baseline.json"
UNNAMED_RULE = "(无规则名)"

Counts = dict[str, dict[str, int]]


def pyright_version() -> str:
    result = subprocess.run([sys.executable, "-m", "pyright", "--version"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", check=True)
    return result.stdout.split()[-1]


def parse_report(report: dict, root: Path) -> Counts:
    """从 pyright --outputjson 报告取 error 级诊断，返回 {相对路径: {规则: 次数}}。"""
    counts: Counts = {}
    for item in report["generalDiagnostics"]:
        if item["severity"] != "error":
            continue
        path = Path(item["file"]).resolve().relative_to(root.resolve()).as_posix()
        rule = item.get("rule") or UNNAMED_RULE
        rules = counts.setdefault(path, {})
        rules[rule] = rules.get(rule, 0) + 1
    return counts


def current_counts(root: Path = ROOT) -> Counts:
    """按 pyproject 配置运行 pyright。退出码 0/1 表示分析完成，其余是配置或运行故障。"""
    result = subprocess.run([sys.executable, "-m", "pyright", "--outputjson"],
                            cwd=root, capture_output=True, text=True, encoding="utf-8")
    if result.returncode not in (0, 1):
        raise RuntimeError(f"pyright 运行失败（退出码 {result.returncode}）：{result.stderr.strip() or result.stdout[:500]}")
    return parse_report(json.loads(result.stdout), root)


def compare(baseline: Counts, current: Counts) -> tuple[list[str], list[str]]:
    """返回 (新增, 减少)，每项形如 `路径 规则 基线→当前`。"""
    added, reduced = [], []
    for path in sorted(set(baseline) | set(current)):
        before, after = baseline.get(path, {}), current.get(path, {})
        for rule in sorted(set(before) | set(after)):
            old, new = before.get(rule, 0), after.get(rule, 0)
            if new > old:
                added.append(f"{path} {rule} {old}→{new}")
            elif new < old:
                reduced.append(f"{path} {rule} {old}→{new}")
    return added, reduced


def load_baseline(path: Path | None = None) -> dict:
    return json.loads((path or BASELINE).read_text(encoding="utf-8"))


def write_baseline(counts: Counts, version: str, path: Path | None = None) -> None:
    payload = {"pyright": version,
               "total": sum(sum(rules.values()) for rules in counts.values()),
               "counts": {file: dict(sorted(rules.items())) for file, rules in sorted(counts.items())}}
    (path or BASELINE).write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--update", action="store_true", help="收紧基线到当前计数；有新增时拒绝")
    mode.add_argument("--rebuild", action="store_true", help="按当前计数重建基线（改配置或升级 pyright 后）")
    args = parser.parse_args(argv)
    version, current = pyright_version(), current_counts()
    if args.rebuild:
        write_baseline(current, version)
        print(f"已重建 {BASELINE.relative_to(ROOT)}（pyright {version}），提交前审查 diff")
        return 0
    baseline = load_baseline()
    if baseline["pyright"] != version:
        print(f"基线由 pyright {baseline['pyright']} 生成，当前为 {version}；诊断可能变化，"
              "确认后运行 python -m tools.pyright_ratchet --rebuild", file=sys.stderr)
        return 1
    added, reduced = compare(baseline["counts"], current)
    if added:
        print("新增 pyright 类型错误（配置见 pyproject.toml [tool.pyright]）：", file=sys.stderr)
        for entry in added:
            print(f"  {entry}", file=sys.stderr)
        print("修掉后重跑；运行 python -m pyright <文件> 查看具体行。", file=sys.stderr)
        return 1
    if args.update:
        write_baseline(current, version)
        print(f"基线已收紧 {len(reduced)} 项")
    elif reduced:
        print(f"已修掉 {len(reduced)} 项存量错误，运行 python -m tools.pyright_ratchet --update 收紧基线")
    else:
        print("pyright 类型错误与基线一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
