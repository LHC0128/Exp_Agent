"""低上下文、只读的能力发现。

按固定落点读取实验注册表、设备类型/工厂、共享步骤公开导出、开发入口和
``scripts/README.md`` 索引；不读取运行配置、数据目录、地址或脚本内容。
"""

from __future__ import annotations

import ast
import inspect
import re
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
_CATEGORIES = ("experiments", "instruments", "components", "development", "scripts")

_CATEGORY_INFO: dict[str, dict[str, Any]] = {
    "experiments": {
        "title": "实验",
        "purpose": "检索正式实验的定义、文档、分析与相似示例（默认排除归档）",
        "development_entry": "lab_workflows/experiments/registry.py",
        "research_entry": "docs/experiments/",
    },
    "instruments": {
        "title": "仪器",
        "purpose": "查看驱动支持的角色、型号与工厂入口（不读取真实配置或地址）",
        "development_entry": "lab_workflows/devices.py",
        "research_entry": "lab_workflows/device_types.py",
    },
    "components": {
        "title": "共享组件",
        "purpose": "检索 steps 公开导出的作用、定位、签名与测试示例",
        "development_entry": "lab_workflows/steps/__init__.py",
        "research_entry": "lab_workflows/steps/",
    },
    "development": {
        "title": "开发入口",
        "purpose": "探索脚本、正式实验、分析与共享步骤、模板、验证工具与示例",
        "development_entry": "lab_workflows/experiments/registry.py",
        "research_entry": "scripts/README.md",
    },
    "scripts": {
        "title": "研究脚本",
        "purpose": "检索 scripts/README.md 现有脚本索引（不读取或执行脚本）",
        "development_entry": "tools/gen_script_index.py",
        "research_entry": "scripts/README.md",
    },
}

_CJK_RE = re.compile(r"[\u3400-\u9fff]+")
_SEPARATORS_RE = re.compile(r"[\s_\-/]+")

_ROLE_META: dict[str, tuple[str, str, str, str | None]] = {
    "Lockin": ("lockin_amplifier", "锁相放大器",
               "锁相放大器解调与采集；按映射经 create_lockin 创建，不连接硬件。",
               "lab_workflows.devices.create_lockin"),
    "SignalGenerator": ("signal_generator", "信号发生器",
                        "DG4000/DG900 信号发生器；按映射经 create_signal_generator 创建。",
                        "lab_workflows.devices.create_signal_generator"),
    "CurrentSource": ("current_source", "电流源",
                      "GS200/6221 直流电流源；按角色用于主磁场或线圈驱动。", None),
    "Laser": ("laser", "激光器",
              "TOPTICA DLC pro 激光控制；按映射经 create_dlc_pro 创建。",
              "lab_workflows.devices.create_dlc_pro"),
    "Oscilloscope": ("oscilloscope", "示波器",
                     "DHO900 系列/SDS 波形采集；经 oscilloscope.create_oscilloscope 创建。",
                     "oscilloscope.create_oscilloscope"),
    "PowerAmplifier": ("power_amplifier", "功率放大器",
                       "Aigtek 1200B 功率放大器，用于 Z 线圈驱动。", None),
    "TemperatureController": ("temperature_controller", "温控器",
                              "TEC103 温控器，用于设温与温控开关。", None),
}


def _rel(path: str | Path) -> str:
    resolved = Path(path).resolve()
    try:
        return resolved.relative_to(_ROOT).as_posix()
    except ValueError:
        return ""


def _exists(relative: str) -> bool:
    return (_ROOT / relative).exists()


def _clip(text: str, limit: int = 180) -> str:
    cleaned = " ".join(str(text or "").split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1].rstrip() + "…"


def _query_matches(query: str, text: str) -> bool:
    """支持中英子串、分隔符归一化与中文双字词组合匹配。"""
    haystack = text.casefold()
    compact = _SEPARATORS_RE.sub("", haystack)
    for token in query.casefold().split():
        if token in haystack:
            continue
        compact_token = _SEPARATORS_RE.sub("", token)
        if compact_token and compact_token in compact:
            continue
        runs = _CJK_RE.findall(token)
        if runs:
            grams = [run[index:index + 2] for run in runs for index in range(0, len(run), 2)]
            if grams and all(gram in haystack for gram in grams):
                continue
        return False
    return True


