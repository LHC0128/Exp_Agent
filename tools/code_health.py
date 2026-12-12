"""代码健康度度量入口：超长文件、跨文件重复块、未使用顶层定义与超大函数。

只依赖标准库，输出可复现的 JSON 基线或人类可读摘要。度量口径与用法见
docs/code_health.md；本工具不加入 python -m tools.check。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .code_health_python import (
    Definition,
    ScanResult,
    parse_python_files,
    reference_counts,
    unused_definitions,
)
from .code_health_report import compare_with_baseline, format_human
from .code_health_scan import (
    DuplicateBlock,
    EXCLUDED_DIR_NAMES,
    GENERATED_FILES,
    SourceFile,
    find_duplicate_blocks,
    walk_repository,
)

ROOT = Path(__file__).resolve().parent.parent


DEFAULT_THRESHOLDS = {
    "long_file": 400,
    "duplicate_block": 8,
    "duplicate_files": 3,
    "function_lines": 80,
}


THRESHOLD_KEY_HELP = "、".join(DEFAULT_THRESHOLDS)


def _scan(root: Path) -> ScanResult:
    """扫描并解析一次，供 analyze 与测试复用。"""
    sources, references, warnings = walk_repository(root)
    parsed = parse_python_files(sources)
    return ScanResult(
        files=sources,
        references=references,
        definitions=parsed.definitions,
        functions=parsed.functions,
        definition_tokens=parsed.definition_tokens,
        dynamic_prefixes=parsed.dynamic_prefixes,
        dynamic_suffixes=parsed.dynamic_suffixes,
        warnings=[*warnings, *parsed.warnings],
    )


def _metric_summary(
    long_files: list[dict],
    blocks: list[DuplicateBlock],
    block_total: int,
    unused: list[Definition],
    large_functions: list[dict],
) -> dict:
    return {
        "long_files": {
            "production": sum(1 for record in long_files if record["category"] == "production"),
            "tests": sum(1 for record in long_files if record["category"] == "test"),
        },
        "duplicate_blocks": {
            "count": block_total,
            "lines": sum(block.lines for block in blocks),
            "removable_lines": sum(
                block.lines * (len(block.occurrences) - 1) for block in blocks
            ),
        },
        "unused_definitions": {
            "count": len(unused),
            "functions": sum(1 for item in unused if item.kind == "function"),
            "classes": sum(1 for item in unused if item.kind == "class"),
            "lines": sum(item.lines for item in unused),
        },
        "large_functions": {
            "production": sum(
                1 for record in large_functions if record["category"] == "production"
            ),
            "tests": sum(1 for record in large_functions if record["category"] == "test"),
        },
    }


def _scope_summary(files: list[SourceFile]) -> dict:
    return {
        "python_files": sum(1 for item in files if item.language == "python"),
        "frontend_files": sum(1 for item in files if item.language == "frontend"),
        "production_files": sum(1 for item in files if item.category == "production"),
        "test_files": sum(1 for item in files if item.category == "test"),
        "lines": sum(item.lines for item in files),
    }


def _root_label(root: Path) -> str:
    try:
        return root.relative_to(ROOT).as_posix() or "."
    except ValueError:
        return root.as_posix()


def _long_file_records(scan: ScanResult, settings: dict[str, int]) -> list[dict]:
    records = [
        {
            "path": item.rel,
            "lines": item.lines,
            "language": item.language,
            "category": item.category,
            "area": item.area,
        }
        for item in scan.files
        if item.lines >= settings["long_file"]
    ]
    records.sort(key=lambda record: (-record["lines"], record["path"]))
    return records


def _large_function_records(scan: ScanResult, settings: dict[str, int]) -> list[dict]:
    records = [
        {
            "path": item.rel,
            "line": item.line,
            "name": item.name,
            "kind": item.kind,
            "lines": item.lines,
            "category": item.category,
            "area": item.area,
        }
        for item in scan.functions
        if item.lines >= settings["function_lines"]
    ]
    records.sort(key=lambda record: (-record["lines"], record["path"], record["line"]))
    return records


def _block_record(block) -> dict:
    return {
        "language": block.language,
        "lines": block.lines,
        "files": list(block.files),
        "occurrences": [
            {"path": path, "start": start, "end": end}
            for path, start, end in block.occurrences
        ],
        "preview": list(block.preview),
    }


def _definition_record(item) -> dict:
    return {
        "path": item.rel,
        "line": item.line,
        "name": item.name,
        "kind": item.kind,
        "area": item.area,
        "lines": item.lines,
    }


def analyze(
    root: Path,
    *,
    thresholds: dict[str, int] | None = None,
    max_blocks: int = 500,
) -> dict:
    """度量指定根目录并返回可序列化的报告。"""
    resolved = root.resolve()
    if not resolved.is_dir():
        raise ValueError(f"扫描路径不是目录：{root}")
    settings = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    scan = _scan(resolved)
    long_files = _long_file_records(scan, settings)
    unused = unused_definitions(
        scan.definitions,
        reference_counts(scan.references),
        scan.definition_tokens,
        dynamic_prefixes=scan.dynamic_prefixes,
        dynamic_suffixes=scan.dynamic_suffixes,
    )
    large_functions = _large_function_records(scan, settings)
    blocks, block_total, block_warnings = find_duplicate_blocks(
        scan.files, settings, max_blocks=max_blocks
    )
    return {
        "schema_version": 1,
        "tool": "tools.code_health",
        "root": _root_label(resolved),
        "thresholds": settings,
        "summary": {
            "scope": _scope_summary(scan.files),
            "metrics": _metric_summary(long_files, blocks, block_total, unused, large_functions),
        },
        "scope": {
            "excluded_dirs": sorted(EXCLUDED_DIR_NAMES),
            "generated_files": list(GENERATED_FILES),
        },
        "long_files": long_files,
        "duplicate_blocks": [_block_record(block) for block in blocks],
        "unused_definitions": [_definition_record(item) for item in unused],
        "large_functions": large_functions,
        "warnings": [*scan.warnings, *block_warnings],
    }


def _parse_thresholds(values: list[str] | None) -> dict[str, int]:
    thresholds: dict[str, int] = {}
    for raw in values or ():
        key, separator, value = raw.partition("=")
        key = key.strip()
        if not separator:
            raise ValueError(f"阈值格式应为 键=值：{raw}")
        if key not in DEFAULT_THRESHOLDS:
            raise ValueError(f"未知阈值键 {key}，可选：{THRESHOLD_KEY_HELP}")
        try:
            number = int(value)
        except ValueError as exc:
            raise ValueError(f"阈值 {key} 不是整数：{value}") from exc
        if number < 1:
            raise ValueError(f"阈值 {key} 必须为正整数：{number}")
        thresholds[key] = number
    if thresholds.get("duplicate_files", 2) < 2:
        raise ValueError("阈值 duplicate_files 至少为 2")
    return thresholds


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"需要正整数：{value}") from exc
    if number < 1:
        raise argparse.ArgumentTypeError(f"需要正整数：{value}")
    return number


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="代码健康度度量：超长文件、跨文件重复块、未使用顶层定义与超大函数。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "阈值键：" + THRESHOLD_KEY_HELP + "；默认 "
            + "、".join(f"{key}={value}" for key, value in DEFAULT_THRESHOLDS.items())
        ),
    )
    parser.add_argument("--path", type=Path, default=ROOT, help="扫描根目录，默认仓库根目录")
    parser.add_argument(
        "--threshold", action="append", metavar="键=值",
        help=f"覆盖阈值，可重复：{THRESHOLD_KEY_HELP}",
    )
    parser.add_argument("--json", action="store_true", help="输出完整 JSON 而不是摘要")
    parser.add_argument("--output", type=Path, help="把 JSON 写入文件（UTF-8）")
    parser.add_argument("--top", type=_positive_int, default=10, help="摘要每类最多列出的条目数，默认 10")
    parser.add_argument(
        "--max-blocks", type=_positive_int, default=500, help="JSON 最多保留的重复块数，默认 500"
    )
    parser.add_argument("--check", action="store_true", help="与基线比较，指标退化时退出码 1")
    parser.add_argument(
        "--baseline", type=Path, help="基线 JSON，默认 <扫描根>/docs/code_health_baseline.json"
    )
    return parser


def _apply_check(report: dict, args: argparse.Namespace) -> int:
    baseline_path = args.baseline or (args.path.resolve() / "docs" / "code_health_baseline.json")
    try:
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    except OSError as exc:
        print(f"[health] 读取基线失败：{baseline_path}：{exc}", file=sys.stderr)
        return 2
    except json.JSONDecodeError as exc:
        print(f"[health] 基线不是合法 JSON：{baseline_path}：{exc}", file=sys.stderr)
        return 2
    try:
        check = compare_with_baseline(report, baseline)
    except ValueError as exc:
        print(f"[health] {exc}", file=sys.stderr)
        return 2
    report["check"] = check
    return 0 if check["status"] == "passed" else 1


def _emit(report: dict, args: argparse.Namespace) -> int:
    payload = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output is not None:
        try:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(payload, encoding="utf-8")
        except OSError as exc:
            print(f"[health] 写入 JSON 失败：{args.output}：{exc}", file=sys.stderr)
            return 2
    if args.json:
        sys.stdout.write(payload)
    else:
        sys.stdout.write(format_human(report, top=args.top))
        if args.output is not None:
            print(f"JSON 已写入：{args.output}")
    return 0


def _report_check(check: dict) -> None:
    if check["regressions"]:
        for item in check["regressions"]:
            print(
                f"[health] 指标退化：{item['metric']} {item['baseline']} -> {item['current']}",
                file=sys.stderr,
            )
    elif check["missing_metrics"]:
        print(f"[health] 基线缺少指标：{', '.join(check['missing_metrics'])}", file=sys.stderr)
    else:
        print("[health] 与基线一致或有所改善")


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        thresholds = _parse_thresholds(args.threshold)
        report = analyze(args.path, thresholds=thresholds, max_blocks=args.max_blocks)
    except ValueError as exc:
        parser.error(str(exc))
    exit_code = _apply_check(report, args) if args.check else 0
    if exit_code == 2:
        return exit_code
    emit_code = _emit(report, args)
    if emit_code:
        return emit_code
    if args.check:
        _report_check(report["check"])
    return exit_code

if __name__ == "__main__":
    raise SystemExit(main())
