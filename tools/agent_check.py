"""agent 迭代快检：选择受影响测试，安全路径退回固定完整快检。"""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
import time

from lab_workflows.experiment_validation import (
    changed_files,
    discover_test_cases,
    repository_path,
    source_dependencies,
    verify_pytest_results,
)
from tools import check


ROOT = Path(__file__).resolve().parent.parent
CACHE_RELATIVE = Path(".cache/agent-check/import-graph.json")
CACHE_VERSION = 4
TEST_DIRECTORIES = ("GUI/backend", "lab_workflows", "src", "tools")
EXCLUDED_TESTS = {"src/hardware_gate/test_gate.py"}
MAX_TARGETED_TEST_FILES = 12
DEFAULT_TIMEOUT_S = float(check.COMMAND_TIMEOUT_S)
FULL_CHECK_CLEANUP_GRACE_S = 25
FULL_SUITE_PREFIXES = (
    "params/",
    "src/",
    "lab_workflows/steps/",
    "constraints/",
)
FULL_SUITE_FILES = {
    "conftest.py",
    "pyproject.toml",
    "tools/check.py",
    "tools/agent_check.py",
    "lab_workflows/common.py",
    "lab_workflows/devices.py",
    "lab_workflows/wiring.py",
    "lab_workflows/setups.py",
    "lab_workflows/instrument_config.py",
    "lab_workflows/clock_sync.py",
    "lab_workflows/lockin_control.py",
    "lab_workflows/lockin_compatibility.py",
    "lab_workflows/experiment_params.py",
    "lab_workflows/experiment_runtime.py",
    "lab_workflows/experiment_validation.py",
    "lab_workflows/experiments/contracts.py",
    "lab_workflows/experiments/registry.py",
}