def _validate_limit(limit: Any) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        raise ValueError("limit 必须是 1..50 的整数")
    return limit


def _validate_offset(offset: Any) -> int:
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("offset 必须是非负整数")
    return offset


def _definition_sources() -> dict[int, str]:
    mapping: dict[int, str] = {}
    for name, module in list(sys.modules.items()):
        if not (name.startswith("lab_workflows.experiment_modules.") and name.endswith(".definition")):
            continue
        definition = getattr(module, "DEFINITION", None)
        source = getattr(module, "__file__", None)
        if definition is not None and source:
            mapping[id(definition)] = _rel(source)
    return mapping


def _active_experiments():
    from .experiments.archived import ARCHIVED_EXPERIMENTS
    from .experiments.catalog import load_catalog
    from .experiments.registry import list_experiments

    definitions = list_experiments()
    catalog = load_catalog({item.id: item.category for item in definitions})
    archived = set(catalog["archived_experiments"]) | set(ARCHIVED_EXPERIMENTS)
    return definitions, catalog, [item for item in definitions if item.id not in archived]


def _experiment_entries() -> list[dict[str, Any]]:
    definitions, catalog, active = _active_experiments()
    sources = _definition_sources()
    labels = {item["id"]: item["label"] for item in catalog.get("tags", [])}
    defaults = {item.id: item.category for item in definitions}
    tags = {
        item.id: catalog["assignments"].get(item.id, defaults[item.id])
        for item in active
    }
    entries: list[dict[str, Any]] = []
    for definition in active:
        source = sources.get(id(definition))
        definition_path = source
        folder = (_ROOT / source).parent if source else None
        analysis_path = None
        if folder is not None:
            candidate = folder / "analysis.py"
            if candidate.is_file():
                analysis_path = _rel(candidate)
        documentation = (
            definition.documentation
            if definition.documentation and _exists(definition.documentation)
            else None
        )
        peers = [
            item.id for item in active
            if item.id != definition.id
            and item.family == definition.family
        ]
        if len(peers) < 2:
            fallback = [
                item.id for item in active
                if item.id != definition.id and item.id not in peers
                and tags[item.id] == tags[definition.id]
            ]
            peers.extend(fallback)
        similar = peers[:3]
        title = catalog["experiment_titles"].get(definition.id) or definition.title
        raw_summary = (
            catalog["experiment_descriptions"].get(definition.id)
            or definition.description
            or title
        )
        tag_id = tags[definition.id]
        tag_label = labels.get(tag_id, tag_id)
        item = {
            "category": "experiments",
            "id": definition.id,
            "title": title,
            "summary": _clip(raw_summary),
            "data_type": definition.data_type,
            "execution_mode": definition.execution_mode,
            "can_analyze": getattr(definition, "analysis_runner", None) is not None,
            "catalog_category": tag_label,
            "definition": definition_path,
            "documentation": documentation,
            "analysis": analysis_path,
            "similar": similar,
        }
        search_text = " ".join(str(part or "") for part in (
            definition.id, title, raw_summary, definition.data_type, definition.execution_mode,
            getattr(definition, "family", ""), getattr(definition, "variant", ""),
            tag_id, tag_label, " ".join(getattr(definition, "required_devices", ()) or ()),
            definition_path or "", documentation or "", analysis_path or "",
        ))
        entries.append({"item": item, "search": search_text})
    return entries


def _driver_source(cls: type | None) -> str | None:
    if cls is None:
        return None
    try:
        source = inspect.getsourcefile(cls)
    except (OSError, TypeError):
        source = None
    return _rel(source) if source else None


