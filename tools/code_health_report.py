"""报告输出与基线比较：人类可读摘要与指标回归判定。"""

from __future__ import annotations


def _metric_leaves(metrics: dict) -> dict[str, int]:
    leaves: dict[str, int] = {}

    def visit(prefix: str, value: object) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                visit(f"{prefix}.{key}" if prefix else key, child)
        elif isinstance(value, int):
            leaves[prefix] = value

    visit("", metrics)
    return leaves


def compare_with_baseline(report: dict, baseline: dict) -> dict:
    """比较当前报告与基线，返回检查结果。"""
    if baseline.get("thresholds") != report["thresholds"]:
        raise ValueError(
            "基线阈值与当前阈值不同，无法比较；请用相同阈值重新生成基线"
            f"（基线 {baseline.get('thresholds')}，当前 {report['thresholds']}）"
        )
    current = _metric_leaves(report["summary"]["metrics"])
    previous = _metric_leaves(baseline["summary"]["metrics"])
    regressions = [
        {"metric": name, "baseline": previous[name], "current": current[name]}
        for name in sorted(current)
        if name in previous and current[name] > previous[name]
    ]
    improvements = [
        {"metric": name, "baseline": previous[name], "current": current[name]}
        for name in sorted(current)
        if name in previous and current[name] < previous[name]
    ]
    missing = sorted(set(previous) - set(current))
    return {
        "status": "failed" if regressions or missing else "passed",
        "baseline_root": baseline.get("root"),
        "current_root": report["root"],
        "regressions": regressions,
        "improvements": improvements,
        "missing_metrics": missing,
    }


def _format_long_files(report: dict, top: int) -> list[str]:
    production = [r for r in report["long_files"] if r["category"] == "production"]
    tests = [r for r in report["long_files"] if r["category"] == "test"]
    lines = [
        f"超长文件：生产 {len(production)} 个、测试 {len(tests)} 个"
        f"（阈值 >= {report['thresholds']['long_file']} 行）"
    ]
    for record in production[:top]:
        lines.append(f"    {record['lines']:>6} 行  {record['path']}  [{record['area']}]")
    if len(production) > top:
        lines.append(f"    ……其余 {len(production) - top} 个生产文件从略")
    return lines


def _format_duplicates(report: dict, top: int) -> list[str]:
    metrics = report["summary"]["metrics"]["duplicate_blocks"]
    blocks = report["duplicate_blocks"]
    if not metrics["count"]:
        return [
            "跨文件重复块：0 处"
            f"（阈值 >= {report['thresholds']['duplicate_block']} 行且"
            f" >= {report['thresholds']['duplicate_files']} 个文件）"
        ]
    lines = [
        f"跨文件重复块：{metrics['count']} 处，涉及 {metrics['lines']} 行，"
        f"合并重复副本约可减少 {metrics['removable_lines']} 行"
    ]
    for block in blocks[:top]:
        files = "、".join(block["files"])
        lines.append(f"    {block['lines']:>4} 行 × {len(block['files'])} 文件：{files}")
        if block["preview"]:
            lines.append(f"           首行：{block['preview'][0]}")
    if metrics["count"] > len(blocks):
        lines.append(f"    ……JSON 已截断到前 {len(blocks)} 处")
    return lines


def _format_unused(report: dict, top: int) -> list[str]:
    metrics = report["summary"]["metrics"]["unused_definitions"]
    records = report["unused_definitions"]
    lines = [
        f"未使用顶层定义：{metrics['count']} 个"
        f"（函数 {metrics['functions']}、类 {metrics['classes']}，共 {metrics['lines']} 行）"
    ]
    for record in records[:top]:
        lines.append(f"    {record['path']}:{record['line']}  {record['kind']} {record['name']}")
    if len(records) > top:
        lines.append(f"    ……其余 {len(records) - top} 个从略")
    return lines


def _format_large_functions(report: dict, top: int) -> list[str]:
    production = [r for r in report["large_functions"] if r["category"] == "production"]
    tests = [r for r in report["large_functions"] if r["category"] == "test"]
    lines = [
        f"超大函数：生产 {len(production)} 个、测试 {len(tests)} 个"
        f"（阈值 >= {report['thresholds']['function_lines']} 行）"
    ]
    for record in production[:top]:
        lines.append(
            f"    {record['lines']:>4} 行  {record['path']}:{record['line']}"
            f"  {record['kind']} {record['name']}"
        )
    if len(production) > top:
        lines.append(f"    ……其余 {len(production) - top} 个生产函数从略")
    return lines


def format_human(report: dict, *, top: int = 10) -> str:
    """把报告格式化为人类可读摘要。"""
    scope = report["summary"]["scope"]
    thresholds = report["thresholds"]
    threshold_text = (
        f"超长文件 >= {thresholds['long_file']} 行、"
        f"重复块 >= {thresholds['duplicate_block']} 行且 >= {thresholds['duplicate_files']} 个文件、"
        f"超大函数 >= {thresholds['function_lines']} 行"
    )
    lines = [
        f"代码健康度（扫描根：{report['root']}；阈值：{threshold_text}）",
        f"扫描：Python {scope['python_files']} 个、前端 {scope['frontend_files']} 个；"
        f"生产 {scope['production_files']} 个、测试 {scope['test_files']} 个；"
        f"合计 {scope['lines']} 行",
        f"已排除生成文件：{', '.join(report['scope']['generated_files'])}",
        "",
    ]
    for section in (
        _format_long_files(report, top),
        _format_duplicates(report, top),
        _format_unused(report, top),
        _format_large_functions(report, top),
    ):
        lines.extend(section)
        lines.append("")
    if report["warnings"]:
        lines.append("警告：")
        lines.extend(f"    {warning}" for warning in report["warnings"])
    return "\n".join(lines).rstrip() + "\n"
