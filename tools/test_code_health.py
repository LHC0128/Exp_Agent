"""代码健康度度量：四类指标口径、生成文件/测试/__init__ 排除、JSON 输出与基线比较。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools import code_health as health


def _write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _filler(lines: int, prefix: str = "value") -> str:
    return "".join(f"{prefix}_{index} = {index}\n" for index in range(lines))


def _block(prefix: str = "shared", size: int = 10) -> str:
    return "".join(f"{prefix}_{index} = compute({index})\n" for index in range(size))


def _simple_repo(root: Path) -> None:
    _write(root, "lab_workflows/alpha.py", _filler(400))
    _write(root, "lab_workflows/beta.py", _filler(399, "other"))
    _write(root, "lab_workflows/test_alpha.py", _filler(500, "test_value"))
    _write(root, "GUI/frontend/src/types/openapi.d.ts", _filler(1000, "generated"))
    _write(root, "GUI/frontend/src/Page.tsx", _filler(400, "const"))


def _report(root: Path, **kwargs):
    return health.analyze(root, **kwargs)


def test_long_files_threshold_and_generated_test_split(tmp_path):
    _simple_repo(tmp_path)
    report = _report(tmp_path)
    records = {record["path"]: record for record in report["long_files"]}
    assert records["lab_workflows/alpha.py"]["category"] == "production"
    assert records["GUI/frontend/src/Page.tsx"]["language"] == "frontend"
    assert records["lab_workflows/test_alpha.py"]["category"] == "test"
    assert "GUI/frontend/src/types/openapi.d.ts" not in records
    metrics = report["summary"]["metrics"]["long_files"]
    assert metrics["production"] == 2
    assert metrics["tests"] == 1
    # 阈值可配置：调低后 399 行的文件也进入统计。
    lowered = _report(tmp_path, thresholds={"long_file": 300})
    assert lowered["summary"]["metrics"]["long_files"]["production"] == 3


def test_duplicate_blocks_need_three_files_and_report_removable_lines(tmp_path):
    for name in ("lab_workflows/a.py", "lab_workflows/b.py", "lab_workflows/c.py"):
        _write(tmp_path, name, f"start_{name[-4]} = 1\n" + _block() + f"tail_{name[-4]} = 2\n")
    for name in ("lab_workflows/d.py", "lab_workflows/e.py"):
        _write(tmp_path, name, f"start_{name[-4]} = 1\n" + _block("pair", 12) + f"tail_{name[-4]} = 2\n")
    report = _report(tmp_path)
    blocks = report["duplicate_blocks"]
    assert len(blocks) == 1
    assert blocks[0]["lines"] == 10
    assert blocks[0]["files"] == [
        "lab_workflows/a.py", "lab_workflows/b.py", "lab_workflows/c.py",
    ]
    assert len(blocks[0]["occurrences"]) == 3
    metrics = report["summary"]["metrics"]["duplicate_blocks"]
    assert metrics["count"] == 1
    assert metrics["removable_lines"] == 20
    # 只有两个文件共有的代码块不计入。
    assert all("pair" not in line for block in blocks for line in block["preview"])


def test_dynamic_attribute_names_are_not_reported_unused(tmp_path):
    _write(
        tmp_path,
        "lab_workflows/steps.py",
        "def step_B01(ctx):\n    return ctx\n\n"
        "def step_B02(ctx):\n    return ctx\n\n"
        "def orphan_step(ctx):\n    return ctx\n",
    )
    _write(
        tmp_path,
        "lab_workflows/analysis.py",
        "from . import steps\n\n"
        "def run(ctx, item):\n"
        "    return getattr(steps, \"step_\" + item)(ctx)\n",
    )
    _write(
        tmp_path,
        "lab_workflows/driver.py",
        "def set_mock_range(value):\n    return value\n",
    )
    _write(
        tmp_path,
        "lab_workflows/use.py",
        "def run(obj, name):\n    return getattr(obj, \"set_\" + name)\n",
    )
    unused = {record["name"] for record in _report(tmp_path)["unused_definitions"]}
    # 模块别名上的动态前缀按模块生效：steps.step_B01/step_B02 视为被引用。
    assert "step_B01" not in unused
    assert "step_B02" not in unused
    assert "orphan_step" in unused
    # 实例属性拼接不豁免 top-level 函数。
    assert "set_mock_range" in unused


def test_unused_definitions_skip_decorated_init_and_tests(tmp_path):
    _write(
        tmp_path,
        "lab_workflows/alpha.py",
        "def used_by_other_module():\n    return 1\n\n"
        "def exported_through_init():\n    return 2\n\n"
        "def orphan():\n    return 3\n\n"
        "@register\n"
        "def decorated_entry():\n    return 4\n\n"
        "class UnusedClass:\n"
        "    def method(self):\n"
        "        def nested():\n            return 5\n        return nested\n",
    )
    _write(
        tmp_path,
        "lab_workflows/consumer.py",
        "from .alpha import used_by_other_module\n\n"
        "value = used_by_other_module()\n",
    )
    _write(
        tmp_path,
        "lab_workflows/__init__.py",
        "from .alpha import exported_through_init\n\n"
        "__all__ = [\"exported_through_init\"]\n",
    )
    _write(
        tmp_path,
        "lab_workflows/test_alpha.py",
        "def test_helper_without_reference():\n    return 1\n",
    )
    records = {record["name"]: record for record in _report(tmp_path)["unused_definitions"]}
    assert set(records) == {"orphan", "UnusedClass"}
    assert records["orphan"]["kind"] == "function"
    assert records["UnusedClass"]["kind"] == "class"
    assert records["orphan"]["lines"] == 2


def test_large_functions_threshold_and_kind(tmp_path):
    _write(
        tmp_path,
        "lab_workflows/shapes.py",
        "def big_80():\n" + "".join(f"    value = {index}\n" for index in range(79)) + "\n"
        "def small_79():\n" + "".join(f"    value = {index}\n" for index in range(78)) + "\n"
        "class Holder:\n"
        "    def wide_method(self):\n"
        + "".join(f"        value = {index}\n" for index in range(84))
        + "    def narrow_method(self):\n        return 1\n",
    )
    records = {record["name"]: record for record in _report(tmp_path)["large_functions"]}
    assert records["big_80"]["lines"] == 80
    assert records["big_80"]["kind"] == "function"
    assert "small_79" not in records
    assert records["wide_method"]["lines"] == 85
    assert records["wide_method"]["kind"] == "method"
    assert "narrow_method" not in records
    metrics = _report(tmp_path)["summary"]["metrics"]["large_functions"]
    assert metrics["production"] == 2


def test_cli_json_human_output_and_threshold(tmp_path, capsys):
    _simple_repo(tmp_path)
    assert health.main(["--path", str(tmp_path), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["schema_version"] == 1
    assert report["thresholds"]["long_file"] == 400
    assert report["summary"]["metrics"]["long_files"]["production"] == 2

    assert health.main(["--path", str(tmp_path), "--top", "1"]) == 0
    text = capsys.readouterr().out
    assert "代码健康度" in text
    assert "超长文件" in text
    assert "跨文件重复块" in text
    assert "未使用顶层定义" in text
    assert "超大函数" in text

    target = tmp_path / "out" / "baseline.json"
    assert health.main(["--path", str(tmp_path), "--json", "--output", str(target)]) == 0
    capsys.readouterr()
    assert json.loads(target.read_text(encoding="utf-8"))["tool"] == "tools.code_health"

    assert health.main(["--path", str(tmp_path), "--json", "--threshold", "long_file=300"]) == 0
    lowered = json.loads(capsys.readouterr().out)
    assert lowered["thresholds"]["long_file"] == 300
    assert lowered["summary"]["metrics"]["long_files"]["production"] == 3

    with pytest.raises(SystemExit) as error:
        health.main(["--path", str(tmp_path), "--threshold", "unknown=1"])
    assert error.value.code == 2


def test_check_compares_with_baseline(tmp_path, capsys):
    _simple_repo(tmp_path)
    baseline = tmp_path / "docs" / "code_health_baseline.json"
    assert health.main(["--path", str(tmp_path), "--json", "--output", str(baseline)]) == 0
    capsys.readouterr()
    assert health.main(["--path", str(tmp_path), "--check"]) == 0
    assert "与基线一致" in capsys.readouterr().out

    _write(tmp_path, "lab_workflows/gamma.py", _filler(420, "gamma"))
    assert health.main(["--path", str(tmp_path), "--check"]) == 1
    captured = capsys.readouterr()
    assert "指标退化" in captured.err
    assert "long_files.production" in captured.err

    assert health.main(["--path", str(tmp_path), "--check", "--threshold", "long_file=300"]) == 2
    assert "阈值与当前阈值不同" in capsys.readouterr().err

    empty = tmp_path / "empty"
    empty.mkdir()
    assert health.main(["--path", str(empty), "--check"]) == 2
    assert "读取基线失败" in capsys.readouterr().err


def test_real_repository_scan_keeps_generated_and_test_files_out():
    """真实仓库冒烟：生成文件、测试定义与 __init__ 导出不进入对应指标。"""
    report = health.analyze(health.ROOT)
    long_paths = {record["path"] for record in report["long_files"]}
    assert "GUI/frontend/src/types/openapi.d.ts" not in long_paths
    assert "GUI/frontend/src/types/openapi.d.ts" in report["scope"]["generated_files"]
    production = [record for record in report["long_files"] if record["category"] == "production"]
    assert all(not Path(record["path"]).name.startswith("test_") for record in production)
    assert all(not record["path"].endswith("__init__.py")
               for record in report["unused_definitions"])
    assert all("test_" not in Path(record["path"]).name
               for record in report["unused_definitions"])
    assert not report["warnings"] or all("语法解析失败" not in item for item in report["warnings"])
