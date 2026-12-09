"""C2 16:9 组会演示引擎单元测试。"""

from __future__ import annotations

import json
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from tools.report_builder.obsidian_md import parse_slides_markdown

PKG_DIR = Path(__file__).resolve().parent


def test_slides_css_forbids_transform_scale_and_keeps_print_16_9():
    css = (PKG_DIR / "static" / "slides.css").read_text(encoding="utf-8")
    assert "transform: scale" not in css
    assert "transform:scale" not in css
    assert "aspect-ratio: 16 / 9" in css
    assert "size: 16in 9in" in css
    assert "@media print" in css


def test_slides_runtime_calls_report_charts_resize():
    js = (PKG_DIR / "static" / "slides_runtime.js").read_text(encoding="utf-8")
    assert "window.ReportCharts.resizeIn" in js
    assert "is-overview" in js
    assert "notes-drawer" in js


def test_slides_template_renders_cover_and_contract_dom(tmp_path: Path):
    png = tmp_path / "demo.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n")
    sidecar = tmp_path / "demo.plotly.json"
    sidecar.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "engine": "plotly",
                "title": "Demo",
                "plotly": {"data": [{"x": [1, 2], "y": [2, 3]}], "layout": {}},
            }
        ),
        encoding="utf-8",
    )

    deck = parse_slides_markdown(
        "---\n"
        "title: 2026-12-16 组会汇报\n"
        "author: 刘洪辰\n"
        "date: 2026-12-16\n"
        "---\n\n"
        "## 核心实验结论\n\n"
        "::: cols 40 60\n"
        "::: left\n"
        "- ==最优点== 达 220 mV。\n"
        "::: right\n"
        f"![演示图]({png.as_posix()})\n"
        ":::\n\n"
        "::: notes\n"
        "备注内容\n"
        ":::\n",
        base_dir=tmp_path,
    )

    env = Environment(loader=FileSystemLoader(str(PKG_DIR / "templates")))
    template = env.get_template("slides.html.j2")
    html_out = template.render(
        bundle=True,
        title=deck.title,
        short_title="周报",
        subtitle="",
        author="刘洪辰",
        institute="中国科学技术大学",
        date="2026-12-16",
        show_cover=True,
        slides=deck.slides,
        total_slides=len(deck.slides) + 1,
        katex_css="",
        theme_css="",
        slides_css=(PKG_DIR / "static" / "slides.css").read_text(encoding="utf-8"),
        plotly_js="",
        katex_js="",
        chart_runtime_js="",
        slides_runtime_js=(PKG_DIR / "static" / "slides_runtime.js").read_text(encoding="utf-8"),
        watch_reload=False,
    )

    assert 'class="slide slide-cover is-active"' in html_out
    assert "2026-12-16 组会汇报" in html_out
    assert 'data-chart-id="chart-001"' in html_out
    assert '<aside class="slide-notes">' in html_out
    assert "2 / 2" in html_out
