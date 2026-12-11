"""工作总结 HTML 构建器命令行入口。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from tools.report_builder import builder, server


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.report_builder",
        description="将工作总结 Markdown 构建为交互式 HTML 周报或 16:9 组会演示稿。",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="构建静态 HTML 或单文件离线包")
    p_build.add_argument("md_path", type=Path, help="输入 Markdown 文件路径")
    p_build.add_argument("-o", "--output", type=Path, default=None, help="输出 HTML 路径")
    p_build.add_argument(
        "--mode",
        choices=("auto", "report", "slides"),
        default="auto",
        help="构建模式（默认按文件名自动识别）",
    )
    p_build.add_argument(
        "--bundle",
        action="store_true",
        help="生成单文件自包含离线 HTML（内联图片、脚本与样式）",
    )
    p_build.add_argument(
        "--profile",
        choices=("serve", "bundle", "lite"),
        default=None,
        help="交付形态；lite 共享 assets/plotly.min.js，其余内容内联",
    )

    p_serve = sub.add_parser("serve", help="启动本地实时预览与文件监听服务")
    p_serve.add_argument("md_path", type=Path, help="输入 Markdown 文件路径")
    p_serve.add_argument(
        "--mode",
        choices=("auto", "report", "slides"),
        default="auto",
        help="预览模式",
    )
    p_serve.add_argument("--host", default="127.0.0.1", help="监听地址")
    p_serve.add_argument("--port", type=int, default=8765, help="监听端口（0 为自动分配）")
    p_serve.add_argument("--no-open", action="store_true", help="不自动打开浏览器")

    p_draft = sub.add_parser("draft-slides", help="从周报 main.md 抽取 slides.md 初始骨架")
    p_draft.add_argument("md_path", type=Path, help="输入 main.md 路径")
    p_draft.add_argument("-o", "--output", type=Path, default=None, help="输出 slides.md 路径")
    p_draft.add_argument("--overwrite", action="store_true", help="允许覆盖已有 slides.md")

    p_check = sub.add_parser("check", help="校验 Markdown 溯源或离线 HTML 产物")
    p_check.add_argument("target", type=Path, help="待检查的 .md 或 .html 文件路径")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "build":
        try:
            result, precheck, postcheck = builder.build_and_check(
                args.md_path, args.output, mode=args.mode, bundle=args.bundle, profile=args.profile
            )
        except builder.BuildQualityError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(f"[build] ({result.mode}) -> {result.output_path}")
        print(f"[build] charts={len(result.charts)}, assets={len(result.assets)}, profile={result.profile}")
        print(f"[check] sources={precheck.stats}, artifact={postcheck.stats}")
        for w in result.warnings:
            print(f"[warn] {w}")
        return 0

    if args.command == "serve":
        server.serve_and_watch(
            args.md_path,
            mode=args.mode,
            host=args.host,
            port=args.port,
            open_browser=not args.no_open,
        )
        return 0

    if args.command == "draft-slides":
        out = builder.draft_slides(args.md_path, args.output, overwrite=args.overwrite)
        print(f"[draft-slides] -> {out}")
        return 0

    if args.command == "check":
        try:
            from tools.report_builder import checker
        except ImportError:
            print(
                "[check] checker.py（T4）尚未合入当前分支，无法执行校验。",
                file=sys.stderr,
            )
            return 2

        target = args.target.resolve()
        if target.suffix.lower() in {".html", ".htm"}:
            report = checker.check_bundled_html(
                target, require_manifest=True, check_local_assets=True
            )
        else:
            report = checker.check_markdown_sources(target)
        if hasattr(checker, "format_report"):
            print(checker.format_report(report))
        else:
            print(report)
        return 0 if report.ok else 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
