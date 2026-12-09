"""工作总结 HTML 总装构建器（对接 C1/C2 及 T2/T3 静态资产）。"""

from __future__ import annotations

import base64
import mimetypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from jinja2 import Environment, FileSystemLoader

from tools.report_builder.obsidian_md import (
    AssetRef,
    ChartRef,
    draft_slides_from_report,
    parse_report_markdown,
    parse_slides_markdown,
)

PKG_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = PKG_DIR / "templates"
STATIC_DIR = PKG_DIR / "static"

_FALLBACK_THEME_CSS = """
:root {
  --accent-primary: #004C97;
  --accent-focus: #B5382A;
  --ink-dark: #1E242B;
  --border-subtle: #DCE4EE;
}
.hi { color: var(--accent-primary); font-weight: 700; }
.key { color: var(--accent-focus); font-weight: 700; }
""".strip()

_FALLBACK_REPORT_CSS = """
* { box-sizing: border-box; }
body {
  margin: 0;
  color: var(--ink-dark, #1E242B);
  background: #F6F8FB;
  font-family: "Segoe UI", "Microsoft YaHei", "PingFang SC", sans-serif;
  line-height: 1.65;
}
.report-layout { display: flex; min-height: 100vh; }
.report-sidebar {
  width: 280px;
  flex: 0 0 280px;
  position: sticky;
  top: 0;
  height: 100vh;
  overflow-y: auto;
  background: #FFFFFF;
  border-right: 1px solid var(--border-subtle, #DCE4EE);
  padding: 20px 16px;
}
.sidebar-title { font-size: 16px; font-weight: 700; color: var(--accent-primary, #004C97); }
.sidebar-meta { margin-top: 6px; font-size: 12px; color: #52606D; display: flex; gap: 10px; }
.sidebar-actions { margin: 14px 0; display: flex; gap: 8px; flex-wrap: wrap; }
.toolbar-btn {
  padding: 5px 10px; font-size: 12px; border: 1px solid #CBD5E1;
  border-radius: 4px; background: #F8FAFC; cursor: pointer;
}
.toc-list { list-style: none; padding: 0; margin: 8px 0 0; }
.toc-item a { display: block; padding: 4px 6px; color: #334E68; text-decoration: none; font-size: 13px; border-radius: 4px; }
.toc-item a:hover { background: #EEF4FB; color: var(--accent-primary, #004C97); }
.toc-level-3 { padding-left: 14px; font-size: 12px; }
.report-main { flex: 1 1 auto; min-width: 0; padding: 28px 32px; }
.report-article {
  max-width: 1000px; margin: 0 auto; background: #FFFFFF;
  padding: 32px 40px; border-radius: 8px; border: 1px solid var(--border-subtle, #DCE4EE);
}
.report-article h1, .report-article h2 { color: var(--accent-primary, #004C97); }
.report-article table { width: 100%; border-collapse: collapse; margin: 16px 0; font-size: 14px; }
.report-article th { border-top: 2px solid #1E242B; border-bottom: 1.5px solid #1E242B; padding: 8px; text-align: left; }
.report-article td { border-bottom: 1px solid #DCE4EE; padding: 7px 8px; }
details.callout { margin: 12px 0; border: 1px solid #D9E2EC; border-left: 4px solid var(--accent-primary, #004C97); border-radius: 4px; padding: 8px 12px; background: #F8FBFF; }
details.callout summary { cursor: pointer; font-weight: 600; color: var(--accent-primary, #004C97); }
.chart-card, .static-figure { margin: 18px 0; border: 1px solid #DCE4EE; border-radius: 6px; padding: 10px 12px; background: #FFFFFF; }
.chart-toolbar { display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; gap: 8px; }
.chart-badge { font-size: 11px; font-weight: 700; color: var(--accent-primary, #004C97); }
.chart-actions { display: flex; gap: 6px; flex-wrap: wrap; }
.chart-actions button { font-size: 12px; padding: 3px 8px; border: 1px solid #CBD5E1; border-radius: 4px; background: #F8FAFC; cursor: pointer; }
.chart-stage { width: 100%; min-height: 360px; }
.static-figure img, .chart-static-view img { max-width: 100%; height: auto; display: block; margin: 0 auto; }
figcaption { margin-top: 8px; font-size: 13px; color: #52606D; text-align: center; }
@media (max-width: 900px) { .report-layout { flex-direction: column; } .report-sidebar { width: 100%; height: auto; position: static; } }
@media print { .report-sidebar, .chart-toolbar { display: none !important; } .report-article { border: none; padding: 0; } }
""".strip()

