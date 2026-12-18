"""实验说明文档按章节读取：大纲、选节、未匹配与 CRLF。"""

from types import SimpleNamespace

import pytest

from . import experiment_docs
from .experiment_docs import experiment_doc

DOC = (
    "---\r\ntitle: 演示\r\nlearned_notes:\r\n  - 一条经验\r\n---\r\n"
    "# 演示实验\r\n\r\n引言。\r\n\r\n"
    "## 参数\r\n\r\nAMP 是幅度。\r\n\r\n### 细节\r\n\r\n归入参数节。\r\n\r\n"
    "## 安全收尾与边界\r\n\r\n先关输出。\r\n"
)


@pytest.fixture
def root(tmp_path, monkeypatch):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/demo.md").write_bytes(DOC.encode("utf-8"))
    definitions = {"demo": SimpleNamespace(documentation="docs/demo.md"), "bare": SimpleNamespace(documentation="")}
    monkeypatch.setattr(experiment_docs, "get_experiment", lambda experiment_id: definitions[experiment_id])
    return tmp_path


def test_outline_lists_sections_with_sizes(root):
    outline = experiment_doc(root, "demo")
    assert outline["path"] == "docs/demo.md"
    assert [item["title"] for item in outline["sections"]] == ["frontmatter", "开头", "参数", "安全收尾与边界"]
    assert outline["bytes"] == sum(item["bytes"] for item in outline["sections"])


def test_sections_by_title_substring(root):
    picked = experiment_doc(root, "demo", ["参数", "安全"])["sections"]
    assert [item["title"] for item in picked] == ["参数", "安全收尾与边界"]
    assert "### 细节" in picked[0]["text"] and "\r" not in picked[0]["text"]
    assert experiment_doc(root, "demo", ["FRONTMATTER"])["sections"][0]["text"].startswith("title: 演示")


def test_unmatched_empty_and_missing_doc_are_rejected(root):
    with pytest.raises(ValueError, match="可选：frontmatter、开头、参数"):
        experiment_doc(root, "demo", ["参数", "不存在"])
    with pytest.raises(ValueError, match="不能为空"):
        experiment_doc(root, "demo", [" "])
    with pytest.raises(ValueError, match="没有说明文档"):
        experiment_doc(root, "bare")
    with pytest.raises(KeyError):
        experiment_doc(root, "unknown")