def _role_models(role: str, device_types: Any, devices: Any) -> list[tuple[str, str, str | None]]:
    if role == "Oscilloscope":
        models = [("SDS", "SDSInstrument")]
        try:
            from dho900.instrument import MODELS as DHO_MODELS
        except ImportError:
            dho_models = {"DHO900"}
        else:
            dho_models = set(DHO_MODELS) | {"DHO900"}
        models.extend((model, "DHO900Instrument") for model in sorted(dho_models))
        return [
            (model, class_name, _driver_source(getattr(device_types, class_name, None)))
            for model, class_name in models
        ]
    specs = {
        "Lockin": (("HF2", "HF2Instrument"), ("MFLI", "MFLIInstrument")),
        "SignalGenerator": (("DG4000", "DG4000Instrument"), ("DG900", "DG900Instrument")),
        "CurrentSource": (("GS200", "GS200Instrument"), ("6221", "Keithley6221Instrument")),
        "Laser": (("DLC_PRO", "DLCProInstrument"),),
        "PowerAmplifier": (("1200B", "Aigtek1200BInstrument"),),
        "TemperatureController": (("TEC103", "TECInstrument"),),
    }
    output = []
    for model, class_name in specs.get(role, ()):
        cls = getattr(device_types, class_name, None) or getattr(devices, class_name, None)
        output.append((model, class_name, _driver_source(cls)))
    return output


def _instrument_entries() -> list[dict[str, Any]]:
    from . import device_types, devices

    entries: list[dict[str, Any]] = []
    for role in getattr(device_types, "__all__", ()):
        meta = _ROLE_META.get(role)
        if meta is None:
            continue
        role_id, title, summary, factory = meta
        models = _role_models(role, device_types, devices)
        drivers = [
            {"model": model, "class": class_name, "path": path}
            for model, class_name, path in models
        ]
        item = {
            "category": "instruments",
            "id": role_id,
            "title": title,
            "summary": summary,
            "type": role,
            "models": [model for model, _, _ in models],
            "drivers": drivers,
            "factory": factory,
        }
        search_text = " ".join(str(part or "") for part in (
            role_id, role, title, summary, factory or "",
            *(model for model, _, _ in models),
            *(class_name for _, class_name, _ in models),
            *(path or "" for _, _, path in models),
        ))
        entries.append({"item": item, "search": search_text})
    return entries


def _steps_export_modules() -> dict[str, tuple[str, str]]:
    path = _ROOT / "lab_workflows" / "steps" / "__init__.py"
    if not path.is_file():
        return {}
    tree = ast.parse(path.read_text(encoding="utf-8"))
    mapping: dict[str, tuple[str, str]] = {}
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom) or node.level != 1 or not node.module:
            continue
        module_name = f"lab_workflows.steps.{node.module}"
        source = f"lab_workflows/steps/{node.module}.py"
        for alias in node.names:
            mapping[alias.asname or alias.name] = (module_name, source)
    return mapping


def _definition_line(path: str, name: str) -> int | None:
    try:
        pattern = re.compile(rf"^{re.escape(name)}\s*(?::[^=]+)?=")
        for number, text in enumerate(
            (_ROOT / path).read_text(encoding="utf-8").splitlines(), 1
        ):
            if pattern.match(text):
                return number
    except OSError:
        return None
    return None


def _module_summary(module_name: str) -> str:
    module = sys.modules.get(module_name)
    if module is None:
        return ""
    for line in (inspect.getdoc(module) or "").splitlines():
        text = line.strip()
        if text:
            return text
    return ""


def _object_location(obj: Any, name: str, fallback_path: str | None = None) -> tuple[str | None, int | None]:
    module = inspect.getmodule(inspect.unwrap(obj) if callable(obj) else obj)
    if not callable(obj) or module is None or not getattr(module, "__name__", "").startswith("lab_workflows.steps"):
        path = fallback_path
        return path, _definition_line(path, name) if path else None
    target = inspect.unwrap(obj)
    source = None
    try:
        source = inspect.getsourcefile(target)
    except (OSError, TypeError):
        pass
    if source is None and module is not None:
        source = getattr(module, "__file__", None)
    if source is None:
        path = fallback_path
        return path, _definition_line(path, name) if path else None
    line = None
    try:
        line = inspect.getsourcelines(target)[1]
    except (OSError, TypeError):
        pass
    path = _rel(source)
    if line is None:
        line = _definition_line(path, name)
    return path, line


def _object_summary(obj: Any, name: str, module_name: str) -> str:
    if callable(obj):
        doc = inspect.getdoc(obj) or ""
        for line in doc.splitlines():
            text = line.strip()
            if text and not text.startswith(f"{name}("):
                return text
    return _module_summary(module_name) or name


