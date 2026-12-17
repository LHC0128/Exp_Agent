"""开发目录的离线脚手架。默认预览，显式 --write 才生成文件。"""

from __future__ import annotations

import argparse
import json
import keyword
import re
import runpy
from pathlib import Path
from tempfile import TemporaryDirectory

from lab_workflows.common import atomic_write

from . import gen_experiment_registry as registry
from . import gen_script_index as scripts

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / ".agents/skills/expcodegen/scripts/scaffold_experiment.py"
BACKEND = Path("GUI/backend")
PAGES = Path("GUI/frontend/src/pages")


def _insert(text: str, anchor: str, addition: str) -> str:
    if text.count(anchor) != 1:
        raise ValueError(f"无法唯一定位接线位置 {anchor!r}")
    return text.replace(anchor, addition + anchor)


def _gui(root: Path, exp: str, cls: str, module: str) -> tuple[dict[Path, str], dict[Path, str]]:
    main = BACKEND / "main.py"
    pages = PAGES / "experimentPageRegistry.tsx"
    backend = registry.read_text(root / main)
    frontend = registry.read_text(root / pages)
    if (f'"{exp}"' in frontend or f"{cls}Page" in frontend or f"{cls}SessionService" in backend
            or re.search(rf"\b{module}_(?:router|sessions)\b", backend) or f"from .{module} import " in backend):
        raise FileExistsError(f"实验 ID、服务或页面已登记：{exp}")
    backend = _insert(backend, "from .schemas import (",
                      f"from .{module} import {cls}SessionService, create_router as {module}_router\n")
    backend = _insert(backend, "updates_service = UpdatesService(",
                      f"{module}_sessions = _register_session({cls}SessionService, {module}_router)\n")
    frontend = _insert(frontend, "\nexport type ExperimentPageRoute =",
                       f'import {{ {cls}Page }} from "./{cls}Page";\n')
    frontend = _insert(frontend, "\n};", f'\n  "{exp}": () => <{cls}Page />,')
    return {
        BACKEND / f"{module}.py": f'''"""{cls} 的分步会话。"""

from lab_workflows.experiment_modules.{module}.definition import DEFINITION

from .session_factory import DeclaredSessionService
from .workflow_history import RunHistoryGate, add_history_routes
from .workflow_sessions import create_router as workflow_router


class {cls}SessionService(RunHistoryGate, DeclaredSessionService):
    experiment = "{module}"
    run_history = DEFINITION.run_history


def create_router(service):
    return add_history_routes(workflow_router(service), service)
''',
        PAGES / f"{cls}Page.tsx": f'''import {{ workflowPage }} from "./workflowPage";

export const {cls}Page = workflowPage("{exp}");
''',
    }, {main: backend, pages: frontend}


def experiment(root: Path, exp: str, cls: str, mode: str):
    """复用本地 expcodegen，先在临时目录渲染全部骨架。"""
    from lab_workflows.experiments.archived import ARCHIVED_EXPERIMENTS

    module = exp.replace("-", "_")
    if not module.isidentifier() or keyword.iskeyword(module):
        raise ValueError("实验 ID 须可转换为 Python 模块名")
    if exp in registry.read_order(root) or exp in ARCHIVED_EXPERIMENTS:
        raise FileExistsError(f"已有或归档实验：{exp}")
    if not TEMPLATE.is_file():
        raise ValueError("本地缺少 expcodegen，请按 README 的手工开发入口创建实验")
    with TemporaryDirectory() as tmp:
        stage = Path(tmp)
        files = runpy.run_path(str(TEMPLATE))["scaffold"](
            stage, exp, cls, with_workflow=True, acquisition_mode=mode,
        )
        new = {path.relative_to(stage): registry.read_text(path) for path in files}
    package = registry.MODULES_RELATIVE / module
    definition = package / "definition.py"
    new[definition] = _insert(new[definition], "from ...experiments.typed import",
                              "from ...experiments.contracts import RunHistory\nfrom . import run_format\n")
    new[definition] = _insert(new[definition], "    schema_provider=",
                              "    run_history=RunHistory(run_format=run_format),\n")
    new[package / "run_format.py"] += f"""


def format_block_reason(config):
    try:
        require_raw_format(config)
        if config.get("data_type") != DATA_TYPE:
            return "运行目录属于其他实验"
        from .models import {cls}Params
        {cls}Params.from_external(config["parameters"])
    except (KeyError, TypeError, ValueError) as exc:
        return str(exc)
    return ""


def analysis_block_reason(config):
    if reason := format_block_reason(config):
        return reason
    return "采集尚未完成" if config.get("completion_status") == "running" else ""
"""
    extra, updates = _gui(root, exp, cls, module)
    # 顺序文件和注册表由 gen_experiment_registry 同时生成，沿用其追加规则。
    return new | extra, updates


