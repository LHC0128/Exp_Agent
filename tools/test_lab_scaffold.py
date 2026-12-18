"""脚手架只写临时项目，借用现有会话与脚本索引做离线验收。"""

import argparse
import importlib
import json
import runpy
import shutil
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import lab_workflows.experiment_modules as modules
from tools import lab_scaffold as scaffold

# 会话按 definition.workflow_api 自动挂载、页面按清单渲染；复制这两份只为核对脚手架不改动它们。
GUI_WIRING = (Path("GUI/backend/main.py"), Path("GUI/frontend/src/pages/experimentPageRegistry.tsx"))


def _repo(tmp_path):
    for rel in (*GUI_WIRING, scaffold.registry.ORDER_RELATIVE):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(scaffold.ROOT / rel, tmp_path / rel)
    return tmp_path


def _experiment(write=True):
    return argparse.Namespace(kind="experiment", id="scaffold-demo", class_name="ScaffoldDemo",
                              acquisition_mode="single", write=write)


def test_preview_and_service_contract(tmp_path):
    root = _repo(tmp_path)
    if not scaffold.TEMPLATE.is_file():
        with pytest.raises(ValueError, match="expcodegen"):
            scaffold.generate(root, _experiment())
        return
    from GUI.backend.jobs import JobManager
    from GUI.backend.session_factory import service_for

    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    preview = scaffold.generate(root, _experiment(False))
    assert not preview["written"] and len(preview["create"]) == 16 and preview["update"] == []
    assert not [path for path in preview["create"] if path.startswith("GUI/")]
    assert before == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    report = scaffold.generate(root, _experiment())
    assert report == dict(preview, written=True)
    assert all((root / rel).read_bytes() == before[root / rel] for rel in GUI_WIRING)
    with (patch.object(modules, "__path__", [str(root / scaffold.registry.MODULES_RELATIVE), *modules.__path__]),
          patch.dict(sys.modules)):
        definition = importlib.import_module("lab_workflows.experiment_modules.scaffold_demo.definition").DEFINITION
        manager = JobManager()
        # 与 main._mount_declared_workflows 同一装配入口。
        service, router = service_for(definition, lambda: root, manager)
        identity = definition.run_history.run_format
        config = dict(experiment_id="scaffold-demo", data_type="ScaffoldDemo", parameters={},
                      raw_format_version=1, completion_status="running")
        assert not identity.format_block_reason(config)
        assert identity.analysis_block_reason(config)
        assert identity.format_block_reason(config | {"raw_format_version": True})
        assert identity.format_block_reason(config | {"data_type": "other"})
        app = FastAPI()
        app.include_router(router)
        with TestClient(app) as client:
            base = "/api/experiments/scaffold-demo"
            assert client.get(base + "/workflow").json()["finish_step_id"] == "A04"
            assert client.get(base + "/sessions/active").json() is None
            assert client.get(base + "/runs").status_code == 200
        assert not manager.jobs
        assert scaffold.registry.discover(root) == {"scaffold-demo": "scaffold_demo"}
    with pytest.raises(FileExistsError):
        scaffold.generate(root, _experiment())


def test_conflict_or_anchor_drift_prevents_partial_writes(tmp_path):
    root = _repo(tmp_path)
    with pytest.raises(FileExistsError):
        scaffold.generate(root, argparse.Namespace(**vars(_experiment()) | {"id": "pi-width-scan"}))
    with pytest.raises(ValueError):
        scaffold.generate(root, argparse.Namespace(**vars(_experiment()) | {"id": "../bad"}))

    def drifted(stage, exp, cls, **_):
        # 模板 definition 的导入与字段位置已改变，接线锚点找不到。
        path = stage / scaffold.registry.MODULES_RELATIVE / "scaffold_demo" / "definition.py"
        path.parent.mkdir(parents=True)
        path.write_text("导入位置已改变", encoding="utf-8")
        return [path]

    with (patch.object(scaffold, "TEMPLATE", Path(__file__)),
          patch.object(scaffold.runpy, "run_path", return_value={"scaffold": drifted})):
        with pytest.raises(ValueError, match="定位"):
            scaffold.generate(root, _experiment())
    assert not (root / scaffold.registry.MODULES_RELATIVE).exists()
    assert not (root / "params").exists()


def test_late_conflict(tmp_path):
    root = _repo(tmp_path)
    relative = Path("docs/experiments/scaffold_demo.md")
    target = root / relative
    target.parent.mkdir(parents=True)
    target.write_text("保留", encoding="utf-8")
    with patch.object(scaffold, "experiment", return_value=({relative: "新说明"}, {})):
        with pytest.raises(FileExistsError):
            scaffold.generate(root, _experiment())
    assert target.read_text("utf8") == "保留"
    assert not (root / "params").exists()


def test_script_and_index(tmp_path, monkeypatch, capsys):
    folder = tmp_path / "scripts"
    folder.mkdir()
    index = folder / "README.md"
    index.write_text(scaffold.scripts.render_block([]), encoding="utf-8")
    monkeypatch.setattr(scaffold, "ROOT", tmp_path)
    args = ["script", "Coil_Constant_Calibration", "coil_check", "--question", "斜率是否一致？"]
    assert scaffold.main(args) == 0
    report = json.loads(capsys.readouterr().out)
    path = tmp_path / report["create"][0]
    assert not path.exists()
    assert scaffold.main([*args, "--write"]) == 0
    assert "斜率是否一致？" in index.read_text("utf8")
    assert scaffold.scripts.run(tmp_path, check=True, ignored=lambda _: [])[0] == 0
    run = tmp_path / "data/Coil_Constant_Calibration/synthetic"
    run.mkdir(parents=True)
    monkeypatch.setattr("lab_workflows.common.data_root", lambda: tmp_path / "data")
    monkeypatch.setattr(sys, "argv", [str(path), "synthetic"])
    runpy.run_path(str(path), run_name="__main__")
    assert str(run) in capsys.readouterr().out
    for invalid in ([*args, "--write"], ["script", "_devices", "demo", "--question", "测试"],
                    ["script", args[1], "../demo", "--question", "测试"]):
        with pytest.raises(SystemExit) as exc:
            scaffold.main(invalid)
        assert exc.value.code == 2
