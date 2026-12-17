"""以注册表为范围的静态边界回归；不导入实验模块，不连接硬件。

跨实验执行类继承、父执行器状态重建、外部执行器状态写入**零容忍**：三项都必须为空。
动态工厂、容器传播和反射仍须代码审查。

注册表顺序守卫同样只读文本与 `glob`：`_DEFINITIONS` 的稳定 ID 尾注顺序必须与
`experiments/registry_order.txt` 逐项相同，且顺序文件覆盖的模块目录集合必须等于磁盘上
带 `definition.py` 的目录集合。生成与改写由 `python -m tools.gen_experiment_registry` 负责。

依赖方向守卫扫描 `src/` 生产代码，禁止驱动层反向导入 `lab_workflows`。

安全校验单一来源守卫扫描脚本、notebook 与生产代码：`validate_safety_limit` 只允许定义在
`lab_workflows/common.py`。

跨实验导入棘轮按模块级冻结现有 `导入方 -> 被导入模块`，新增与消失都要改白名单 `CROSS_EXPERIMENT_IMPORTS`；
共享包 `z_chain_common` 作为被导入方不受限。
"""
from __future__ import annotations

import ast
import json
import os
import re
from collections import Counter
from importlib.util import resolve_name
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PREFIX = "lab_workflows.experiment_modules."
REGISTRY_PATH = "lab_workflows/experiments/registry.py"
ORDER_PATH = "lab_workflows/experiments/registry_order.txt"
MODULES_PATH = "lab_workflows/experiment_modules"
_SKIP_DIRS = {"__pycache__", ".pytest_cache", ".ipynb_checkpoints", ".git"}
_WALK_CACHE: dict[tuple[str, tuple[str, ...]], tuple[Path, ...]] = {}
_TEXT_CACHE: dict[tuple[Path, str], str] = {}
_AST_CACHE: dict[Path, ast.Module] = {}
_SOURCES_ROOT: dict[str, ast.Module] | None = None
_MODULE_EXISTS_CACHE: dict[str, bool] = {}


def _walk_files(root: Path, directory: str, suffixes: tuple[str, ...]) -> tuple[Path, ...]:
    if root == ROOT:
        key = (directory, suffixes)
        cached = _WALK_CACHE.get(key)
        if cached is not None:
            return cached
    base = root / directory
    found: list[Path] = []
    if base.is_dir():
        for current, dirs, files in os.walk(base):
            dirs[:] = sorted(name for name in dirs if name not in _SKIP_DIRS)
            current_path = Path(current)
            for name in sorted(files):
                if name.endswith(suffixes):
                    path = current_path / name
                    if path.is_file():
                        found.append(path)
    result = tuple(sorted(found))
    if root == ROOT:
        _WALK_CACHE[(directory, suffixes)] = result
    return result


def _read_text(path: Path, *, root: Path | None = None, encoding: str = "utf-8-sig") -> str:
    if root != ROOT:
        return path.read_text(encoding=encoding)
    key = (path, encoding)
    cached = _TEXT_CACHE.get(key)
    if cached is None:
        cached = path.read_text(encoding=encoding)
        _TEXT_CACHE[key] = cached
    return cached


def _parse_ast(path: Path, *, root: Path | None = None) -> ast.Module:
    if root != ROOT:
        return ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    cached = _AST_CACHE.get(path)
    if cached is None:
        cached = ast.parse(_read_text(path, root=root, encoding="utf-8-sig"), filename=str(path))
        _AST_CACHE[path] = cached
    return cached


def _imports(tree: ast.Module, package: str) -> dict[str, str]:
    result = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package) if node.level else node.module
            for alias in node.names:
                if alias.name != "*":
                    result[alias.asname or alias.name] = f"{module}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                key = alias.asname or alias.name.split(".")[0]
                result[key] = alias.name if alias.asname else key
    return result


def _imported_modules(tree: ast.Module, package: str) -> set[str]:
    imports = ast.Module(body=[node for node in ast.walk(tree)
        if isinstance(node, (ast.ImportFrom, ast.Import))], type_ignores=[])
    return set(_imports(imports, package).values())


def _name(node: ast.AST, names: dict[str, str]) -> str:
    if isinstance(node, ast.Name):
        return names.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        prefix = _name(node.value, names)
        return f"{prefix}.{node.attr}" if prefix else ""
    return ""


