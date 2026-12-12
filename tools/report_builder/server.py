"""本地 HTTP 实时预览、文件变更监听与 Markdown 双向回写服务器。"""

from __future__ import annotations

import base64
import json
import mimetypes
import re
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs, unquote, urlparse

from tools.report_builder import builder, source_map

_ALLOWED_LOCAL_EXTS = {
    ".png", ".jpg", ".jpeg", ".svg", ".webp", ".gif",
    ".pdf", ".csv", ".json", ".yaml", ".yml", ".md", ".txt",
    ".woff", ".woff2",
}


class WatchableReportState:
    """维护最新 HTML、被引用本地依赖的 mtime 指纹与热刷新版本号。"""

    def __init__(self, source_path: Path, *, mode: Literal["report", "slides"]) -> None:
        self.source_path = source_path.resolve()
        self.mode: Literal["report", "slides"] = mode
        self._lock = threading.Lock()
        self._version = 0
        self._html_bytes = b""
        self._watched_files: set[Path] = {self.source_path}
        self._mtimes: dict[Path, float] = {}
        self._sha256 = ""
        self.rebuild(force=True)

    @property
    def version(self) -> int:
        with self._lock:
            return self._version

    @property
    def sha256(self) -> str:
        with self._lock:
            return self._sha256

    @property
    def html_bytes(self) -> bytes:
        with self._lock:
            return self._html_bytes

    def _snapshot_mtimes(self, paths: set[Path]) -> dict[Path, float]:
        snap: dict[Path, float] = {}
        for p in paths:
            try:
                snap[p] = p.stat().st_mtime
            except OSError:
                snap[p] = -1.0
        return snap

    def _rebuild_locked(self, *, force: bool) -> bool:
        if not force:
            current = self._snapshot_mtimes(self._watched_files)
            if current == self._mtimes:
                return False

        build_fn = builder.build_slides if self.mode == "slides" else builder.build_report
        result = build_fn(self.source_path, bundle=False, watch_reload=True, editable=True)
        html_bytes = result.output_path.read_bytes()

        watched: set[Path] = {self.source_path}
        for chart in result.charts:
            watched.add(chart.json_path)
            if chart.static_path is not None:
                watched.add(chart.static_path)
        for asset in result.assets:
            if asset.kind == "image":
                watched.add(asset.path)

        self._watched_files = watched
        self._mtimes = self._snapshot_mtimes(watched)
        self._html_bytes = html_bytes
        self._sha256 = source_map.sha256_file(self.source_path)
        self._version += 1
        return True

    def rebuild(self, *, force: bool = False) -> bool:
        with self._lock:
            return self._rebuild_locked(force=force)

    def read_source(self) -> dict[str, object]:
        with self._lock:
            content = self.source_path.read_bytes().decode("utf-8")
            return {
                "sha256": source_map.sha256_text(content),
                "content": content,
                "path": str(self.source_path),
                "mode": self.mode,
                "version": self._version,
            }

    def read_block(self, start_line: int, end_line: int) -> dict[str, object]:
        with self._lock:
            sha, markdown = source_map.read_line_slice(self.source_path, start_line, end_line)
            return {
                "sha256": sha,
                "start_line": start_line,
                "end_line": end_line,
                "markdown": markdown,
            }

    def patch_block(
        self,
        *,
        expected_sha256: str,
        start_line: int,
        end_line: int,
        markdown: str,
    ) -> dict[str, object]:
        with self._lock:
            new_sha, _updated = source_map.apply_block_patch(
                self.source_path,
                expected_sha256=expected_sha256,
                start_line=start_line,
                end_line=end_line,
                new_markdown=markdown,
            )
            self._rebuild_locked(force=True)
            return {"ok": True, "sha256": new_sha, "version": self._version}

    def save_source(self, *, expected_sha256: str, content: str) -> dict[str, object]:
        with self._lock:
            new_sha = source_map.apply_full_save(
                self.source_path,
                expected_sha256=expected_sha256,
                new_text=content,
            )
            self._rebuild_locked(force=True)
            return {"ok": True, "sha256": new_sha, "version": self._version}

    def export_bundle(self) -> dict[str, object]:
        with self._lock:
            result, _precheck, postcheck = builder.build_and_check(
                self.source_path, mode=self.mode, bundle=True
            )
            return {
                "ok": True,
                "output_path": str(result.output_path),
                "filename": result.output_path.name,
                "quality": postcheck.stats,
            }