def _git_output(root: Path, arguments: list[str]) -> str | None:
    try:
        process = subprocess.run(
            ["git", *arguments],
            cwd=root,
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if process.returncode:
        return None
    return process.stdout.decode("utf-8", errors="replace")


def _git_head(root: Path) -> str | None:
    output = _git_output(root, ["rev-parse", "HEAD"])
    if output is None:
        return None
    return output.strip() or None


def _parser_fingerprint() -> str:
    module_path = Path(__file__).resolve()
    digest = sha256()
    for path in (module_path, module_path.parent.parent / "lab_workflows/experiment_validation.py"):
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _normalize_changes(root: Path, changes: list[str]) -> list[str]:
    resolved_root = root.resolve()
    return sorted({repository_path(resolved_root, path).relative_to(resolved_root).as_posix()
                   for path in changes})


def _is_test_file(relative: str) -> bool:
    path = Path(relative)
    return (
        path.suffix == ".py"
        and path.name.startswith("test_")
        and relative not in EXCLUDED_TESTS
        and any(relative.startswith(directory + "/") for directory in TEST_DIRECTORIES)
    )


def _full_suite_reason(relative: str) -> str | None:
    if relative in FULL_SUITE_FILES:
        return "测试基础设施或共享安全契约变化"
    if relative.startswith(FULL_SUITE_PREFIXES):
        return "驱动、参数、约束或共享安全步骤变化"
    return None


def _not_applicable_reason(relative: str) -> str | None:
    if relative.startswith("GUI/frontend/"):
        return "前端变更需运行 tools.check --profile frontend"
    if relative.startswith(("docs/", ".agents/", ".obsidian/")):
        return "文档或本地协作资产变化不执行 Python 测试"
    if relative in {"AGENTS.md", "README.md"}:
        return "文档变化不执行 Python 测试"
    if relative.startswith("scripts/") and Path(relative).suffix != ".py":
        return "脚本数据或说明变化不执行 Python 测试"
    return None


def _git_tracked_python(root: Path) -> dict[str, str] | None:
    output = _git_output(root, ["ls-files", "-s", "-z", "--", "*.py"])
    if output is None:
        return None
    tracked: dict[str, str] = {}
    for record in output.split("\0"):
        if not record:
            continue
        try:
            metadata, path = record.split("\t", 1)
            _mode, blob, stage = metadata.split()
        except ValueError:
            return None
        if stage != "0":
            return None
        tracked[path] = blob
    return tracked


def _scan_python_files(root: Path, changes: list[str]) -> dict[str, tuple[Path, str]]:
    tracked = _git_tracked_python(root)
    dirty = {relative for relative in changes if relative.endswith(".py")}
    if tracked is not None:
        deleted = {relative for relative in dirty if not (root / relative).is_file()}
        relatives = (set(tracked) - deleted) | {relative for relative in dirty if relative not in tracked}
        files: dict[str, tuple[Path, str]] = {}
        for relative in sorted(relatives):
            if not any(relative.startswith(directory + "/") for directory in check.SOURCE_DIRECTORIES):
                continue
            path = root / relative
            if not path.is_file():
                continue
            digest = tracked.get(relative)
            if relative in dirty or digest is None:
                digest = sha256(path.read_bytes()).hexdigest()
            files[relative] = (path, digest)
        return files

    files: dict[str, tuple[Path, str]] = {}
    for directory in check.SOURCE_DIRECTORIES:
        base = root / directory
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            if path.is_file():
                relative = path.relative_to(root).as_posix()
                files[relative] = (path, sha256(path.read_bytes()).hexdigest())
    return files


def _valid_cache_files(files: object) -> bool:
    if not isinstance(files, dict):
        return False
    referenced: set[str] = set()
    for relative, entry in files.items():
        if not isinstance(entry, dict):
            return False
        if "content_id" not in entry:
            return False
        content_id = entry["content_id"]
        if content_id is not None and not isinstance(content_id, str):
            return False
        dependencies = entry.get("dependencies")
        if dependencies is not None:
            if not isinstance(dependencies, list) or any(not isinstance(item, str) for item in dependencies):
                return False
            referenced.update(dependencies)
    for dependency in referenced:
        entry = files.get(dependency)
        if not isinstance(entry, dict) or entry.get("dependencies") is None:
            return False
    return True


def _load_graph(
    cache_path: Path, *, head: str | None, parser_fingerprint: str
) -> dict | None:
    try:
        graph = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        not isinstance(graph, dict)
        or graph.get("schema_version") != CACHE_VERSION
        or graph.get("head") != head
        or graph.get("parser_fingerprint") != parser_fingerprint
        or not _valid_cache_files(graph.get("files"))
    ):
        return None
    declarations = graph.get("declarations")
    if not isinstance(declarations, list) or any(
        not isinstance(item, list)
        or len(item) != 2
        or any(not isinstance(part, str) for part in item)
        for item in declarations
    ):
        return None
    return graph


def _save_graph(cache_path: Path, graph: dict) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=cache_path.parent, prefix="import-graph-", suffix=".tmp", delete=False
        ) as temporary:
            json.dump(graph, temporary, ensure_ascii=False, sort_keys=True)
            temporary.write("\n")
            temporary_path = Path(temporary.name)
        temporary_path.replace(cache_path)
    except OSError:
        return


def _discover_tests(root: Path, scanned: dict[str, tuple[Path, str]]) -> list[Path]:
    return [scanned[relative][0] for relative in sorted(scanned) if _is_test_file(relative)]


def _rebuild_graph(
    root: Path,
    scanned: dict[str, tuple[Path, str]],
    known_files: set[Path],
) -> tuple[dict[Path, set[Path]], bool]:
    cache: dict[Path, set[Path]] = {}
    for test in _discover_tests(root, scanned):
        source_dependencies(root, [test], cache, known_files)
    return cache, True


