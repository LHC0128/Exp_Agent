"""Claim–Evidence 模型与覆盖门禁测试。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from tools.report_builder import checker, report_model


def _workspace(tmp_path: Path) -> tuple[Path, Path, Path]:
    data = tmp_path / "data.csv"
    data.write_text("vpp,y\n300,140\n", encoding="utf-8")
    model_path = tmp_path / "evidence.json"
    model_path.write_text(json.dumps({
        "schema_version": 1,
        "title": "测试报告",
        "evidence": [{
            "id": "runs", "path": "data.csv",
            "sha256": hashlib.sha256(data.read_bytes()).hexdigest(),
        }],
        "claims": [{
            "id": "yopt-300", "statement": "300 mVpp 最优 Y 为 140 mV",
            "evidence": ["runs"],
            "metrics": [{
                "id": "yopt-300", "value": 140, "display": "140", "unit": "mV",
                "evidence": "runs", "selector": "vpp_mv=300; min floor_urad",
            }],
        }],
    }, ensure_ascii=False), encoding="utf-8")
    main = tmp_path / "main.md"
    main.write_text(
        "---\nevidence_model: evidence.json\n---\n\n"
        "# 报告\n\n300 mVpp 最优 Y 为 140 mV。\n\n<!-- claim:yopt-300 -->\n",
        encoding="utf-8",
    )
    slides = tmp_path / "build" / "slides.md"
    slides.parent.mkdir()
    slides.write_text(
        "---\nevidence_model: ../evidence.json\n---\n\n"
        "## 结果\n\n- 300 mVpp 最优 Y 为 140 mV。\n\n<!-- claim:yopt-300 -->\n",
        encoding="utf-8",
    )
    return main, slides, data


def test_valid_model_covers_main_and_slides(tmp_path: Path) -> None:
    main, _slides, _data = _workspace(tmp_path)
    report = checker.check_markdown_sources(main)
    assert report.ok, report
    assert report.stats["claims"] == 1
    assert report.stats["claim_markers"] == 2


def test_missing_claim_marker_fails(tmp_path: Path) -> None:
    main, slides, _data = _workspace(tmp_path)
    slides.write_text(slides.read_text(encoding="utf-8").replace("<!-- claim:yopt-300 -->", ""), encoding="utf-8")
    report = checker.check_markdown_sources(main)
    assert not report.ok
    assert "claim_uncovered" in {issue.code for issue in report.issues}


def test_missing_metric_display_fails(tmp_path: Path) -> None:
    main, _slides, _data = _workspace(tmp_path)
    main.write_text(main.read_text(encoding="utf-8").replace("140 mV", "约一百四十毫伏"), encoding="utf-8")
    report = checker.check_markdown_sources(main)
    assert not report.ok
    assert "metric_value_missing" in {issue.code for issue in report.issues}


def test_stale_evidence_fails(tmp_path: Path) -> None:
    main, _slides, data = _workspace(tmp_path)
    data.write_text("vpp,y\n300,141\n", encoding="utf-8")
    report = checker.check_markdown_sources(main)
    assert not report.ok
    assert "evidence_stale" in {issue.code for issue in report.issues}


def test_unknown_claim_marker_fails(tmp_path: Path) -> None:
    main, _slides, _data = _workspace(tmp_path)
    main.write_text(main.read_text(encoding="utf-8") + "<!-- claim:unknown -->\n", encoding="utf-8")
    report = checker.check_markdown_sources(main)
    assert not report.ok
    assert "claim_unknown" in {issue.code for issue in report.issues}


def test_provenance_manifest_includes_model_and_evidence(tmp_path: Path) -> None:
    from tools.report_builder import provenance

    main, _slides, data = _workspace(tmp_path)
    manifest = provenance.build_manifest(main, mode="report")
    paths = {record.path for record in manifest.dependencies}
    assert str(data.resolve()) in paths
    assert str((tmp_path / "evidence.json").resolve()) in paths
