"""来源清单、Sidecar 溯源与 HTML 新鲜度测试。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from tools.report_builder import checker, provenance


def _workspace(tmp_path: Path) -> tuple[Path, Path, Path]:
    data = tmp_path / "data.csv"
    data.write_text("x,y\n1,2\n", encoding="utf-8")
    script = tmp_path / "plot.py"
    script.write_text("# plotting\n", encoding="utf-8")
    image = tmp_path / "fig.png"
    image.write_bytes(b"png")
    sidecar = tmp_path / "fig.plotly.json"
    sidecar.write_text(json.dumps({
        "schema_version": 1,
        "engine": "plotly",
        "source_script": "plot.py",
        "data_sources": ["data.csv"],
        "source_sha256": {
            "plot.py": hashlib.sha256(script.read_bytes()).hexdigest(),
            "data.csv": hashlib.sha256(data.read_bytes()).hexdigest(),
        },
        "plotly": {"data": [], "layout": {}},
    }), encoding="utf-8")
    md = tmp_path / "main.md"
    md.write_text("# 报告\n\n![图](fig.png)\n", encoding="utf-8")
    return md, data, sidecar


def test_manifest_detects_source_and_dependency_changes(tmp_path: Path) -> None:
    md, data, _sidecar = _workspace(tmp_path)
    manifest = provenance.build_manifest(md, mode="report")
    paths = {record.path for record in manifest.dependencies}
    assert str(md.resolve()) in paths
    assert str(data.resolve()) in paths
    assert str((tmp_path / "plot.py").resolve()) in paths
    assert str((tmp_path / "fig.plotly.json").resolve()) in paths
    assert provenance.verify_manifest(manifest) == []

    data.write_text("x,y\n1,3\n", encoding="utf-8")
    issues = provenance.verify_manifest(manifest)
    assert [code for code, _message, _path in issues] == ["manifest_dependency_stale"]


def test_html_manifest_roundtrip_and_cli_style_check(tmp_path: Path) -> None:
    md, data, _sidecar = _workspace(tmp_path)
    manifest = provenance.build_manifest(md, mode="report")
    html = tmp_path / "report.html"
    html.write_text(
        "<!doctype html><html><head></head><body>"
        + provenance.inject_manifest("<h1>报告</h1>", manifest)
        + "</body></html>",
        encoding="utf-8",
    )
    assert provenance.extract_manifest(html) == manifest
    assert checker.check_bundled_html(html, require_manifest=True).ok

    data.write_text("x,y\n1,4\n", encoding="utf-8")
    report = checker.check_bundled_html(html, require_manifest=True)
    assert not report.ok
    assert "manifest_dependency_stale" in {issue.code for issue in report.issues}


def test_missing_and_invalid_manifest_fail_when_required(tmp_path: Path) -> None:
    html = tmp_path / "report.html"
    html.write_text("<html><body>旧产物</body></html>", encoding="utf-8")
    assert checker.check_bundled_html(html).ok
    required = checker.check_bundled_html(html, require_manifest=True)
    assert not required.ok
    assert "manifest_missing" in {issue.code for issue in required.issues}

    html.write_text('<meta name="dsh-report-manifest" content="broken">', encoding="utf-8")
    invalid = checker.check_bundled_html(html, require_manifest=True)
    assert not invalid.ok
    assert "manifest_invalid" in {issue.code for issue in invalid.issues}


def test_sidecar_source_hash_mismatch_fails_markdown_check(tmp_path: Path) -> None:
    md, data, _sidecar = _workspace(tmp_path)
    data.write_text("x,y\n1,5\n", encoding="utf-8")
    report = checker.check_markdown_sources(md)
    assert not report.ok
    assert "sidecar_source_stale" in {issue.code for issue in report.issues}