def _update_graph(
    root: Path,
    scanned: dict[str, tuple[Path, str]],
    cached_files: dict,
    known_files: set[Path],
) -> tuple[dict[Path, set[Path]], bool]:
    cache = {
        root / relative: {root / dependency for dependency in entry["dependencies"]}
        for relative, entry in cached_files.items()
        if entry["dependencies"] is not None
    }
    stale = [
        relative
        for relative, (_, digest) in scanned.items()
        if relative not in cached_files or cached_files[relative]["content_id"] != digest
    ]
    for relative in stale:
        cache.pop(root / relative, None)
    for relative in stale:
        source_dependencies(root, [scanned[relative][0]], cache, known_files)
    return cache, any(_is_test_file(relative) for relative in stale)


def _canonicalize_cache(
    root: Path,
    cache: dict[Path, set[Path]],
    scanned: dict[str, tuple[Path, str]],
) -> None:
    """Windows 导入名与 Git 路径大小写不同，统一到扫描到的实际路径。"""
    by_case = {relative.casefold(): path for relative, (path, _) in scanned.items()}

    def canonical(path: Path) -> Path:
        relative = path.relative_to(root).as_posix()
        return by_case.get(relative.casefold(), path)

    normalized = {
        canonical(path): {canonical(dependency) for dependency in dependencies}
        for path, dependencies in cache.items()
    }
    cache.clear()
    cache.update(normalized)


def _complete_graph(
    root: Path,
    cache: dict[Path, set[Path]],
    known_files: set[Path],
    scanned: dict[str, tuple[Path, str]],
) -> None:
    """补齐引用节点并统一路径大小写；注册表与已删除节点为终节点。"""
    _canonicalize_cache(root, cache, scanned)
    referenced = {
        dependency.relative_to(root).as_posix()
        for dependencies in cache.values()
        for dependency in dependencies
    }
    cached = {path.relative_to(root).as_posix() for path in cache}
    for relative in referenced - cached:
        path = scanned[relative][0] if relative in scanned else root / relative
        if not path.is_file() or relative == "lab_workflows/experiments/registry.py":
            cache[path] = set()
        else:
            source_dependencies(root, [path], cache, known_files)
    _canonicalize_cache(root, cache, scanned)


def _reverse_index(cache: dict[Path, set[Path]]) -> dict[Path, set[Path]]:
    reverse: dict[Path, set[Path]] = {}
    for importer, dependencies in cache.items():
        for dependency in dependencies:
            reverse.setdefault(dependency, set()).add(importer)
    return reverse


def _declared_test_sources(root: Path) -> list[tuple[Path, str]]:
    acquisitions, regressions = discover_test_cases(root)
    declarations: list[tuple[Path, str]] = []
    for claim in acquisitions.values():
        tests = sorted({node.split("::")[0] for cases in claim["cases"].values() for node in cases})
        declarations.extend((root / source, test) for source in claim["sources"] for test in tests)
    for claim in regressions.values():
        for details in claim.values():
            tests = sorted({node.split("::")[0] for node in details["nodes"]})
            declarations.extend((root / source, test) for source in details["sources"] for test in tests)
    return declarations


def _reachable_importers(reverse: dict[Path, set[Path]], source: Path) -> set[Path]:
    seen: set[Path] = set()
    pending = list(reverse.get(source, ()))
    while pending:
        importer = pending.pop()
        if importer in seen:
            continue
        seen.add(importer)
        pending.extend(reverse.get(importer, ()))
    return seen


