"""支持 Windows 路径、标题锚点与 Sidecar 交互图升级的 HTML 渲染器。"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote

import mistune

from .models import AssetHrefResolver, AssetRef, ChartRef, TocItem
from .plugins import _build_inline_plugins
from .protection import _ProtectionVault

_STATIC_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".svg", ".webp", ".gif"}
_INTERACTIVE_SUFFIXES: tuple[tuple[str, Literal["plotly", "echarts"]], ...] = (
    (".plotly.json", "plotly"), (".echarts.json", "echarts"),
)
_DRIVE_PATH_RE = re.compile(r"^[A-Za-z]:[/\\]")
_UNSAFE_SCHEME_RE = re.compile(r"^\s*(?:javascript|vbscript)\s*:", re.IGNORECASE)


class _ObsidianHTMLRenderer(mistune.HTMLRenderer):
    """支持 Windows 本地路径、标题锚点与 Sidecar 自动升级的 HTML 渲染器。"""

    def __init__(
        self,
        *,
        base_dir: Path,
        vault: _ProtectionVault,
        anchor_map: dict[str, str],
        toc: list[TocItem],
        charts: list[ChartRef],
        assets: list[AssetRef],
        warnings: list[str],
        asset_href_resolver: AssetHrefResolver | None = None,
    ) -> None:
        super().__init__(escape=False)
        self.base_dir = base_dir
        self.vault = vault
        self.anchor_map = anchor_map
        self.toc = toc
        self.charts = charts
        self.assets = assets
        self.warnings = warnings
        self.asset_href_resolver = asset_href_resolver
        self._heading_cursor = 0
        self._heading_anchors: list[tuple[int, str, str]] = []

    def set_precomputed_headings(self, items: list[tuple[int, str, str]]) -> None:
        self._heading_cursor = 0
        self._heading_anchors = items

    def sanitize_url(self, url: str) -> str:
        stripped = url.strip()
        if _UNSAFE_SCHEME_RE.match(stripped):
            return "#harmful-link"
        if _DRIVE_PATH_RE.match(unquote(stripped)):
            return stripped
        return super().sanitize_url(url)

    def heading(self, text: str, level: int, **attrs: Any) -> str:
        anchor_id = attrs.get("id")
        if not anchor_id and self._heading_cursor < len(self._heading_anchors):
            expected_level, _raw_title, assigned = self._heading_anchors[self._heading_cursor]
            if expected_level == level:
                anchor_id = assigned
                self._heading_cursor += 1
        rendered_attrs = self.render_attrs({"id": anchor_id}) if anchor_id else ""
        return f"<h{level}{rendered_attrs}>{text}</h{level}>\n"

    def link(self, text: str, url: str, title: str | None = None) -> str:
        clean_url = unquote(url.strip())
        href = self.sanitize_url(url)
        if not _is_remote_or_anchor(clean_url):
            resolved = _resolve_local_path(clean_url, self.base_dir)
            exists = resolved.exists()
            self.assets.append(AssetRef(kind="link", path=resolved, exists=exists))
            if self.asset_href_resolver is not None and exists:
                href = self.escape_attribute(self.asset_href_resolver(resolved))
        attrs: dict[str, Any] = {"href": href}
        if title:
            attrs["title"] = title
        return "<a" + self.render_attrs(attrs) + ">" + text + "</a>"

    def image(self, text: str, url: str, title: str | None = None) -> str:
        alt = mistune.util.striptags(self.vault.restore_inline_text(text)).strip()
        clean_url = unquote(url.strip())
        if clean_url.startswith(("http://", "https://", "data:")):
            attrs: dict[str, Any] = {"src": self.sanitize_url(url), "alt": alt}
            if title:
                attrs["title"] = title
            cap = f"<figcaption>{html.escape(alt)}</figcaption>" if alt else ""
            return f'<figure class="static-figure"><img{self.render_attrs(attrs)} />{cap}</figure>'

        resolved = _resolve_local_path(clean_url, self.base_dir)
        # 情况 1：Markdown 直接引用交互图 JSON
        direct_engine = _detect_interactive_engine(resolved)
        if direct_engine is not None:
            return self._render_chart_card(
                json_path=resolved,
                engine=direct_engine,
                static_path=None,
                alt=alt,
            )

        # 情况 2：静态图路径，优先探测同名 Sidecar 交互图 JSON
        exists = resolved.exists()
        self.assets.append(AssetRef(kind="image", path=resolved, exists=exists))
        if resolved.suffix.lower() in _STATIC_IMAGE_EXTS:
            sidecar = _discover_sidecar(resolved)
            if sidecar is not None:
                json_path, engine = sidecar
                return self._render_chart_card(
                    json_path=json_path,
                    engine=engine,
                    static_path=resolved if exists else None,
                    alt=alt,
                )

        if not exists:
            self.warnings.append(f"图片不存在：{resolved}")
        src = (
            self.asset_href_resolver(resolved)
            if (self.asset_href_resolver is not None and exists)
            else self.sanitize_url(url)
        )
        attrs = {"src": src, "alt": alt}
        if title:
            attrs["title"] = title
        cap = f"<figcaption>{html.escape(alt)}</figcaption>" if alt else ""
        return f'<figure class="static-figure"><img{self.render_attrs(attrs)} />{cap}</figure>'

    def _render_chart_card(
        self,
        *,
        json_path: Path,
        engine: Literal["plotly", "echarts"],
        static_path: Path | None,
        alt: str,
    ) -> str:
        if not json_path.exists():
            self.warnings.append(f"交互图 JSON 不存在：{json_path}")
            return (
                '<figure class="static-figure missing-figure">'
                f"<figcaption>{html.escape(alt or json_path.name)}（缺失交互图：{html.escape(str(json_path))}）</figcaption>"
                "</figure>"
            )

        try:
            raw_text = json_path.read_text(encoding="utf-8")
            payload = json.loads(raw_text)
        except Exception as exc:
            self.warnings.append(f"交互图 JSON 解析失败（{json_path}）：{exc}")
            if static_path is not None and static_path.exists():
                src = (
                    self.asset_href_resolver(static_path)
                    if self.asset_href_resolver is not None
                    else static_path.as_posix()
                )
                cap = f"<figcaption>{html.escape(alt)}</figcaption>" if alt else ""
                return f'<figure class="static-figure"><img{self.render_attrs({"src": src, "alt": alt})} />{cap}</figure>'
            return f'<figure class="static-figure"><figcaption>{html.escape(alt)}</figcaption></figure>'

        detected_engine: Literal["plotly", "echarts"] = engine
        if isinstance(payload, dict) and payload.get("engine") in ("plotly", "echarts"):
            detected_engine = payload["engine"]

        chart_index = len(self.charts) + 1
        chart_id = f"chart-{chart_index:03d}"
        chart_title = (
            str(payload.get("title") or alt or json_path.stem)
            if isinstance(payload, dict)
            else (alt or json_path.stem)
        )
        header_title = str(payload.get("title") or "").strip() if isinstance(payload, dict) else ""
        header_subtitle = str(payload.get("subtitle") or "").strip() if isinstance(payload, dict) else ""
        header_parts: list[str] = []
        if header_title:
            header_parts.append(f'<div class="chart-title">{html.escape(header_title)}</div>')
        if header_subtitle:
            header_parts.append(f'<p class="chart-subtitle">{html.escape(header_subtitle)}</p>')
        header_html = f'<div class="chart-header">{"".join(header_parts)}</div>' if header_parts else ""
        self.charts.append(
            ChartRef(
                chart_id=chart_id,
                engine=detected_engine,
                json_path=json_path,
                static_path=static_path,
                title=chart_title,
            )
        )

        has_static = static_path is not None and static_path.exists()
        if has_static and static_path is not None:
            static_src = (
                self.asset_href_resolver(static_path)
                if self.asset_href_resolver is not None
                else static_path.as_posix()
            )
            static_html = (
                '<div class="chart-static-view" hidden>'
                f'<img{self.render_attrs({"src": static_src, "alt": alt or chart_title})} />'
                "</div>"
            )
        else:
            static_html = ""

        safe_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
        caption_html = f"<figcaption>{html.escape(alt)}</figcaption>" if alt else "<figcaption></figcaption>"
        return (
            f'<figure class="chart-card" data-chart-id="{chart_id}" '
            f'data-chart-engine="{detected_engine}" '
            f'data-has-static="{"true" if has_static else "false"}">'
            f"{header_html}"
            f'<div class="chart-stage" id="{chart_id}"></div>'
            f"{static_html}"
            f'<script type="application/json" class="chart-payload" data-for="{chart_id}">{safe_json}</script>'
            f"{caption_html}"
            "</figure>"
        )


def _is_remote_or_anchor(url: str) -> bool:
    return url.startswith(("#", "http://", "https://", "mailto:", "data:"))


def _resolve_local_path(raw: str, base_dir: Path) -> Path:
    path = Path(raw)
    if path.is_absolute() or _DRIVE_PATH_RE.match(raw):
        return path
    return (base_dir / path).resolve()


def _detect_interactive_engine(path: Path) -> Literal["plotly", "echarts"] | None:
    lower = path.name.lower()
    for suffix, engine in _INTERACTIVE_SUFFIXES:
        if lower.endswith(suffix):
            return engine
    return None


def _discover_sidecar(static_path: Path) -> tuple[Path, Literal["plotly", "echarts"]] | None:
    for suffix, engine in _INTERACTIVE_SUFFIXES:
        candidate = static_path.with_suffix(suffix)
        if candidate.is_file():
            return candidate, engine
    return None


def _create_markdown_engine(
    *,
    base_dir: Path,
    vault: _ProtectionVault,
    anchor_map: dict[str, str],
    toc: list[TocItem],
    charts: list[ChartRef],
    assets: list[AssetRef],
    warnings: list[str],
    asset_href_resolver: AssetHrefResolver | None,
) -> tuple[mistune.Markdown, _ObsidianHTMLRenderer]:
    renderer = _ObsidianHTMLRenderer(
        base_dir=base_dir,
        vault=vault,
        anchor_map=anchor_map,
        toc=toc,
        charts=charts,
        assets=assets,
        warnings=warnings,
        asset_href_resolver=asset_href_resolver,
    )
    plugins = _build_inline_plugins(anchor_map, warnings)
    md = mistune.create_markdown(renderer=renderer, plugins=plugins)
    return md, renderer
