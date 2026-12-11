"""Claim–Evidence 最小模型：证据哈希、结论覆盖与正文数值绑定检查。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from tools.report_builder.provenance import _resolve_reference, sha256_file

SCHEMA_VERSION = 1
_CLAIM_MARKER = re.compile(r"<!--\s*claim:([A-Za-z0-9_-]+)\s*-->")


@dataclass(frozen=True)
class Evidence:
    id: str
    path: str
    sha256: str
    description: str = ""


@dataclass(frozen=True)
class Metric:
    id: str
    value: int | float | str
    display: str
    unit: str
    evidence: str
    selector: str


@dataclass(frozen=True)
class Claim:
    id: str
    statement: str
    evidence: tuple[str, ...]
    metrics: tuple[Metric, ...]


@dataclass(frozen=True)
class ReportModel:
    title: str
    evidence: tuple[Evidence, ...]
    claims: tuple[Claim, ...]


def _frontmatter(text: str) -> dict[str, Any]:
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---\n", 4)
    if end < 0:
        return {}
    try:
        data = yaml.safe_load(text[4:end]) or {}
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def model_path_for_markdown(md_path: Path) -> Path | None:
    meta = _frontmatter(md_path.read_text(encoding="utf-8"))
    reference = meta.get("evidence_model")
    if not isinstance(reference, str) or not reference.strip():
        return None
    return _resolve_reference(md_path.parent, reference)


def _tuple_of_dicts(value: Any, field: str) -> tuple[dict, ...]:
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError(f"{field} 必须是对象列表")
    return tuple(value)


def load_model(path: Path) -> ReportModel:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"schema_version 必须为 {SCHEMA_VERSION}")
    evidence = tuple(
        Evidence(
            id=str(item["id"]), path=str(item["path"]), sha256=str(item["sha256"]),
            description=str(item.get("description", "")),
        )
        for item in _tuple_of_dicts(data.get("evidence"), "evidence")
    )
    claims: list[Claim] = []
    for item in _tuple_of_dicts(data.get("claims"), "claims"):
        metrics = tuple(
            Metric(
                id=str(metric["id"]), value=metric["value"], display=str(metric["display"]),
                unit=str(metric["unit"]), evidence=str(metric["evidence"]),
                selector=str(metric.get("selector", "")),
            )
            for metric in _tuple_of_dicts(item.get("metrics", []), "claims[].metrics")
        )
        raw_evidence = item.get("evidence", [])
        if not isinstance(raw_evidence, list) or not all(isinstance(value, str) for value in raw_evidence):
            raise ValueError("claims[].evidence 必须是字符串列表")
        claims.append(Claim(
            id=str(item["id"]), statement=str(item["statement"]),
            evidence=tuple(raw_evidence), metrics=metrics,
        ))
    return ReportModel(title=str(data.get("title", "")), evidence=evidence, claims=tuple(claims))


def _duplicates(ids: list[str]) -> set[str]:
    return {item for item in ids if ids.count(item) > 1}


def validate_model(model: ReportModel, *, base_dir: Path) -> list[tuple[str, str, str | None]]:
    issues: list[tuple[str, str, str | None]] = []
    evidence_ids = [item.id for item in model.evidence]
    for duplicate in sorted(_duplicates(evidence_ids)):
        issues.append(("evidence_id_duplicate", f"证据 ID 重复：{duplicate}", None))
    evidence_map = {item.id: item for item in model.evidence}
    for item in model.evidence:
        path = _resolve_reference(base_dir, item.path)
        if path is None:
            issues.append(("evidence_missing", f"证据文件不存在：{item.path}", item.path))
        elif sha256_file(path) != item.sha256:
            issues.append(("evidence_stale", f"证据文件哈希已变化：{item.path}", item.path))

    claim_ids = [claim.id for claim in model.claims]
    for duplicate in sorted(_duplicates(claim_ids)):
        issues.append(("claim_id_duplicate", f"结论 ID 重复：{duplicate}", None))
    metric_ids = [metric.id for claim in model.claims for metric in claim.metrics]
    for duplicate in sorted(_duplicates(metric_ids)):
        issues.append(("metric_id_duplicate", f"指标 ID 重复：{duplicate}", None))
    for claim in model.claims:
        if not claim.evidence:
            issues.append(("claim_without_evidence", f"结论没有证据：{claim.id}", None))
        for evidence_id in claim.evidence:
            if evidence_id not in evidence_map:
                issues.append(("claim_evidence_unknown", f"结论引用未知证据：{claim.id} → {evidence_id}", None))
        for metric in claim.metrics:
            if metric.evidence not in evidence_map:
                issues.append(("metric_evidence_unknown", f"指标引用未知证据：{metric.id} → {metric.evidence}", None))
            if not metric.unit or not metric.display:
                issues.append(("metric_incomplete", f"指标缺少单位或展示值：{metric.id}", None))
    return issues


def check_coverage(model: ReportModel, markdown_paths: list[Path], *, base_dir: Path):
    from tools.report_builder.checker import CheckIssue, CheckReport

    issues = [CheckIssue("error", code, message, path) for code, message, path in validate_model(model, base_dir=base_dir)]
    known_claims = {claim.id for claim in model.claims}
    marker_total = 0
    for md_path in markdown_paths:
        text = md_path.read_text(encoding="utf-8")
        markers = _CLAIM_MARKER.findall(text)
        marker_total += len(markers)
        present = set(markers)
        for marker in present - known_claims:
            issues.append(CheckIssue("error", "claim_unknown", f"未知结论标记：{marker}", str(md_path)))
        for claim in model.claims:
            if claim.id not in present:
                issues.append(CheckIssue("error", "claim_uncovered", f"结论未覆盖：{claim.id}", str(md_path)))
        if md_path.stem == "main":
            for claim in model.claims:
                for metric in claim.metrics:
                    if metric.display not in text:
                        issues.append(CheckIssue(
                            "error", "metric_value_missing",
                            f"正文缺少指标展示值：{metric.id} = {metric.display} {metric.unit}",
                            str(md_path),
                        ))
    return CheckReport(
        ok=not any(issue.level == "error" for issue in issues),
        issues=issues,
        stats={"claims": len(model.claims), "evidence": len(model.evidence), "claim_markers": marker_total},
    )


def check_markdown_model(md_path: Path):
    from tools.report_builder.checker import CheckIssue, CheckReport

    model_path = model_path_for_markdown(md_path)
    if model_path is None:
        return CheckReport(True, [], {"evidence_models": 0})
    try:
        model = load_model(model_path)
    except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        return CheckReport(False, [CheckIssue(
            "error", "evidence_model_invalid", f"证据模型无法读取：{exc}", str(model_path),
        )], {"evidence_models": 1})
    targets = [md_path]
    sibling = md_path.parent / "main.md" if md_path.stem == "slides" else md_path.parent / "build" / "slides.md"
    if sibling.is_file() and sibling.resolve() != md_path.resolve():
        targets.append(sibling)
    report = check_coverage(model, targets, base_dir=model_path.parent)
    report.stats["evidence_models"] = 1
    return report