def _select_tests(
    root: Path,
    changes: list[str],
    *,
    cache_path: Path,
    head: str | None,
) -> dict:
    root = root.resolve()
    normalized = _normalize_changes(root, changes)
    plan = {
        "mode": "none",
        "status": "planned",
        "changed_files": normalized,
        "selected_tests": [],
        "candidate_tests": [],
        "ignored_files": [],
        "matches": {},
        "unmapped_files": [],
        "deleted_files": [relative for relative in normalized if not (root / relative).exists()],
        "full_reason": None,
        "reason": None,
        "coverage": "static_imports_and_declared_sources",
    }
    if not normalized:
        plan.update(status="not_applicable", reason="没有变更文件")
        return plan

    full_reasons = [reason for relative in normalized if (reason := _full_suite_reason(relative))]
    if full_reasons:
        plan.update(mode="full", full_reason="；".join(sorted(set(full_reasons))))
        return plan

    ignored_reasons = {relative: _not_applicable_reason(relative) for relative in normalized}
    non_python = [relative for relative in normalized if Path(relative).suffix != ".py"]
    ignored_non_python = [relative for relative in non_python if ignored_reasons[relative]]
    plan["ignored_files"] = sorted(ignored_non_python)
    if set(non_python) - set(ignored_non_python):
        plan.update(mode="full", full_reason="未分类的非 Python 配置或资源变化")
        return plan

    python_files = [relative for relative in normalized if Path(relative).suffix == ".py"]
    if not python_files:
        reasons = sorted({reason for reason in ignored_reasons.values() if reason})
        reason = "；".join(reasons) if reasons else "没有 Python 源码变化"
        plan.update(status="not_applicable", reason=reason)
        return plan

    parser_fingerprint = _parser_fingerprint()
    graph = _load_graph(cache_path, head=head, parser_fingerprint=parser_fingerprint)
    previous_files = graph.get("files", {}) if graph else {}
    scanned = _scan_python_files(root, normalized)
    file_set = sha256("\0".join(sorted(scanned)).encode("utf-8")).hexdigest()
    if graph is not None and graph.get("file_set") != file_set:
        graph = None
    known_files = {path for path, _ in scanned.values()}
    known_files.update(root / relative for relative in normalized)
    known_files.update(root / relative for relative in previous_files)
    if graph is None:
        cache, declarations_stale = _rebuild_graph(root, scanned, known_files)
    else:
        cache, declarations_stale = _update_graph(root, scanned, previous_files, known_files)

    try:
        if declarations_stale or graph is None:  # 无缓存图时重建，declarations_stale 必为 True
            declarations = _declared_test_sources(root)
        else:
            declarations = [(root / source, test) for source, test in graph["declarations"]]
    except ValueError as exc:
        plan.update(mode="full", full_reason=f"测试声明无法解析，保守退回完整快检: {exc}")
        return plan
    declared_reverse: dict[Path, set[str]] = {}
    for source, test in declarations:
        for dependency in source_dependencies(root, [source], cache, known_files):
            declared_reverse.setdefault(dependency, set()).add(test)
    _complete_graph(root, cache, known_files, scanned)
    reverse = _reverse_index(cache)

    selected: set[str] = set()
    unmapped: list[str] = []
    for relative in python_files:
        path = root / relative
        is_test = _is_test_file(relative)
        if is_test:
            matches = [relative] if path.is_file() else []
        else:
            matches = sorted(
                {
                    importer.relative_to(root).as_posix()
                    for importer in _reachable_importers(reverse, path)
                    if _is_test_file(importer.relative_to(root).as_posix()) and importer.is_file()
                }
                | declared_reverse.get(path, set())
            )
        plan["matches"][relative] = matches
        selected.update(matches)
        if not matches and not is_test:
            unmapped.append(relative)

    plan["candidate_tests"] = sorted(selected)
    plan["unmapped_files"] = sorted(unmapped)
    saved_files = {}
    for relative, (path, digest) in scanned.items():
        dependencies = cache.get(path)
        saved_files[relative] = {
            "content_id": digest,
            "dependencies": None if dependencies is None else sorted(
                dependency.relative_to(root).as_posix() for dependency in dependencies
            ),
        }
    scanned_paths = {path for path, _ in scanned.values()}
    for path in set(cache) - scanned_paths:
        saved_files[path.relative_to(root).as_posix()] = {"content_id": None, "dependencies": []}
    _save_graph(cache_path, {
        "schema_version": CACHE_VERSION,
        "head": head,
        "parser_fingerprint": parser_fingerprint,
        "file_set": file_set,
        "files": saved_files,
        "declarations": [[source.relative_to(root).as_posix(), test] for source, test in declarations],
    })

    if unmapped:
        plan.update(mode="full", full_reason="变更源码没有命中测试，保守退回完整快检")
        return plan
    if len(selected) > MAX_TARGETED_TEST_FILES:
        plan.update(mode="full", full_reason=f"影响面过大：{len(selected)} 个测试文件超过 {MAX_TARGETED_TEST_FILES}")
        return plan
    if not selected:
        plan.update(status="not_applicable", reason="没有可执行的现存测试目标")
        return plan
    plan["selected_tests"] = sorted(selected)
    plan.update(mode="targeted", reason="按静态导入与显式测试声明选择受影响测试")
    return plan


