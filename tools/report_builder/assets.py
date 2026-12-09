"""工作总结 HTML 构建器的离线资产与本地资源解析。

KaTeX 字体随仓库提供；Plotly JavaScript 从当前 Python 环境读取。
``serve`` 路由使用 URL 安全的 Base64 编码绝对路径，HTML 中不暴露磁盘路径。
"""

from __future__ import annotations

import base64
import re
from pathlib import Path
from typing import Literal
from urllib.parse import quote, urlsplit

_KATEX_DIR = Path(__file__).resolve().parent / "vendor" / "katex"
_IMAGE_MIME_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
}
_CSS_FONT_URL = re.compile(
    r"url\(\s*(?P<quote>[\"']?)(?P<path>fonts/[^\"')]+\.(?:woff2|woff|ttf))(?P=quote)\s*\)",
    re.IGNORECASE,
)


def get_plotly_js() -> str:
    """返回当前环境自带的 Plotly JavaScript；不访问网络。"""
    try:
        from plotly.offline import get_plotlyjs
    except ImportError as exc:
        raise ImportError(
            "缺少 Plotly。请安装报告依赖：python -m pip install -e '.[report]'"
        ) from exc
    javascript = get_plotlyjs()
    if not isinstance(javascript, str) or not javascript.strip():
        raise RuntimeError("Plotly 返回了空的 JavaScript 运行时")
    return javascript


def _encode_path(path: Path) -> str:
    normalized = str(path.resolve()).replace("\\", "/")
    return base64.urlsafe_b64encode(normalized.encode("utf-8")).decode("ascii").rstrip("=")


def _inline_katex_css(css: str) -> str:
    """内联 WOFF2，并连同格式声明一起删除旧字体回退源。"""

    def replace_font(match: re.Match[str]) -> str:
        relative_path = match.group("path").replace("\\", "/")
        font_path = (_KATEX_DIR / relative_path).resolve()
        if font_path.parent != (_KATEX_DIR / "fonts").resolve():
            raise ValueError(f"KaTeX CSS 包含越界字体路径：{relative_path}")
        if font_path.suffix.lower() != ".woff2":
            # 前导逗号属于前一个有效字体源之间的分隔符。
            return ""
        encoded = base64.b64encode(font_path.read_bytes()).decode("ascii")
        return f"url(\"data:font/woff2;base64,{encoded}\")"

    css = _CSS_FONT_URL.sub(replace_font, css)
    # 回退源已被移除，遗留的 format() 不再有对应 url()。
    return re.sub(r",\s*format\(\"(?:woff|truetype)\"\s*\)", "", css)


def get_katex_assets(*, bundle: bool = False) -> dict[str, str]:
    """读取本地 KaTeX；``bundle=True`` 时返回字体全内联的 CSS。"""
    required = ("katex.min.js", "katex.min.css", "LICENSE")
    missing = [name for name in required if not (_KATEX_DIR / name).is_file()]
    if missing:
        raise FileNotFoundError(f"KaTeX 离线资产不完整，缺少：{', '.join(missing)}")
    javascript = (_KATEX_DIR / "katex.min.js").read_text(encoding="utf-8")
    css = (_KATEX_DIR / "katex.min.css").read_text(encoding="utf-8")
    return {
        "js": javascript,
        "css": _inline_katex_css(css) if bundle else css,
        "fonts_dir": str(_KATEX_DIR / "fonts"),
    }


def inline_image_data_uri(image_path: Path) -> str:
    """把 PNG、JPEG、SVG 或 WebP 图片编码为 Data URI。"""
    path = Path(image_path).resolve()
    mime_type = _IMAGE_MIME_TYPES.get(path.suffix.lower())
    if mime_type is None:
        supported = ", ".join(sorted(_IMAGE_MIME_TYPES))
        raise ValueError(f"不支持的图片格式 {path.suffix!r}；支持：{supported}")
    if not path.is_file():
        raise FileNotFoundError(f"图片不存在：{path}")
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


def resolve_asset_href(
    path: Path,
    *,
    mode: Literal["serve", "bundle"],
    mount_prefix: str = "/_local",
) -> str:
    """把图片解析为单文件 Data URI 或本地服务路径。

    serve 路由形如 ``/_local?path=<urlsafe-base64>``，查询参数使用无填充
    Base64URL，可跨 Windows/POSIX 还原绝对路径；它不包含可点击的本机路径。
    """
    image_path = Path(path).resolve()
    if not image_path.is_file():
        raise FileNotFoundError(f"图片不存在：{image_path}")
    if mode == "bundle":
        return inline_image_data_uri(image_path)
    if mode != "serve":
        raise ValueError("mode 只能是 'serve' 或 'bundle'")
    if urlsplit(mount_prefix).query or urlsplit(mount_prefix).fragment:
        raise ValueError("mount_prefix 不能包含查询参数或片段")
    prefix = quote(mount_prefix.rstrip("/"), safe="/").encode("utf-8").decode("ascii")
    if not prefix.startswith("/") or "\\" in mount_prefix:
        raise ValueError("mount_prefix 必须是以 / 开头的绝对路由")
    return f"{prefix}?path={_encode_path(image_path)}"