def script(root: Path, data_type: str, name: str, question: str):
    """生成能定位已有数据的离线单文件脚本，并复用研究索引生成器。"""
    groups = scripts.registry_groups()
    if data_type not in groups or not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        raise ValueError("需要已有 data_type 和小写 snake_case 脚本名")
    question = question.strip()
    if not question or len(question.splitlines()) != 1:
        raise ValueError("请用一行写明研究问题")
    path = Path("scripts") / data_type / f"{name}.py"
    code = f'''{json.dumps(question, ensure_ascii=False)}

import argparse

from lab_workflows.common import data_root


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    args = parser.parse_args()
    base = (data_root() / "{data_type}").resolve()
    run = (base / args.run_id).resolve()
    if run.parent != base or not run.is_dir():
        parser.error("请选择该实验下已有的运行目录")
    # 在这里添加针对研究问题的离线计算。
    print(run)


if __name__ == "__main__":
    main()
'''
    entries, problems, _ = scripts.collect(root, groups)
    if problems:
        raise ValueError("、".join(problems))
    entries.append(scripts.Entry(data_type, path.name, question, (), False))
    entries.sort(key=lambda entry: (entry.group, entry.name))
    index = Path("scripts/README.md")
    return {path: code}, {index: scripts.update_readme(registry.read_text(root / index), scripts.render_block(entries))}


def generate(root: Path, args: argparse.Namespace) -> dict:
    root = root.resolve()
    if args.kind == "experiment":
        new, updates = experiment(root, args.id, args.class_name, args.acquisition_mode)
    else:
        new, updates = script(root, args.data_type, args.name, args.question)
    for relative, content in (new | updates).items():
        target = root / relative
        if target.resolve() != target or target.is_symlink():
            raise ValueError(f"生成路径经过链接：{relative}")
        if relative in new and target.exists():
            raise FileExistsError(f"拒绝覆盖 {relative}")
        if relative.suffix == ".py":
            compile(content, str(relative), "exec")
    if args.write:
        for relative, content in new.items():
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(target, content, overwrite=False)
        for relative, content in updates.items():
            target = root / relative
            atomic_write(target, content, newline=registry.newline_of(target))
    return {"written": args.write, "create": [p.as_posix() for p in new],
            "update": [p.as_posix() for p in updates],
            "next": "python -m tools.gen_experiment_registry" if args.kind == "experiment"
            else "python -m tools.gen_script_index --check"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="kind", required=True)
    exp = commands.add_parser("experiment", help="正式实验骨架与 GUI 接线，需本地 expcodegen")
    exp.add_argument("id")
    exp.add_argument("class_name")
    exp.add_argument("--acquisition-mode", choices=("single", "grouped", "paired"), default="single")
    study = commands.add_parser("script", help="已有实验的离线研究脚本")
    study.add_argument("data_type")
    study.add_argument("name")
    study.add_argument("--question", required=True)
    for command in (exp, study):
        command.add_argument("--write", action="store_true", help="在开发目录创建文件并更新接线或索引")
    try:
        report = generate(ROOT, parser.parse_args(argv))
    except (OSError, SyntaxError, ValueError, registry.RegistryError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