def _test_roots() -> list[Path]:
    return [
        _ROOT / "lab_workflows",
        _ROOT / "GUI" / "backend",
        _ROOT / "tools",
    ]


@lru_cache(maxsize=1)
def _step_test_references() -> dict[str, tuple[str, ...]]:
    from . import steps

    names = tuple(getattr(steps, "__all__", ()))
    hits: dict[str, list[str]] = {name: [] for name in names}
    seen: set[Path] = set()
    for root in _test_roots():
        if not root.exists():
            continue
        for path in sorted(root.rglob("test_*.py")):
            if path in seen:
                continue
            seen.add(path)
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            relative = _rel(path)
            for name in names:
                if len(hits[name]) < 20 and name in text:
                    hits[name].append(relative)
    return {name: tuple(paths) for name, paths in hits.items()}


def _component_entries() -> list[dict[str, Any]]:
    from . import steps

    tests = _step_test_references()
    export_modules = _steps_export_modules()
    entries: list[dict[str, Any]] = []
    for name in getattr(steps, "__all__", ()):
        obj = getattr(steps, name)
        module_name, fallback_path = export_modules.get(name, ("", None))
        location, line = _object_location(obj, name, fallback_path)
        summary = _clip(_object_summary(obj, name, module_name), 200)
        module_doc = _module_summary(module_name)
        module_dir = location.rsplit("/", 1)[0] if location and "/" in location else ""
        module_stem = Path(location).stem if location else ""
        matched_tests = sorted(
            tests.get(name, ()),
            key=lambda test_path: (
                0 if module_dir and test_path.startswith(module_dir + "/") else 1,
                0 if module_stem and module_stem in Path(test_path).name else 1,
                test_path,
            ),
        )[:2]
        try:
            signature = str(inspect.signature(obj)) if callable(obj) else None
        except (TypeError, ValueError):
            signature = None
        kind = "function" if inspect.isfunction(obj) else "class" if inspect.isclass(obj) else type(obj).__name__
        item = {
            "category": "components",
            "id": name,
            "title": name,
            "summary": summary,
            "kind": kind,
            "module": module_name,
            "path": location,
            "line": line,
            "signature": signature,
            "tests": matched_tests,
        }
        search_text = " ".join(str(part or "") for part in (
            name, kind, module_name, location or "", signature or "",
            _object_summary(obj, name, module_name), module_doc, " ".join(matched_tests),
        ))
        entries.append({"item": item, "search": search_text})
    return entries