def _registered_entries(root: Path) -> list[tuple[str, str]]:
    """静态读出 `_DEFINITIONS` 的 `(模块目录名, 稳定 ID 尾注)`，顺序即列表顺序。

    稳定 ID 取自生成器写在条目行尾的注记；只读文本与 AST，不导入实验模块。
    缺少尾注时返回空串，由顺序守卫另行断言。
    """
    text = (root / REGISTRY_PATH).read_text(encoding="utf-8")
    tree = ast.parse(text)
    imports = _imports(tree, "lab_workflows.experiments")
    definitions = next(node.value for node in tree.body if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "_DEFINITIONS" for target in node.targets))
    assert isinstance(definitions, (ast.List, ast.Tuple)), "注册表达方式变化，须显式更新静态覆盖入口"
    lines = text.split("\n")
    entries = []
    for item in definitions.elts:
        assert isinstance(item, ast.Name) and item.id in imports, "存在未纳入静态覆盖的注册定义"
        qualified = imports[item.id]
        assert qualified.startswith(PREFIX) and ".definition." in qualified, qualified
        _, _, note = lines[item.lineno - 1][item.col_offset:].partition("#")
        entries.append((qualified[len(PREFIX):].split(".")[0], note.strip()))
    return entries


def _registered_families(root: Path) -> set[str]:
    families = [directory for directory, _ in _registered_entries(root)]
    assert len(set(families)) == len(families), "重复模块注册须重新审查覆盖方式"
    return set(families)


def _order_file_ids(root: Path) -> list[str]:
    """读取顺序文件的稳定 ID，一行一个，顺序即 GUI 展示顺序。"""
    return [line for line in (root / ORDER_PATH).read_text(encoding="utf-8").splitlines() if line]


def _sources(root: Path) -> dict[str, ast.Module]:
    global _SOURCES_ROOT
    if root == ROOT and _SOURCES_ROOT is not None:
        return dict(_SOURCES_ROOT)
    sources = {}
    for family in sorted(_registered_families(root)):
        directory = root / "lab_workflows/experiment_modules" / family
        paths = sorted(directory.glob("*.py"))
        assert paths, f"注册实验缺少源码目录：{family}"
        for path in paths:
            if path.name.startswith("test_"):
                continue
            module = f"{PREFIX}{family}.{path.stem}"
            sources[module] = _parse_ast(path, root=root)
    if root == ROOT:
        _SOURCES_ROOT = dict(sources)
    return sources


def _foreign_executor(target: str, module: str) -> bool:
    return (target.startswith(PREFIX) and target.rsplit(".", 1)[-1].endswith("Workflow")
        and target[len(PREFIX):].split(".")[0] != module[len(PREFIX):].split(".")[0])


def _self_writes(function: ast.FunctionDef | None) -> Counter[str]:
    counts: Counter[str] = Counter()
    if function is None:
        return counts
    for node in ast.walk(function):
        targets = node.targets if isinstance(node, ast.Assign) else (
            [node.target] if isinstance(node, (ast.AnnAssign, ast.AugAssign)) else [])
        for target in targets:
            for item in ast.walk(target):
                if isinstance(item, ast.Attribute) and isinstance(item.value, ast.Name) and item.value.id == "self":
                    counts[item.attr] += 1
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"update", "clear", "setdefault", "pop"}
                and isinstance(node.func.value, ast.Attribute)
                and isinstance(node.func.value.value, ast.Name) and node.func.value.value.id == "self"):
            counts[node.func.value.attr] += 1
    return counts


def _body_nodes(function: ast.FunctionDef | ast.AsyncFunctionDef):
    """分开分析词法作用域，不把嵌套函数里同名变量误当成外层对象。"""
    def visit(node):
        yield node
        for child in ast.iter_child_nodes(node):
            if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                yield from visit(child)
    for statement in function.body:
        if not isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield from visit(statement)


def _instance_writes(tree: ast.Module, names: dict[str, str], module: str) -> Counter[str]:
    counts: Counter[str] = Counter()
    for function in (node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))):
        objects: dict[str, str] = {}
        local_names = dict(names)
        for node in _body_nodes(function):
            if isinstance(node, (ast.ImportFrom, ast.Import)):
                imported = _imports(ast.Module(body=[node], type_ignores=[]), module.rsplit(".", 1)[0])
                local_names.update(imported)
                for name in imported:
                    objects.pop(name, None)
            targets = node.targets if isinstance(node, ast.Assign) else (
                [node.target] if isinstance(node, (ast.AnnAssign, ast.AugAssign)) else [])
            value = getattr(node, "value", None)
            inferred = objects.get(value.id) if isinstance(value, ast.Name) else None
            if isinstance(value, ast.Call):
                target = _name(value.func, local_names)
                # 也识别显式类工厂；不推断任意函数返回类型。
                if not target.rsplit(".", 1)[-1].endswith("Workflow"):
                    target = target.rsplit(".", 1)[0]
                if _foreign_executor(target, module):
                    inferred = target
            for item in targets:
                if isinstance(item, ast.Name):
                    local_names.pop(item.id, None)
                    if inferred:
                        objects[item.id] = inferred
                    else:
                        objects.pop(item.id, None)
            accesses = [item for target in targets for item in ast.walk(target)]
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"update", "clear", "setdefault", "pop"}):
                accesses.extend(ast.walk(node.func.value))
            for item in accesses:
                if (isinstance(item, ast.Attribute) and isinstance(item.value, ast.Name)
                        and item.value.id in objects):
                    counts[f"{objects[item.value.id]}.{item.attr}"] += 1
    return counts


