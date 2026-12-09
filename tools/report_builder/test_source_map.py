"""source_map.py 单元测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from tools.report_builder.source_map import (
    ConflictError,
    apply_block_patch,
    apply_full_save,
    read_line_slice,
    split_markdown_blocks,
)


def test_split_markdown_blocks_tracks_frontmatter_and_all_block_kinds():
    md = (
        "---\n"
        "title: 示例\n"
        "date: 2026-12-09\n"
        "---\n\n"
        "# 一级标题\n\n"
        "第一段文字。\n"
        "第二行续写。\n\n"
        "![图1](D:/Code/fig.png)\n\n"
        "图 1：图注说明。\n\n"
        "> [!note]- 细节\n"
        "> 折叠正文。\n\n"
        "| a | b |\n"
        "| --- | --- |\n"
        "| 1 | 2 |\n\n"
        "$$\n"
        "E = mc^2\n"
        "$$\n"
    )
    body_start, blocks = split_markdown_blocks(md)
    assert body_start == 5
    kinds = [b.kind for b in blocks]
    assert kinds == ["heading", "paragraph", "figure", "caption", "callout", "table", "math_block"]
    assert blocks[0].start_line == 6 and blocks[0].end_line == 6
    assert blocks[1].start_line == 8 and blocks[1].end_line == 9
    assert blocks[2].start_line == 11 and blocks[2].end_line == 11
    assert blocks[3].start_line == 13 and blocks[3].end_line == 13
    assert blocks[4].start_line == 15 and blocks[4].end_line == 16
    assert blocks[5].start_line == 18 and blocks[5].end_line == 20
    assert blocks[6].start_line == 22 and blocks[6].end_line == 24


def test_apply_block_patch_and_conflict_protection(tmp_path: Path):
    md_file = tmp_path / "main.md"
    md_file.write_bytes(b"# Title\r\n\r\nOld line 1.\r\n\r\nFooter.\r\n")

    sha, slice_text = read_line_slice(md_file, 3, 3)
    assert slice_text == "Old line 1."

    new_sha, updated = apply_block_patch(
        md_file,
        expected_sha256=sha,
        start_line=3,
        end_line=3,
        new_markdown="New line A.\nNew line B.",
    )
    assert new_sha != sha
    raw_bytes = md_file.read_bytes()
    assert b"\r\n" in raw_bytes
    assert updated == "# Title\r\n\r\nNew line A.\r\nNew line B.\r\n\r\nFooter.\r\n"

    # 使用过期 sha256 修改必须触发 ConflictError 且不改文件
    with pytest.raises(ConflictError):
        apply_block_patch(
            md_file,
            expected_sha256=sha,
            start_line=3,
            end_line=4,
            new_markdown="Should fail",
        )
    assert md_file.read_text(encoding="utf-8").endswith("Footer.\n")

    # 全文保存正常与冲突校验
    with pytest.raises(ConflictError):
        apply_full_save(md_file, expected_sha256=sha, new_text="# Bad")
    final_sha = apply_full_save(md_file, expected_sha256=new_sha, new_text="# Title\n\nReplaced.\n")
    assert final_sha != new_sha
    assert "Replaced." in md_file.read_text(encoding="utf-8")