_FALLBACK_CHART_RUNTIME_JS = """
(function () {
  "use strict";
  function parsePayload(card) {
    var script = card.querySelector("script.chart-payload");
    if (!script) return null;
    try { return JSON.parse(script.textContent || "{}"); } catch (e) { return null; }
  }
  function renderCard(card) {
    var stage = card.querySelector(".chart-stage");
    var payload = parsePayload(card);
    if (!stage || !payload) return;
    var spec = payload.plotly || payload;
    if (window.Plotly && spec && Array.isArray(spec.data)) {
      var layout = Object.assign({ autosize: true }, spec.layout || {});
      var config = Object.assign({ responsive: true, displaylogo: false }, spec.config || {});
      window.Plotly.newPlot(stage, spec.data, layout, config);
    }
    if (!card.dataset.rbBound) {
      card.dataset.rbBound = "1";
      card.addEventListener("click", function (ev) {
        var btn = ev.target && ev.target.closest ? ev.target.closest("button[data-action]") : null;
        if (!btn) return;
        var action = btn.getAttribute("data-action");
        if (action === "reset" && window.Plotly) {
          window.Plotly.relayout(stage, { "xaxis.autorange": true, "yaxis.autorange": true });
        } else if (action === "toggle-static") {
          var sv = card.querySelector(".chart-static-view");
          if (sv) {
            var showStatic = sv.hasAttribute("hidden");
            sv.hidden = !showStatic;
            stage.hidden = showStatic;
            if (!showStatic && window.Plotly) window.Plotly.Plots.resize(stage);
          }
        } else if (action === "fullscreen") {
          card.classList.toggle("is-fullscreen");
          if (window.Plotly) window.Plotly.Plots.resize(stage);
        } else if (action === "download-svg" && window.Plotly) {
          window.Plotly.downloadImage(stage, { format: "svg", filename: stage.id || "chart" });
        }
      });
    }
  }
  function resizeIn(container) {
    var root = container || document;
    root.querySelectorAll(".chart-stage").forEach(function (stage) {
      if (window.Plotly && stage.data) {
        try { window.Plotly.Plots.resize(stage); } catch (e) {}
      }
    });
  }
  function initAll(root) {
    var scope = root || document;
    scope.querySelectorAll(".chart-card").forEach(renderCard);
    if (typeof ResizeObserver !== "undefined") {
      var ro = new ResizeObserver(function (entries) {
        entries.forEach(function (entry) {
          if (window.Plotly && entry.target && entry.target.data) {
            try { window.Plotly.Plots.resize(entry.target); } catch (e) {}
          }
        });
      });
      scope.querySelectorAll(".chart-stage").forEach(function (el) { ro.observe(el); });
    }
  }
  window.ReportCharts = { initAll: initAll, resizeIn: resizeIn };
})();
""".strip()


@dataclass
class BuildResult:
    """单次构建结果与统计信息。"""

    mode: Literal["report", "slides"]
    source_path: Path
    output_path: Path
    bundle: bool
    charts: list[ChartRef] = field(default_factory=list)
    assets: list[AssetRef] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _try_import_assets():
    try:
        from tools.report_builder import assets as rb_assets

        return rb_assets
    except ImportError:
        return None


def _inline_image_fallback(path: Path) -> str:
    mime, _ = mimetypes.guess_type(path.name)
    mime = mime or "application/octet-stream"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


_BUNDLE_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".svg", ".webp"}