def _decode_base64_path(token: str) -> Path | None:
    """解码 T2 `resolve_asset_href(..., mode='serve')` 生成的无填充 Base64URL 路径。"""
    if not token or not re.fullmatch(r"[A-Za-z0-9_-]+", token):
        return None
    padded = token + ("=" * ((4 - len(token) % 4) % 4))
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    except Exception:
        return None
    candidate = Path(decoded)
    return candidate if candidate.exists() else None


def _resolve_local_request_path(parsed_url) -> Path | None:
    """兼容 Base64URL `?path=...`、明文 `?path=...` 与 `/_local/<drive>/<subpath>` 本地资源路由。"""
    qs = parse_qs(parsed_url.query)
    if "path" in qs and qs["path"]:
        raw_param = qs["path"][0]
        decoded_b64 = _decode_base64_path(raw_param)
        if decoded_b64 is not None:
            return decoded_b64
        return Path(unquote(raw_param))

    rel = unquote(parsed_url.path[len("/_local"):]).lstrip("/")
    if not rel:
        return None
    m_drive = re.match(r"^([A-Za-z])/(.+)$", rel)
    if m_drive:
        return Path(f"{m_drive.group(1)}:/{m_drive.group(2)}")
    return Path(rel)


def _create_handler(state: WatchableReportState):
    rb_assets = builder._try_import_assets()

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def _send_bytes(self, content: bytes, content_type: str, status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(content)

        def _send_json(self, obj: object, status: int = 200) -> None:
            payload = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self._send_bytes(payload, "application/json; charset=utf-8", status=status)

        def _read_json_body(self) -> dict:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0 or length > 20 * 1024 * 1024:
                raise ValueError("请求体长度无效")
            raw = self.rfile.read(length).decode("utf-8")
            parsed_body = json.loads(raw)
            if not isinstance(parsed_body, dict):
                raise ValueError("请求体必须是 JSON 对象")
            return parsed_body

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            route = parsed.path

            if route in ("/", "/index.html"):
                state.rebuild(force=False)
                self._send_bytes(state.html_bytes, "text/html; charset=utf-8")
                return

            if route == "/favicon.ico":
                self._send_bytes(b"", "image/x-icon", HTTPStatus.NO_CONTENT)
                return

            if route == "/__reload_version":
                state.rebuild(force=False)
                self._send_json({"version": state.version, "sha256": state.sha256})
                return

            if route == "/__api/source":
                self._send_json(state.read_source())
                return

            if route == "/__api/block":
                qs = parse_qs(parsed.query)
                try:
                    start_line = int(qs.get("start", ["0"])[0])
                    end_line = int(qs.get("end", ["0"])[0])
                    self._send_json(state.read_block(start_line, end_line))
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                return

            if route == "/_plotly/plotly.min.js":
                try:
                    import plotly.offline

                    js = plotly.offline.get_plotlyjs().encode("utf-8")
                    self._send_bytes(js, "application/javascript; charset=utf-8")
                except Exception:
                    self._send_bytes(b"", "application/javascript", HTTPStatus.NOT_FOUND)
                return

            if route.startswith("/_static/"):
                rel_name = route[len("/_static/"):]
                if ".." in rel_name or "/" in rel_name or "\\" in rel_name:
                    self._send_bytes(b"forbidden", "text/plain", HTTPStatus.FORBIDDEN)
                    return
                static_file = builder.STATIC_DIR / rel_name
                if static_file.is_file():
                    mime, _ = mimetypes.guess_type(static_file.name)
                    self._send_bytes(static_file.read_bytes(), f"{mime or 'text/plain'}; charset=utf-8")
                    return
                fallback_map = {
                    "theme_ustc.css": (builder._FALLBACK_THEME_CSS.encode("utf-8"), "text/css; charset=utf-8"),
                    "report.css": (builder._FALLBACK_REPORT_CSS.encode("utf-8"), "text/css; charset=utf-8"),
                    "chart_runtime.js": (
                        builder._FALLBACK_CHART_RUNTIME_JS.encode("utf-8"),
                        "application/javascript; charset=utf-8",
                    ),
                }
                if rel_name in fallback_map:
                    body, ctype = fallback_map[rel_name]
                    self._send_bytes(body, ctype)
                    return
                self._send_bytes(b"not found", "text/plain", HTTPStatus.NOT_FOUND)
                return

            if route.startswith("/_katex/") and rb_assets is not None:
                katex = rb_assets.get_katex_assets(bundle=False)
                rel_katex = route[len("/_katex/"):]
                if rel_katex == "katex.min.css":
                    self._send_bytes(katex.get("css", "").encode("utf-8"), "text/css; charset=utf-8")
                    return
                if rel_katex == "katex.min.js":
                    self._send_bytes(katex.get("js", "").encode("utf-8"), "application/javascript; charset=utf-8")
                    return
                fonts_dir = Path(katex.get("fonts_dir", ""))
                if rel_katex.startswith("fonts/") and fonts_dir.is_dir():
                    font_name = rel_katex[len("fonts/"):]
                    if ".." not in font_name and "/" not in font_name:
                        font_path = fonts_dir / font_name
                        if font_path.is_file():
                            mime, _ = mimetypes.guess_type(font_path.name)
                            self._send_bytes(font_path.read_bytes(), mime or "font/woff2")
                            return
                self._send_bytes(b"not found", "text/plain", HTTPStatus.NOT_FOUND)
                return

            if route == "/_local" or route.startswith("/_local/"):
                target = _resolve_local_request_path(parsed)
                if (
                    target is None
                    or not target.is_file()
                    or target.suffix.lower() not in _ALLOWED_LOCAL_EXTS
                ):
                    self._send_bytes(b"not found", "text/plain", HTTPStatus.NOT_FOUND)
                    return
                mime, _ = mimetypes.guess_type(target.name)
                self._send_bytes(target.read_bytes(), mime or "application/octet-stream")
                return

            self._send_bytes(b"not found", "text/plain", HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            route = urlparse(self.path).path
            if route == "/__api/patch_block":
                try:
                    body = self._read_json_body()
                    res = state.patch_block(
                        expected_sha256=str(body["expected_sha256"]),
                        start_line=int(body["start_line"]),
                        end_line=int(body["end_line"]),
                        markdown=str(body["markdown"]),
                    )
                    self._send_json(res)
                except source_map.ConflictError as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.CONFLICT)
                except (KeyError, ValueError, TypeError, json.JSONDecodeError) as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                return

            if route == "/__api/save_source":
                try:
                    body = self._read_json_body()
                    res = state.save_source(
                        expected_sha256=str(body["expected_sha256"]),
                        content=str(body["content"]),
                    )
                    self._send_json(res)
                except source_map.ConflictError as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.CONFLICT)
                except (KeyError, ValueError, TypeError, json.JSONDecodeError) as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                return

            if route == "/__api/export_bundle":
                try:
                    self._send_json(state.export_bundle())
                except Exception as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                return

            self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)

    return _Handler


