"""agent 快检的影响选择、保守降级与执行契约。"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

from tools import agent_check


def write(root: Path, relative: str, content: str = "VALUE = 1\n") -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def select(root: Path, changes: list[str], *, head: str = "head-1"):
    return agent_check._select_tests(
        root, changes, cache_path=root / ".cache/agent-check/import-graph.json", head=head
    )


def test_source_change_selects_colocated_and_importer_tests(tmp_path):
    write(tmp_path, "lab_workflows/pkg/core.py")
    write(tmp_path, "lab_workflows/pkg/test_core.py", "from lab_workflows.pkg.core import VALUE\n")
    write(tmp_path, "lab_workflows/pkg/test_other.py", "from lab_workflows.pkg import core\n")
    write(tmp_path, "lab_workflows/pkg/unrelated.py")

    plan = select(tmp_path, ["lab_workflows/pkg/core.py"])

    assert plan["mode"] == "targeted"
    assert plan["selected_tests"] == [
        "lab_workflows/pkg/test_core.py",
        "lab_workflows/pkg/test_other.py",
    ]
    assert plan["unmapped_files"] == []


def test_changed_test_selects_itself(tmp_path):
    write(tmp_path, "tools/test_example.py", "def test_example():\n    assert True\n")

    plan = select(tmp_path, ["tools/test_example.py"])

    assert plan["mode"] == "targeted"
    assert plan["selected_tests"] == ["tools/test_example.py"]


def test_critical_path_forces_full_suite(tmp_path):
    write(tmp_path, "params/safety_limits.yaml", "limits: {}\n")

    plan = select(tmp_path, ["params/safety_limits.yaml"])

    assert plan["mode"] == "full"
    assert plan["full_reason"]
    assert plan["selected_tests"] == []


def test_large_impact_forces_full_suite(tmp_path):
    write(tmp_path, "lab_workflows/pkg/core.py")
    for index in range(agent_check.MAX_TARGETED_TEST_FILES + 1):
        write(
            tmp_path,
            f"lab_workflows/pkg/test_consumer_{index}.py",
            "from lab_workflows.pkg.core import VALUE\n",
        )

    plan = select(tmp_path, ["lab_workflows/pkg/core.py"])

    assert plan["mode"] == "full"
    assert "影响面过大" in plan["full_reason"]


def test_unmapped_python_source_forces_full_suite(tmp_path):
    write(tmp_path, "lab_workflows/lonely.py")

    plan = select(tmp_path, ["lab_workflows/lonely.py"])

    assert plan["mode"] == "full"
    assert plan["unmapped_files"] == ["lab_workflows/lonely.py"]
    assert "没有命中测试" in plan["full_reason"]


def test_documentation_change_is_not_applicable(tmp_path):
    write(tmp_path, "docs/example.md", "# 说明\n")

    plan = select(tmp_path, ["docs/example.md"])

    assert plan["mode"] == "none"
    assert plan["status"] == "not_applicable"
    assert plan["selected_tests"] == []


def test_frontend_change_is_not_applicable(tmp_path):
    write(tmp_path, "GUI/frontend/src/example.ts", "export const value = 1;\n")

    plan = select(tmp_path, ["GUI/frontend/src/example.ts"])

    assert plan["mode"] == "none"
    assert plan["status"] == "not_applicable"
    assert "frontend" in plan["reason"]


def test_syntax_error_prevents_pytest(tmp_path, monkeypatch, capsys):
    root = tmp_path / "repo"
    write(root, "lab_workflows/broken.py", "def broken(:\n")
    monkeypatch.setattr(agent_check, "ROOT", root)

    def unexpected(*args, **kwargs):
        raise AssertionError("语法错误时不能启动 pytest")

    monkeypatch.setattr(agent_check, "_run_command", unexpected)

    assert agent_check.main(["--changed-file", "lab_workflows/broken.py", "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "failed"
    assert report["stage"] == "syntax"
    assert "SyntaxError" in report["reason"]


def test_dry_run_plans_without_executing(tmp_path, monkeypatch, capsys):
    root = tmp_path / "repo"
    write(root, "lab_workflows/pkg/core.py")
    write(root, "lab_workflows/pkg/test_core.py", "from lab_workflows.pkg.core import VALUE\n")
    monkeypatch.setattr(agent_check, "ROOT", root)

    def unexpected(*args, **kwargs):
        raise AssertionError("dry-run 不能执行测试")

    monkeypatch.setattr(agent_check, "_run_command", unexpected)

    assert agent_check.main(["--changed-file", "lab_workflows/pkg/core.py", "--dry-run", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "dry_run"
    assert report["mode"] == "targeted"
    assert report["selected_tests"] == ["lab_workflows/pkg/test_core.py"]


def test_targeted_execution_returns_json_and_pytest_command(tmp_path, monkeypatch, capsys):
    root = tmp_path / "repo"
    write(root, "lab_workflows/pkg/core.py")
    write(root, "lab_workflows/pkg/test_core.py", "from lab_workflows.pkg.core import VALUE\n")
    monkeypatch.setattr(agent_check, "ROOT", root)
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, "1 passed\n", "")

    monkeypatch.setattr(agent_check, "_run_command", run)
    monkeypatch.setattr(agent_check, "verify_pytest_results", lambda path, nodes: 1)

    assert agent_check.main(["--changed-file", "lab_workflows/pkg/core.py", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "passed"
    assert report["selected_tests"] == ["lab_workflows/pkg/test_core.py"]
    command, kwargs = calls[0]
    assert command[:4] == [sys.executable, "-m", "pytest", "-q"]
    assert command[-1] == "lab_workflows/pkg/test_core.py"
    junit = Path(next(item.split("=", 1)[1] for item in command if item.startswith("--junitxml=")))
    basetemp = Path(next(item.split("=", 1)[1] for item in command if item.startswith("--basetemp=")))
    assert junit.parent == basetemp.parent and junit.parent != root
    assert kwargs["cwd"] == root


def test_full_mode_invokes_existing_fixed_check(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(agent_check, "ROOT", tmp_path)
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, "ok\n", "")

    monkeypatch.setattr(agent_check, "_run_command", run)

    assert agent_check.main(["--full", "--timeout", "30", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "passed"
    assert report["mode"] == "full"
    assert calls[0][0] == [sys.executable, "-m", "tools.check", "--timeout", "30.0"]
    assert calls[0][1]["timeout_s"] == 55.0


def test_full_mode_default_timeout_preserves_command_string(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(agent_check, "ROOT", tmp_path)
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, "ok\n", "")

    monkeypatch.setattr(agent_check, "_run_command", run)

    assert agent_check.main(["--full", "--json"]) == 0
    assert calls[0][0][-1] == "60.0"
    assert calls[0][1]["timeout_s"] == 85.0


def test_path_outside_repository_is_rejected(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(agent_check, "ROOT", tmp_path / "repo")

    assert agent_check.main(["--changed-file", "../outside.py", "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "failed"
    assert report["stage"] == "selection"
    assert "路径必须位于仓库内" in report["reason"]


def test_test_failure_is_not_reported_as_pass(tmp_path, monkeypatch, capsys):
    root = tmp_path / "repo"
    write(root, "tools/test_example.py", "def test_example():\n    assert True\n")
    monkeypatch.setattr(agent_check, "ROOT", root)

    def run(command, **kwargs):
        return subprocess.CompletedProcess(command, 1, "assert False\n", "")

    monkeypatch.setattr(agent_check, "_run_command", run)

    assert agent_check.main(["--changed-file", "tools/test_example.py", "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "failed"
    assert report["stage"] == "tests"
    assert report["returncode"] == 1


def test_transitive_importer_is_selected(tmp_path):
    write(tmp_path, "lab_workflows/pkg/changed.py")
    write(tmp_path, "lab_workflows/pkg/caller.py", "from lab_workflows.pkg.changed import VALUE\n")
    write(
        tmp_path,
        "lab_workflows/pkg/test_caller.py",
        "from lab_workflows.pkg.caller import VALUE\n",
    )

    plan = select(tmp_path, ["lab_workflows/pkg/changed.py"])

    assert plan["mode"] == "targeted"
    assert plan["selected_tests"] == ["lab_workflows/pkg/test_caller.py"]


def test_deleted_source_still_selects_importer(tmp_path):
    source = write(tmp_path, "lab_workflows/pkg/core.py")
    write(tmp_path, "lab_workflows/pkg/test_core.py", "from lab_workflows.pkg.core import VALUE\n")
    assert select(tmp_path, ["lab_workflows/pkg/core.py"])["mode"] == "targeted"

    source.unlink()
    plan = select(tmp_path, ["lab_workflows/pkg/core.py"])

    assert plan["mode"] == "targeted"
    assert plan["selected_tests"] == ["lab_workflows/pkg/test_core.py"]
    assert plan["deleted_files"] == ["lab_workflows/pkg/core.py"]


def test_added_module_rebuilds_previously_unresolved_import(tmp_path):
    write(tmp_path, "lab_workflows/pkg/other.py")
    write(
        tmp_path,
        "lab_workflows/pkg/test_optional.py",
        "from lab_workflows.pkg.other import VALUE\nimport lab_workflows.pkg.optional\n",
    )
    assert select(tmp_path, ["lab_workflows/pkg/other.py"])["mode"] == "targeted"

    write(tmp_path, "lab_workflows/pkg/optional.py")
    plan = select(tmp_path, ["lab_workflows/pkg/optional.py"])

    assert plan["mode"] == "targeted"
    assert plan["selected_tests"] == ["lab_workflows/pkg/test_optional.py"]


def test_content_change_reuses_graph_and_reparses_only_stale_files(tmp_path, monkeypatch):
    write(tmp_path, "lab_workflows/pkg/core.py")
    write(tmp_path, "lab_workflows/pkg/test_core.py", "from lab_workflows.pkg.core import VALUE\n")
    calls = []
    original = agent_check.source_dependencies

    def counted(*args, **kwargs):
        calls.append(args[1])
        return original(*args, **kwargs)

    monkeypatch.setattr(agent_check, "source_dependencies", counted)
    select(tmp_path, ["lab_workflows/pkg/core.py"])
    first_calls = len(calls)
    write(tmp_path, "lab_workflows/pkg/core.py", "VALUE = 2\n")
    calls.clear()
    select(tmp_path, ["lab_workflows/pkg/core.py"])

    assert first_calls == 1
    assert len(calls) == 1
    assert calls[0] == [tmp_path / "lab_workflows/pkg/core.py"]


def test_deleted_test_is_not_executed(tmp_path):
    test = write(tmp_path, "tools/test_example.py", "def test_example():\n    assert True\n")
    select(tmp_path, ["tools/test_example.py"])
    test.unlink()

    plan = select(tmp_path, ["tools/test_example.py"])

    assert plan["mode"] == "none"
    assert plan["status"] == "not_applicable"
    assert plan["selected_tests"] == []
    assert plan["deleted_files"] == ["tools/test_example.py"]


def test_scripts_and_experiments_are_graph_nodes_not_test_roots(tmp_path):
    write(tmp_path, "scripts/pkg/helper.py")
    write(tmp_path, "experiments/example.py", "from scripts.pkg.helper import VALUE\n")
    write(tmp_path, "lab_workflows/test_entry.py", "from experiments.example import VALUE\n")

    plan = select(tmp_path, ["scripts/pkg/helper.py"])

    assert plan["mode"] == "targeted"
    assert plan["selected_tests"] == ["lab_workflows/test_entry.py"]


def test_documentation_and_code_change_still_targets_code(tmp_path):
    write(tmp_path, "docs/example.md", "# 说明\n")
    write(tmp_path, "lab_workflows/pkg/core.py")
    write(tmp_path, "lab_workflows/pkg/test_core.py", "from lab_workflows.pkg.core import VALUE\n")

    plan = select(tmp_path, ["docs/example.md", "lab_workflows/pkg/core.py"])

    assert plan["mode"] == "targeted"
    assert plan["selected_tests"] == ["lab_workflows/pkg/test_core.py"]
    assert plan["ignored_files"] == ["docs/example.md"]


def test_declared_source_selects_business_test_without_import(tmp_path):
    write(tmp_path, "experiments/example.py")
    write(
        tmp_path,
        "lab_workflows/test_declared.py",
        "REGRESSION_CASES = {\n"
        "    'demo': {'analysis': {'sources': ['experiments/example.py'], 'tests': ['test_declared']}}\n"
        "}\n"
        "def test_declared():\n    assert True\n",
    )

    plan = select(tmp_path, ["experiments/example.py"])

    assert plan["mode"] == "targeted"
    assert plan["selected_tests"] == ["lab_workflows/test_declared.py"]
    assert plan["unmapped_files"] == []


def test_declaration_cache_invalidates_when_test_changes(tmp_path):
    write(tmp_path, "experiments/example.py")
    test = write(
        tmp_path,
        "lab_workflows/test_declared.py",
        "REGRESSION_CASES = {\n"
        "    'demo': {'analysis': {'sources': ['experiments/example.py'], 'tests': ['test_declared']}}\n"
        "}\n"
        "def test_declared():\n    assert True\n",
    )
    assert select(tmp_path, ["experiments/example.py"])["mode"] == "targeted"

    test.write_text("def test_declared():\n    assert True\n", encoding="utf-8")
    plan = select(tmp_path, ["experiments/example.py"])

    assert plan["mode"] == "full"
    assert plan["unmapped_files"] == ["experiments/example.py"]


def test_targeted_zero_exit_requires_junit_evidence(tmp_path, monkeypatch, capsys):
    root = tmp_path / "repo"
    write(root, "tools/test_example.py", "def test_example():\n    assert True\n")
    monkeypatch.setattr(agent_check, "ROOT", root)
    monkeypatch.setattr(
        agent_check,
        "_run_command",
        lambda command, **kwargs: subprocess.CompletedProcess(command, 0, "", ""),
    )

    def reject(path, nodes):
        raise ValueError("缺失、跳过或未实际执行关联节点")

    monkeypatch.setattr(agent_check, "verify_pytest_results", reject)

    assert agent_check.main(["--changed-file", "tools/test_example.py", "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "failed"
    assert report["stage"] == "tests"
    assert report["returncode"] == 0
    assert "未实际执行" in report["reason"]


def test_targeted_rejects_skipped_junit(tmp_path, monkeypatch, capsys):
    root = tmp_path / "repo"
    write(root, "tools/test_example.py", "def test_example():\n    assert True\n")
    monkeypatch.setattr(agent_check, "ROOT", root)

    def run(command, **kwargs):
        junit = Path(next(item.split("=", 1)[1] for item in command if item.startswith("--junitxml=")))
        junit.write_text(
            "<testsuites><testsuite><testcase classname=\"tools.test_example\" "
            "name=\"test_example\"><skipped/></testcase></testsuite></testsuites>",
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(command, 0, "1 skipped\n", "")

    monkeypatch.setattr(agent_check, "_run_command", run)

    assert agent_check.main(["--changed-file", "tools/test_example.py", "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "failed"
    assert report["stage"] == "tests"
    assert "跳过" in report["reason"]


def test_targeted_multiple_files_uses_parallel(tmp_path, monkeypatch, capsys):
    root = tmp_path / "repo"
    write(root, "tools/test_one.py", "def test_one():\n    assert True\n")
    write(root, "tools/test_two.py", "def test_two():\n    assert True\n")
    monkeypatch.setattr(agent_check, "ROOT", root)
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, "2 passed\n", "")

    monkeypatch.setattr(agent_check, "_run_command", run)
    monkeypatch.setattr(agent_check, "verify_pytest_results", lambda path, nodes: 2)

    assert agent_check.main([
        "--changed-file", "tools/test_one.py", "--changed-file", "tools/test_two.py", "--json"
    ]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "passed"
    assert calls[0][6:8] == ["-n", "auto"]


def test_pytest_deselect_addopts_is_rejected_before_launch(tmp_path, monkeypatch, capsys):
    root = tmp_path / "repo"
    write(root, "tools/test_example.py", "def test_example():\n    assert True\n")
    monkeypatch.setattr(agent_check, "ROOT", root)
    monkeypatch.setenv("PYTEST_ADDOPTS", "--deselect=tools/test_example.py::test_example")

    def unexpected(*args, **kwargs):
        raise AssertionError("缩减固定选择时不能启动 pytest")

    monkeypatch.setattr(agent_check, "_run_command", unexpected)

    assert agent_check.main(["--changed-file", "tools/test_example.py", "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "failed"
    assert report["stage"] == "tests"
    assert "不能缩小固定测试集合" in report["reason"]


def test_run_command_timeout_reaps_owned_tree(tmp_path, monkeypatch):
    from test_support import scaled_timeout

    helper = tmp_path / "owned_tree.py"
    helper.write_text(
        "import os\n"
        "from pathlib import Path\n"
        "import subprocess\n"
        "import sys\n"
        "import time\n"
        "role, directory = sys.argv[1:]\n"
        "root = Path(directory)\n"
        "if role == 'parent':\n"
        "    subprocess.Popen([sys.executable, '-B', '-S', __file__, 'child', directory])\n"
        "ready = root / f'{role}.ready'\n"
        "temporary = ready.with_suffix('.tmp')\n"
        "temporary.write_text(str(os.getpid()), encoding='utf-8')\n"
        "temporary.replace(ready)\n"
        f"deadline = time.monotonic() + {scaled_timeout(30)!r}\n"
        "while time.monotonic() < deadline:\n"
        "    if (root / 'release').exists():\n"
        "        (root / f'{role}.survived').write_text('alive', encoding='utf-8')\n"
        "        break\n"
        "    time.sleep(0.005)\n",
        encoding="utf-8",
    )
    command = [sys.executable, "-B", "-S", str(helper), "parent", str(tmp_path)]
    release = tmp_path / "release"
    survived = [tmp_path / f"{role}.survived" for role in ("parent", "child")]
    real_popen = agent_check.subprocess.Popen

    def gated_popen(cmd, *args, **kwargs):
        proc = real_popen(cmd, *args, **kwargs)
        if cmd == command:
            # 高负载下先等真实父子完成就绪标记，再让 _run_command 的 0.3 s 超时开始计时。
            ready_deadline = time.monotonic() + scaled_timeout(20)
            while time.monotonic() < ready_deadline and proc.poll() is None:
                if all((tmp_path / f"{role}.ready").is_file() for role in ("parent", "child")):
                    break
                time.sleep(0.01)
        return proc

    monkeypatch.setattr(agent_check.subprocess, "Popen", gated_popen)
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            agent_check._run_command(command, cwd=tmp_path, timeout_s=0.3)
        assert all((tmp_path / f"{role}.ready").is_file() for role in ("parent", "child"))
        release.touch()
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline and not any(path.exists() for path in survived):
            time.sleep(0.005)
        assert not any(path.exists() for path in survived), "超时返回后本轮父子仍在执行"
    finally:
        release.touch()


@pytest.mark.parametrize("full", [False, True])
def test_timeout_cleanup_notes_are_preserved(tmp_path, monkeypatch, capsys, full):
    root = tmp_path / "repo"
    write(root, "tools/test_example.py", "def test_example():\n    assert True\n")
    monkeypatch.setattr(agent_check, "ROOT", root)

    def timeout(command, **kwargs):
        error = subprocess.TimeoutExpired(command, 1)
        error.__notes__ = ["本次进程树清理失败，不能确认子孙进程已停止"]
        raise error

    monkeypatch.setattr(agent_check, "_run_command", timeout)
    arguments = ["--full"] if full else ["--changed-file", "tools/test_example.py"]

    assert agent_check.main([*arguments, "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "failed"
    assert report["stage"] == "full_check" if full else report["stage"] == "tests"
    assert report["notes"] == ["本次进程树清理失败，不能确认子孙进程已停止"]
    assert "不能确认子孙进程已停止" in report["reason"]


def test_parser_fingerprint_change_invalidates_cache(tmp_path, monkeypatch):
    write(tmp_path, "lab_workflows/pkg/core.py")
    write(tmp_path, "lab_workflows/pkg/test_core.py", "from lab_workflows.pkg.core import VALUE\n")
    fingerprint = iter(["parser-a", "parser-b"])
    monkeypatch.setattr(agent_check, "_parser_fingerprint", lambda: next(fingerprint))
    calls = []
    original = agent_check.source_dependencies

    def counted(*args, **kwargs):
        calls.append(args[1])
        return original(*args, **kwargs)

    monkeypatch.setattr(agent_check, "source_dependencies", counted)
    assert select(tmp_path, ["lab_workflows/pkg/core.py"])["mode"] == "targeted"
    calls.clear()
    assert select(tmp_path, ["lab_workflows/pkg/core.py"])["mode"] == "targeted"
    assert calls


def test_corrupt_cache_dependency_type_rebuilds(tmp_path):
    write(tmp_path, "lab_workflows/pkg/core.py")
    write(tmp_path, "lab_workflows/pkg/test_core.py", "from lab_workflows.pkg.core import VALUE\n")
    cache_path = tmp_path / ".cache/agent-check/import-graph.json"
    assert select(tmp_path, ["lab_workflows/pkg/core.py"])["mode"] == "targeted"
    graph = json.loads(cache_path.read_text(encoding="utf-8"))
    graph["files"]["lab_workflows/pkg/core.py"]["dependencies"] = [123]
    cache_path.write_text(json.dumps(graph), encoding="utf-8")

    assert select(tmp_path, ["lab_workflows/pkg/core.py"])["mode"] == "targeted"


def test_cache_entry_without_content_id_rebuilds(tmp_path):
    write(tmp_path, "lab_workflows/pkg/core.py")
    write(tmp_path, "lab_workflows/pkg/test_core.py", "from lab_workflows.pkg.core import VALUE\n")
    cache_path = tmp_path / ".cache/agent-check/import-graph.json"
    assert select(tmp_path, ["lab_workflows/pkg/core.py"])["mode"] == "targeted"
    graph = json.loads(cache_path.read_text(encoding="utf-8"))
    del graph["files"]["lab_workflows/pkg/core.py"]["content_id"]
    cache_path.write_text(json.dumps(graph), encoding="utf-8")

    assert select(tmp_path, ["lab_workflows/pkg/core.py"])["mode"] == "targeted"


def test_referenced_node_with_null_dependencies_rebuilds(tmp_path):
    write(tmp_path, "lab_workflows/pkg/core.py")
    write(tmp_path, "lab_workflows/pkg/test_core.py", "from lab_workflows.pkg.core import VALUE\n")
    cache_path = tmp_path / ".cache/agent-check/import-graph.json"
    assert select(tmp_path, ["lab_workflows/pkg/core.py"])["mode"] == "targeted"
    graph = json.loads(cache_path.read_text(encoding="utf-8"))
    graph["files"]["lab_workflows/pkg/core.py"]["dependencies"] = None
    cache_path.write_text(json.dumps(graph), encoding="utf-8")

    assert select(tmp_path, ["lab_workflows/pkg/core.py"])["mode"] == "targeted"


def test_git_scan_uses_blob_for_clean_and_sha_for_dirty(tmp_path):
    from test_support import scaled_timeout

    def git(*arguments):
        return subprocess.run(
            ["git", *arguments], cwd=tmp_path, capture_output=True, timeout=scaled_timeout(30), check=True
        ).stdout.decode("utf-8").strip()

    git("init")
    source = write(tmp_path, "lab_workflows/core.py")
    git("add", "lab_workflows/core.py")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "fixture")

    clean = agent_check._scan_python_files(tmp_path, [])
    assert clean["lab_workflows/core.py"][1] == git("rev-parse", "HEAD:lab_workflows/core.py")

    source.write_text("VALUE = 2\n", encoding="utf-8")
    dirty = agent_check._scan_python_files(tmp_path, ["lab_workflows/core.py"])
    assert dirty["lab_workflows/core.py"][1] == agent_check.sha256(source.read_bytes()).hexdigest()
    assert dirty["lab_workflows/core.py"][1] != clean["lab_workflows/core.py"][1]
