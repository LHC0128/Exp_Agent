"""obsidian_md.py 单元测试与真实周报只读冒烟测试。"""

from __future__ import annotations

import json
from pathlib import Path

from tools.report_builder.obsidian_md import (
    draft_slides_from_report,
    parse_report_markdown,
    parse_slides_markdown,
)


def _write_png_and_sidecar(directory: Path, stem: str, title: str = "Demo Chart") -> tuple[Path, Path]:
    png = directory / f"{stem}.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n")
    sidecar = directory / f"{stem}.plotly.json"
    payload = {
        "schema_version": 1,
        "engine": "plotly",
        "title": title,
        "plotly": {
            "data": [{"x": [1, 2], "y": [3, 4], "type": "scatter"}],
            "layout": {"title": {"text": title}},
            "config": {"responsive": True, "displaylogo": False},
        },
    }
    sidecar.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return png, sidecar


def test_math_and_code_protection(tmp_path: Path):
    md = (
        "# 数学与代码\n\n"
        "行内公式 $s_f \\approx 0.54$，价格 \\$100 和 $100 与 $200 不应误判。\n\n"
        "行内代码 `$x_1 + y_2$` 保持原样。\n\n"
        "```python\n"
        "val = '$not_math_1$'\n"
        "```\n\n"
        "$$\n"
        "Z(\\varphi) = X_0 + i Y_0\n"
        "$$\n"
    )
    doc = parse_report_markdown(md, base_dir=tmp_path)
    assert 'class="math-inline"' in doc.html
    assert r'data-latex="s_f \approx 0.54"' in doc.html
    assert 'class="math-block"' in doc.html
    assert r'data-latex="Z(\varphi) = X_0 + i Y_0"' in doc.html
    assert "<code>$x_1 + y_2$</code>" in doc.html
    assert "$not_math_1$" in doc.html
    assert not doc.warnings


def test_wiki_links_callouts_highlights_and_paths(tmp_path: Path):
    target_dir = tmp_path / "with space"
    target_dir.mkdir()
    doc_file = target_dir / "record.md"
    doc_file.write_text("# ok", encoding="utf-8")
    png_path = target_dir / "fig 1.png"
    png_path.write_bytes(b"\x89PNG\r\n\x1a\n")

    md = (
        "# 标题\n\n"
        "## 目录\n\n"
        "- [[#一、Mx 的圆形相图与 π 脉冲|Mx 与 π 脉冲]]\n\n"
        "## 一、Mx 的圆形相图与 π 脉冲\n\n"
        "这是 ==主蓝重点== 与 !!暗红关键结论!!。\n\n"
        f"![静态图](<{png_path.as_posix()}>)\n\n"
        "图 1：静态图说明文字。\n\n"
        "> [!note]- 图 1 逐图细节\n"
        "> （a）第一行；公式 $k_0 = 1.2$。\n"
        f"> 详见 [记录](<{doc_file.as_posix()}>)。\n"
    )
    doc = parse_report_markdown(md, base_dir=tmp_path)
    assert len(doc.toc) == 1
    assert doc.toc[0].title == "一、Mx 的圆形相图与 π 脉冲"
    assert f'href="#{doc.toc[0].anchor}"' in doc.html
    assert '<span class="hi">主蓝重点</span>' in doc.html
    assert '<span class="key">暗红关键结论</span>' in doc.html
    assert '<details class="callout callout-note" data-callout="note">' in doc.html
    assert 'open>' not in doc.html.split('<details class="callout callout-note"', 1)[1].split(">", 1)[0]
    assert "<figcaption>图 1：静态图说明文字。</figcaption>" in doc.html
    assert "<p><figure" not in doc.html
    assert not doc.warnings


def test_sidecar_auto_upgrade_and_direct_plotly_json(tmp_path: Path):
    png, sidecar = _write_png_and_sidecar(tmp_path, "y_opt", title="Optimal Y")
    payload = json.loads(sidecar.read_text(encoding="utf-8"))
    payload["subtitle"] = "结论副标题说明"
    sidecar.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    direct_json = tmp_path / "direct_curve.plotly.json"
    direct_json.write_text(
        json.dumps({"data": [{"x": [0, 1], "y": [1, 2]}], "layout": {}}),
        encoding="utf-8",
    )

    md = (
        "# Sidecar 测试\n\n"
        f"![最优 Y 偏置](<{png.as_posix()}>)\n\n"
        "图 1：Sidecar 升级图注。\n\n"
        f"![直连交互图](<{direct_json.as_posix()}>)\n"
    )
    doc = parse_report_markdown(
        md,
        base_dir=tmp_path,
        asset_href_resolver=lambda p: f"/served/{p.name}",
    )
    assert len(doc.charts) == 2
    assert doc.charts[0].chart_id == "chart-001"
    assert doc.charts[0].static_path == png
    assert doc.charts[1].chart_id == "chart-002"
    assert doc.charts[1].static_path is None

    assert 'data-chart-id="chart-001"' in doc.html
    assert 'data-has-static="true"' in doc.html
    assert 'src="/served/y_opt.png"' in doc.html
    assert '<div class="chart-header">' in doc.html
    assert '<div class="chart-title">Optimal Y</div>' in doc.html
    assert '<p class="chart-subtitle">结论副标题说明</p>' in doc.html
    assert "<figcaption>图 1：Sidecar 升级图注。</figcaption>" in doc.html
    assert 'data-chart-id="chart-002"' in doc.html
    assert 'data-has-static="false"' in doc.html
    assert "chart-toolbar" not in doc.html
    assert "重置视图" not in doc.html
    assert "切换静态图" not in doc.html
    assert not doc.warnings