def _development_entries() -> list[dict[str, Any]]:
    has_agents = (_ROOT / ".agents").is_dir()
    scaffold = ".agents/skills/expcodegen/scripts/scaffold_experiment.py"
    specs = [
        (
            "exploration-scripts", "探索脚本",
            "scripts/README.md 管理可重跑的分析/对比脚本与研究记录；一次性观察放 .cache/，"
            "正式能力再升为实验模块。",
            ["scripts/README.md", "scripts/"],
            ["python -m tools.lab_scaffold script <data_type> <name> --question <研究问题>",
             "python -m tools.gen_script_index"],
            ["scripts/_shared/rf_amplitude_compare.py", "scripts/_devices/scope_frozen_capture_example.py"],
        ),
        (
            "formal-experiment", "正式实验",
            "新增或修改正式实验：强类型定义、注册表、薄入口、文档与假仪器/GUI 验收。",
            ["tools/lab_scaffold.py", "lab_workflows/experiments/registry.py", "lab_workflows/experiment_modules/",
             "experiments/", "docs/experiments/", "params/experiments/"],
            ["python -m tools.gen_experiment_registry", "python -m tools.gen_experiment_registry --check"],
            ["lab_workflows/experiment_modules/pi_width_scan/definition.py",
             "GUI/backend/test_pi_width_scan.py"],
        ),
        (
            "analysis", "离线分析与绘图",
            "离线分析骨架、分析步骤共享辅助与绘图库；不连接仪器。",
            ["lab_workflows/analysis/", "lab_workflows/experiments/analysis_workflow.py",
             "lab_workflows/experiments/analysis_steps_helpers.py", "lab_workflows/plotting/"],
            [],
            ["lab_workflows/analysis/test_noise_quality.py",
             "GUI/backend/test_coil_constant_calibration.py"],
        ),
        (
            "shared-steps", "共享步骤组件",
            "lab_workflows/steps 的公开导出；组合实验前优先复用，作用/签名/测试见 components 类别。",
            ["lab_workflows/steps/__init__.py", "lab_workflows/steps/",
             ".agents/skills/expcodegen/references/shared-steps.md"],
            [],
            ["lab_workflows/steps/test_lockin.py", "lab_workflows/steps/test_main_field.py"],
        ),
        (
            "templates", "实验模板与脚手架",
            "expcodegen 模板、脚手架与页面接线参考；.agents 资产仅本地存在时可用。",
            [".agents/skills/expcodegen/SKILL.md", ".agents/skills/expcodegen/assets/python",
             ".agents/skills/expcodegen/references"],
            ["agent_exp_env\\Scripts\\python.exe .agents\\skills\\expcodegen\\scripts\\scaffold_experiment.py "
             "<experiment_id> <class_name> --root ."],
            [".agents/skills/expcodegen/scripts/scaffold_experiment.py"],
        ),
        (
            "validation", "验证与准入",
            "无硬件快检、按变更选择回归与实验契约验收；实际执行前遵守验证约定。",
            ["tools/check.py", "tools/agent_check.py", ".agents/project-guides/validation.md",
             ".agents/skills/expcodegen/scripts/validate_experiment.py"],
            ["python -m tools.check", "python -m tools.agent_check --changed --json",
             "agent_exp_env\\Scripts\\python.exe .agents\\skills\\expcodegen\\scripts\\validate_experiment.py "
             "--root . --plan-only"],
            ["lab_workflows/analysis/test_noise_quality.py"],
        ),
        (
            "examples", "示例与假仪器测试",
            "离线/假仪器测试示例与入口；优先按测试编写，不连接真实仪器。",
            ["GUI/backend/test_coil_constant_calibration.py",
             "lab_workflows/experiment_modules/pi_width_scan/test_workflow.py",
             "lab_workflows/analysis/test_noise_quality.py", "lab_workflows/steps/test_lockin.py"],
            ["agent_exp_env\\Scripts\\python.exe -m pytest -n auto "
             "lab_workflows/analysis/test_noise_quality.py -q"],
            ["GUI/backend/test_coil_constant_calibration.py"],
        ),
    ]
    entries: list[dict[str, Any]] = []
    for item_id, title, summary, paths, commands, examples in specs:
        if item_id == "formal-experiment" and _exists(scaffold):
            paths.append(scaffold)
            commands.insert(0, "python -m tools.lab_scaffold experiment <id> <ClassName>")
            summary += " 脚手架默认预览，用 --write 写入并接线。"
        if not has_agents:
            paths = [path for path in paths if not path.startswith(".agents/")]
            commands = [command for command in commands if ".agents" not in command]
            examples = [path for path in examples if not path.startswith(".agents/")]
        paths = [path for path in paths if _exists(path)]
        examples = [path for path in examples if _exists(path)]
        if not paths and not examples:
            continue
        local_only = any(path.startswith(".agents/") for path in paths + examples) or any(
            ".agents" in command for command in commands
        )
        note = "（含 .agents 本地资产，仅本机可见）" if local_only else ""
        item = {
            "category": "development",
            "id": item_id,
            "title": title,
            "summary": summary + note,
            "paths": paths,
            "commands": commands,
            "examples": examples,
            "local_only": local_only,
        }
        search_text = " ".join(str(part or "") for part in (
            item_id, title, summary, note, " ".join(paths), " ".join(commands),
            " ".join(examples),
        ))
        entries.append({"item": item, "search": search_text})
    return entries