def _make_asset_resolver(*, bundle: bool):
    rb_assets = _try_import_assets()

    def _resolve(path: Path) -> str:
        ext = path.suffix.lower()
        if bundle:
            if path.is_file() and ext in _BUNDLE_IMAGE_EXTS:
                if rb_assets is not None:
                    return rb_assets.resolve_asset_href(
                        path,
                        mode="bundle",
                        mount_prefix="/_local",
                    )
                return _inline_image_fallback(path)
            if path.is_file() and ext == ".gif":
                return _inline_image_fallback(path)
            return path.as_uri() if path.is_absolute() else path.as_posix()

        if rb_assets is not None and path.is_file():
            return rb_assets.resolve_asset_href(
                path,
                mode="serve",
                mount_prefix="/_local",
            )
        return f"/_local?path={quote(str(path), safe='')}"

    return _resolve


def _load_runtime_assets(*, bundle: bool, need_plotly: bool) -> tuple[dict[str, str], list[str]]:
    """按 bundle/serve 模式收集 CSS/JS 资产，并对尚未合入的 T2/T3 提供优雅降级。"""
    warnings: list[str] = []
    rb_assets = _try_import_assets()

    plotly_js = ""
    if need_plotly:
        if rb_assets is not None:
            plotly_js = rb_assets.get_plotly_js()
        else:
            try:
                import plotly.offline

                plotly_js = plotly.offline.get_plotlyjs()
            except Exception as exc:
                warnings.append(f"加载 plotly.js 失败：{exc}")

    katex_css = ""
    katex_js = ""
    has_katex = False
    if rb_assets is not None:
        try:
            katex_bundle = rb_assets.get_katex_assets(bundle=bundle)
            katex_css = katex_bundle.get("css", "")
            katex_js = katex_bundle.get("js", "")
            has_katex = bool(katex_css and katex_js)
        except Exception as exc:
            warnings.append(f"加载离线 KaTeX 失败：{exc}")
    else:
        warnings.append("assets.py（T2）尚未合入，当前构建暂未注入离线 KaTeX，公式保留原始 TeX 文本。")

    def _read_static(name: str, fallback: str) -> str:
        candidate = STATIC_DIR / name
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8")
        return fallback

    theme_css = _read_static("theme_ustc.css", _FALLBACK_THEME_CSS)
    report_css = _read_static("report.css", _FALLBACK_REPORT_CSS)
    chart_runtime_js = _read_static("chart_runtime.js", _FALLBACK_CHART_RUNTIME_JS)
    slides_css = _read_static("slides.css", "")
    slides_runtime_js = _read_static("slides_runtime.js", "")

    data: dict[str, str] = {
        "plotly_js": plotly_js if bundle else "",
        "plotly_js_href": "/_plotly/plotly.min.js" if (not bundle and need_plotly) else "",
        "katex_css": katex_css if bundle else "",
        "katex_js": katex_js if bundle else "",
        "katex_css_href": "/_katex/katex.min.css" if (not bundle and has_katex) else "",
        "katex_js_href": "/_katex/katex.min.js" if (not bundle and has_katex) else "",
        "theme_css": theme_css if bundle else "",
        "report_css": report_css if bundle else "",
        "slides_css": slides_css if bundle else "",
        "chart_runtime_js": chart_runtime_js if bundle else "",
        "slides_runtime_js": slides_runtime_js if bundle else "",
        "theme_css_href": "/_static/theme_ustc.css" if not bundle else "",
        "report_css_href": "/_static/report.css" if not bundle else "",
        "slides_css_href": "/_static/slides.css" if not bundle else "",
        "chart_runtime_href": "/_static/chart_runtime.js" if (not bundle and need_plotly) else "",
        "slides_runtime_href": "/_static/slides_runtime.js" if not bundle else "",
        "live_editor_css_href": "/_static/live_editor.css" if not bundle else "",
        "live_editor_js_href": "/_static/live_editor.js" if not bundle else "",
    }
    return data, warnings


def _jinja_env() -> Environment:
    return Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)), autoescape=False)