def _snapshot(root: Path):
    sources = _sources(root)
    classes = {}
    for module, tree in sources.items():
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                constructor = next((item for item in node.body
                    if isinstance(item, ast.FunctionDef) and item.name == "__init__"), None)
                classes[f"{module}.{node.name}"] = _self_writes(constructor)
    edges = set()
    constructors = {}
    instances = {}
    for module, tree in sources.items():
        names = _imports(tree, module.rsplit(".", 1)[0])
        constructor_names = dict(names)
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            for base in node.bases:
                target = _name(base, names)
                if not _foreign_executor(target, module):
                    continue
                key = f"{module}.{node.name}"
                edges.add((key, target))
                constructor_names[node.name] = target
                assert target in classes, f"父执行器不存在或未纳入注册源码覆盖：{target}"
                inherited = classes[target]
                direct = classes[key]
                copied = {field: count for field, count in direct.items() if field in inherited}
                if copied:
                    constructors[f"{key} -> {target}"] = copied
        writes = _instance_writes(tree, constructor_names, module)
        if writes:
            instances[module] = dict(writes)
    return edges, constructors, instances


def _extra_writes(actual: dict[str, dict[str, int]], allowed: dict[str, dict[str, int]]):
    return {key: dict(extra) for key, value in actual.items()
        if (extra := Counter(value) - Counter(allowed.get(key, {})))}


def test_all_registered_experiments_cannot_add_executor_coupling():
    edges, constructors, instances = _snapshot(ROOT)
    assert not edges, f"存在跨实验执行类继承：{sorted(edges)}"
    assert not constructors, f"存在父执行器状态重建：{constructors}"
    assert not instances, f"存在外部执行器状态写入：{instances}"


@pytest.mark.parametrize("source", [
    "from ..other.workflow import Workflow as Parent\nclass Workflow(Parent): pass",
    "from ..other import workflow as sibling\nclass Workflow(sibling.Workflow): pass",
    "import lab_workflows.experiment_modules.other.analysis as sibling\nclass AnalysisWorkflow(sibling.AnalysisWorkflow): pass",
])
def test_aliases_cannot_hide_foreign_executor_bases(source):
    tree = ast.parse(source)
    module = f"{PREFIX}sample.workflow"
    names = _imports(tree, module.rsplit(".", 1)[0])
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef))
    assert _foreign_executor(_name(cls.bases[0], names), module)


def test_direct_factory_alias_and_container_writes_are_detected():
    tree = ast.parse("""
from ..other.workflow import Workflow as Parent

def build():
    run = Parent.create_control_run()
    alias = run
    alias.devices = {}
    alias.state['calibration'] = {}
    alias.options.update({'threshold': 1})
    alias.closed = True
    alias.demod_mode = 'noise'
    alias.device_session = None
    alias.shutdown_parameters = {}
    alias.execute(['A01'])
""")
    module = f"{PREFIX}sample.workflow"
    writes = _instance_writes(tree, _imports(tree, module.rsplit(".", 1)[0]), module)
    assert writes == Counter({f"{PREFIX}other.workflow.Workflow.{field}": 1
        for field in ("devices", "state", "options", "closed", "demod_mode", "device_session", "shutdown_parameters")})
    assert _extra_writes({module: dict(writes)}, {})
    assert not _extra_writes({module: dict(writes)}, {module: dict(writes)})


@pytest.mark.parametrize("source, expected_fields", [
    ("def build():\n    from ..other.workflow import Workflow as Parent\n    run = Parent()\n    run.closed = True", ("closed",)),
    ("from ..other.workflow import Workflow as Parent\nfrom ..other.analysis import fit_curve\n"
     "def build():\n    run = Parent()\n    run = fit_curve([1, 2])\n    run.params = [3]", ()),
])
def test_local_import_and_rebinding_keep_static_type_ownership(source, expected_fields):
    tree = ast.parse(source)
    module = f"{PREFIX}sample.workflow"
    writes = _instance_writes(tree, _imports(tree, module.rsplit(".", 1)[0]), module)
    assert writes == Counter({f"{PREFIX}other.workflow.Workflow.{field}": 1 for field in expected_fields})