def _script_rows() -> list[tuple[str, str, str, str, str, str]]:
    path = _ROOT / "scripts" / "README.md"
    if not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    try:
        start = next(index for index, line in enumerate(lines) if "BEGIN GENERATED SCRIPT INDEX" in line)
        end = next(index for index, line in enumerate(lines) if "END GENERATED SCRIPT INDEX" in line)
    except StopIteration:
        return []
    rows: list[tuple[str, str, str, str, str, str]] = []
    for line in lines[start + 1:end]:
        text = line.strip()
        if not text.startswith("|"):
            continue
        cells = [
            cell.strip().replace("\\|", "|")
            for cell in re.split(r"(?<!\\)\|", text)[1:-1]
        ]
        if len(cells) < 5:
            continue
        if cells[0] == "分组" or set(cells[0]) <= {"-", ":", " "}:
            continue
        group, entry, summary, data, hardware = cells[:5]
        match = re.search(r"\[([^\]]+)\]\(([^)]+)\)", entry)
        if match is None:
            continue
        rows.append((
            group,
            match.group(1).strip(),
            summary.replace("<br>", "；"),
            match.group(2).strip(),
            data,
            hardware,
        ))
    return rows


def _scripts_by_data_type() -> dict[str, tuple[str, str]]:
    from .experiments.registry import list_experiments

    result = {}
    for definition in list_experiments():
        result.setdefault(definition.data_type.casefold(), (definition.id, definition.title))
    return result


def _script_entries() -> list[dict[str, Any]]:
    related = _scripts_by_data_type()
    entries: list[dict[str, Any]] = []
    for group, title, summary, target, _data, hardware in _script_rows():
        # 研究目录的索引摘要来自历史结论。仅展示入口，避免跨装置引用旧数值。
        if target.endswith("/README.md"):
            summary = "历史研究记录，系统和器件归属待核对。"
        item = {
            "category": "scripts",
            "id": target,
            "title": title,
            "summary": _clip(summary, 200),
            "path": f"scripts/{target}",
            "group": group,
            "hardware_required": hardware not in ("", "—", "-"),
        }
        experiment = related.get(group.casefold())
        search_text = " ".join(str(part or "") for part in (
            group, title, target, summary, " ".join(experiment or ()),
        ))
        entries.append({"item": item, "search": search_text})
    return entries


def _category_entries(category: str) -> list[dict[str, Any]]:
    if category == "experiments":
        return _experiment_entries()
    if category == "instruments":
        return _instrument_entries()
    if category == "components":
        return _component_entries()
    if category == "development":
        return _development_entries()
    if category == "scripts":
        return _script_entries()
    raise ValueError(f"未知能力类别: {category!r}")


def _category_count(category: str) -> int:
    if category == "experiments":
        return len(_active_experiments()[2])
    if category == "instruments":
        return len(_instrument_entries())
    if category == "components":
        from . import steps

        return len(getattr(steps, "__all__", ()))
    if category == "development":
        return len(_development_entries())
    if category == "scripts":
        return len(_script_rows())
    raise ValueError(f"未知能力类别: {category!r}")


def _overview() -> dict[str, Any]:
    categories = []
    for category in _CATEGORIES:
        info = _CATEGORY_INFO[category]
        categories.append({
            "category": category,
            "title": info["title"],
            "count": _category_count(category),
            "purpose": info["purpose"],
            "development_entry": info["development_entry"],
            "research_entry": info["research_entry"],
        })
    return {"categories": categories}


def discover(
    *,
    category: str | None = None,
    query: str | None = None,
    limit: int = 10,
    offset: int = 0,
) -> dict[str, Any]:
    """只读发现入口。

    无 ``category`` 且无 ``query`` 时返回精简 categories 概览；否则返回
    ``{total, limit, offset, items}``。所有参数在入口校验，坏输入抛 ValueError。
    """
    limit = _validate_limit(limit)
    offset = _validate_offset(offset)
    selected_category: str | None = None
    if category is not None:
        if not isinstance(category, str) or not category.strip():
            raise ValueError("category 必须是非空字符串")
        selected_category = category.strip().casefold()
        if selected_category not in _CATEGORIES:
            raise ValueError(f"未知能力类别: {category!r}；可选: {', '.join(_CATEGORIES)}")
    selected_query: str | None = None
    if query is not None:
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query 必须是非空字符串")
        selected_query = query.strip()
    if selected_category is None and selected_query is None:
        return _overview()

    categories = (selected_category,) if selected_category else _CATEGORIES
    items: list[dict[str, Any]] = []
    for category_id in categories:
        for entry in _category_entries(category_id):
            if selected_query is None or _query_matches(selected_query, entry["search"]):
                items.append(entry["item"])
    total = len(items)
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": items[offset:offset + limit],
    }


__all__ = ["discover"]
