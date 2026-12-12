"""工作报告来源清单、SHA-256 指纹与产物新鲜度验证。"""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import cast
from urllib.parse import unquote, urlsplit

import mistune
import yaml

from tools.report_builder.checker import _local_destination, _walk_tokens

SCHEMA_VERSION = 1
META_NAME = "dsh-report-manifest"
_REPO_ROOT = Path(__file__).resolve().parents[2]
_RESOURCE_SUFFIXES = {
    ".png", ".jpg", ".jpeg", ".svg", ".webp", ".gif",
    ".csv", ".json", ".yaml", ".yml", ".md", ".txt", ".pdf", ".npz",
}
_SIDECAR_SUFFIXES = (".plotly.json", ".echarts.json")


@dataclass(frozen=True)
class SourceRecord:
    path: str
    sha256: str
    size: int


@dataclass(frozen=True)
class ReportManifest:
    mode: str
    source: str
    source_sha256: str
    dependencies: tuple[SourceRecord, ...]
    built_at: str

    def to_dict(self) -> dict:
        return {
            "schema_version": SCHEMA_VERSION,
            "mode": self.mode,
            "source": self.source,
            "source_sha256": self.source_sha256,
            "dependencies": [record.__dict__ for record in self.dependencies],
            "built_at": self.built_at,
        }

    def to_meta_content(self) -> str:
        raw = json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return base64.b64encode(raw).decode("ascii")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_reference(base_dir: Path, raw: str) -> Path | None:
    destination = _local_destination(raw)
    if not destination:
        return None
    path = Path(destination)
    candidates = [path] if path.is_absolute() else [base_dir / path, _REPO_ROOT / path, Path.cwd() / path]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return None


def _sidecar_for(image_path: Path) -> Path | None:
    for suffix in _SIDECAR_SUFFIXES:
        candidate = image_path.with_suffix(suffix)
        if candidate.is_file():
            return candidate.resolve()
    return None


def _markdown_resources(md_path: Path) -> list[Path]:
    source = md_path.read_text(encoding="utf-8")
    markdown = mistune.create_markdown(renderer="ast", plugins=["table"])
    resources: list[Path] = []
    for token in _walk_tokens(cast(list[dict], markdown(source))):
        if token.get("type") in {"image", "link"}:
            raw = token.get("attrs", {}).get("url", "")
            path = _resolve_reference(md_path.parent, raw)
            if path is not None and path.suffix.lower() in _RESOURCE_SUFFIXES:
                resources.append(path)
    return resources


def _sidecar_sources(sidecar: Path) -> list[Path]:
    try:
        payload = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return []
    if not isinstance(payload, dict):
        return []
    references = [payload.get("source_script", ""), *payload.get("data_sources", [])]
    sources: list[Path] = []
    for reference in references:
        if not isinstance(reference, str) or not reference.strip():
            continue
        path = _resolve_reference(sidecar.parent, reference)
        if path is not None:
            sources.append(path)
    return sources


def _evidence_sources(md_path: Path) -> list[Path]:
    text = md_path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        return []
    end = text.find("\n---\n", 4)
    if end < 0:
        return []
    try:
        meta = yaml.safe_load(text[4:end]) or {}
    except yaml.YAMLError:
        return []
    reference = meta.get("evidence_model") if isinstance(meta, dict) else None
    if not isinstance(reference, str) or not reference:
        return []
    model_path = _resolve_reference(md_path.parent, reference)
    if model_path is None:
        return []
    sources = [model_path]
    try:
        model = json.loads(model_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return sources
    for item in model.get("evidence", []):
        if isinstance(item, dict) and isinstance(item.get("path"), str):
            path = _resolve_reference(model_path.parent, item["path"])
            if path is not None:
                sources.append(path)
    return sources


def collect_sources(md_path: Path) -> tuple[Path, ...]:
    """收集 Markdown 本地资源、Sidecar、证据模型及其声明的来源。"""
    md_path = md_path.resolve()
    found: set[Path] = {md_path, *_evidence_sources(md_path)}
    for resource in _markdown_resources(md_path):
        found.add(resource)
        sidecar = _sidecar_for(resource)
        if sidecar is not None:
            found.add(sidecar)
            found.update(_sidecar_sources(sidecar))
    return tuple(sorted(found, key=lambda path: str(path).lower()))


def build_manifest(md_path: Path, *, mode: str, extra_files: tuple[Path, ...] = ()) -> ReportManifest:
    source = md_path.resolve()
    paths = set(collect_sources(source))
    paths.update(path.resolve() for path in extra_files if path.is_file())
    records = tuple(
        SourceRecord(str(path), sha256_file(path), path.stat().st_size)
        for path in sorted(paths, key=lambda item: str(item).lower())
    )
    return ReportManifest(
        mode=mode,
        source=str(source),
        source_sha256=sha256_file(source),
        dependencies=records,
        built_at=datetime.now(timezone.utc).isoformat(),
    )


def inject_manifest(html_text: str, manifest: ReportManifest) -> str:
    tag = f'<meta name="{META_NAME}" content="{manifest.to_meta_content()}">'
    if "</head>" in html_text:
        return html_text.replace("</head>", tag + "\n</head>", 1)
    return tag + "\n" + html_text


class _ManifestParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.contents: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "meta" and attributes.get("name") == META_NAME:
            self.contents.append(attributes.get("content") or "")


def extract_manifest(html_path: Path) -> ReportManifest | None:
    parser = _ManifestParser()
    parser.feed(html_path.read_text(encoding="utf-8"))
    if not parser.contents:
        return None
    raw = base64.b64decode(parser.contents[0]).decode("utf-8")
    data = json.loads(raw)
    return ReportManifest(
        mode=str(data["mode"]),
        source=str(data["source"]),
        source_sha256=str(data["source_sha256"]),
        dependencies=tuple(SourceRecord(**item) for item in data["dependencies"]),
        built_at=str(data["built_at"]),
    )


def verify_manifest(manifest: ReportManifest) -> list[tuple[str, str, str | None]]:
    """返回 (code, message, path)；空列表表示所有来源仍与构建时一致。"""
    issues: list[tuple[str, str, str | None]] = []
    source = Path(manifest.source)
    if not source.is_file():
        issues.append(("manifest_source_missing", "构建源文件已不存在，无法核对产物新鲜度。", manifest.source))
    elif sha256_file(source) != manifest.source_sha256:
        issues.append(("manifest_source_stale", "构建源文件已在生成 HTML 后修改。", manifest.source))
    for record in manifest.dependencies:
        path = Path(record.path)
        if not path.is_file():
            issues.append(("manifest_dependency_missing", "构建依赖已不存在。", record.path))
        elif sha256_file(path) != record.sha256:
            issues.append(("manifest_dependency_stale", "构建依赖已在生成 HTML 后修改。", record.path))
    return issues