def _syntax_check(root: Path, relatives: list[str]) -> None:
    for relative in relatives:
        path = root / relative
        if path.is_file():
            compile(path.read_bytes(), str(path), "exec", dont_inherit=True)


def _run_command(command: list[str], *, cwd: Path, timeout_s: float) -> subprocess.CompletedProcess:
    windows = os.name == "nt"
    process = subprocess.Popen(
        command,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=not windows,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired as original:
        notes = []
        try:
            if windows:
                if process.poll() is None:
                    subprocess.run(
                        ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                        timeout=10,
                        check=True,
                    )
                else:
                    notes.append("本次父进程已退出，不能确认子孙进程已停止")
            else:
                # 仅非 Windows 执行；Windows 上的类型存根没有 killpg/SIGKILL。
                os.killpg(process.pid, signal.SIGKILL)  # pyright: ignore[reportAttributeAccessIssue]
        except Exception as exc:
            notes.append(f"本次进程树清理失败，不能确认子孙进程已停止: {type(exc).__name__}: {exc}")
        try:
            process.communicate(timeout=10)
        except Exception as exc:
            notes.append(f"本次父进程回收失败: {type(exc).__name__}: {exc}")
        if notes:
            setattr(original, "__notes__", [*getattr(original, "__notes__", ()), *notes])
        raise
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def _tail(value: str | None, limit: int = 4000) -> str:
    text = value or ""
    return text[-limit:]


def _emit(report: dict, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    print(
        f"[agent-check] mode={report['mode']} status={report['status']} "
        f"tests={len(report['selected_tests'])} duration={report['duration_s']:.3f}s"
    )
    if report.get("full_reason"):
        print(f"[agent-check] full: {report['full_reason']}")
    if report.get("reason"):
        print(f"[agent-check] {report['reason']}")
    for test in report["selected_tests"]:
        print(f"[agent-check] test: {test}")
    if report["status"] == "failed":
        if report.get("stdout_tail"):
            print(report["stdout_tail"], file=sys.stderr)
        if report.get("stderr_tail"):
            print(report["stderr_tail"], file=sys.stderr)


def _timeout_failure(exc: subprocess.TimeoutExpired, stage: str) -> dict:
    notes = list(getattr(exc, "__notes__", ()))
    reason = f"TimeoutExpired: {exc}"
    if notes:
        reason += "; " + "; ".join(notes)
    return {"status": "failed", "stage": stage, "reason": reason, "notes": notes}


def _command_result(result: subprocess.CompletedProcess, stage: str) -> dict:
    return {
        "status": "passed" if result.returncode == 0 else "failed",
        "stage": stage,
        "returncode": result.returncode,
        "stdout_tail": _tail(result.stdout),
        "stderr_tail": _tail(result.stderr),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--changed", action="store_true", help="选择相对 HEAD 的工作区与新文件变更")
    source.add_argument("--changed-since", metavar="REF", help="选择相对指定 Git 基线的变更")
    source.add_argument("--changed-file", action="append", metavar="PATH", help="显式指定变更文件，可重复")
    parser.add_argument("--full", action="store_true", help="直接运行既有固定完整快检")
    parser.add_argument("--dry-run", action="store_true", help="只报告选择结果，不执行测试")
    parser.add_argument("--json", action="store_true", help="向 stdout 输出机器可读 JSON")
    parser.add_argument("--timeout", type=check._positive_seconds, default=DEFAULT_TIMEOUT_S, help="测试子进程超时秒数，默认 60")
    args = parser.parse_args(argv)
    if not args.full and not (args.changed or args.changed_since or args.changed_file):
        parser.error("需要 --changed、--changed-since、--changed-file 或 --full 之一")

    started = time.monotonic()
    report = {
        "schema_version": 1,
        "mode": "none",
        "status": "not_applicable",
        "stage": "selection",
        "changed_files": [],
        "selected_tests": [],
        "candidate_tests": [],
        "ignored_files": [],
        "matches": {},
        "unmapped_files": [],
        "deleted_files": [],
        "full_reason": None,
        "reason": None,
        "coverage": "static_imports_and_declared_sources",
        "command": [],
        "returncode": None,
        "tests_executed": None,
        "notes": [],
        "stdout_tail": "",
        "stderr_tail": "",
        "duration_s": 0.0,
    }
    try:
        if args.full:
            report.update(mode="full", status="planned", reason="显式完整快检")
        else:
            if args.changed_file:
                changes = args.changed_file
            else:
                changes = changed_files(ROOT, args.changed_since or "HEAD")
            plan = _select_tests(
                ROOT,
                changes,
                cache_path=ROOT / CACHE_RELATIVE,
                head=_git_head(ROOT),
            )
            report.update(plan)
            report["stage"] = "selection"
            if report["mode"] == "none":
                report["duration_s"] = round(time.monotonic() - started, 3)
                _emit(report, as_json=args.json)
                return 0

        syntax_files = [relative for relative in report["changed_files"] if Path(relative).suffix == ".py"]
        try:
            _syntax_check(ROOT, syntax_files)
        except (OSError, SyntaxError) as exc:
            report.update(status="failed", stage="syntax", reason=f"{type(exc).__name__}: {exc}")
        else:
            if args.dry_run:
                report.update(status="dry_run", stage="dry_run")
            else:
                if report["mode"] == "full":
                    command = [sys.executable, "-m", "tools.check", "--timeout", str(args.timeout)]
                    report["command"] = command
                    try:
                        result = _run_command(
                            command, cwd=ROOT, timeout_s=args.timeout + FULL_CHECK_CLEANUP_GRACE_S
                        )
                    except subprocess.TimeoutExpired as exc:
                        report.update(_timeout_failure(exc, "full_check"))
                    else:
                        report.update(_command_result(result, "full_check"))
                else:
                    try:
                        check._validate_pytest_addopts()
                        with TemporaryDirectory(prefix="agent-check-") as temporary:
                            junit = Path(temporary) / "pytest.xml"
                            basetemp = Path(temporary) / "pytest-tmp"
                            command = [
                                sys.executable, "-m", "pytest", "-q",
                                f"--junitxml={junit}", f"--basetemp={basetemp}",
                            ]
                            if len(report["selected_tests"]) > 1:
                                command.extend(["-n", "auto"])
                            command.extend(report["selected_tests"])
                            report["command"] = command
                            result = _run_command(command, cwd=ROOT, timeout_s=args.timeout)
                            report.update(_command_result(result, "tests"))
                            if result.returncode == 0:
                                report["tests_executed"] = verify_pytest_results(
                                    junit, report["selected_tests"]
                                )
                    except subprocess.TimeoutExpired as exc:
                        report.update(_timeout_failure(exc, "tests"))
                    except (OSError, ValueError) as exc:
                        report.update(status="failed", stage="tests", reason=f"{type(exc).__name__}: {exc}")
    except (OSError, ValueError, SyntaxError) as exc:
        report.update(status="failed", stage="selection", reason=f"{type(exc).__name__}: {exc}")

    report["duration_s"] = round(time.monotonic() - started, 3)
    _emit(report, as_json=args.json)
    return 0 if report["status"] in {"passed", "not_applicable", "dry_run"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
