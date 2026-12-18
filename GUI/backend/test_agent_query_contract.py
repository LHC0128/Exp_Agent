"""Agent 的目录、历史摘要、归档语义与离线分析契约（无硬件）。"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml
from fastapi import HTTPException
from fastapi.testclient import TestClient

from test_support import scaled_timeout
from lab_workflows import agent_readout, agent_views, common
from lab_workflows.experiment_modules.scope_capture import run_format as scope_capture_format
from lab_workflows.experiment_modules.static_sensitivity import run_format as static_sensitivity_format
from lab_workflows.experiments import catalog, get_experiment, list_experiments
from lab_workflows.experiments.archived import ARCHIVED_EXPERIMENTS, ARCHIVE_PATH
from lab_workflows.experiments.contracts import AgentReadout, ReadoutMetric, ReadoutTable

from tools.lab_client import LabClient, execute
from tools.lab_mcp_server import (
    call_analysis, call_job_summary, call_list_experiments, call_results, call_show,
)

from . import main
from .job_ledger import JobLedger
from .jobs import Job, JobManager


@pytest.fixture
def client(tmp_path, monkeypatch):
    """隔离数据根、目录配置与映射，不启动服务也不读取用户配置。"""
    monkeypatch.setattr(catalog, "catalog_path", lambda: tmp_path / "experiment_catalog.yaml")
    monkeypatch.setattr(main, "ROOT", tmp_path)
    monkeypatch.setattr(main, "load_mapping", lambda: {})
    monkeypatch.setattr(common, "load_mapping", lambda: {})
    test_client = TestClient(main.app)
    try:
        yield test_client
    finally:
        test_client.close()


def write_run(
    base: Path,
    run_id: str,
    config: dict,
    files: dict[str, bytes | str] | None = None,
) -> Path:
    path = base / run_id
    path.mkdir(parents=True)
    (path / "experiment_config.yaml").write_text(
        yaml.safe_dump(config, allow_unicode=True), encoding="utf-8"
    )
    if files:
        results = path / "results"
        results.mkdir()
        for name, content in files.items():
            target = results / name
            if isinstance(content, bytes):
                target.write_bytes(content)
            else:
                target.write_bytes(content.encode("utf-8"))
    return path


def test_catalog_projection_exposes_agent_query_fields_and_archive_state(client):
    sample = next(definition for definition in list_experiments() if definition.id not in ARCHIVED_EXPERIMENTS)
    catalog_path = catalog.catalog_path()
    catalog_path.write_text(
        yaml.safe_dump(
            {
                "experiment_titles": {sample.id: "隔离标题"},
                "experiment_descriptions": {sample.id: "隔离描述"},
                "assignments": {sample.id: "calibration"},
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )

    response = client.get("/api/experiments")
    assert response.status_code == 200
    items = response.json()
    assert isinstance(items, list)
    assert {item["id"] for item in items} == {
        definition.id for definition in list_experiments(include_archived=True)
    }
    required = {"id", "title", "description", "category", "category_label", "data_type", "archived", "can_analyze"}
    for item in items:
        assert required <= item.keys()
        assert all(isinstance(item[key], str) and item[key] for key in (
            "id", "title", "category", "category_label", "data_type",
        ))
        assert isinstance(item["description"], str)
        assert isinstance(item["archived"], bool)
        assert isinstance(item["can_analyze"], bool)
        availability = item["hardware_availability"]
        assert availability is None or (
            set(availability) == {"available", "reasons"}
            and availability["available"] in (True, False, None)
            and all(isinstance(reason, str) for reason in availability["reasons"])
        )

    by_id = {item["id"]: item for item in items}
    assert by_id[sample.id]["title"] == "隔离标题"
    assert by_id[sample.id]["description"] == "隔离描述"
    assert by_id[sample.id]["category"] == "calibration"
    assert by_id[sample.id]["category_label"] == "标定"
    assert by_id[sample.id]["archived"] is False
    assert by_id[sample.id]["archive_path"] is None

    archived_id = next(item_id for item_id in by_id if item_id in ARCHIVED_EXPERIMENTS)
    assert by_id[archived_id]["archived"] is True
    assert by_id[archived_id]["archive_path"] == ARCHIVE_PATH
    assert by_id[archived_id]["can_analyze"] is False

    catalog_result = call_list_experiments(LabClient(client), query="隔离描述")
    assert catalog_result["exit_code"] == 0
    assert [row["id"] for row in catalog_result["report"]["experiments"]] == [sample.id]
    assert isinstance(catalog_result["report"]["experiments"][0]["hw"], str)
    shown_result = call_show(LabClient(client), sample.id)
    assert shown_result["exit_code"] == 0
    assert shown_result["report"]["hardware_availability"] == by_id[sample.id]["hardware_availability"]

    for experiment_id in (sample.id, archived_id):
        detail = client.get(f"/api/experiments/{experiment_id}")
        assert detail.status_code == 200
        assert detail.json() == by_id[experiment_id]

    compact = client.get("/api/experiments", params={"view": "compact"})
    assert compact.status_code == 200
    compact_body = compact.json()
    assert compact_body["total"] == len(compact_body["experiments"])
    assert {item["id"] for item in compact_body["experiments"]} == {
        item["id"] for item in items if not item["archived"]
    }
    for entry in compact_body["experiments"]:
        assert set(entry) == {"id", "title", "category", "category_label", "data_type", "archived", "can_analyze", "hw"}
        assert entry["archived"] is False
        assert isinstance(entry["hw"], str) and entry["hw"]
    filtered = client.get(
        "/api/experiments", params={"view": "compact", "query": "隔离描述"}
    ).json()
    assert [row["id"] for row in filtered["experiments"]] == [sample.id]
    assert "description" not in filtered["experiments"][0]
    archived_rows = client.get(
        "/api/experiments", params={"view": "compact", "include_archived": "true"}
    ).json()
    assert archived_id in {row["id"] for row in archived_rows["experiments"]}

    compact_show = client.get(f"/api/experiments/{sample.id}", params={"view": "compact"})
    assert compact_show.status_code == 200
    compact_show_body = compact_show.json()
    assert compact_show_body["experiment_id"] == sample.id
    assert compact_show_body["mode"] in {"session", "job"}
    assert compact_show_body["description"] == "隔离描述"
    assert compact_show_body["hardware_availability"] == by_id[sample.id]["hardware_availability"]
    full_show = client.get(
        f"/api/experiments/{sample.id}", params={"view": "compact", "full": "true"}
    ).json()
    assert full_show["description"] == "隔离描述"
    assert isinstance(full_show["metrics"], list)
    assert client.get(
        f"/api/experiments/{archived_id}", params={"view": "compact"}
    ).status_code == 410


def _write_hw_params(root: Path, options: list[str]) -> Path:
    params = root / "params"
    params.mkdir(parents=True, exist_ok=True)
    devices_path = params / "devices.yaml"
    devices_path.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "network_resources": [],
                "devices": {
                    "mfli_test": {
                        "instrument": "lockin_amplifier",
                        "model": "MFLI",
                        "label": "测试 MFLI",
                        "resource": None,
                        "reference_clock": "EXT",
                        "connection": {
                            "device_id": "dev99999",
                            "host": "127.0.0.1",
                            "port": 8004,
                            "interface": "PCIe",
                        },
                        "capabilities": {
                            "channels": [0],
                            "options": options,
                            "max_frequency_hz": 500000,
                            "voltage_inputs": 1,
                            "aux_input_feedback_verified": False,
                        },
                        "acquisition_mode": "auto",
                    }
                },
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (params / "mapping.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 2,
                "mapping": {
                    "lockin_demod0": {
                        "instrument": "lockin_amplifier",
                        "device_id": "mfli_test",
                        "endpoint": {"kind": "demod", "index": 0},
                        "label": "锁相解调器 0",
                    }
                },
                "constraints": {},
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    return devices_path


def test_compact_and_detail_hardware_availability_with_fake_mfli(client, tmp_path, monkeypatch):
    from lab_workflows import hardware_availability as hw

    monkeypatch.setattr(hw, "find_project_root", lambda *args, **kwargs: tmp_path)
    devices_path = _write_hw_params(tmp_path, [])

    body = client.get("/api/experiments", params={"view": "compact"}).json()
    entries = body["experiments"]
    row = next(item for item in entries if item["id"] == "bperp-null")
    assert row["hw"].startswith("blocked: ")
    assert "解调器索引 1" in row["hw"]
    detail = client.get("/api/experiments/bperp-null", params={"view": "compact"}).json()
    assert detail["hardware_availability"]["available"] is False
    assert any("解调器" in reason for reason in detail["hardware_availability"]["reasons"])
    default_row = next(
        item for item in client.get("/api/experiments").json() if item["id"] == "bperp-null"
    )
    assert default_row["hardware_availability"]["available"] is False

    with_hw = json.dumps(entries, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    without = [{key: value for key, value in item.items() if key != "hw"} for item in entries]
    without_hw = json.dumps(without, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    delta = len(with_hw) - len(without_hw)
    assert 0 < delta < 2500, f"compact hw 体积增量为 {delta} 字节"

    _write_hw_params(tmp_path, ["MF-MD", "MF-DIG"])
    stamp = devices_path.stat().st_mtime_ns + 1_000_000_000
    os.utime(devices_path, ns=(stamp, stamp))
    body_after = client.get("/api/experiments", params={"view": "compact"}).json()
    row_after = next(item for item in body_after["experiments"] if item["id"] == "bperp-null")
    assert row_after["hw"] == "ok"
    detail_after = client.get("/api/experiments/bperp-null", params={"view": "compact"}).json()
    assert detail_after["hardware_availability"] == {"available": True, "reasons": []}


def test_archived_experiments_are_blocked_for_agent_query_routes(client):
    archived_id = next(iter(ARCHIVED_EXPERIMENTS))
    detail = client.get(f"/api/experiments/{archived_id}")
    assert detail.status_code == 200
    assert detail.json()["archived"] is True

    requests = (
        ("GET", f"/api/experiments/{archived_id}/schema", None),
        ("POST", f"/api/experiments/{archived_id}/preflight", {"parameters": {}}),
        ("GET", f"/api/experiments/{archived_id}/runs", None),
        ("GET", f"/api/experiments/{archived_id}/runs/fake/summary", None),
        ("GET", f"/api/experiments/{archived_id}/workflow", None),
    )
    assert client.get(
        f"/api/experiments/{archived_id}", params={"view": "compact"}
    ).status_code == 410
    for method, path, payload in requests:
        response = client.request(method, path, json=payload)
        assert response.status_code == 410, (method, path, response.text)
        assert ARCHIVE_PATH in response.json()["detail"]


def test_shared_history_list_and_summary_shape_with_isolated_fake_runs(client, tmp_path):
    experiment_id = scope_capture_format.EXPERIMENT_ID
    base = tmp_path / "data" / get_experiment(experiment_id).data_type
    old_id, new_id = "1013_090000_old", "1014_120000_new"
    write_run(
        base,
        old_id,
        {
            "experiment_id": experiment_id,
            "experiment_type": scope_capture_format.DATA_TYPE,
            "raw_format_version": scope_capture_format.RAW_FORMAT_VERSION,
            "completion_status": "completed",
            "timestamp": "1013_090000",
            "run_tag": "旧",
            "parameters": {"mode": "time"},
        },
    )
    chart = {
        "schema_version": 1,
        "chart_id": "waveform",
        "title": "波形",
        "option": {"series": [{"type": "line", "data": [1, 2]}]},
        "static_name": "waveform.png",
    }
    write_run(
        base,
        new_id,
        {
            "experiment_id": experiment_id,
            "experiment_type": scope_capture_format.DATA_TYPE,
            "raw_format_version": scope_capture_format.RAW_FORMAT_VERSION,
            "completion_status": "completed",
            "timestamp": "1014_120000",
            "run_tag": "新",
            "parameters": {"mode": "time"},
            "analysis_status": "completed",
        },
        files={
            "result.csv": "frequency,value\n1,2\n",
            "waveform.chart.json": json.dumps(chart, ensure_ascii=False),
            "waveform.png": b"png-result",
        },
    )

    page = client.get(f"/api/experiments/{experiment_id}/runs?limit=1&offset=0")
    assert page.status_code == 200
    page_body = page.json()
    assert {"runs", "total"} <= page_body.keys()
    assert page_body["total"] == 2
    assert len(page_body["runs"]) == 1
    item = page_body["runs"][0]
    assert {"run_id", "timestamp", "run_tag", "completion_status", "artifacts"} <= item.keys()
    assert item["run_id"] == new_id
    assert set(item["artifacts"]) == {"result.csv", "waveform.chart.json", "waveform.png"}

    compact_page = client.get(
        f"/api/experiments/{experiment_id}/runs",
        params={"view": "compact", "limit": "1", "offset": "0"},
    )
    assert compact_page.status_code == 200
    compact_page_body = compact_page.json()
    assert compact_page_body == {
        "experiment_id": experiment_id,
        "total": 2,
        "limit": 1,
        "offset": 0,
        "runs": [{
            "run_id": new_id,
            "timestamp": "1014_120000",
            "run_tag": "新",
            "completion_status": "completed",
            "analysis_status": "completed",
            "artifact_count": 3,
        }],
    }
    # 按参数列出：取值与 summary 的 parameters 同源，快照里没有的键列入 parameters_missing。
    by_parameter = client.get(
        f"/api/experiments/{experiment_id}/runs",
        params=[("view", "compact"), ("limit", "2"), ("parameters", "mode"), ("parameters", "missing_param")],
    ).json()
    assert [(run["run_id"], run["parameters"], run["parameters_missing"]) for run in by_parameter["runs"]] == [
        (new_id, {"mode": "time"}, ["missing_param"]), (old_id, {"mode": "time"}, ["missing_param"])]
    bad_name = client.get(f"/api/experiments/{experiment_id}/runs",
                          params=[("view", "compact"), ("parameters", "a b")])
    assert bad_name.status_code == 422
    # 未接取参函数的旧实验路由明确拒绝，不静默忽略。
    legacy = client.get("/api/experiments/bell-bloom-z-field-calibration/runs",
                        params=[("view", "compact"), ("parameters", "mode")])
    assert legacy.status_code == 422 and "逐个运行" in legacy.json()["detail"]

    summary_response = client.get(f"/api/experiments/{experiment_id}/runs/{new_id}/summary")
    assert summary_response.status_code == 200
    summary = summary_response.json()
    assert {
        "run_id", "timestamp", "run_tag", "completion_status",
        "analysis_status", "analysis_error", "parameters", "artifacts", "charts",
    } <= summary.keys()
    assert summary["run_id"] == new_id
    assert summary["completion_status"] == "completed"
    assert summary["analysis_status"] == "completed"
    assert summary["parameters"] == {"mode": "time"}
    assert "results/result.csv" in summary["artifacts"]
    artifact_url = summary["artifacts"]["results/result.csv"]
    assert artifact_url.startswith(f"/api/experiments/{experiment_id}/runs/{new_id}/files/")
    assert client.get(artifact_url).content == b"frequency,value\n1,2\n"
    assert summary["charts"]["waveform"]["has_png"] is True
    assert summary["charts"]["waveform"]["has_pdf"] is False
    assert summary["charts"]["waveform"]["static_name"] == "waveform.png"

    compact_summary = client.get(
        f"/api/experiments/{experiment_id}/runs/{new_id}/summary",
        params={"view": "compact", "parameters": "mode"},
    )
    assert compact_summary.status_code == 200
    assert compact_summary.json() == {
        "experiment_id": experiment_id,
        "run_id": new_id,
        "completion_status": "completed",
        "analysis_status": "completed",
        "criteria_pass": None,
        "artifact_count": len(summary["artifacts"]),
        "parameters": [{"name": "mode", "value": "time", "status": "ok"}],
    }
    assert client.get(
        f"/api/experiments/{experiment_id}/runs/{new_id}/summary",
        params={"view": "compact", "metrics": "bad..path"},
    ).status_code == 422

    lab = LabClient(client)
    listing = call_results(lab, experiment_id, limit=1)
    assert listing["exit_code"] == 0
    assert listing["report"]["runs"] == compact_page_body["runs"]
    assert call_results(lab, experiment_id, new_id) == {
        "exit_code": 0,
        "report": {
            "experiment_id": experiment_id,
            "run_id": new_id,
            "completion_status": "completed",
            "analysis_status": "completed",
            "criteria_pass": None,
            "artifact_count": len(summary["artifacts"]),
        },
    }


def test_compact_run_list_reports_recorded_analysis_status_and_version(client, tmp_path, monkeypatch):
    """紧凑列表按已落盘记录给分析状态与版本，不触发分析状态核对；默认视图不变。"""
    experiment_id = scope_capture_format.EXPERIMENT_ID
    base = tmp_path / "data" / get_experiment(experiment_id).data_type
    identity = {
        "experiment_id": experiment_id,
        "experiment_type": scope_capture_format.DATA_TYPE,
        "raw_format_version": scope_capture_format.RAW_FORMAT_VERSION,
        "completion_status": "completed",
        "parameters": {"mode": "time"},
    }
    analyzed = write_run(base, "1016_090000_analyzed", identity)
    state = {"run_id": analyzed.name, "steps": {}, "summary": {"status": "completed", "analysis_version": "v1"}}
    (analyzed / "analysis_state.json").write_text(json.dumps(state), encoding="utf-8")
    write_run(base, "1016_080000_config_only", {**identity, "analysis_status": "failed"})
    write_run(base, "1016_070000_untouched", identity)
    broken = write_run(base, "1016_060000_broken_state", identity)
    (broken / "analysis_state.json").write_text("{", encoding="utf-8")
    monkeypatch.setattr(get_experiment(experiment_id), "readout",
                        AgentReadout(metrics=READOUT.metrics, tables=READOUT.tables,
                                     analysis_version="v2", rerun_steps=("B01",)))
    service = main.workflow_services[experiment_id]

    def forbidden(run_id):
        raise AssertionError("运行列表不应读取或核对分析状态")

    monkeypatch.setattr(service, "analysis_state", forbidden)
    monkeypatch.setattr(service, "analysis_view", forbidden)
    url = f"/api/experiments/{experiment_id}/runs"

    def compact():
        response = client.get(url, params={"view": "compact"})
        assert response.status_code == 200
        return response.json()

    page = compact()
    assert page["analysis_version_current"] == "v2"
    assert [{key: run.get(key) for key in ("run_id", "analysis_status", "analysis_version")}
            for run in page["runs"]] == [
        {"run_id": "1016_090000_analyzed", "analysis_status": "completed", "analysis_version": "v1"},
        {"run_id": "1016_080000_config_only", "analysis_status": "failed", "analysis_version": None},
        {"run_id": "1016_070000_untouched", "analysis_status": "not_started", "analysis_version": None},
        {"run_id": "1016_060000_broken_state", "analysis_status": None, "analysis_version": None},
    ]
    assert "analysis_version" not in page["runs"][1] and "analysis_status" not in page["runs"][3]
    default = client.get(url)
    assert default.status_code == 200
    assert all(set(run) == {"run_id", "timestamp", "run_tag", "completion_status", "artifacts"}
               for run in default.json()["runs"])
    assert call_results(LabClient(client), experiment_id)["report"] == {**page, "limit": 20}

    # 重跑分析改写记录后，列表按文件戳失效缓存。
    state["summary"].update(status="running", analysis_version="v2-rerun")
    (analyzed / "analysis_state.json").write_text(json.dumps(state), encoding="utf-8")
    assert compact()["runs"][0] == {
        "run_id": "1016_090000_analyzed", "timestamp": "", "run_tag": "", "completion_status": "completed",
        "analysis_status": "running", "analysis_version": "v2-rerun", "artifact_count": 0,
    }


def test_legacy_static_history_list_and_summary_shape_with_isolated_fake_runs(client, tmp_path):
    experiment_id = static_sensitivity_format.EXPERIMENT_ID
    base = tmp_path / "data" / get_experiment(experiment_id).data_type
    old_id, new_id = "1013_090000_old", "1014_120000_new"
    write_run(
        base,
        old_id,
        {
            "experiment_id": experiment_id,
            "completion_status": "completed",
            "timestamp": "1013_090000",
            "run_tag": "旧",
            "parameters": {"ramp_low": -0.1},
        },
    )
    analysis_payload = {
        "fit_is_valid": True,
        "sens_flat_fT_per_sqrt_Hz": 42.5,
        "rejection_reasons": [],
    }
    write_run(
        base,
        new_id,
        {
            "experiment_id": experiment_id,
            "completion_status": "completed",
            "timestamp": "1014_120000",
            "run_tag": "新",
            "parameters": {"ramp_low": -0.1},
        },
        files={"analysis.json": json.dumps(analysis_payload, ensure_ascii=False)},
    )

    runs_response = client.get(f"/api/experiments/{experiment_id}/runs")
    assert runs_response.status_code == 200
    runs_body = runs_response.json()
    assert {"total", "limit", "offset", "runs"} <= runs_body.keys()
    assert runs_body["total"] == 2
    item = runs_body["runs"][0]
    assert {"run_id", "timestamp", "run_tag", "completion_status"} <= item.keys()
    assert item["run_id"] == new_id

    summary_response = client.get(f"/api/experiments/{experiment_id}/runs/{new_id}/summary")
    assert summary_response.status_code == 200
    summary = summary_response.json()
    assert {
        "run_id", "timestamp", "run_tag", "completion_status",
        "parameters", "analysis", "artifacts", "charts",
    } <= summary.keys()
    compact_summary = client.get(
        f"/api/experiments/{experiment_id}/runs/{new_id}/summary",
        params={"view": "compact"},
    )
    assert compact_summary.status_code == 200
    assert compact_summary.json() == {
        "experiment_id": experiment_id,
        "run_id": new_id,
        "completion_status": "completed",
        "analysis_status": None,
        "criteria_pass": None,
        "artifact_count": len(summary["artifacts"]),
    }
    assert summary["run_id"] == new_id
    assert summary["parameters"] == {"ramp_low": -0.1}
    assert summary["analysis"]["fit_valid"] is True
    assert summary["analysis"]["fit_is_valid"] is True
    assert summary["analysis"]["sensitivity_flat_fT_per_sqrt_Hz"] == 42.5
    assert summary["analysis"]["fit_rejection_reasons"] == []
    artifact_url = summary["artifacts"]["analysis.json"]
    assert artifact_url == f"/api/runs/{experiment_id}/{new_id}/artifacts/analysis.json"
    assert client.get(artifact_url).json() == analysis_payload


def test_job_detail_shape_for_agent_job_summary(client, monkeypatch):
    manager = JobManager()
    job = Job(
        id="contract-job",
        kind="experiment:demo",
        status="completed",
        stage="complete",
        percent=100,
        message="任务完成",
        result={"run_dir": "/tmp/fake-run", "artifacts": ["result.csv"]},
    )
    manager.jobs[job.id] = job
    monkeypatch.setattr(main, "manager", manager)

    detail = client.get(f"/api/jobs/{job.id}")
    assert detail.status_code == 200
    body = detail.json()
    assert {
        "id", "kind", "setup_id", "status", "stage", "percent",
        "estimated_remaining_seconds", "message", "created_at", "started_at",
        "finished_at", "result", "error", "events",
    } <= body.keys()
    assert body["id"] == job.id
    assert body["status"] == "completed"
    assert body["error"] is None
    assert body["result"]["run_dir"] == "/tmp/fake-run"
    assert isinstance(body["events"], list)

    compact_detail = client.get(f"/api/jobs/{job.id}", params={"view": "compact"})
    assert compact_detail.status_code == 200
    compact_body = compact_detail.json()
    assert set(compact_body) == {
        "job_id", "kind", "setup_id", "status", "stage", "percent",
        "estimated_remaining_seconds", "message", "created_at", "started_at",
        "finished_at", "error", "result", "run_dir",
    }
    assert compact_body["job_id"] == job.id
    assert compact_body["run_dir"] == "/tmp/fake-run"
    compact_only = client.get(
        f"/api/jobs/{job.id}", params={"view": "compact", "compact": "true"}
    ).json()
    assert set(compact_only) == {
        "job_id", "kind", "setup_id", "status", "stage", "percent",
        "estimated_remaining_seconds", "message", "created_at", "started_at",
        "finished_at", "error",
    }

    result = call_job_summary(LabClient(client), job.id)
    assert result["exit_code"] == 0
    assert result["report"]["run_dir"] == "/tmp/fake-run"
    assert "events" not in result["report"]

    listing = client.get("/api/jobs")
    assert listing.status_code == 200
    summaries = listing.json()
    assert [item["id"] for item in summaries] == [job.id]
    assert "result" not in summaries[0] and "events" not in summaries[0]
    assert client.get("/api/jobs/missing").status_code == 404


@pytest.mark.slow
def test_coil_analysis_to_metric_comparison(client, tmp_path, monkeypatch):
    """合成两组扫描，经过真实子进程分析和历史路由核对拟合结果。"""
    import shutil
    from lab_workflows.experiment_modules.coil_constant_calibration.test_analysis import make_run

    service = main.workflow_services["coil-constant-calibration"]
    ledger_path = tmp_path / "jobs.sqlite3"
    manager = JobManager(ledger=JobLedger(ledger_path))
    monkeypatch.setattr(main, "manager", manager)
    monkeypatch.setattr(service, "manager", manager)
    monkeypatch.setattr(service, "root", lambda: tmp_path)
    manager.hardware_policy = lambda: pytest.fail("离线分析不能申请硬件")
    lab = LabClient(client, poll_s=0.1)
    exp = service.adapter.id
    runs = []
    expected = [600.0, 650.0]
    for i, k in enumerate(expected):
        source = make_run(tmp_path / str(i), k_hz_per_ma=k)
        run = f"0116_080{i}_synthetic"
        runs.append(run)
        shutil.copytree(source, tmp_path / "data" / service.adapter.data_type / run)
        state = lab.analysis_state(exp, run)
        request_id = f"coil-{i}"
        steps = ["B01", "B02", "B03", "B04"]
        receipt = lab.analyze(exp, run, revision=state["revision"], steps=steps, request_id=request_id)
        job = lab.wait_job_summary(receipt["job_id"], timeout=scaled_timeout(120), compact=True)
        assert job["status"] == "completed", job["error"]
        assert "result" not in job
        assert [row["id"] for row in lab.find_jobs(request_id=request_id)] == [receipt["job_id"]]

    # 使用新的任务管理器打开原台账，按原始修订号重放最后一次请求。
    restarted = JobManager(ledger=JobLedger(ledger_path))
    assert restarted.recover_from_ledger() == []
    monkeypatch.setattr(main, "manager", restarted)
    monkeypatch.setattr(service, "manager", restarted)
    recovered, = lab.find_jobs(request_id=request_id)
    assert recovered["id"] == receipt["job_id"]
    assert recovered["status"] == "completed"
    replay = lab.analyze(exp, run, revision=state["revision"], steps=steps, request_id=request_id)
    assert replay["job_id"] == recovered["id"]
    assert not restarted.jobs
    result = lab.compare(exp, runs, metrics=["K_Hz_per_mA", "I0_ma"], parameters=["CURRENT_STEP_MA"])
    assert result["total"] == 2
    for row, k in zip(result["runs"], expected, strict=True):
        assert row["metrics_status"] == "ok", row
        slope, crossing = row["metrics"]
        assert slope["value"] == pytest.approx(k, rel=0.01)
        assert slope["unit"] is None
        assert "unit_source" not in slope and "uncertainty" not in slope
        assert crossing["value"] == pytest.approx(-50, abs=1)
        assert row["parameters"][0]["value"] == 25
        assert row["criteria_pass"] is None

    # 对接另一实验的真实 schema：只聚合源值/目标字段事实，不做单位/质量策略判断。
    requests = []
    client.event_hooks["request"].append(lambda request: requests.append((request.method, request.url.path)))
    plan = lab.compose(
        exp, runs[0], "pi-width-scan", metrics={"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"}
    )
    assert plan["overrides"] == {"COIL_CONSTANT_HZ_PER_MA": result["runs"][0]["metrics"][0]["value"]}
    assert plan["metrics"][0]["unit"] is None
    assert plan["metrics"][0]["target_field"]["name"] == "COIL_CONSTANT_HZ_PER_MA"
    assert plan["metrics"][0]["target_field"]["unit"] == "Hz/mA"
    assert "status" not in plan["quality"]
    assert plan["quality"]["completion_status"] == "completed"
    assert plan["quality"]["criteria_pass"] is None
    assert plan["quality"]["native_quality"]["success"] is True
    assert requests == [
        ("GET", f"/api/experiments/{exp}/runs/{runs[0]}/summary"),
        ("GET", "/api/experiments/pi-width-scan/schema"),
    ]
    assert not restarted.jobs


def test_health_declares_agent_version_and_capabilities(client):
    body = client.get("/api/health").json()
    assert body["agent_api_version"] == 1
    assert body["agent_capabilities"] == ["compact_views", "readout"]


def test_capabilities_discovery_read_only(client):
    from tools.lab_client import execute
    from tools.lab_mcp_server import call_capabilities

    lab = LabClient(client)
    requests = []
    client.event_hooks["request"].append(lambda req: requests.append((req.method, req.url.path)))
    assert len(lab.capabilities()["categories"]) == 5
    flags = ["capabilities", "--category", "experiments", "--query", "线圈", "--limit", "1"]
    code, page = execute(flags, lab)
    assert code == 0 and len(page["items"]) == 1
    assert call_capabilities(lab, category="experiments", query="线圈", limit=1)["report"] == page
    assert requests == [("GET", "/api/capabilities")] * 3
    hidden = page["items"][0]["id"]
    path = catalog.catalog_path()
    path.write_text(yaml.safe_dump({"archived_experiments": [hidden]}), encoding="utf-8")
    before = path.read_bytes()
    active = lab.capabilities(category="experiments", limit=50)["items"]
    assert hidden not in {item["id"] for item in active}
    assert not {item["id"] for item in active}.intersection(ARCHIVED_EXPERIMENTS)
    assert path.read_bytes() == before
    assert client.get("/api/capabilities?category=unknown").status_code == 422


def test_experiment_doc_outline_and_sections_through_http_cli_and_mcp(client, monkeypatch):
    from tools.lab_client import execute
    from tools.lab_mcp_server import call_doc

    monkeypatch.setattr(main, "ROOT", Path(__file__).resolve().parents[2])
    experiment_id = "mx-sine-control-field-optimization"
    lab = LabClient(client)
    code, outline = execute(["doc", experiment_id], lab)
    assert code == 0 and outline == call_doc(lab, experiment_id)["report"]
    titles = [item["title"] for item in outline["sections"]]
    assert {"frontmatter", "参数", "安全收尾与边界"} <= set(titles)
    assert all("text" not in item for item in outline["sections"])
    code, picked = execute(["doc", experiment_id, "--section", "参数", "--section", "安全收尾"], lab)
    assert code == 0 and [item["title"] for item in picked["sections"]] == ["参数", "安全收尾与边界"]
    assert sum(len(item["text"].encode()) for item in picked["sections"]) < outline["bytes"] / 2
    assert client.get(f"/api/experiments/{experiment_id}/doc", params={"section": "不存在"}).status_code == 422
    assert client.get("/api/experiments/no-such-experiment/doc").status_code == 404


def test_knowledge_discovery_read_only(client, monkeypatch):
    from tools.lab_client import execute
    from tools.lab_mcp_server import call_knowledge

    assert client.get("/api/knowledge").json()["total"] == 0
    monkeypatch.setattr(main, "ROOT", Path(__file__).resolve().parents[2])
    lab = LabClient(client)
    requests = []
    client.event_hooks["request"].append(lambda req: requests.append((req.method, req.url.path)))
    for category in ("theory", "evidence"):
        options = dict(topic="coil-calibration", category=category, detail=True)
        args = ["knowledge", "--topic", "coil-calibration", "--category", category, "--detail"]
        if category == "evidence":
            options["query"] = "1116_181213_coil_const_fine"
            args.extend(["--query", options["query"]])
        code, page = execute(args, lab)
        assert code == 0 and page == lab.knowledge(**options) == call_knowledge(lab, **options)["report"]
        if category == "theory":
            card, = page["items"]
            assert "Hz/mA" in card["text"] and "653.73" not in card["text"]
            assert "1116_181213_coil_const_fine" not in card["runs"].get("coil-constant-calibration", [])
        else:
            assert page["total"] == 0 and page["items"] == []
    assert requests == [("GET", "/api/knowledge")] * 6
    assert client.get("/api/knowledge?category=bad").status_code == 422
    assert client.get("/api/knowledge?limit=51").status_code == 422
    assert client.get("/api/knowledge?topic=../AGENTS").json()["total"] == 0


# ---------------------------------------------------------------- 结果读回：紧凑分析视图、取表与 readout

READOUT = AgentReadout(
    tables=(ReadoutTable("points", "points", ("mode", "vpp", "floor_urad"), "逐点结果",
                         units=(("vpp", "Vpp"), ("floor_urad", "µrad/√Hz"))),),
    metrics=(
        ReadoutMetric("best_sine_floor", "µrad/√Hz", "正弦最低底噪", table="points",
                      column="floor_urad", reduce="min", where=(("mode", "sine"),), at=("vpp",)),
        ReadoutMetric("coefficient", "mVpp·µrad", "反比系数", path="inverse_fit.coefficient_mvpp_urad"),
    ),
)


def _large_snapshot(run_id: str) -> dict:
    """模拟大运行：指纹与产物清单占绝大部分体积，summary 带一张 120 行记录表。"""
    files = {f"raw/p{i:04d}.npz": [i, "f" * 64] for i in range(1500)}
    points = [
        {"index": i, "mode": "sine" if i % 2 else "standard", "vpp": 0.01 * (i // 2 + 1),
         "floor_urad": 200.0 / (i + 1), "residual_v": 1e-5, "segments": 8}
        for i in range(120)
    ]
    return {
        "run_id": run_id,
        "revision": 2,
        "options": {"FIT_MIN_VPP": 0.01},
        "steps": {"B01": {"status": "completed", "error": "",
                          "artifacts": [f"p{i:04d}.png" for i in range(300)],
                          "files": files, "input_fingerprint": files}},
        "fingerprint": files,
        "summary": {"status": "completed", "error": None, "quality_passed": True, "points": points,
                    "inverse_fit": {"coefficient_mvpp_urad": 1422.5483843914822, "log_se": 0.0146}},
    }


@pytest.fixture
def readout_run(client, tmp_path, monkeypatch):
    """scope-capture 的隔离运行：注入自造 readout 声明与分析快照（替换 service.analysis_state）。"""
    experiment_id = scope_capture_format.EXPERIMENT_ID
    run_id = "1015_100000_readout"
    write_run(
        tmp_path / "data" / get_experiment(experiment_id).data_type,
        run_id,
        {
            "experiment_id": experiment_id,
            "experiment_type": scope_capture_format.DATA_TYPE,
            "raw_format_version": scope_capture_format.RAW_FORMAT_VERSION,
            "completion_status": "completed",
            "timestamp": "1015_100000",
            "run_tag": "读回",
            "parameters": {"mode": "time"},
            "analysis_status": "completed",
        },
        files={"result.csv": "a\n1\n"},
    )
    monkeypatch.setattr(get_experiment(experiment_id), "readout", READOUT)
    service = main.workflow_services[experiment_id]
    state = {"snapshot": _large_snapshot(run_id), "error": None}

    def analysis_state(requested: str):
        if state["error"] is not None:
            raise state["error"]
        assert requested == run_id
        return json.loads(json.dumps(state["snapshot"]))

    monkeypatch.setattr(service, "analysis_state", analysis_state)
    return experiment_id, run_id, state


def test_analysis_compact_view_is_small_and_default_view_unchanged(client, readout_run):
    experiment_id, run_id, state = readout_run
    url = f"/api/experiments/{experiment_id}/runs/{run_id}/analysis"
    default = client.get(url)
    assert default.status_code == 200
    body = default.json()
    assert set(body) == {"run_id", "revision", "options", "steps", "fingerprint", "summary", "source_signature"}
    assert body["fingerprint"] == state["snapshot"]["fingerprint"]
    assert body["summary"] == state["snapshot"]["summary"]
    openapi = main.app.openapi()["paths"][url.replace(run_id, "{run_id}")]["get"]
    schema = openapi["responses"]["200"]["content"]["application/json"]["schema"]
    assert schema == {"$ref": "#/components/schemas/XYAnalysisState"}

    compact = client.get(url, params={"view": "compact"})
    assert compact.status_code == 200
    payload = compact.json()
    assert list(payload) == ["experiment_id", "run_id", "revision", "status", "error", "options",
                             "steps", "summary", "readout"]
    assert payload["steps"] == [{"id": "B01", "status": "completed", "error": "", "artifact_count": 300}]
    assert payload["summary"]["points"] == {
        "_table": 120, "columns": ["index", "mode", "vpp", "floor_urad", "residual_v", "segments"]}
    best, coefficient = payload["readout"]
    assert (best["status"], best["value"], best["at"]) == ("ok", 200.0 / 120, {"vpp": 0.6})
    assert coefficient["value"] == 1422.5483843914822 and coefficient["unit"] == "mVpp·µrad"
    assert len(compact.content) < 8 * 1024 < 100 * 1024 < len(default.content)

    lab = LabClient(client)
    assert lab.analysis_state(experiment_id, run_id) == payload
    assert call_analysis(lab, experiment_id, run_id)["report"] == payload


def test_analysis_compact_table_paging_and_errors(client, readout_run):
    experiment_id, run_id, state = readout_run
    url = f"/api/experiments/{experiment_id}/runs/{run_id}/analysis"
    response = client.get(url, params=[("view", "compact"), ("table", "points"), ("columns", "vpp"),
                                       ("columns", "floor_urad"), ("limit", "2"), ("offset", "3")])
    assert response.status_code == 200
    assert response.json()["table"] == {
        "name": "points", "path": "points", "columns": ["vpp", "floor_urad"],
        "units": {"vpp": "Vpp", "floor_urad": "µrad/√Hz"}, "total": 120, "offset": 3,
        "rows": [[0.02, 50.0], [0.03, 40.0]],
    }
    default_columns = client.get(url, params={"view": "compact", "table": "points"}).json()["table"]
    assert default_columns["columns"] == ["mode", "vpp", "floor_urad"] and len(default_columns["rows"]) == 50
    # 取表时 readout 用精简形：含义与来源 show 已给，不随每次取数重复。
    best, coefficient = response.json()["readout"]
    assert best == {"name": "best_sine_floor", "value": 200.0 / 120, "unit": "µrad/√Hz",
                    "at": {"vpp": 0.6}, "status": "ok"}
    assert set(coefficient) == {"name", "value", "unit", "status"}
    lab = LabClient(client)
    assert call_analysis(lab, experiment_id, run_id, table="points", limit=1)["report"]["readout"] == [
        best, coefficient]

    missing_table = client.get(url, params={"view": "compact", "table": "inverse_fit"})
    assert missing_table.status_code == 404 and "可取的表：points" in missing_table.json()["detail"]
    missing_column = client.get(url, params=[("view", "compact"), ("table", "points"), ("columns", "nope")])
    assert missing_column.status_code == 404
    assert "现有列：floor_urad、index、mode、residual_v、segments、vpp" in missing_column.json()["detail"]
    for params in (
        {"view": "compact", "table": "../x"},
        {"view": "compact", "table": "points", "limit": "0"},
        {"view": "compact", "table": "points", "limit": "501"},
        {"view": "compact", "table": "points", "offset": "-1"},
        [("view", "compact"), ("table", "points"), ("columns", "a"), ("columns", "a")],
        {"view": "compact", "columns": "vpp"},
        {"table": "points"},
        {"view": "other"},
    ):
        assert client.get(url, params=params).status_code == 422, params

    state["error"] = HTTPException(409, "本轮扫描仍在写入数据", headers={"X-Error-Code": "run_busy"})
    for params in ({}, {"view": "compact"}):
        busy = client.get(url, params=params)
        assert busy.status_code == 409 and busy.headers["X-Error-Code"] == "run_busy"
    state["error"] = HTTPException(422, "运行目录与实验不匹配")
    assert client.get(url, params={"view": "compact"}).status_code == 422


def test_summary_readout_ok_blocked_and_cli_text(client, readout_run):
    experiment_id, run_id, state = readout_run
    url = f"/api/experiments/{experiment_id}/runs/{run_id}/summary"
    assert "readout" not in client.get(url).json()
    ok = client.get(url, params={"view": "compact"}).json()
    assert [item["status"] for item in ok["readout"]] == ["ok", "ok"]
    assert ok["readout"][0]["at"] == {"vpp": 0.6}

    lab = LabClient(client)
    assert call_results(lab, experiment_id, run_id)["report"] == ok
    code, text = execute(["results", experiment_id, run_id, "--text"], lab)
    assert code == 0 and text.splitlines()[1:] == [
        "best_sine_floor = 1.667 µrad/√Hz (at vpp=0.6)", "coefficient = 1423 mVpp·µrad"]
    assert {"meaning", "source"} <= set(ok["readout"][0])
    code, report = execute(["results", experiment_id, run_id, "--table", "points", "--limit", "1"], lab)
    assert code == 0 and report["table"]["rows"] == [["standard", 0.01, 200.0]]
    brief = agent_views.brief_readout(ok["readout"])
    assert report["readout"] == brief and not any({"meaning", "source"} & set(item) for item in brief)
    # 带历史参数时服务端直接给精简形，CLI 与 MCP 同源。
    with_parameter = client.get(url, params={"view": "compact", "parameters": "mode"}).json()
    assert with_parameter["readout"] == brief
    assert call_results(lab, experiment_id, run_id, parameters=["mode"])["report"]["readout"] == brief
    code, report = execute(["results", experiment_id, run_id, "--parameter", "mode"], lab)
    assert code == 0 and report["readout"] == brief and report["parameters"][0]["value"] == "time"

    state["error"] = HTTPException(409, "本轮扫描仍在写入数据", headers={"X-Error-Code": "run_busy"})
    blocked = client.get(url, params={"view": "compact"})
    assert blocked.status_code == 200
    items = blocked.json()["readout"]
    assert [item["status"] for item in items] == ["blocked", "blocked"]
    assert all(item["value"] is None and "HTTP 409" in item["reason"] for item in items)
    state["error"] = None
    state["snapshot"]["steps"]["B01"]["status"] = "stale"
    stale = client.get(url, params={"view": "compact"}).json()["readout"]
    assert {item["status"] for item in stale} == {"blocked"} and "B01=stale" in stale[0]["reason"]


def test_compact_paths_fill_legacy_step_defaults_like_default_view(client, readout_run):
    """旧快照步骤缺 error/artifacts 时，两条紧凑路径与默认视图一样按响应模型补缺省值。"""
    experiment_id, run_id, state = readout_run
    state["snapshot"]["steps"]["B01"] = {"status": "completed"}
    base = f"/api/experiments/{experiment_id}/runs/{run_id}"
    assert client.get(f"{base}/analysis").json()["steps"]["B01"]["artifacts"] == []
    compact = client.get(f"{base}/analysis", params={"view": "compact"})
    assert compact.status_code == 200
    assert compact.json()["steps"] == [{"id": "B01", "status": "completed", "error": "", "artifact_count": 0}]
    summary = client.get(f"{base}/summary", params={"view": "compact"})
    assert summary.status_code == 200
    assert [item["status"] for item in summary.json()["readout"]] == ["ok", "ok"]


def test_experiment_detail_and_show_expose_readout_declaration(client, readout_run):
    experiment_id, _, _ = readout_run
    described = agent_readout.describe_readout(READOUT)
    assert client.get(f"/api/experiments/{experiment_id}").json()["readout"] == described
    listing = {item["id"]: item for item in client.get("/api/experiments").json()}
    assert listing[experiment_id]["readout"] == described
    assert all("readout" in item for item in listing.values())
    shown = client.get(f"/api/experiments/{experiment_id}", params={"view": "compact"}).json()
    assert shown["readout"] == described
    assert call_show(LabClient(client), experiment_id)["report"]["readout"] == described
    other = next(item["id"] for item in listing.values()
                 if item["readout"] is None and not item["archived"])
    assert "readout" not in call_show(LabClient(client), other)["report"]


def test_compact_run_list_attaches_acquisition_duration(tmp_path, monkeypatch):
    """运行目录名的开始时刻到 acquisition_state.json 最后写入的秒数；没有状态文件的运行不附。"""
    from datetime import datetime
    from types import SimpleNamespace

    from . import workflow_history

    run = tmp_path / "Demo_Data" / "1218_135204_demo"
    run.mkdir(parents=True)
    state = run / "acquisition_state.json"
    state.write_text("{}", encoding="utf-8")
    finished = datetime(2026, 12, 18, 14, 8, 5).timestamp()
    os.utime(state, (finished, finished))
    (tmp_path / "Demo_Data" / "1218_140000_old").mkdir()
    monkeypatch.setattr(workflow_history, "data_root", lambda: tmp_path)
    monkeypatch.setattr(workflow_history, "get_experiment", lambda _id: SimpleNamespace(data_type="Demo_Data"))
    runs = [{"run_id": "1218_135204_demo"}, {"run_id": "1218_140000_old"}]
    workflow_history._attach_durations("demo", runs)
    assert runs == [{"run_id": "1218_135204_demo", "duration_s": 961}, {"run_id": "1218_140000_old"}]
