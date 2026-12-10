"""Obsidian 解析结果的数据模型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal

AssetHrefResolver = Callable[[Path], str]


@dataclass(frozen=True)
class TocItem:
    """文档目录节点。"""

    level: int
    title: str
    anchor: str


@dataclass(frozen=True)
class ChartRef:
    """文档中挂载的交互图引用信息。"""

    chart_id: str
    engine: Literal["plotly", "echarts"]
    json_path: Path
    static_path: Path | None
    title: str


@dataclass(frozen=True)
class AssetRef:
    """文档引用的本地静态资源（图片或外部本地文件）。"""

    kind: Literal["image", "link"]
    path: Path
    exists: bool


@dataclass
class ParsedDocument:
    """周报长文解析结果。"""

    meta: dict[str, Any]
    title: str
    toc: list[TocItem]
    html: str
    charts: list[ChartRef] = field(default_factory=list)
    assets: list[AssetRef] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class SlideItem:
    """单页幻灯片解析结果。"""

    index: int
    title: str
    body_html: str
    notes_html: str = ""
    is_cover: bool = False
    src_start: int | None = None
    src_end: int | None = None
    title_line: int | None = None


@dataclass
class ParsedDeck:
    """幻灯片文稿解析结果。"""

    meta: dict[str, Any]
    title: str
    slides: list[SlideItem]
    charts: list[ChartRef] = field(default_factory=list)
    assets: list[AssetRef] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
