"""工作总结 HTML 总装构建器（对接 C1/C2 及 T2/T3 静态资产）。"""

from __future__ import annotations

import base64
import mimetypes
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from jinja2 import Environment, FileSystemLoader

from tools.report_builder import provenance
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
  color: var(--ink-dark, #1F2937);
  background: #FFFFFF;
  font-family: "Segoe UI", "Microsoft YaHei", "PingFang SC", sans-serif;
  line-height: 1.75;
}
.report-main { width: 100%; padding: 36px 0 72px; }
.report-header { width: min(100% - 2.5rem, 47rem); margin: 0 auto 2rem; }
.report-content {
  display: grid;
  grid-template-columns:
    [full-start] minmax(1.25rem, 1fr)
    [wide-start] minmax(0, 10.5rem)
    [prose-start] minmax(0, 47rem)
    [prose-end] minmax(0, 10.5rem)
    [wide-end] minmax(1.25rem, 1fr)
    [full-end];
}
.report-content > * { grid-column: prose; min-width: 0; }
.report-content > figure.chart-card,
.report-content > figure.static-figure,
.report-content > .table-scroll,
.report-content > table,
.report-content > [data-block-kind="table"] { grid-column: prose; }
.report-content table { width: 100%; border-collapse: collapse; margin: 16px 0; font-size: 14px; }
.report-content th { border-top: 2px solid #0F172A; border-bottom: 1px solid #0F172A; padding: 8px; text-align: left; }
.report-content td { border-bottom: 1px solid #E2E8F0; padding: 7px 8px; }
details.callout { margin: 14px 0; border: 1px solid #E2E8F0; border-left: 3px solid var(--accent-primary, #004C97); border-radius: 6px; padding: 10px 14px; background: #F8FAFC; }
details.callout summary { cursor: pointer; font-weight: 600; color: var(--accent-primary, #004C97); }
.chart-card, .static-figure { margin: 24px 0; border: 0; padding: 0; background: transparent; }
.chart-stage { width: 100%; min-height: 360px; }
.static-figure img, .chart-static-view img { max-width: 100%; height: auto; display: block; margin: 0 auto; }
figcaption { margin-top: 8px; font-size: 13px; color: #64748B; text-align: left; }
@media print { .chart-toolbar, .reading-progress { display: none !important; } }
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


AssetProfile = Literal["serve", "bundle", "lite"]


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
    profile: AssetProfile = "serve"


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


def _load_runtime_assets(
    *, profile: AssetProfile, need_plotly: bool, output_path: Path
) -> tuple[dict[str, str], list[str], tuple[Path, ...]]:
    """收集运行时资产；lite 仅将 Plotly 写到共享 assets 目录。"""
    warnings: list[str] = []
    extra_files: tuple[Path, ...] = ()
    rb_assets = _try_import_assets()
    inline = profile in {"bundle", "lite"}

    plotly_js = ""
    plotly_js_href = "/_plotly/plotly.min.js" if (profile == "serve" and need_plotly) else ""
    if need_plotly:
        if rb_assets is not None:
            plotly_js = rb_assets.get_plotly_js()
        else:
            try:
                import plotly.offline

                plotly_js = plotly.offline.get_plotlyjs()
            except Exception as exc:
                warnings.append(f"加载 plotly.js 失败：{exc}")
        if profile == "lite" and plotly_js:
            asset_path = output_path.parent / "assets" / "plotly.min.js"
            asset_path.parent.mkdir(parents=True, exist_ok=True)
            handle, temp_name = tempfile.mkstemp(prefix=".plotly-", suffix=".js", dir=asset_path.parent)
            os.close(handle)
            temp_path = Path(temp_name)
            try:
                temp_path.write_text(plotly_js, encoding="utf-8")
                os.replace(temp_path, asset_path)
            finally:
                if temp_path.exists():
                    temp_path.unlink()
            plotly_js = ""
            plotly_js_href = "assets/plotly.min.js"
            extra_files = (asset_path,)

    katex_css = ""
    katex_js = ""
    has_katex = False
    if rb_assets is not None:
        try:
            katex_bundle = rb_assets.get_katex_assets(bundle=inline)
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
        "plotly_js": plotly_js if profile == "bundle" else "",
        "plotly_js_href": plotly_js_href,
        "katex_css": katex_css if inline else "",
        "katex_js": katex_js if inline else "",
        "katex_css_href": "/_katex/katex.min.css" if (not inline and has_katex) else "",
        "katex_js_href": "/_katex/katex.min.js" if (not inline and has_katex) else "",
        "theme_css": theme_css if inline else "",
        "report_css": report_css if inline else "",
        "slides_css": slides_css if inline else "",
        "chart_runtime_js": chart_runtime_js if inline else "",
        "slides_runtime_js": slides_runtime_js if inline else "",
        "theme_css_href": "/_static/theme_ustc.css" if not inline else "",
        "report_css_href": "/_static/report.css" if not inline else "",
        "slides_css_href": "/_static/slides.css" if not inline else "",
        "chart_runtime_href": "/_static/chart_runtime.js" if (not inline and need_plotly) else "",
        "slides_runtime_href": "/_static/slides_runtime.js" if not inline else "",
        "live_editor_css_href": "/_static/live_editor.css" if not inline else "",
        "live_editor_js_href": "/_static/live_editor.js" if not inline else "",
    }
    return data, warnings, extra_files


def _jinja_env() -> Environment:
    return Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)), autoescape=False)


def _default_output(source: Path, mode: Literal["report", "slides"], profile: AssetProfile = "serve") -> Path:
    base = source.parent.parent if source.parent.name == "build" else source.parent
    if profile == "lite":
        return base / "build" / "lite" / f"{mode}.html"
    if source.parent.name == "build":
        return source.parent / f"{mode}.html"
    return source.parent / "build" / f"{mode}.html"


def _resolve_profile(bundle: bool, profile: AssetProfile | None) -> AssetProfile:
    if profile is not None:
        return profile
    return "bundle" if bundle else "serve"


def build_report(
    md_path: Path | str,
    output_path: Path | str | None = None,
    *,
    bundle: bool = False,
    profile: AssetProfile | None = None,
    watch_reload: bool = False,
    editable: bool = False,
) -> BuildResult:
    """将周报 `main.md` 构建为交互式阅读版 HTML。"""
    source = Path(md_path).resolve()
    resolved_profile = _resolve_profile(bundle, profile)
    out = Path(output_path).resolve() if output_path else _default_output(source, "report", resolved_profile)
    resolver = _make_asset_resolver(bundle=resolved_profile != "serve")
    use_editable = bool(editable and resolved_profile == "serve")
    doc = parse_report_markdown(
        source.read_bytes().decode("utf-8"),
        base_dir=source.parent,
        asset_href_resolver=resolver,
        editable=use_editable,
    )
    need_plotly = any(c.engine == "plotly" for c in doc.charts)
    assets_ctx, asset_warnings, extra_files = _load_runtime_assets(
        profile=resolved_profile, need_plotly=need_plotly, output_path=out
    )
    has_leading_h1 = bool(re.search(r"<h1\b", doc.html[:400]))

    template = _jinja_env().get_template("report.html.j2")
    rendered = template.render(
        bundle=resolved_profile != "serve",
        watch_reload=watch_reload,
        editable=use_editable,
        title=doc.title,
        author=str(doc.meta.get("author") or ""),
        date=str(doc.meta.get("date") or ""),
        has_leading_h1=has_leading_h1,
        toc=doc.toc,
        content_html=doc.html,
        **assets_ctx,
    )
    rendered = provenance.inject_manifest(
        rendered, provenance.build_manifest(source, mode="report", extra_files=extra_files)
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(rendered, encoding="utf-8")

    return BuildResult(
        mode="report",
        source_path=source,
        output_path=out,
        bundle=resolved_profile != "serve",
        charts=doc.charts,
        assets=doc.assets,
        warnings=[*doc.warnings, *asset_warnings],
        profile=resolved_profile,
    )


def build_slides(
    md_path: Path | str,
    output_path: Path | str | None = None,
    *,
    bundle: bool = False,
    profile: AssetProfile | None = None,
    watch_reload: bool = False,
    editable: bool = False,
) -> BuildResult:
    """将组会演示 `slides.md`（或含 `---` 分页的短文）构建为 16:9 HTML。"""
    source = Path(md_path).resolve()
    resolved_profile = _resolve_profile(bundle, profile)
    out = Path(output_path).resolve() if output_path else _default_output(source, "slides", resolved_profile)
    resolver = _make_asset_resolver(bundle=resolved_profile != "serve")
    use_editable = bool(editable and resolved_profile == "serve")
    deck = parse_slides_markdown(
        source.read_bytes().decode("utf-8"),
        base_dir=source.parent,
        asset_href_resolver=resolver,
        editable=use_editable,
    )
    need_plotly = any(c.engine == "plotly" for c in deck.charts)
    assets_ctx, asset_warnings, extra_files = _load_runtime_assets(
        profile=resolved_profile, need_plotly=need_plotly, output_path=out
    )

    show_cover = not bool(deck.meta.get("no_cover", False)) and not (
        deck.slides and deck.slides[0].is_cover
    )
    total_slides = len(deck.slides) + (1 if show_cover else 0)

    template = _jinja_env().get_template("slides.html.j2")
    rendered = template.render(
        bundle=resolved_profile != "serve",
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
    rendered = provenance.inject_manifest(
        rendered, provenance.build_manifest(source, mode="slides", extra_files=extra_files)
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(rendered, encoding="utf-8")

    return BuildResult(
        mode="slides",
        source_path=source,
        output_path=out,
        bundle=resolved_profile != "serve",
        charts=deck.charts,
        assets=deck.assets,
        warnings=[*deck.warnings, *asset_warnings],
        profile=resolved_profile,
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


class BuildQualityError(RuntimeError):
    """构建前或构建后质检失败；旧产物保持不变。"""

    def __init__(self, stage: str, report) -> None:
        from tools.report_builder.checker import format_report

        self.stage = stage
        self.report = report
        super().__init__(f"{stage}质检未通过：\n{format_report(report)}")


def build_and_check(
    md_path: Path | str,
    output_path: Path | str | None = None,
    *,
    mode: Literal["auto", "report", "slides"] = "auto",
    bundle: bool = False,
    profile: AssetProfile | None = None,
):
    """先检查来源，再构建临时产物，质检通过后原子替换目标文件。"""
    from tools.report_builder import checker

    source = Path(md_path).resolve()
    resolved_mode = infer_mode(source, mode)
    resolved_profile = _resolve_profile(bundle, profile)
    build_fn = build_slides if resolved_mode == "slides" else build_report
    target = Path(output_path).resolve() if output_path else _default_output(source, resolved_mode, resolved_profile)
    precheck = checker.check_markdown_sources(source)
    if not precheck.ok:
        raise BuildQualityError("构建前", precheck)

    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(prefix=f".{target.stem}-", suffix=".html", dir=target.parent)
    os.close(handle)
    temp_path = Path(temp_name)
    try:
        result = build_fn(source, temp_path, profile=resolved_profile)
        postcheck = checker.check_bundled_html(
            temp_path, require_manifest=True, check_local_assets=resolved_profile == "lite"
        )
        if not postcheck.ok:
            raise BuildQualityError("构建后", postcheck)
        os.replace(temp_path, target)
        result.output_path = target
        return result, precheck, postcheck
    finally:
        if temp_path.exists():
            temp_path.unlink()


def infer_mode(md_path: Path, explicit_mode: Literal["auto", "report", "slides"] = "auto") -> Literal["report", "slides"]:
    """根据参数或文件名/Frontmatter 自动推断构建模式。"""
    if explicit_mode in ("report", "slides"):
        return explicit_mode
    if md_path.stem.lower().startswith("slides"):
        return "slides"
    return "report"