def start_preview_server(
    source_path: Path | str,
    *,
    mode: Literal["auto", "report", "slides"] = "auto",
    host: str = "127.0.0.1",
    port: int = 8765,
) -> tuple[ThreadingHTTPServer, WatchableReportState, str]:
    """启动预览服务器并返回 `(server, state, url)`，便于测试或交互运行。"""
    source = Path(source_path).resolve()
    resolved_mode = builder.infer_mode(source, mode)
    state = WatchableReportState(source, mode=resolved_mode)
    handler = _create_handler(state)
    httpd = ThreadingHTTPServer((host, port), handler)
    actual_port = httpd.server_address[1]
    url = f"http://{host}:{actual_port}/"
    return httpd, state, url


def serve_and_watch(
    source_path: Path | str,
    *,
    mode: Literal["auto", "report", "slides"] = "auto",
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
) -> None:
    """阻塞运行实时预览与双向编辑服务器，支持 Ctrl+C 退出。"""
    httpd, _state, url = start_preview_server(source_path, mode=mode, host=host, port=port)
    print(f"[report_builder] 双向编辑预览地址: {url}")
    print("[report_builder] 双击网页内文字即可编辑并回写 Markdown；外部修改 Markdown 会自动刷新。按 Ctrl+C 停止。")
    if open_browser:
        threading.Timer(0.3, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        httpd.shutdown()
        httpd.server_close()