def test_missing_parent_executor_is_not_silent_debt_reduction(tmp_path):
    registry = tmp_path / "lab_workflows/experiments/registry.py"
    registry.parent.mkdir(parents=True)
    registry.write_text(
        "from ..experiment_modules.child.definition import DEFINITION as CHILD\n"
        "from ..experiment_modules.parent.definition import DEFINITION as PARENT\n"
        "_DEFINITIONS = [CHILD, PARENT]\n", encoding="utf-8")
    modules = tmp_path / "lab_workflows/experiment_modules"
    for family in ("child", "parent"):
        directory = modules / family
        directory.mkdir(parents=True)
        (directory / "definition.py").write_text("DEFINITION = None\n", encoding="utf-8")
    (modules / "child/workflow.py").write_text(
        "from ..parent.workflow import Workflow as Parent\n"
        "class Workflow(Parent):\n    def __init__(self):\n        self.state = {}\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="父执行器不存在"):
        _snapshot(tmp_path)


def test_constructor_state_rebuild_and_repeated_writes_cannot_expand():
    tree = ast.parse("""
class Child:
    def __init__(self):
        self.run_dir, self.states = None, {}
        self.options.update({'threshold': 1})
""")
    constructor = tree.body[0].body[0]
    writes = _self_writes(constructor)
    assert writes == Counter(run_dir=1, states=1, options=1)
    allowed = {"child": {"run_dir": 1, "states": 1}}
    assert _extra_writes({"child": dict(writes)}, allowed) == {"child": {"options": 1}}
    allowed["child"]["options"] = 1
    assert not _extra_writes({"child": dict(writes)}, allowed)
    writes["options"] += 1
    assert _extra_writes({"child": dict(writes)}, allowed) == {"child": {"options": 1}}


def test_numeric_reuse_and_own_state_do_not_count_as_executor_coupling():
    tree = ast.parse("""
from ..other.analysis import fit_curve

def analyze():
    result = fit_curve([1, 2])
    result.parameters = [3]
    state = {'summary': 'local'}
    state.update({'complete': True})
""")
    module = f"{PREFIX}sample.analysis"
    assert not _instance_writes(tree, _imports(tree, module.rsplit(".", 1)[0]), module)


@pytest.mark.parametrize("filename", ["workflow_stages.py", "analysis_execution.py", "steps/lockin.py",
                                      "steps/noise_xy_scan.py", "steps/direct_aw_control.py",
                                      "steps/direct_aw_state.py", "steps/direct_aw_control_runs.py",
                                      "analysis/direct_aw_analysis.py"])
def test_shared_execution_capabilities_do_not_import_experiments(filename):
    path = ROOT / "lab_workflows" / filename
    tree = ast.parse(path.read_text(encoding="utf-8"))
    if filename.startswith("steps/"):
        package = "lab_workflows.steps"
    elif filename.startswith("analysis/"):
        package = "lab_workflows.analysis"
    else:
        package = "lab_workflows"
    imports = ast.Module(body=[node for node in ast.walk(tree)
        if isinstance(node, (ast.ImportFrom, ast.Import))], type_ignores=[])
    assert not {name for name in _imports(imports, package).values() if name.startswith(PREFIX)}


@pytest.mark.parametrize("source", [
    "import lab_workflows",
    "import lab_workflows.plotting as plotting",
    "from lab_workflows.plotting import new_figure",
    "def build():\n    from lab_workflows import plotting",
])
def test_src_dependency_guard_detects_workflow_imports(source):
    modules = _imported_modules(ast.parse(source), "sds_acquisition.cli")
    assert any(module == "lab_workflows" or module.startswith("lab_workflows.") for module in modules)


def test_src_production_code_does_not_import_lab_workflows():
    violations = []
    for path in _walk_files(ROOT, "src", (".py",)):
        if path.name.startswith("test_"):
            continue
        tree = _parse_ast(path, root=ROOT)
        package = ".".join(path.relative_to(ROOT / "src").parent.parts)
        for module in sorted(_imported_modules(tree, package)):
            if module == "lab_workflows" or module.startswith("lab_workflows."):
                violations.append(f"{path.relative_to(ROOT).as_posix()} -> {module}")
    assert not violations, "src 驱动层不得反向依赖 lab_workflows：" + "；".join(violations)


SAFETY_LIMIT_HOME = "lab_workflows/common.py"
SAFETY_LIMIT_SCAN_DIRS = ("experiments", "scripts", "lab_workflows", "src", "GUI/backend", "tools")
_SAFETY_LIMIT_DEF = re.compile(r"^[ \t]*def[ \t]+validate_safety_limit[ \t]*\(", re.MULTILINE)


def _safety_limit_definitions(path: Path, *, root: Path | None = None) -> list[str]:
    """返回文件里定义 validate_safety_limit 的位置；notebook 按代码单元逐个检查。"""
    if path.suffix == ".py":
        raw = _read_text(path, root=root, encoding="utf-8-sig")
        if "validate_safety_limit" not in raw:
            return []
        sources = [("", raw)]
    else:
        raw = _read_text(path, root=root, encoding="utf-8")
        if "validate_safety_limit" not in raw and "\\u" not in raw:
            return []
        cells = json.loads(raw).get("cells", [])
        sources = [(f" cell {index}", "".join(cell.get("source", [])))
                   for index, cell in enumerate(cells) if cell.get("cell_type") == "code"]
    return [label for label, text in sources if _SAFETY_LIMIT_DEF.search(text)]


@pytest.mark.parametrize("source", [
    "def validate_safety_limit(name, value):\n    return value\n",
    "class Guard:\n    def validate_safety_limit (self, name, value):\n        return value\n",
])
def test_safety_limit_guard_detects_redefinition(source, tmp_path):
    script = tmp_path / "copy.py"
    script.write_text(source, encoding="utf-8")
    notebook = tmp_path / "copy.ipynb"
    notebook.write_text(json.dumps({"cells": [{"cell_type": "code", "source": source.splitlines(True)}]}),
                        encoding="utf-8")
    assert _safety_limit_definitions(script) == [""]
    assert _safety_limit_definitions(notebook) == [" cell 0"]


def test_safety_limit_has_single_definition():
    """脚本和 notebook 复制的校验会漏掉 NaN 与单侧限值，只允许 import 正式实现。"""
    violations = []
    for directory in SAFETY_LIMIT_SCAN_DIRS:
        for path in _walk_files(ROOT, directory, (".py", ".ipynb")):
            relative = path.relative_to(ROOT).as_posix()
            if relative == SAFETY_LIMIT_HOME:
                continue
            violations += [f"{relative}{label}" for label in _safety_limit_definitions(path, root=ROOT)]
    assert not violations, (
        f"validate_safety_limit 只能定义在 {SAFETY_LIMIT_HOME}，请改为 "
        "`from lab_workflows.common import validate_safety_limit`：" + "；".join(violations))


ATOMIC_WRITE_HOME = "lab_workflows/common.py"
ATOMIC_WRITE_SCAN_DIRS = ("lab_workflows", "src", "GUI/backend")
_HAND_ROLLED_REPLACE = re.compile(r"os\.replace\(|\b\w*(?:tmp|temp)\w*\.(?:replace|rename)\(", re.IGNORECASE)
# 手写“临时文件 + 替换”的剩余点，冻结于 2026-12-11，只减不增；新写盘一律用 common.atomic_write。
# 保留原因：抢救文件语义（constxy/z_field_bandwidth save_npz、projection_noise、workflow_state）、
# 替换前版本冲突检查（device_ports、wiring）、占用时退回直写（probe_detuning）、成对替换（interactive）。
# 文件不存在的条目跳过：在研未提交模块（mx_sine）。
HAND_ROLLED_ATOMIC_WRITES = {
    "lab_workflows/device_ports.py": 1,
    "lab_workflows/experiment_modules/mx_sine_control_field_optimization/run_format.py": 1,
    "lab_workflows/experiment_modules/mx_standard_rf_phase_sensitivity/run_format.py": 1,
    "lab_workflows/experiment_modules/mx_y_rf_probe_detuning_optimization/acquisition.py": 1,
    "lab_workflows/experiment_modules/projection_noise/acquisition.py": 1,
    "lab_workflows/experiment_modules/rf_sensitivity_constxy_frequency/storage.py": 2,
    "lab_workflows/experiment_modules/z_field_bandwidth/acquisition.py": 2,
    "lab_workflows/plotting/interactive.py": 2,
    "lab_workflows/wiring.py": 1,
    "lab_workflows/workflow_state.py": 1,
}


def _hand_rolled_replacements(root: Path) -> dict[str, int]:
    counts = {}
    for directory in ATOMIC_WRITE_SCAN_DIRS:
        for path in _walk_files(root, directory, (".py",)):
            relative = path.relative_to(root).as_posix()
            if path.name.startswith("test_") or relative == ATOMIC_WRITE_HOME:
                continue
            found = len(_HAND_ROLLED_REPLACE.findall(_read_text(path, root=root, encoding="utf-8-sig")))
            if found:
                counts[relative] = found
    return counts


def test_hand_rolled_atomic_write_guard_detects_patterns(tmp_path):
    module = tmp_path / "lab_workflows" / "demo.py"
    module.parent.mkdir()
    module.write_text("os.replace(a, b)\ntemporary.replace(path)\ntmp_path.rename(path)\n"
                      "text.replace('a', 'b')\npath.replace(backup / path.name)\n", encoding="utf-8")
    assert _hand_rolled_replacements(tmp_path) == {"lab_workflows/demo.py": 3}


def test_hand_rolled_atomic_writes_only_shrink():
    actual = _hand_rolled_replacements(ROOT)
    grown = [f"{path} {HAND_ROLLED_ATOMIC_WRITES.get(path, 0)}→{count}" for path, count in sorted(actual.items())
             if count > HAND_ROLLED_ATOMIC_WRITES.get(path, 0)]
    assert not grown, ("新增了手写的临时文件替换，请改用 lab_workflows.common.atomic_write"
                       "（覆盖/不覆盖、fsync、占用重试已统一）：" + "；".join(grown))
    stale = [f"{path} {allowed}→{actual.get(path, 0)}" for path, allowed in sorted(HAND_ROLLED_ATOMIC_WRITES.items())
             if (ROOT / path).exists() and actual.get(path, 0) < allowed]
    assert not stale, "手写原子替换已减少，请同步收紧 HAND_ROLLED_ATOMIC_WRITES：" + "；".join(stale)


def test_registry_definitions_follow_order_file():
    """`_DEFINITIONS` 的稳定 ID 顺序必须与 registry_order.txt 逐项相同。"""
    entries = _registered_entries(ROOT)
    missing_notes = [directory for directory, note in entries if not note]
    assert not missing_notes, f"生成块条目缺少稳定 ID 尾注：{missing_notes}"
    assert [note for _, note in entries] == _order_file_ids(ROOT), (
        "注册表顺序与 registry_order.txt 不一致，运行 python -m tools.gen_experiment_registry 更新"
    )


def test_order_file_covers_every_module_with_definition():
    """顺序文件覆盖的模块目录集合必须等于磁盘上带 definition.py 的目录集合。"""
    entries = _registered_entries(ROOT)
    order_ids = _order_file_ids(ROOT)
    assert len(order_ids) == len(set(order_ids)), "registry_order.txt 存在重复 ID"
    directories = {note: directory for directory, note in entries if note}
    uncovered = [experiment_id for experiment_id in order_ids if experiment_id not in directories]
    assert not uncovered, f"顺序文件中的 ID 没有对应的注册定义：{uncovered}"
    on_disk = {path.parent.name for path in (ROOT / MODULES_PATH).glob("*/definition.py")}
    assert {directories[experiment_id] for experiment_id in order_ids} == on_disk, (
        "顺序文件与磁盘上的实验模块目录不一致："
        f"仅顺序文件有 {sorted({directories[experiment_id] for experiment_id in order_ids} - on_disk)}，"
        f"仅磁盘有 {sorted(on_disk - {directories[experiment_id] for experiment_id in order_ids})}"
    )


SHARED_EXPERIMENT_PACKAGES = frozenset({"z_chain_common"})
ARCHIVED_MODULES_PATH = "old/experiments/lab_workflows/experiment_modules"

# 导入方实验 → 被导入的另一实验的模块。冻结于 2026-12-11，只减不增：
# 新增条目会让别的实验的内部实现变成隐式公共接口，复用的能力应先移到 steps/ 或共享包。
CROSS_EXPERIMENT_IMPORTS = {
    "bell_bloom_z_field_calibration": "mx_y_rf_sensitivity.acquisition mx_z_field_calibration.analysis_steps",
    "bperp_null": "z_chain_stability.processing",
    "coil_constant_calibration": "mx_y_rf_sensitivity.acquisition mx_y_rf_sensitivity.analysis_core",
    "mx_main_field_calibration": "mx_y_rf_sensitivity.acquisition mx_y_rf_sensitivity.analysis_core",
    "mx_main_field_scope_noise_spectrum": "mx_main_field_calibration.excitation mx_z_field_calibration.preparation",
    "mx_y_optimal_control_rf_frequency_response": (
        "mx_y_rf_sensitivity.workflow mx_z_control_params "
        "mx_z_optimal_control_rf_sensitivity.workflow"
    ),
    "mx_y_rf_frequency_response": (
        "mx_y_rf_sensitivity.acquisition mx_y_rf_sensitivity.analysis_core "
        "mx_y_rf_sensitivity.excitation mx_y_rf_sensitivity.models "
        "mx_y_rf_sensitivity.preparation mx_y_rf_sensitivity.workflow"
    ),
    "mx_y_rf_power_optimization": (
        "mx_y_rf_grid_analysis mx_y_rf_sensitivity.acquisition_steps "
        "mx_y_rf_sensitivity.analysis_plotting mx_y_rf_sensitivity.analysis_steps "
        "mx_y_rf_sensitivity.excitation mx_y_rf_sensitivity.models "
        "mx_y_rf_sensitivity.point_analysis mx_y_rf_sensitivity.preparation "
        "mx_y_rf_sensitivity.workflow"
    ),
    "mx_y_rf_probe_detuning_optimization": (
        "mx_y_rf_grid_analysis mx_y_rf_sensitivity.acquisition_steps "
        "mx_y_rf_sensitivity.analysis_plotting mx_y_rf_sensitivity.excitation "
        "mx_y_rf_sensitivity.models mx_y_rf_sensitivity.point_analysis "
        "mx_y_rf_sensitivity.preparation"
    ),
    "mx_z_control_params": "mx_y_rf_sensitivity.models",
    "mx_z_field_calibration": "mx_y_rf_sensitivity.acquisition mx_y_rf_sensitivity.analysis_core",
    "mx_z_optimal_control_rf_sensitivity": (
        "mx_y_rf_sensitivity.acquisition mx_y_rf_sensitivity.analysis "
        "mx_y_rf_sensitivity.analysis_plotting mx_y_rf_sensitivity.analysis_steps "
        "mx_y_rf_sensitivity.excitation mx_y_rf_sensitivity.point_analysis "
        "mx_y_rf_sensitivity.scan mx_y_rf_sensitivity.workflow mx_z_control_params "
        "mx_z_field_calibration.workflow"
    ),
    "noise_spectrum_xy": "mx_main_field_scope_noise_spectrum.global_analysis",
    "noise_spectrum_xy_demod3_r": "noise_spectrum_xy.calibration",
    "noise_spectrum_xy_known_noise": (
        "noise_spectrum_xy._helpers noise_spectrum_xy.acquisition "
        "noise_spectrum_xy.excitation noise_spectrum_xy.models noise_spectrum_xy.phase "
        "noise_spectrum_xy.preparation noise_spectrum_xy.processing "
        "noise_spectrum_xy.stages noise_spectrum_xy.workflow "
        "static_sensitivity.analysis_steps static_sensitivity.run_format"
    ),
    "noise_spectrum_xy_probe_am": (
        "noise_spectrum_xy._helpers noise_spectrum_xy.acquisition "
        "noise_spectrum_xy.excitation noise_spectrum_xy.models noise_spectrum_xy.phase "
        "noise_spectrum_xy.preparation noise_spectrum_xy.processing "
        "noise_spectrum_xy.stages noise_spectrum_xy.workflow "
        "noise_spectrum_xy_known_noise.acquisition "
        "noise_spectrum_xy_known_noise.analysis_core "
        "noise_spectrum_xy_known_noise.generation noise_spectrum_xy_known_noise.models"
    ),
    "pi_pulse_calibration": "z_chain_stability.processing",
    "rf_control_scale_sensitivity": (
        "rf_sensitivity_aw_known_noise.models rf_sensitivity_direct_aw._helpers "
        "rf_sensitivity_direct_aw.acquisition rf_sensitivity_direct_aw.analysis_steps "
        "rf_sensitivity_direct_aw.definition rf_sensitivity_direct_aw.models "
        "rf_sensitivity_direct_aw.phase rf_sensitivity_direct_aw.preparation "
        "rf_sensitivity_direct_aw.run_format rf_sensitivity_direct_aw.stages "
        "rf_sensitivity_direct_aw.waveform rf_sensitivity_direct_aw.workflow"
    ),
    "rf_phase_sensitivity_main_field_scan": (
        "rf_phase_sensitivity.acquisition rf_phase_sensitivity.analysis_steps "
        "rf_phase_sensitivity.models rf_phase_sensitivity.preparation "
        "rf_phase_sensitivity.run_format rf_phase_sensitivity.stages"
    ),
    "rf_sensitivity_aw_known_noise": (
        "noise_spectrum_xy_known_noise.generation rf_sensitivity_direct_aw._helpers "
        "rf_sensitivity_direct_aw.analysis rf_sensitivity_direct_aw.control_analysis "
        "rf_sensitivity_direct_aw.control_phase rf_sensitivity_direct_aw.control_runs "
        "rf_sensitivity_direct_aw.definition rf_sensitivity_direct_aw.models "
        "rf_sensitivity_direct_aw.preparation rf_sensitivity_direct_aw.run_format "
        "rf_sensitivity_direct_aw.stages rf_sensitivity_direct_aw.workflow"
    ),
    "rf_sensitivity_direct_aw": "mx_y_rf_sensitivity.analysis_core mx_z_optimal_control_rf_sensitivity.phase",
}


def _allowed_cross_experiment_edges() -> set[str]:
    return {f"{owner} -> {target}" for owner, targets in CROSS_EXPERIMENT_IMPORTS.items()
            for target in targets.split()}


def _experiment_module_exists(root: Path, dotted: str) -> bool:
    if root == ROOT:
        cached = _MODULE_EXISTS_CACHE.get(dotted)
        if cached is not None:
            return cached
    exists = False
    for base in (root / MODULES_PATH, root / ARCHIVED_MODULES_PATH):
        path = base.joinpath(*dotted.split("."))
        if path.with_suffix(".py").is_file() or (path / "__init__.py").is_file():
            exists = True
            break
    if root == ROOT:
        _MODULE_EXISTS_CACHE[dotted] = exists
    return exists


def _cross_experiment_edges(root: Path) -> set[str]:
    """扫描实验模块生产代码（含函数内导入），返回 `导入方 -> 被导入模块` 的模块级边。"""
    base = root / MODULES_PATH
    edges = set()
    for path in _walk_files(root, MODULES_PATH, (".py",)):
        if path.name.startswith("test_"):
            continue
        relative = path.relative_to(base).with_suffix("")
        owner = relative.parts[0]
        module = ".".join(("lab_workflows", "experiment_modules", *relative.parts))
        package = module.removesuffix(".__init__") if path.name == "__init__.py" else module.rpartition(".")[0]
        tree = _parse_ast(path, root=root)
        # `_imported_modules` 把 `import a.b.c` 记成绑定名 `a`，这里补上完整模块名。
        dotted = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
        for name in _imported_modules(tree, package) | dotted:
            if not name.startswith(PREFIX):
                continue
            parts = name[len(PREFIX):].split(".")
            target = next((".".join(parts[:size]) for size in range(len(parts), 0, -1)
                           if _experiment_module_exists(root, ".".join(parts[:size]))), ".".join(parts))
            if parts[0] not in {owner, *SHARED_EXPERIMENT_PACKAGES}:
                edges.add(f"{owner} -> {target}")
    return edges


def test_cross_experiment_guard_detects_module_level_edges(tmp_path):
    files = {
        "alpha/__init__.py": "",
        "alpha/workflow.py": (
            "from ..beta._helpers import wait\n"
            "from ..beta import models\n"
            "from ..z_chain_common import prep\n"
            "from . import local\n"
            "def run():\n    import lab_workflows.experiment_modules.gamma\n"),
        "alpha/test_workflow.py": "from ..beta import workflow\n",
        "beta/__init__.py": "", "beta/_helpers.py": "", "beta/models.py": "", "beta/workflow.py": "",
        "gamma.py": "",
        "z_chain_common/__init__.py": "", "z_chain_common/prep.py": "from ..beta import workflow\n",
    }
    for relative, text in files.items():
        path = tmp_path / MODULES_PATH / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    assert _cross_experiment_edges(tmp_path) == {
        "alpha -> beta._helpers", "alpha -> beta.models", "alpha -> gamma", "z_chain_common -> beta.workflow"}


def test_cross_experiment_imports_only_shrink():
    """跨实验导入白名单是棘轮：新增即失败，消失的条目也要从白名单删掉。"""
    actual, allowed = _cross_experiment_edges(ROOT), _allowed_cross_experiment_edges()
    added, removed = sorted(actual - allowed), sorted(allowed - actual)
    assert not added, (
        "新增跨实验导入：" + "；".join(added) + "。不要直接依赖另一实验的模块，"
        "把要复用的能力移到 lab_workflows/steps/ 或 experiment_modules/z_chain_common/ 后再导入。")
    assert not removed, (
        "这些跨实验导入已经消失，请从 CROSS_EXPERIMENT_IMPORTS 删掉，锁住减少的耦合：" + "；".join(removed))


# 新实验的离线分析统一用 staged_workflow.StagedAnalysis；其余骨架只减不增，迁走一个就从清单删一个。
LEGACY_ANALYSIS_SKELETONS = {
    "OutputsAnalysisWorkflow": {
        "bb_power_scan_burst", "noise_spectrum_xy_demod3_r", "photon_shot_noise",
        "rf_sensitivity_constxy_frequency", "t1_calibration", "z_field_bandwidth",
    },
    "ResponseAnalysisWorkflow": {
        "mx_y_optimal_control_rf_frequency_response", "mx_y_rf_frequency_response",
        "mx_y_rf_power_optimization", "mx_z_optimal_control_rf_sensitivity",
    },
}


def _legacy_skeleton_users() -> dict[str, set[str]]:
    users: dict[str, set[str]] = {name: set() for name in LEGACY_ANALYSIS_SKELETONS}
    for path in _walk_files(ROOT, MODULES_PATH, (".py",)):
        if path.name.startswith("test_"):
            continue
        for node in ast.walk(_parse_ast(path, root=ROOT)):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name in users:
                        module = path.relative_to(ROOT / "lab_workflows" / "experiment_modules").parts[0]
                        users[alias.name].add(module)
    return users


def test_legacy_analysis_skeletons_only_shrink():
    users = _legacy_skeleton_users()
    for skeleton, allowed in LEGACY_ANALYSIS_SKELETONS.items():
        extra = users[skeleton] - allowed
        assert not extra, f"新实验的离线分析用 StagedAnalysis，不要再用 {skeleton}：{sorted(extra)}"
        stale = allowed - users[skeleton]
        assert not stale, f"{skeleton} 已迁走的模块请从白名单删除：{sorted(stale)}"
