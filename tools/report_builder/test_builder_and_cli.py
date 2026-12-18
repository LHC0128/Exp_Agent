"""C3 构建器、预览服务器与 CLI 端到端单元测试。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from test_support import scaled_timeout
from tools.report_builder import assets as rb_assets
from tools.report_builder import builder, checker, cli, server


def _prepare_sample_workspace(tmp_path: Path) -> tuple[Path, Path]:
    fig_dir = tmp_path / "figs"
    fig_dir.mkdir()
    trace_md = fig_dir / "README.md"
    trace_md.write_text("# 研究记录\n", encoding="utf-8")
    png = fig_dir / "sample.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n")
    sidecar = fig_dir / "sample.plotly.json"
    sidecar.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "engine": "plotly",
                "title": "Sample Curve",
                "plotly": {
                    "data": [{"x": [1, 2, 3], "y": [10, 20, 15], "type": "scatter"}],
                    "layout": {"title": {"text": "Sample Curve"}},
                    "config": {"responsive": True, "displaylogo": False},
                },
            }
        ),
        encoding="utf-8",
    )

    main_md = tmp_path / "main.md"
    main_md.write_text(
        "---\n"
        "title: 端到端测试周报\n"
        "author: 测试员\n"
        "date: 2026-12-09\n"
        "---\n\n"
        "## 目录\n\n"
        "- [[#一、示例实验|示例实验]]\n\n"
        "## 一、示例实验\n\n"
        "为检验单文件构建与交互图升级，实测峰值为 ==20==，模型参数 $Y_{{opt}} = 1$。\n\n"
        f"![示例图](<{png.as_posix()}>)\n\n"
        "图 1：示例交互曲线。\n\n"
        f"**溯源**：[研究记录](<{trace_md.as_posix()}>)\n",
        encoding="utf-8",
    )
    return main_md, png


def test_cli_build_report_bundle_and_draft_slides(tmp_path: Path):
    main_md, _png = _prepare_sample_workspace(tmp_path)
    assert cli.main(["check", str(main_md)]) == 0

    report_out = tmp_path / "build" / "report.bundle.html"
    rc = cli.main(["build", str(main_md), "-o", str(report_out), "--mode", "report", "--bundle"])
    assert rc == 0
    assert cli.main(["check", str(report_out)]) == 0

    html_text = report_out.read_text(encoding="utf-8")
    assert "端到端测试周报" in html_text
    assert '<aside class="report-sidebar"' not in html_text
    assert 'class="chart-header"' in html_text
    assert "data:image/png;base64," in html_text
    assert 'data-chart-id="chart-001"' in html_text
    assert "Plotly" in html_text
    assert "data:font/woff2;base64," in html_text

    # Markdown 开头已有 H1 时不重复渲染第二个 <h1>
    leading_h1_md = tmp_path / "leading_h1.md"
    leading_h1_md.write_text("# 唯一主标题\n\n正文段落。\n", encoding="utf-8")
    leading_h1_html = tmp_path / "build" / "leading_h1.html"
    assert cli.main(["build", str(leading_h1_md), "-o", str(leading_h1_html), "--mode", "report", "--bundle"]) == 0
    leading_text = leading_h1_html.read_text(encoding="utf-8")
    assert leading_text.count("<h1") == 1

    slides_md = tmp_path / "slides.md"
    rc_draft = cli.main(["draft-slides", str(main_md), "-o", str(slides_md)])
    assert rc_draft == 0
    assert slides_md.is_file()

    slides_out = tmp_path / "build" / "slides.bundle.html"
    rc_slides = cli.main(["build", str(slides_md), "-o", str(slides_out), "--bundle"])
    assert rc_slides == 0
    assert cli.main(["check", str(slides_out)]) == 0
    slides_html = slides_out.read_text(encoding="utf-8")
    assert 'class="slide slide-cover is-active"' in slides_html
    assert 'data-chart-id="chart-001"' in slides_html


def test_lite_profile_shares_plotly_asset_and_checks_freshness(tmp_path: Path):
    main_md, _png = _prepare_sample_workspace(tmp_path)
    output = tmp_path / "lite" / "report.html"
    assert cli.main(["build", str(main_md), "-o", str(output), "--profile", "lite"]) == 0
    text = output.read_text(encoding="utf-8")
    asset = output.parent / "assets" / "plotly.min.js"
    assert output.stat().st_size < 2_000_000
    assert 'src="assets/plotly.min.js"' in text
    assert asset.is_file() and asset.stat().st_size > 1_000_000
    assert cli.main(["check", str(output)]) == 0

    asset.write_text(asset.read_text(encoding="utf-8") + "\n// changed\n", encoding="utf-8")
    assert cli.main(["check", str(output)]) == 1
    assert cli.main(["build", str(main_md), "-o", str(output), "--profile", "lite"]) == 0
    assert cli.main(["check", str(output)]) == 0


def test_lite_profile_missing_asset_fails(tmp_path: Path):
    main_md, _png = _prepare_sample_workspace(tmp_path)
    output = tmp_path / "lite" / "report.html"
    assert cli.main(["build", str(main_md), "-o", str(output), "--profile", "lite"]) == 0
    (output.parent / "assets" / "plotly.min.js").unlink()
    assert cli.main(["check", str(output)]) == 1


def test_slides_default_output_stays_in_build_directory(tmp_path: Path):
    slides = tmp_path / "build" / "slides.md"
    slides.parent.mkdir()
    slides.write_text("## 结果\n\n- 结论一。\n", encoding="utf-8")
    assert cli.main(["build", str(slides), "--bundle"]) == 0
    assert (tmp_path / "build" / "slides.html").is_file()
    assert not (tmp_path / "build" / "build" / "slides.html").exists()


def test_cli_check_detects_stale_html_and_build_refreshes_it(tmp_path: Path):
    main_md, _png = _prepare_sample_workspace(tmp_path)
    output = tmp_path / "build" / "report.html"
    assert cli.main(["build", str(main_md), "-o", str(output), "--bundle"]) == 0
    main_md.write_text(main_md.read_text(encoding="utf-8") + "\n新增结论。\n", encoding="utf-8")
    assert cli.main(["check", str(output)]) == 1
    assert cli.main(["build", str(main_md), "-o", str(output), "--bundle"]) == 0
    assert cli.main(["check", str(output)]) == 0


def test_failed_build_does_not_replace_previous_artifact(tmp_path: Path):
    main_md = tmp_path / "main.md"
    main_md.write_text("# 报告\n\n![缺图](missing.png)\n", encoding="utf-8")
    output = tmp_path / "report.html"
    output.write_text("previous artifact", encoding="utf-8")
    assert cli.main(["build", str(main_md), "-o", str(output), "--bundle"]) == 1
    assert output.read_text(encoding="utf-8") == "previous artifact"


def test_preview_server_serves_html_reload_and_local_assets(tmp_path: Path):
    main_md, png = _prepare_sample_workspace(tmp_path)
    httpd, state, url = server.start_preview_server(main_md, mode="report", port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        with urllib.request.urlopen(url, timeout=scaled_timeout(5)) as resp:
            assert resp.status == 200
            body = resp.read().decode("utf-8")
            assert "端到端测试周报" in body
            assert "live_editor.js" in body
            assert "data-src-start=" in body

        with urllib.request.urlopen(f"{url}__reload_version", timeout=scaled_timeout(5)) as resp:
            assert resp.status == 200
            ver = json.loads(resp.read().decode("utf-8"))["version"]
            assert ver >= 1

        # 测试 T2 Base64URL 编码的 /_local?path=... 路由
        b64_href = rb_assets.resolve_asset_href(png, mode="serve", mount_prefix="/_local").lstrip("/")
        with urllib.request.urlopen(f"{url}{b64_href}", timeout=scaled_timeout(5)) as resp:
            assert resp.status == 200
            assert resp.read().startswith(b"\x89PNG")

        # 测试明文 /_local?path= 与 /_local/<drive>/... 兼容路由
        from urllib.parse import quote

        with urllib.request.urlopen(f"{url}_local?path={quote(str(png), safe='')}", timeout=scaled_timeout(5)) as resp:
            assert resp.status == 200
            assert resp.read().startswith(b"\x89PNG")

        drive_rel = png.as_posix().replace(":/", "/")
        with urllib.request.urlopen(f"{url}_local/{drive_rel}", timeout=scaled_timeout(5)) as resp:
            assert resp.status == 200
            assert resp.read().startswith(b"\x89PNG")
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=scaled_timeout(3))


def _post_json(url: str, body: dict) -> tuple[int, dict]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=scaled_timeout(5)) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_bidirectional_live_editing_conflict_and_export(tmp_path: Path):
    main_md, _png = _prepare_sample_workspace(tmp_path)
    httpd, state, url = server.start_preview_server(main_md, mode="report", port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        # 1. 拉取第 13 行段落原文（"为检验单文件构建与交互图升级..."）
        with urllib.request.urlopen(f"{url}__api/source", timeout=scaled_timeout(5)) as resp:
            src_data = json.loads(resp.read().decode("utf-8"))
        lines = src_data["content"].splitlines()
        target_line = next(i + 1 for i, ln in enumerate(lines) if "为检验单文件构建" in ln)

        with urllib.request.urlopen(f"{url}__api/block?start={target_line}&end={target_line}", timeout=scaled_timeout(5)) as resp:
            blk = json.loads(resp.read().decode("utf-8"))
        assert "为检验单文件构建" in blk["markdown"]

        # 2. HTML 侧修改段落文字 -> 必须同步写回磁盘 Markdown 且重新渲染 HTML
        status, patched = _post_json(
            f"{url}__api/patch_block",
            {
                "expected_sha256": blk["sha256"],
                "start_line": target_line,
                "end_line": target_line,
                "markdown": "HTML 端原地修改后：实测峰值为 ==42==。",
            },
        )
        assert status == 200 and patched["ok"] is True
        assert "HTML 端原地修改后" in main_md.read_text(encoding="utf-8")
        with urllib.request.urlopen(url, timeout=scaled_timeout(5)) as resp:
            assert "HTML 端原地修改后" in resp.read().decode("utf-8")

        # 3. 使用旧 sha256 提交必须返回 409 Conflict，不覆盖文件
        conflict_status, _conflict_body = _post_json(
            f"{url}__api/patch_block",
            {
                "expected_sha256": blk["sha256"],
                "start_line": target_line,
                "end_line": target_line,
                "markdown": "不应该覆盖",
            },
        )
        assert conflict_status == 409
        assert "不应该覆盖" not in main_md.read_text(encoding="utf-8")

        # 4. 外部直接修改 Markdown -> /__reload_version 递增且页面自动同步
        old_ver = patched["version"]
        disk_text = main_md.read_text(encoding="utf-8")
        main_md.write_text(disk_text + "\n外部 Obsidian 新增的一段。\n", encoding="utf-8")
        with urllib.request.urlopen(f"{url}__reload_version", timeout=scaled_timeout(5)) as resp:
            new_ver = json.loads(resp.read().decode("utf-8"))["version"]
        assert new_ver > old_ver
        with urllib.request.urlopen(url, timeout=scaled_timeout(5)) as resp:
            assert "外部 Obsidian 新增的一段" in resp.read().decode("utf-8")

        # 5. 一键导出离线单文件 HTML：通过质检且不含 live_editor / editable-block
        exp_status, exp_body = _post_json(f"{url}__api/export_bundle", {})
        assert exp_status == 200 and exp_body["ok"] is True
        exported_html = Path(exp_body["output_path"])
        assert exported_html.is_file()
        exported_text = exported_html.read_text(encoding="utf-8")
        assert "live_editor.js" not in exported_text
        assert "editable-block" not in exported_text
        assert "外部 Obsidian 新增的一段" in exported_text
        report = checker.check_bundled_html(exported_html)
        assert report.ok, report
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=scaled_timeout(3))