def test_slides_parsing_and_draft_generation(tmp_path: Path):
    png, _sidecar = _write_png_and_sidecar(tmp_path, "demo_plot", title="Demo Plot")
    main_md = tmp_path / "main.md"
    main_md.write_text(
        "# 2026-12-16 期：测试周报\n\n"
        "## 目录\n\n"
        "- [[#一、射频扫描|射频扫描]]\n\n"
        "## 一、射频扫描\n\n"
        "为检验最优点随幅度变化，实测最低底噪降至 1.94 µrad/√Hz。\n\n"
        f"![最优点曲线]({png.as_posix()})\n\n"
        "图 1：单句图注。\n",
        encoding="utf-8",
    )

    draft = draft_slides_from_report(main_md)
    assert "## 本期内容" in draft
    assert "::: cols 42 58" in draft
    assert "demo_plot.png" in draft

    slides_md = (
        "---\n"
        "title: 测试汇报\n"
        "author: 测试员\n"
        "cover_first: false\n"
        "---\n\n"
        "## 核心结论\n\n"
        "::: cols 40 60\n"
        "::: left\n"
        "- ==最优点== 随幅度上移。\n"
        "- 底噪达 !!1.94!! µrad/√Hz。\n"
        "::: right\n"
        f"![最优点]({png.as_posix()})\n"
        ":::\n\n"
        "::: notes\n"
        "口头强调 $R^2=0.98$。\n"
        ":::\n\n"
        "---\n\n"
        "## 下一步\n\n"
        "- 恢复 TEC 温控。\n"
    )
    deck = parse_slides_markdown(slides_md, base_dir=tmp_path)
    assert deck.title == "测试汇报"
    assert len(deck.slides) == 2
    assert deck.slides[0].title == "核心结论"
    assert 'class="slide-cols"' in deck.slides[0].body_html
    assert '--col-left: 40%; --col-right: 60%;' in deck.slides[0].body_html
    assert 'data-chart-id="chart-001"' in deck.slides[0].body_html
    assert 'class="math-inline"' in deck.slides[0].notes_html
    assert deck.slides[1].title == "下一步"


def test_editable_mode_annotates_blocks_and_captions(tmp_path: Path):
    png, _sidecar = _write_png_and_sidecar(tmp_path, "edit_fig", title="Edit Fig")
    md = (
        "---\n"
        "title: 可编辑测试\n"
        "---\n\n"
        "# 一级标题\n\n"
        "第一段内容。\n\n"
        f"![图标题](<{png.as_posix()}>)\n\n"
        "图 1：原始图注。\n"
    )
    doc_static = parse_report_markdown(md, base_dir=tmp_path, editable=False)
    assert "editable-block" not in doc_static.html
    assert "data-src-start" not in doc_static.html

    doc_edit = parse_report_markdown(md, base_dir=tmp_path, editable=True)
    assert 'data-src-start="5" data-src-end="5" data-block-kind="heading"' in doc_edit.html
    assert 'data-src-start="7" data-src-end="7" data-block-kind="paragraph"' in doc_edit.html
    assert '<figcaption class="editable-block" data-src-start="11" data-src-end="11" data-block-kind="caption">' in doc_edit.html
    assert len(doc_edit.charts) == 1

    slides_md = "---\ntitle: S\n---\n\n## 第一页\n\n- 要点一\n\n---\n\n## 第二页\n\n- 要点二\n"
    deck = parse_slides_markdown(slides_md, base_dir=tmp_path, editable=True)
    assert deck.slides[0].src_start == 5
    assert deck.slides[0].src_end == 7
    assert deck.slides[0].title_line == 5
    assert deck.slides[1].src_start == 11


def test_real_2026_12_16_readonly_smoke():
    real_md = Path("D:/Code/exp_agent/工作总结/2026-12-16/main.md")
    if not real_md.is_file():
        return
    doc = parse_report_markdown(real_md.read_text(encoding="utf-8"), base_dir=real_md.parent)
    assert len(doc.toc) >= 3
    image_refs = [a for a in doc.assets if a.kind == "image"]
    # 真实报告随实验推进会追加图片，这里只锁定两张关键图与引用可解析，不钉死总数。
    assert len(image_refs) >= 2
    assert any("all_intensities" in a.path.name for a in image_refs)
    assert any("optimal_y_vs_rf_amplitude" in a.path.name for a in image_refs)
    assert all(a.exists for a in image_refs)
    assert not doc.warnings
