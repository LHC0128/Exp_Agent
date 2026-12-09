"""Markdown 溯源与离线 HTML 质检器测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.report_builder.checker import (
    CheckIssue,
    CheckReport,
    check_bundled_html,
    check_markdown_sources,
    format_report,
    _local_destination,
)


def _plotly_payload() -> dict:
    return {
        "schema_version": 1,
        "engine": "plotly",
        "plotly": {"data": [], "layout": {}},
    }


def _write_md(tmp_path: Path, source: str) -> Path:
    path = tmp_path / "main.md"
    path.write_text(source, encoding="utf-8")
    return path


def _codes(report: CheckReport) -> set[str]:
    return {issue.code for issue in report.issues}


def test_complete_markdown_passes(tmp_path: Path) -> None:
    (tmp_path / "图 1.png").write_bytes(b"png")
    (tmp_path / "图 1.plotly.json").write_text(
        json.dumps(_plotly_payload()), encoding="utf-8"
    )
    (tmp_path / "数据.csv").write_text("x,y\n1,2\n", encoding="utf-8")
    path = _write_md(
        tmp_path,
        "# 报告\n\n## 结果 **摘要**\n\n"
        "[[#结果 摘要|短名]] 与 [[#结果 摘要]]\n\n"
        "![图](<图 1.png>) [数据](数据.csv#row)\n\n"
        "[外部](https://example.com/a.png) ![远程](http://example.com/b.png)\n",
    )
    report = check_markdown_sources(path)
    assert report.ok, report
    assert report.stats["headings"] == 2
    assert report.stats["internal_anchors"] == 2
    assert report.stats["local_resources"] == 2
    assert report.stats["sidecars"] == 1


def test_absolute_windows_paths_and_percent_encoding(tmp_path: Path) -> None:
    image = tmp_path / "a b.png"
    image.write_bytes(b"png")
    absolute = image.as_posix().replace(" ", "%20")
    path = _write_md(tmp_path, f"![图](<{absolute}>)\n")
    assert check_markdown_sources(path).ok


def test_missing_image_and_file_are_errors(tmp_path: Path) -> None:
    path = _write_md(
        tmp_path, "![缺图](missing.png)\n\n[缺文件](<D:/not-here/data.csv>)\n"
    )
    report = check_markdown_sources(path)
    assert not report.ok
    assert _codes(report) == {"local_resource_missing"}
    assert len(report.issues) == 2


def test_missing_anchor_reports_line_and_ignores_code_samples(tmp_path: Path) -> None:
    fence = chr(96) * 3
    path = _write_md(
        tmp_path,
        "# 真标题\n\n[[#不存在|短名]]\n\n"
        f"{fence}markdown\n[[#假标题]]\n{fence}\n",
    )
    report = check_markdown_sources(path)
    assert not report.ok
    assert _codes(report) == {"anchor_missing"}
    assert report.issues[0].line == 3


def test_duplicate_heading_is_warning(tmp_path: Path) -> None:
    path = _write_md(tmp_path, "# 同名\n\n## 同名\n")
    report = check_markdown_sources(path)
    assert report.ok
    assert _codes(report) == {"heading_duplicate"}


def test_oversized_sidecar_is_warning(tmp_path: Path) -> None:
    (tmp_path / "fig.png").write_bytes(b"png")
    payload = json.dumps(_plotly_payload())
    (tmp_path / "fig.plotly.json").write_text(
        payload + " " * 1_000_000, encoding="utf-8"
    )
    report = check_markdown_sources(_write_md(tmp_path, "![图](fig.png)\n"))
    assert report.ok
    assert _codes(report) == {"sidecar_too_large"}


@pytest.mark.parametrize(
    "payload, code",
    [
        ("{broken", "sidecar_invalid_json"),
        (json.dumps({"schema_version": 1, "engine": "plotly", "plotly": {}}), "sidecar_invalid_schema"),
        (json.dumps({"schema_version": 2, "engine": "plotly", "plotly": {"data": [], "layout": {}}}), "sidecar_invalid_schema"),
        (json.dumps({"schema_version": 1, "engine": "echarts", "echarts": {}}), "sidecar_invalid_schema"),
    ],
)
def test_invalid_sidecars_fail(tmp_path: Path, payload: str, code: str) -> None:
    (tmp_path / "fig.plotly.json").write_text(payload, encoding="utf-8")
    report = check_markdown_sources(
        _write_md(tmp_path, "[交互图](fig.plotly.json)\n")
    )
    assert not report.ok
    assert code in _codes(report)


def test_raw_plotly_and_echarts_sidecars_are_accepted(tmp_path: Path) -> None:
    (tmp_path / "raw.plotly.json").write_text(
        json.dumps({"data": [], "layout": {}}), encoding="utf-8"
    )
    (tmp_path / "bars.echarts.json").write_text(
        json.dumps({"schema_version": 1, "engine": "echarts", "echarts": {"option": {}}}),
        encoding="utf-8",
    )
    path = _write_md(tmp_path, "[A](raw.plotly.json) [B](bars.echarts.json)\n")
    report = check_markdown_sources(path)
    assert report.ok, report
    assert report.stats["sidecars"] == 2


def test_inline_and_indented_anchor_samples_are_ignored(tmp_path: Path) -> None:
    path = _write_md(tmp_path, "# A\n\n`[[#不存在]]`\n\n    [[#不存在]]\n")
    report = check_markdown_sources(path)
    assert report.ok, report
    assert report.stats["internal_anchors"] == 0


def test_native_html_resources_are_checked(tmp_path: Path) -> None:
    (tmp_path / "fig.png").write_bytes(b"png")
    (tmp_path / "fig.plotly.json").write_text(json.dumps(_plotly_payload()), encoding="utf-8")
    path = _write_md(
        tmp_path,
        '<img src="missing.png">\n<a href="missing.csv">数据</a>\n'
        '<img src="fig.png">\n`<img src="code-sample.png">`\n',
    )
    report = check_markdown_sources(path)
    assert not report.ok
    assert _codes(report) == {"local_resource_missing"}
    assert len(report.issues) == 2
    assert report.stats["sidecars"] == 1


@pytest.mark.parametrize(
    "url, expected",
    [
        ("//server/share/a.csv", "//server/share/a.csv"),
        ("file:///D:/Code/a.csv", "D:/Code/a.csv"),
        ("file://server/share/a.csv", "//server/share/a.csv"),
        ("file://localhost/D:/Code/a.csv", "D:/Code/a.csv"),
        ("file:///D:/Code/a%23b.csv", "D:/Code/a#b.csv"),
        ("file:///D:/Code/a%3Fb.csv", "D:/Code/a?b.csv"),
    ],
)
def test_windows_network_and_file_uris(url: str, expected: str) -> None:
    assert _local_destination(url) == expected


@pytest.mark.parametrize("version", [True, 1.0])
def test_non_integer_schema_version_fails(tmp_path: Path, version: object) -> None:
    payload = _plotly_payload()
    payload["schema_version"] = version
    (tmp_path / "fig.plotly.json").write_text(json.dumps(payload), encoding="utf-8")
    report = check_markdown_sources(_write_md(tmp_path, "[图](fig.plotly.json)\n"))
    assert not report.ok
    assert _codes(report) == {"sidecar_invalid_schema"}


def test_oversized_broken_sidecar_has_error_and_warning(tmp_path: Path) -> None:
    (tmp_path / "fig.plotly.json").write_text("{" + " " * 1_000_000, encoding="utf-8")
    report = check_markdown_sources(_write_md(tmp_path, "[图](fig.plotly.json)\n"))
    assert not report.ok
    assert _codes(report) == {"sidecar_invalid_json", "sidecar_too_large"}


def _write_html(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "report.html"
    path.write_text(body, encoding="utf-8")
    return path


def test_complete_bundled_html_passes(tmp_path: Path) -> None:
    payload = json.dumps(_plotly_payload())
    path = _write_html(
        tmp_path,
        "<!doctype html><html><head><link href=\"data:text/css,body{}\"></head>"
        "<body><h1>报告</h1><script>const template = { value: 1 };</script>"
        "<pre><code>{{ example }} {% if example %}</code></pre>"
        f"<script type=\"application/json\" class=\"chart-payload extra\">{payload}</script>"
        "</body></html>",
    )
    report = check_bundled_html(path)
    assert report.ok, report
    assert report.stats["chart_payloads"] == 1


@pytest.mark.parametrize(
    "asset",
    [
        '<script src="https://cdn.example/plotly.js"></script>',
        '<script src="http://cdn.example/plotly.js"></script>',
        '<link rel="stylesheet" href="//cdn.example/a.css">',
        '<LINK HREF="HTTPS://cdn.example/a.css">',
    ],
)
def test_external_assets_fail(tmp_path: Path, asset: str) -> None:
    report = check_bundled_html(_write_html(tmp_path, asset))
    assert not report.ok
    assert _codes(report) == {"external_asset"}


def test_broken_chart_payload_fails(tmp_path: Path) -> None:
    path = _write_html(
        tmp_path,
        '<script type="application/json" class="chart-payload">{"data": [}</script>',
    )
    report = check_bundled_html(path)
    assert not report.ok
    assert _codes(report) == {"payload_invalid_json"}
    assert report.issues[0].line == 1


def test_unclosed_chart_payload_fails(tmp_path: Path) -> None:
    report = check_bundled_html(_write_html(
        tmp_path, '<script type="application/json" class="chart-payload">{}'
    ))
    assert not report.ok
    assert "payload_unclosed" in _codes(report)


@pytest.mark.parametrize("marker", ["{{ title }}", "{% if title %}", "{" + "# comment #}"])
def test_unrendered_jinja_fails(tmp_path: Path, marker: str) -> None:
    report = check_bundled_html(_write_html(tmp_path, f"<h1>{marker}</h1>"))
    assert not report.ok
    assert _codes(report) == {"jinja_unrendered"}


def test_unrendered_jinja_in_attribute_fails(tmp_path: Path) -> None:
    report = check_bundled_html(_write_html(tmp_path, '<div class="{{ kind }}">正文</div>'))
    assert not report.ok
    assert _codes(report) == {"jinja_unrendered"}


def test_math_latex_double_braces_do_not_trigger_jinja_error(tmp_path: Path) -> None:
    html_text = (
        '<span class="math-inline" data-latex="Y_{{opt}} = 1">\\(Y_{{opt}} = 1\\)</span>'
        '<div class="math-block" data-latex="\\frac{{a}}{{b}}">\\[\\frac{{a}}{{b}}\\]</div>'
    )
    report = check_bundled_html(_write_html(tmp_path, html_text))
    assert report.ok, report


def test_missing_source_files_fail(tmp_path: Path) -> None:
    assert _codes(check_markdown_sources(tmp_path / "missing.md")) == {"markdown_unreadable"}
    assert _codes(check_bundled_html(tmp_path / "missing.html")) == {"html_unreadable"}


def test_format_report_includes_issue_and_location() -> None:
    issue = CheckIssue("error", "sample", "示例问题", "report.md", 7)
    text = format_report(CheckReport(False, [issue], {"headings": 1}))
    assert "质检未通过" in text
    assert "[error] sample" in text
    assert "report.md:7" in text
    assert "示例问题" in text
    assert format_report(CheckReport(True, [], {})).startswith("质检通过")