def build_report(
    md_path: Path | str,
    output_path: Path | str | None = None,
    *,
    bundle: bool = False,
    watch_reload: bool = False,
    editable: bool = False,
) -> BuildResult:
    """将周报 `main.md` 构建为交互式阅读版 HTML。"""
    source = Path(md_path).resolve()
    out = Path(output_path).resolve() if output_path else (source.parent / "build" / "report.html")
    resolver = _make_asset_resolver(bundle=bundle)
    use_editable = bool(editable and not bundle)
    doc = parse_report_markdown(
        source.read_bytes().decode("utf-8"),
        base_dir=source.parent,
        asset_href_resolver=resolver,
        editable=use_editable,
    )
    need_plotly = any(c.engine == "plotly" for c in doc.charts)
    assets_ctx, asset_warnings = _load_runtime_assets(bundle=bundle, need_plotly=need_plotly)

    template = _jinja_env().get_template("report.html.j2")
    rendered = template.render(
        bundle=bundle,
        watch_reload=watch_reload,
        editable=use_editable,
        title=doc.title,
        author=str(doc.meta.get("author") or ""),
        date=str(doc.meta.get("date") or ""),
        toc=doc.toc,
        content_html=doc.html,
        **assets_ctx,
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(rendered, encoding="utf-8")

    return BuildResult(
        mode="report",
        source_path=source,
        output_path=out,
        bundle=bundle,
        charts=doc.charts,
        assets=doc.assets,
        warnings=[*doc.warnings, *asset_warnings],
    )


def build_slides(
    md_path: Path | str,
    output_path: Path | str | None = None,
    *,
    bundle: bool = False,
    watch_reload: bool = False,
    editable: bool = False,
) -> BuildResult:
    """将组会演示 `slides.md`（或含 `---` 分页的短文）构建为 16:9 HTML。"""
    source = Path(md_path).resolve()
    out = Path(output_path).resolve() if output_path else (source.parent / "build" / "slides.html")
    resolver = _make_asset_resolver(bundle=bundle)
    use_editable = bool(editable and not bundle)
    deck = parse_slides_markdown(
        source.read_bytes().decode("utf-8"),
        base_dir=source.parent,
        asset_href_resolver=resolver,
        editable=use_editable,
    )
    need_plotly = any(c.engine == "plotly" for c in deck.charts)
    assets_ctx, asset_warnings = _load_runtime_assets(bundle=bundle, need_plotly=need_plotly)

    show_cover = not bool(deck.meta.get("no_cover", False)) and not (
        deck.slides and deck.slides[0].is_cover
    )
    total_slides = len(deck.slides) + (1 if show_cover else 0)

    template = _jinja_env().get_template("slides.html.j2")
    rendered = template.render(
        bundle=bundle,
        watch_reload=watch_reload,
        editable=use_editable,
        title=deck.title,
        short_title=str(deck.meta.get("short_title") or ""),
        subtitle=str(deck.meta.get("subtitle") or ""),
        author=str(deck.meta.get("author") or "刘洪辰"),
        institute=str(deck.meta.get("institute") or "中国科学技术大学"),
        date=str(deck.meta.get("date") or ""),
        show_cover=show_cover,
        slides=deck.slides,
        total_slides=total_slides,
        **assets_ctx,
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(rendered, encoding="utf-8")

    return BuildResult(
        mode="slides",
        source_path=source,
        output_path=out,
        bundle=bundle,
        charts=deck.charts,
        assets=deck.assets,
        warnings=[*deck.warnings, *asset_warnings],
    )


def draft_slides(
    md_path: Path | str,
    output_path: Path | str | None = None,
    *,
    overwrite: bool = False,
) -> Path:
    """从 `main.md` 自动生成 `slides.md` 骨架文件。"""
    source = Path(md_path).resolve()
    out = Path(output_path).resolve() if output_path else (source.parent / "slides.md")
    if out.exists() and not overwrite:
        raise FileExistsError(f"目标文件已存在（如需覆盖请加 --overwrite）：{out}")
    draft = draft_slides_from_report(source)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(draft, encoding="utf-8")
    return out


def infer_mode(md_path: Path, explicit_mode: Literal["auto", "report", "slides"] = "auto") -> Literal["report", "slides"]:
    """根据参数或文件名/Frontmatter 自动推断构建模式。"""
    if explicit_mode in ("report", "slides"):
        return explicit_mode
    if md_path.stem.lower().startswith("slides"):
        return "slides"
    return "report"
