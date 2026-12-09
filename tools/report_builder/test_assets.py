"""离线 KaTeX、Plotly 与图片资源解析的无硬件测试。"""

from __future__ import annotations

import base64
import builtins
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from tools.report_builder import assets


@pytest.mark.parametrize("name", ["katex.min.js", "katex.min.css", "LICENSE"])
def test_katex_core_assets_exist(name: str) -> None:
    path = assets._KATEX_DIR / name
    assert path.is_file()
    assert path.stat().st_size > 0


def test_katex_fonts_are_complete_woff2_only() -> None:
    fonts = sorted((assets._KATEX_DIR / "fonts").glob("*"))
    assert len(fonts) == 20
    assert all(path.suffix == ".woff2" and path.stat().st_size > 0 for path in fonts)
    css = assets.get_katex_assets()["css"]
    referenced = set(re.findall(r"url\(fonts/([^)]+)\.woff2\)", css))
    assert referenced == {path.stem for path in fonts}


def test_bundle_inlines_every_font_and_removes_legacy_fallbacks() -> None:
    bundled = assets.get_katex_assets(bundle=True)
    assert bundled["js"].strip()
    assert "fonts/" not in bundled["css"]
    assert ".woff)" not in bundled["css"]
    assert ".ttf)" not in bundled["css"]
    assert "format(\"woff\")" not in bundled["css"]
    assert "format(\"truetype\")" not in bundled["css"]
    payloads = re.findall(r"data:font/woff2;base64,([A-Za-z0-9+/=]+)", bundled["css"])
    assert len(payloads) == 20
    disk_fonts = {
        base64.b64encode(path.read_bytes()).decode("ascii")
        for path in (assets._KATEX_DIR / "fonts").glob("*.woff2")
    }
    assert set(payloads) == disk_fonts


def test_serve_mode_keeps_css_font_links() -> None:
    assert "fonts/" in assets.get_katex_assets(bundle=False)["css"]


def test_get_plotly_js_is_nonempty_and_offline() -> None:
    javascript = assets.get_plotly_js()
    assert "Plotly" in javascript
    assert len(javascript) > 100_000


def test_get_plotly_js_missing_dependency_has_install_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    original_import = builtins.__import__

    def blocked_import(name: str, *args: object, **kwargs: object) -> object:
        if name.startswith("plotly"):
            raise ImportError("simulated missing plotly")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", blocked_import)
    with pytest.raises(ImportError, match="pip install"):
        assets.get_plotly_js()


def test_get_plotly_js_rejects_empty_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("plotly.offline.get_plotlyjs", lambda: "")
    with pytest.raises(RuntimeError, match="空"):
        assets.get_plotly_js()


@pytest.mark.parametrize(
    ("suffix", "mime"),
    [
        (".png", "image/png"),
        (".jpg", "image/jpeg"),
        (".jpeg", "image/jpeg"),
        (".svg", "image/svg+xml"),
        (".webp", "image/webp"),
    ],
)
def test_inline_image_data_uri_roundtrip(tmp_path: Path, suffix: str, mime: str) -> None:
    content = b"\x00\xffsynthetic-image\x80"
    path = tmp_path / f"image{suffix}"
    path.write_bytes(content)
    uri = assets.inline_image_data_uri(path)
    prefix = f"data:{mime};base64,"
    assert uri.startswith(prefix)
    assert base64.b64decode(uri.removeprefix(prefix)) == content


def test_inline_image_data_uri_rejects_missing_and_unsupported(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        assets.inline_image_data_uri(tmp_path / "missing.png")
    path = tmp_path / "image.gif"
    path.write_bytes(b"GIF89a")
    with pytest.raises(ValueError, match="不支持"):
        assets.inline_image_data_uri(path)


def test_resolve_asset_href_bundle_and_serve_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "中文 空格.png"
    path.write_bytes(b"image")
    assert assets.resolve_asset_href(path, mode="bundle") == assets.inline_image_data_uri(path)
    href = assets.resolve_asset_href(path, mode="serve")
    parsed = urlsplit(href)
    assert parsed.scheme == "" and parsed.netloc == ""
    assert parsed.path == "/_local"
    assert str(path.resolve()) not in href
    token = parse_qs(parsed.query)["path"][0]
    decoded = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode("utf-8")
    assert Path(decoded) == path.resolve()


def test_resolve_asset_href_custom_mount_prefix(tmp_path: Path) -> None:
    path = tmp_path / "image.png"
    path.write_bytes(b"image")
    href = assets.resolve_asset_href(path, mode="serve", mount_prefix="/assets/local/")
    assert href.startswith("/assets/local?path=")


@pytest.mark.parametrize("prefix", ["relative", "/_local?x=1", "/_local#part", "C:\\local"])
def test_resolve_asset_href_rejects_unsafe_mount_prefix(tmp_path: Path, prefix: str) -> None:
    path = tmp_path / "image.png"
    path.write_bytes(b"image")
    with pytest.raises(ValueError, match="mount_prefix"):
        assets.resolve_asset_href(path, mode="serve", mount_prefix=prefix)


def test_resolve_asset_href_rejects_missing_and_bad_mode(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        assets.resolve_asset_href(tmp_path / "missing.png", mode="serve")
    path = tmp_path / "image.png"
    path.write_bytes(b"image")
    with pytest.raises(ValueError, match="mode"):
        assets.resolve_asset_href(path, mode="invalid")  # type: ignore[arg-type]
