"""工作总结 Markdown 溯源与单文件 HTML 离线质检。"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Literal, cast
from urllib.parse import unquote, urlsplit

import mistune

SIDECAR_SUFFIXES = (".plotly.json", ".echarts.json")
SIDECAR_WARNING_BYTES = 1_000_000


@dataclass(frozen=True)
class CheckIssue:
    level: Literal["error", "warning"]
    code: str
    message: str
    path: str | None = None
    line: int | None = None


@dataclass
class CheckReport:
    ok: bool
    issues: list[CheckIssue]
    stats: dict[str, int]


def format_report(report: CheckReport) -> str:
    """输出便于终端与 CI 日志阅读的中文质检摘要。"""
    lines = ["质检通过。" if report.ok else "质检未通过。"]
    if report.stats:
        lines.append("检查统计：" + "，".join(
            f"{key}={value}" for key, value in report.stats.items()
        ))
    for issue in report.issues:
        location = issue.path or ""
        if issue.line is not None:
            location += f":{issue.line}"
        prefix = f"{location}：" if location else ""
        lines.append(f"[{issue.level}] {issue.code}：{prefix}{issue.message}")
    return "\n".join(lines)


def _report(path: Path, issues: list[CheckIssue], **stats: int) -> CheckReport:
    return CheckReport(
        ok=not any(issue.level == "error" for issue in issues),
        issues=issues,
        stats=stats,
    )


def _mask_fenced_code(lines: list[str]) -> list[str]:
    """按原长度屏蔽围栏代码，保留后续扫描的行号与偏移。"""
    masked: list[str] = []
    fence_char = ""
    fence_size = 0
    for line in lines:
        match = re.match(r"^ {0,3}([\x60]{3,}|~{3,})(.*)$", line)
        if fence_char:
            masked.append(" " * len(line))
            if (
                match
                and match.group(1)[0] == fence_char
                and len(match.group(1)) >= fence_size
                and not match.group(2).strip()
            ):
                fence_char = ""
            continue
        if match:
            fence_char = match.group(1)[0]
            fence_size = len(match.group(1))
            masked.append(" " * len(line))
        else:
            masked.append(line)
    return masked


def _mask_anchor_code_samples(lines: list[str]) -> list[str]:
    """屏蔽行内与缩进代码，避免锚点样例参与真实链接检查。"""
    masked: list[str] = []
    for line in lines:
        if re.match(r"^(?: {4}|\t)", line):
            masked.append(" " * len(line))
            continue
        masked.append(re.sub(r"(`+)(.*?)\1", lambda match: " " * len(match.group(0)), line))
    return masked


def _plain_inline(children: list[dict]) -> str:
    parts: list[str] = []
    for child in children:
        kind = child.get("type")
        if kind in {"text", "codespan"}:
            parts.append(child.get("raw", ""))
        elif kind == "softbreak":
            parts.append(" ")
        elif "children" in child:
            parts.append(_plain_inline(child["children"]))
    return html.unescape("".join(parts))


def _parse_ast(markdown: mistune.Markdown, text: str) -> list[dict]:
    """renderer="ast" 的 Markdown 返回 token 列表。"""
    return cast(list[dict], markdown(text))


def _normalize_heading(title: str) -> str:
    return " ".join(title.strip().rstrip("#").strip().split())


def _headings_and_anchors(
    source: str, markdown: mistune.Markdown
) -> tuple[dict[str, int | None], dict[str, list[int | None]]]:
    # 行号为 None 表示可见源码中未定位到该标题行。
    headings: dict[str, int | None] = {}
    duplicates: dict[str, list[int | None]] = {}
    visible_lines = _mask_fenced_code(source.splitlines())
    tokens = _parse_ast(markdown, "\n".join(visible_lines))
    search_start = 0

    def collect(items: list[dict]) -> None:
        nonlocal search_start
        for token in items:
            if token.get("type") == "heading":
                title = _plain_inline(token.get("children", []))
                # 逐个可见标题定位，避免正文中的同名字符串影响行号。
                pattern = re.compile(
                    r"^ {0,3}#{1,6}[ \t]+(.*?)[ \t]*#*[ \t]*$"
                )
                for number, line in enumerate(visible_lines[search_start:], search_start + 1):
                    found = pattern.match(line)
                    if found and _normalize_heading(
                        _plain_inline(_parse_ast(markdown, found.group(1)))
                    ) == _normalize_heading(title):
                        line_number = number
                        search_start = number
                        break
                else:
                    line_number = None
                key = _normalize_heading(title)
                if key in headings:
                    duplicates.setdefault(key, [headings[key]])
                    if line_number is not None:
                        duplicates[key].append(line_number)
                else:
                    headings[key] = line_number
            collect(token.get("children", []))

    collect(tokens)
    return headings, duplicates


def _walk_tokens(tokens: list[dict]):
    for token in tokens:
        yield token
        yield from _walk_tokens(token.get("children", []))


def _local_destination(raw_url: str) -> str | None:
    """返回本地目标；网络、邮箱、数据 URI 与页内锚点不参与磁盘检查。"""
    url = html.unescape(raw_url).strip()
    if url.startswith("#"):
        return None
    if re.match(r"^[A-Za-z]:[\\/]", url) or url.startswith("//"):
        destination = url
    else:
        parsed = urlsplit(url)
        if parsed.scheme and parsed.scheme.lower() != "file":
            return None
        if parsed.scheme.lower() == "file" and parsed.netloc and parsed.netloc != "localhost":
            destination = "//" + parsed.netloc + parsed.path
        else:
            destination = parsed.path
            if re.match(r"^/[A-Za-z]:/", destination):
                destination = destination[1:]
    destination = unquote(destination.split("#", 1)[0].split("?", 1)[0])
    return destination or None


def _resolve_local(md_path: Path, destination: str) -> Path:
    target = Path(destination)
    if not target.is_absolute():
        target = md_path.parent / target
    return target.resolve()


def _sidecar_for(image_path: Path) -> Path | None:
    for suffix in SIDECAR_SUFFIXES:
        candidate = image_path.with_suffix(suffix)
        if candidate.is_file():
            return candidate
    return None


def _validate_sidecar(path: Path, issues: list[CheckIssue]) -> None:
    try:
        size = path.stat().st_size
    except OSError as exc:
        issues.append(CheckIssue(
            "error", "sidecar_unreadable", f"Sidecar 无法读取：{exc}", str(path),
        ))
        return
    if size > SIDECAR_WARNING_BYTES:
        issues.append(CheckIssue(
            "warning", "sidecar_too_large",
            f"Sidecar 为 {size} 字节，超过 {SIDECAR_WARNING_BYTES} 字节建议上限。",
            str(path),
        ))
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        issues.append(CheckIssue(
            "error", "sidecar_invalid_json",
            f"Sidecar JSON 无法解析：{exc}", str(path), exc.lineno,
        ))
        return
    except (OSError, UnicodeError) as exc:
        issues.append(CheckIssue(
            "error", "sidecar_unreadable", f"Sidecar 无法读取：{exc}", str(path),
        ))
        return
    error: str | None = None
    if not isinstance(payload, dict):
        error = "Sidecar 顶层必须是 JSON 对象。"
    elif "schema_version" not in payload:
        # 契约明确兼容原始 Plotly dict，不要求历史文件改写。
        if (
            not isinstance(payload.get("data"), list)
            or not isinstance(payload.get("layout"), dict)
        ):
            error = "原始 Plotly 载荷必须包含 data 列表与 layout 对象。"
    elif type(payload.get("schema_version")) is not int or payload["schema_version"] != 1:
        error = "schema_version 必须为 1。"
    elif payload.get("engine") == "plotly":
        plotly = payload.get("plotly")
        if (
            not isinstance(plotly, dict)
            or not isinstance(plotly.get("data"), list)
            or not isinstance(plotly.get("layout"), dict)
        ):
            error = "契约一缺少 plotly.data 列表或 plotly.layout 对象。"
    elif payload.get("engine") == "echarts":
        echarts = payload.get("echarts")
        if not isinstance(echarts, dict) or not isinstance(echarts.get("option"), dict):
            error = "契约一缺少 echarts.option 对象。"
    else:
        error = "engine 必须为 plotly 或 echarts。"
    if error:
        issues.append(CheckIssue(
            "error", "sidecar_invalid_schema", error, str(path),
        ))
    if isinstance(payload, dict):
        from tools.report_builder.provenance import _resolve_reference, sha256_file

        declared = [payload.get("source_script", ""), *payload.get("data_sources", [])]
        missing_declared: set[str] = set()
        for raw_source in declared:
            if isinstance(raw_source, str) and raw_source and _resolve_reference(path.parent, raw_source) is None:
                missing_declared.add(raw_source)
        for raw_source in sorted(missing_declared):
            issues.append(CheckIssue(
                "error", "sidecar_source_missing",
                f"Sidecar 声明来源不存在：{raw_source}", str(path),
            ))
        hashes = payload.get("source_sha256")
        if isinstance(hashes, dict):
            for raw_source, expected in hashes.items():
                source_path = _resolve_reference(path.parent, str(raw_source))
                if source_path is None:
                    issues.append(CheckIssue(
                        "error", "sidecar_source_missing",
                        f"Sidecar 声明来源不存在：{raw_source}", str(path),
                    ))
                elif sha256_file(source_path) != expected:
                    issues.append(CheckIssue(
                        "error", "sidecar_source_stale",
                        f"Sidecar 来源已变化：{raw_source}", str(path),
                    ))


class _MarkdownHTMLResourceParser(HTMLParser):
    """提取 Markdown 内原生 HTML 的图片与文件链接。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.resources: list[tuple[str, str, int | None]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "img" and (src := attributes.get("src")):
            self.resources.append(("image", src, None))
        elif tag in {"a", "link"} and (href := attributes.get("href")):
            self.resources.append(("link", href, None))


def check_markdown_sources(md_path: Path) -> CheckReport:
    """检查 Markdown 标题锚点、本地资源与同名交互图 Sidecar。"""
    md_path = Path(md_path)
    issues: list[CheckIssue] = []
    try:
        source = md_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        issues.append(CheckIssue(
            "error", "markdown_unreadable", f"Markdown 无法读取：{exc}", str(md_path),
        ))
        return _report(md_path, issues)

    markdown = mistune.create_markdown(renderer="ast", plugins=["table"])
    visible_lines = _mask_fenced_code(source.splitlines())
    visible_source = "\n".join(visible_lines)
    headings, duplicates = _headings_and_anchors(source, markdown)
    for title, lines in duplicates.items():
        issues.append(CheckIssue(
            "warning", "heading_duplicate",
            f"标题“{title}”重复，Obsidian 内部锚点可能歧义。",
            str(md_path), lines[0],
        ))

    anchor_count = 0
    anchor_lines = _mask_anchor_code_samples(visible_lines)
    for number, line in enumerate(anchor_lines, 1):
        for match in re.finditer(r"\[\[#([^\]|#]+)(?:\|[^\]]*)?\]\]", line):
            anchor_count += 1
            title = _normalize_heading(match.group(1))
            if title not in headings:
                issues.append(CheckIssue(
                    "error", "anchor_missing",
                    f"内部锚点“{title}”没有对应标题。", str(md_path), number,
                ))

    local_count = 0
    sidecars: set[Path] = set()
    resources: list[tuple[str, str, int | None]] = []
    for token in _walk_tokens(_parse_ast(markdown, visible_source)):
        if token.get("type") in {"image", "link"}:
            resources.append((
                token["type"], token.get("attrs", {}).get("url", ""), None,
            ))
    html_resources = _MarkdownHTMLResourceParser()
    for token in _walk_tokens(_parse_ast(markdown, visible_source)):
        if token.get("type") in {"inline_html", "block_html"}:
            raw_html = _mask_anchor_code_samples([token.get("raw", "")])[0]
            html_resources.feed(raw_html)
    resources.extend(html_resources.resources)
    unique_resources = list(dict.fromkeys(resources))
    for kind, raw_url, line in unique_resources:
        destination = _local_destination(raw_url)
        if not destination:
            continue
        local_count += 1
        target = _resolve_local(md_path, destination)
        if not target.exists():
            issues.append(CheckIssue(
                "error", "local_resource_missing",
                f"本地资源不存在：{destination}", str(md_path), line,
            ))
            continue
        if kind == "image":
            sidecar = _sidecar_for(target)
            if sidecar:
                sidecars.add(sidecar)
        elif target.name.endswith(SIDECAR_SUFFIXES):
            sidecars.add(target)
    for sidecar in sorted(sidecars):
        _validate_sidecar(sidecar, issues)

    report = _report(
        md_path, issues,
        headings=len(headings),
        internal_anchors=anchor_count,
        local_resources=local_count,
        sidecars=len(sidecars),
    )
    from tools.report_builder.report_model import check_markdown_model

    model_report = check_markdown_model(md_path)
    report.issues.extend(model_report.issues)
    report.stats.update(model_report.stats)
    report.ok = report.ok and model_report.ok
    return report


class _BundledHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.issues: list[CheckIssue] = []
        self.payload_count = 0
        self._payload_depth = 0
        self._payload_parts: list[str] = []
        self._payload_line = 1
        self._skip_depth = 0
        self._skip_tag = ""
        self._math_stack: list[str] = []
        self.manifest_contents: list[str] = []
        self.local_assets: list[tuple[str, int]] = []

    def _check_jinja(self, text: str) -> None:
        if self._skip_depth or self._math_stack:
            return
        for match in re.finditer(r"\{\{|\{%|\{#", text):
            self.issues.append(CheckIssue(
                "error", "jinja_unrendered",
                f"存在未渲染的 Jinja 标记：{match.group(0)}",
                None, self.getpos()[0],
            ))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        for name, value in attributes.items():
            if value and name.lower() != "data-latex":
                self._check_jinja(value)
        if tag == "meta" and attributes.get("name") == "dsh-report-manifest":
            self.manifest_contents.append(attributes.get("content") or "")
        classes = (attributes.get("class") or "").split()
        if "math-inline" in classes or "math-block" in classes:
            self._math_stack.append(tag)
        if (
            tag == "script"
            and (attributes.get("type") or "").lower() == "application/json"
            and "chart-payload" in classes
        ):
            self._payload_depth = 1
            self._payload_parts = []
            self._payload_line = self.getpos()[0]
        elif self._payload_depth:
            self._payload_depth += 1
        if tag in {"script", "style", "pre", "code"}:
            self._skip_depth += 1
            self._skip_tag = tag

        if tag in {"script", "link"}:
            url = attributes.get("src") if tag == "script" else attributes.get("href")
            if url and re.match(r"^(?:https?:)?//", url.strip(), re.IGNORECASE):
                kind = "脚本" if tag == "script" else "样式/资产"
                self.issues.append(CheckIssue(
                    "error", "external_asset",
                    f"离线包包含外部{kind}：{url}",
                    None, self.getpos()[0],
                ))
            elif url and not url.startswith(("/", "#", "data:")):
                self.local_assets.append((url, self.getpos()[0]))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if self._math_stack and self._math_stack[-1] == tag:
            self._math_stack.pop()
        if self._payload_depth:
            self._payload_depth -= 1
            if self._payload_depth == 0:
                self.payload_count += 1
                raw = "".join(self._payload_parts)
                try:
                    json.loads(raw)
                except json.JSONDecodeError as exc:
                    self.issues.append(CheckIssue(
                        "error", "payload_invalid_json",
                        f"图表 payload JSON 无法解析：{exc}",
                        None, self._payload_line + exc.lineno - 1,
                    ))
                self._payload_parts = []
        if tag == self._skip_tag:
            self._skip_depth = max(0, self._skip_depth - 1)
            if not self._skip_depth:
                self._skip_tag = ""

    def handle_comment(self, data: str) -> None:
        self._check_jinja(data)

    def handle_data(self, data: str) -> None:
        if self._payload_depth:
            self._payload_parts.append(data)
        self._check_jinja(data)


def check_bundled_html(
    html_path: Path, *, require_manifest: bool = False, check_local_assets: bool = False
) -> CheckReport:
    """ HTML 外部资产、图表 payload、Jinja 残留、来源新鲜度与 lite 本地资产。 """
    html_path = Path(html_path)
    try:
        source = html_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        issues = [CheckIssue(
            "error", "html_unreadable", f"HTML 无法读取：{exc}", str(html_path),
        )]
        return _report(html_path, issues)
    parser = _BundledHTMLParser()
    parser.feed(source)
    parser.close()
    if parser._payload_depth:
        parser.issues.append(CheckIssue(
            "error", "payload_unclosed", "图表 payload 的 script 标签未闭合。",
            None, parser._payload_line,
        ))
    if check_local_assets:
        for raw_url, line in parser.local_assets:
            relative = unquote(urlsplit(raw_url).path)
            target = (html_path.parent / relative).resolve()
            if not target.is_file():
                parser.issues.append(CheckIssue(
                    "error", "local_asset_missing", f"本地资产不存在：{raw_url}",
                    str(html_path), line,
                ))
    if require_manifest and not parser.manifest_contents:
        parser.issues.append(CheckIssue(
            "error", "manifest_missing", "HTML 缺少来源清单；请重新构建以启用新鲜度检查。",
            None, None,
        ))
    elif parser.manifest_contents:
        from tools.report_builder.provenance import extract_manifest, verify_manifest

        try:
            manifest = extract_manifest(html_path)
            if manifest is None:
                raise ValueError("来源清单为空")
            for code, message, path in verify_manifest(manifest):
                parser.issues.append(CheckIssue("error", code, message, path))
        except (OSError, UnicodeError, ValueError, KeyError, TypeError) as exc:
            parser.issues.append(CheckIssue(
                "error", "manifest_invalid", f"来源清单无法解析：{exc}", None, None,
            ))
    return _report(
        html_path, parser.issues,
        chart_payloads=parser.payload_count,
        manifests=len(parser.manifest_contents),
        local_assets=len(parser.local_assets),
    )
