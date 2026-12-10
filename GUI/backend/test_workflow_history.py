"""公共流程历史读取与无分析器工具的无硬件回归。"""

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import json
import os
from threading import Barrier
import time

import pytest
import yaml
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from .workflow_history import add_history_routes
from .workflow_sessions import WorkflowSessionService, create_router


@pytest.fixture
def history_client(tmp_path):
    adapter = SimpleNamespace(id="history-test", data_type="History_Test", analysis_module=None)
    # 最小合法采集清单：运行与安全结束角色必须指向两个不同的采集节点（结束节点无前置）；无分析节点。
    stage = lambda id, title: dict(id=id, title=title, group="采集", dependencies=[], parameters=[],
        display_parameters=[], artifacts=[])
    stages = SimpleNamespace(definition=lambda: dict(
        run_step_id="A01", finish_step_id="A02", acquisition=[stage("A01", "采集"), stage("A02", "安全结束")],
        analysis=[], parameter_impacts=dict(acquisition={}, analysis={}), diagram_url="/diagram",
    ))
    service = WorkflowSessionService(
        lambda: tmp_path, None, adapter=adapter, preflight=None, stages=stages,
        analysis_workflow=None, session_module="unused", diagram_file="unused",
    )
    app = FastAPI()
    app.include_router(add_history_routes(create_router(service), service))
    return TestClient(app), service, tmp_path / "data" / adapter.data_type


def save_run(base, name, **updates):
    path = base / name
    path.mkdir(parents=True)
    config = dict(experiment_id="history-test", timestamp=name, run_tag="原参数", completion_status="completed",
                  parameters={"RUN_TAG": "历史值", "SYSTEM_SETTLE_S": 3.5})
    config.update(updates)
    (path / "experiment_config.yaml").write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    return path


def test_history_snapshot_missing_results_pagination_and_real_artifact(history_client):
    client, service, base = history_client
    old = save_run(base, "1013_old")
    current = save_run(base, "1014_new", analysis_status="failed", analysis_error="拟合失败")
    (current / "results").mkdir()
    (current / "results" / "result.csv").write_text("frequency,value\n1,2\n", encoding="utf-8")
    archive = current / "results" / "archive"
    archive.mkdir()
    (archive / "old.png").write_bytes(b"old-result")
    prefix = "/api/experiments/history-test"

    response = client.get(f"{prefix}/runs?limit=1&offset=1")
    assert response.status_code == 200
    assert response.json()["total"] == 2
    assert response.json()["runs"][0]["run_id"] == old.name
    summary = client.get(f"{prefix}/runs/{current.name}/summary").json()
    assert summary["parameters"]["RUN_TAG"] == "历史值"
    assert summary["analysis_status"] == "failed" and summary["analysis_error"] == "拟合失败"
    assert set(summary["artifacts"]) == {"results/result.csv"}
    assert summary["charts"] == {}
    artifact = summary["artifacts"]["results/result.csv"]
    assert client.get(artifact).content == (current / "results" / "result.csv").read_bytes()
    assert client.get(f"{prefix}/runs/{old.name}/summary").json()["artifacts"] == {}
    assert client.get(f"{prefix}/runs?offset=-1").status_code == 422
    assert client.get(f"{prefix}/runs?limit=0").status_code == 422
    (current / "analysis_state.json").write_text(json.dumps({"summary": {"status": "completed"}}), encoding="utf-8")
    completed = client.get(f"{prefix}/runs/{current.name}/summary").json()
    assert completed["analysis_status"] == "completed" and completed["analysis_error"] == ""
    (current / "analysis_state.json").write_text(json.dumps({"summary": {"status": "failed", "error": "阶段失败"}}), encoding="utf-8")
    failed = client.get(f"{prefix}/runs/{current.name}/summary").json()
    assert failed["analysis_status"] == "failed" and failed["analysis_error"] == "阶段失败"


def save_chart(run, file_chart_id, **updates):
    results = run / "results"
    results.mkdir(exist_ok=True)
    payload = dict(
        schema_version=1,
        chart_id=file_chart_id,
        title=f"{file_chart_id} 标题",
        option={"xAxis": {"type": "category", "data": ["A", "B"]}, "series": [{"type": "line", "data": [1, 2]}]},
        static_name=f"{file_chart_id}.png",
    )
    payload.update(updates)
    path = results / f"{file_chart_id}.chart.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_history_summary_reads_charts_and_exports_existing_static_files(history_client):
    client, _, base = history_client
    run = save_run(base, "1014_charts")
    save_chart(run, "response")
    png = run / "results" / "response.png"
    pdf = run / "results" / "response.pdf"
    png.write_bytes(b"png-result")
    pdf.write_bytes(b"pdf-result")
    prefix = "/api/experiments/history-test"

    summary = client.get(f"{prefix}/runs/{run.name}/summary").json()
    assert summary["charts"] == {
        "response": {
            "chart_id": "response",
            "title": "response 标题",
            "option": {"xAxis": {"type": "category", "data": ["A", "B"]}, "series": [{"type": "line", "data": [1, 2]}]},
            "static_name": "response.png",
            "has_png": True,
            "has_pdf": True,
        }
    }
    assert "results/response.png" in summary["artifacts"]
    assert client.get(summary["artifacts"]["results/response.png"]).content == b"png-result"

    exported_png = client.get(f"{prefix}/runs/{run.name}/charts/response/export?format=png")
    assert exported_png.status_code == 200
    assert exported_png.content == b"png-result"
    assert exported_png.headers["content-type"].startswith("image/png")
    assert "inline" in exported_png.headers["content-disposition"]
    exported_pdf = client.get(f"{prefix}/runs/{run.name}/charts/response/export?format=pdf")
    assert exported_pdf.status_code == 200
    assert exported_pdf.content == b"pdf-result"
    assert exported_pdf.headers["content-type"].startswith("application/pdf")


def test_history_chart_export_rejects_invalid_requests_and_missing_files(history_client):
    client, _, base = history_client
    run = save_run(base, "1014_export")
    save_chart(run, "response")
    prefix = "/api/experiments/history-test"
    endpoint = f"{prefix}/runs/{run.name}/charts/response/export"

    missing = client.get(f"{endpoint}?format=png")
    assert missing.status_code == 404
    assert "重新分析" in missing.json()["detail"]
    assert client.get(endpoint).status_code == 422
    assert client.get(f"{endpoint}?format=svg").status_code == 422
    assert client.get(f"{prefix}/runs/{run.name}/charts/bad.id/export?format=png").status_code == 404
    assert client.get(f"{prefix}/runs/{run.name}/charts/%2E%2E/export?format=png").status_code == 404
    assert client.get(f"{prefix}/runs/missing/charts/response/export?format=png").status_code == 404
    wrong = save_run(base, "wrong_export", experiment_id="other")
    assert client.get(f"{prefix}/runs/{wrong.name}/charts/response/export?format=png").status_code == 422

    nested = run / "results" / "nested"
    nested.mkdir()
    (nested / "nested.png").write_bytes(b"nested")
    assert client.get(f"{prefix}/runs/{run.name}/charts/nested/export?format=png").status_code == 404


def test_history_summary_ignores_invalid_chart_descriptors_and_keeps_png_fallback(history_client):
    from . import workflow_history

    client, _, base = history_client
    run = save_run(base, "1014_invalid_charts")
    save_chart(run, "good")
    (run / "results" / "good.png").write_bytes(b"fallback")
    (run / "results" / "broken.chart.json").write_text("{broken", encoding="utf-8")
    save_chart(run, "schema", schema_version=2)
    save_chart(run, "boolean_schema", schema_version=True)
    save_chart(run, "mismatch", chart_id="other")
    save_chart(run, "bad_option", option=[1, 2])
    save_chart(run, "empty_option", option={})
    save_chart(run, "empty_series", option={"series": []})
    save_chart(run, "bad_static", static_name="../outside.png")
    save_chart(run, "bad_title", title=3)
    save_chart(run, "oversized", option={"data": "x" * (workflow_history._MAX_CHART_JSON_BYTES + 1)})
    save_chart(run, "bad.id")
    nested = run / "results" / "nested"
    nested.mkdir()
    save_chart(run, "nested_chart")
    (run / "results" / "nested_chart.chart.json").replace(nested / "nested_chart.chart.json")

    response = client.get(f"/api/experiments/history-test/runs/{run.name}/summary")
    assert response.status_code == 200
    summary = response.json()
    assert set(summary["charts"]) == {"good"}
    assert summary["charts"]["good"]["has_png"] is True
    assert summary["charts"]["good"]["has_pdf"] is False
    assert "results/good.png" in summary["artifacts"]
    assert client.get(summary["artifacts"]["results/good.png"]).content == b"fallback"


def test_history_rejects_bad_identity_missing_config_and_outside_files(history_client):
    client, service, base = history_client
    bad = save_run(base, "wrong", experiment_id="other")
    empty = base / "missing_config"
    empty.mkdir()
    prefix = "/api/experiments/history-test"
    assert client.get(f"{prefix}/runs/{bad.name}/summary").status_code == 422
    assert client.get(f"{prefix}/runs/{empty.name}/summary").status_code == 404
    assert client.get(f"{prefix}/runs/missing/summary").status_code == 404
    with pytest.raises(HTTPException) as exc:
        service.run_directory("../outside")
    assert exc.value.status_code == 404
    safe = save_run(base, "safe")
    assert client.get(f"{prefix}/runs/{safe.name}/files/%2E%2E%2Fexperiment_config.yaml").status_code == 404
    (safe / "experiment_config.yaml").write_text("- invalid\n", encoding="utf-8")
    assert client.get(f"{prefix}/runs/{safe.name}/summary").status_code == 422


def test_tool_has_no_fake_analysis_routes(history_client):
    client, service, base = history_client
    prefix = "/api/experiments/history-test"
    assert client.get(f"{prefix}/workflow").json()["analysis"] == []
    assert client.get(f"{prefix}/runs/run/analysis").status_code == 404
    assert client.post(f"{prefix}/runs/run/analysis", json={"revision": 0, "step_ids": ["B01"]}).status_code == 404
    with pytest.raises(HTTPException) as exc:
        service.analysis_state("run")
    assert exc.value.headers["X-Error-Code"] == "no_analyzer"


def test_history_list_keeps_valid_runs_when_other_configs_are_invalid(history_client):
    client, _, base = history_client
    save_run(base, "valid")
    save_run(base, "other", experiment_id="other")
    broken = save_run(base, "broken")
    (broken / "experiment_config.yaml").write_text("parameters: [", encoding="utf-8")
    response = client.get("/api/experiments/history-test/runs")
    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert [item["run_id"] for item in response.json()["runs"]] == ["valid"]


def test_history_list_parses_each_config_once(history_client, monkeypatch):
    client, _, base = history_client
    save_run(base, "first")
    save_run(base, "second")
    broken = save_run(base, "broken")
    (broken / "experiment_config.yaml").write_text("parameters: [", encoding="utf-8")
    original = yaml.load
    parsed = []

    def counted(stream, Loader):
        parsed.append(stream)
        return original(stream, Loader=Loader)

    monkeypatch.setattr(yaml, "load", counted)
    response = client.get("/api/experiments/history-test/runs")
    assert response.status_code == 200
    assert response.json()["total"] == 2
    assert len(parsed) == 3  # 两份有效配置与一份损坏配置各解析一次。


def test_history_list_skips_bulky_snapshots_but_summary_still_reads_full_config(history_client, monkeypatch):
    client, _, base = history_client
    run = save_run(base, "fast", raw_format_version=1)
    config_path = run / "experiment_config.yaml"
    bulky = "unused_snapshot:\n" + "".join(f"  item_{index}: {'x' * 80}\n" for index in range(4000))
    config_path.write_text(config_path.read_text(encoding="utf-8") + bulky, encoding="utf-8")
    original = yaml.load
    parsed = []

    def counted(stream, Loader):
        parsed.append(stream)
        return original(stream, Loader=Loader)

    monkeypatch.setattr(yaml, "load", counted)
    response = client.get("/api/experiments/history-test/runs")
    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert len(parsed) == 1 and "unused_snapshot" not in parsed[0]
    assert client.get(f"/api/experiments/history-test/runs/{run.name}/summary").status_code == 200
    assert len(parsed) == 3 and "unused_snapshot" in parsed[-1]


def test_history_list_keeps_full_read_for_legacy_nested_config(history_client, monkeypatch):
    client, _, base = history_client
    run = save_run(base, "legacy", legacy_structure={"nested": [1, 2, 3]})
    config_path = run / "experiment_config.yaml"
    config_path.write_text(config_path.read_text(encoding="utf-8") + "\nunused_snapshot:\n  nested: value\n", encoding="utf-8")
    original = yaml.load
    parsed = []

    def counted(stream, Loader):
        parsed.append(stream)
        return original(stream, Loader=Loader)

    monkeypatch.setattr(yaml, "load", counted)
    assert client.get("/api/experiments/history-test/runs").json()["total"] == 1
    assert len(parsed) == 1 and "unused_snapshot" in parsed[0]


def test_history_list_falls_back_when_scalar_references_skipped_anchor(history_client, monkeypatch):
    client, _, base = history_client
    run = save_run(base, "anchor", raw_format_version=1)
    config_path = run / "experiment_config.yaml"
    config_path.write_text(config_path.read_text(encoding="utf-8") +
                           "\nunused_snapshot: &anchor\n  nested: value\ncopy: *anchor\n", encoding="utf-8")
    original = yaml.load
    parsed = []

    def counted(stream, Loader):
        parsed.append(stream)
        return original(stream, Loader=Loader)

    monkeypatch.setattr(yaml, "load", counted)
    assert client.get("/api/experiments/history-test/runs").json()["total"] == 1
    assert len(parsed) == 2 and "unused_snapshot" in parsed[-1]


def test_history_list_reuses_cache_until_directory_fingerprint_changes(history_client, monkeypatch):
    client, _, base = history_client
    first = save_run(base, "first")
    original = yaml.load
    parsed = []

    def counted(stream, Loader):
        parsed.append(stream)
        return original(stream, Loader=Loader)

    monkeypatch.setattr(yaml, "load", counted)
    assert client.get("/api/experiments/history-test/runs").json()["total"] == 1
    assert client.get("/api/experiments/history-test/runs").json()["total"] == 1
    assert len(parsed) == 1

    save_run(base, "second")
    assert client.get("/api/experiments/history-test/runs").json()["total"] == 2
    assert len(parsed) == 2

    config = first / "experiment_config.yaml"
    stamp = config.stat()
    config.write_text(config.read_text(encoding="utf-8").replace("run_tag: 原参数", "run_tag: 已更新"), encoding="utf-8")
    os.utime(config, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000_000))
    assert client.get("/api/experiments/history-test/runs").json()["runs"][1]["run_tag"] == "已更新"
    assert len(parsed) == 3

    config.unlink()
    remaining = client.get("/api/experiments/history-test/runs").json()
    assert remaining["total"] == 1
    assert remaining["runs"][0]["run_id"] == "second"
    assert len(parsed) == 3


def test_history_list_reuses_fingerprint_snapshot_without_expiry(history_client, monkeypatch):
    from . import workflow_history

    client, _, base = history_client
    save_run(base, "first")
    original = yaml.load
    parsed = []

    def counted(stream, Loader):
        parsed.append(stream)
        return original(stream, Loader=Loader)

    monkeypatch.setattr(yaml, "load", counted)
    workflow_history.clear_history_cache()
    client.get("/api/experiments/history-test/runs")
    assert len(parsed) == 1
    # 指纹未变时，普通请求与“刷新记录”都只核对目录指纹，不重读配置。
    client.get("/api/experiments/history-test/runs")
    client.get("/api/experiments/history-test/runs", headers={"X-History-Refresh": "1"})
    assert len(parsed) == 1
    workflow_history.clear_history_cache()


def test_history_index_serves_list_without_reparsing_after_backend_restart(history_client, monkeypatch):
    from . import workflow_history

    client, _, base = history_client
    save_run(base, "first")
    save_run(base, "second")
    assert client.get("/api/experiments/history-test/runs").json()["total"] == 2
    original = yaml.load
    parsed = []

    def counted(stream, Loader):
        parsed.append(stream)
        return original(stream, Loader=Loader)

    monkeypatch.setattr(yaml, "load", counted)
    # 模拟后端重启：内存快照丢失，落盘索引还在；列表应完全由索引装配。
    workflow_history.clear_history_cache(remove_index=False)
    assert client.get("/api/experiments/history-test/runs").json()["total"] == 2
    assert parsed == []
    workflow_history.clear_history_cache()


def test_history_index_rebuilds_when_file_is_unusable(history_client):
    from . import workflow_history

    client, _, base = history_client
    save_run(base, "first")
    assert client.get("/api/experiments/history-test/runs").json()["total"] == 1
    indexes = list((base.parents[1] / "tmp" / "history-index").glob("*.json"))
    assert len(indexes) == 1
    indexes[0].write_text("{not json", encoding="utf-8")
    workflow_history.clear_history_cache(remove_index=False)
    assert client.get("/api/experiments/history-test/runs").json()["total"] == 1
    # 损坏的索引被重新写回可用结构。
    assert json.loads(indexes[0].read_text(encoding="utf-8"))["entries"]["first"][2]["run_id"] == "first"
    workflow_history.clear_history_cache()


def test_history_list_resolves_data_root_once(history_client, monkeypatch):
    from . import workflow_history, workflow_sessions

    client, _, base = history_client
    save_run(base, "first")
    save_run(base, "second")
    original = workflow_history.data_root
    calls = []

    def counted(root):
        calls.append(root)
        return original(root)

    monkeypatch.setattr(workflow_history, "data_root", counted)
    monkeypatch.setattr(workflow_sessions, "data_root", counted)
    workflow_history.clear_history_cache()
    assert client.get("/api/experiments/history-test/runs").json()["total"] == 2
    # 数据根（含硬件门控与路径解析）只在请求入口解析一次，不随运行目录数量增长。
    assert len(calls) == 1
    workflow_history.clear_history_cache()


def test_history_list_coalesces_concurrent_cache_misses(history_client, monkeypatch):
    from . import workflow_history

    _, service, base = history_client
    save_run(base, "first")
    workflow_history.clear_history_cache()
    original = workflow_history._load_history_items
    calls = []
    barrier = Barrier(2)

    def slow_load(*args, **kwargs):
        calls.append(1)
        time.sleep(0.05)
        return original(*args, **kwargs)

    def request():
        barrier.wait()
        return workflow_history.list_runs(service, 50, 0)

    monkeypatch.setattr(workflow_history, "_load_history_items", slow_load)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: request(), range(2)))
    assert [result["total"] for result in results] == [1, 1]
    assert len(calls) == 1


def test_history_list_failure_does_not_replace_previous_cache(history_client, monkeypatch):
    from . import workflow_history

    client, _, base = history_client
    save_run(base, "first")
    workflow_history.clear_history_cache()
    assert client.get("/api/experiments/history-test/runs").json()["total"] == 1
    save_run(base, "second")
    original = workflow_history._load_history_item

    def failed_load(*args, **kwargs):
        raise HTTPException(500, "读取失败")

    monkeypatch.setattr(workflow_history, "_load_history_item", failed_load)
    assert client.get("/api/experiments/history-test/runs").status_code == 500
    monkeypatch.setattr(workflow_history, "_load_history_item", original)
    assert client.get("/api/experiments/history-test/runs").json()["total"] == 2


@pytest.mark.parametrize("status", [404, 422, 500])
def test_history_list_skips_only_invalid_or_disappeared_runs(history_client, monkeypatch, status):
    client, service, base = history_client
    save_run(base, "unavailable")

    def unavailable(*args, **kwargs):
        raise HTTPException(status, "无法读取该运行")

    monkeypatch.setattr(service, "run_directory", unavailable)
    response = client.get("/api/experiments/history-test/runs")
    assert response.status_code == (500 if status == 500 else 200)
    if status != 500:
        assert response.json() == {"runs": [], "total": 0}


@pytest.mark.parametrize("python_loader", [False, True])
def test_yaml_readers_keep_safe_types_and_reject_python_tags(tmp_path, monkeypatch, python_loader):
    from .main import _read_yaml
    from .workflow_history import read_config

    if python_loader:
        monkeypatch.delattr(yaml, "CSafeLoader", raising=False)
    path = tmp_path / "config.yaml"
    payload = "名称: 历史参数\nvalues: &values [true, null, 1.5]\ncopy: *values\n"
    path.write_text(payload, encoding="utf-8")
    expected = yaml.safe_load(payload)
    assert read_config(path) == expected
    assert _read_yaml(path) == expected
    path.write_text("!!python/object/apply:builtins.list [[1, 2]]", encoding="utf-8")
    with pytest.raises(HTTPException) as exc:
        read_config(path)
    assert exc.value.status_code == 422
    assert _read_yaml(path) is None


def test_recomputed_artifact_changes_url_and_returns_current_content(history_client):
    import os

    client, service, base = history_client
    run = save_run(base, "1014_recomputed")
    results = run / "results"
    results.mkdir()
    artifact = results / "analysis.json"
    artifact.write_text('{"gain": 1}', encoding="utf-8")
    endpoint = "/api/experiments/history-test/runs/1014_recomputed/summary"
    previous = client.get(endpoint).json()["artifacts"]["results/analysis.json"]
    stamp = artifact.stat()
    artifact.write_text('{"gain": 2}', encoding="utf-8")
    os.utime(artifact, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000_000))
    current = client.get(endpoint).json()["artifacts"]["results/analysis.json"]
    assert current != previous
    assert client.get(current).json() == {"gain": 2}

# 旧路由实验的摘要端点直接注册在 main.py，图表字段与导出路由不在 workflow_history 通用实现内。
LEGACY_CHART_EXPERIMENTS = (
    ("bell-bloom-z-field-calibration", "Bell_Bloom_Z_Field_Calibration"),
    ("static-sensitivity", "Static_Magnetic_Field_Sensitivity"),
    ("mx-y-optimal-control-rf-frequency-response", "Mx_Y_Optimal_Control_RF_Frequency_Response"),
    ("noise-spectrum-xy", "Noise_Spectrum_XY_Ctrl"),
    ("noise-spectrum-xy-known-noise", "Noise_Spectrum_XY_Ctrl_Known_Noise"),
    ("noise-spectrum-xy-uncontrolled-probe-am", "Noise_Spectrum_XY_Ctrl_Uncontrolled_Probe_AM"),
    ("rf-sensitivity-aw", "RF_Field_Sensitivity_AW"),
    ("rf-sensitivity-aw-known-noise", "RF_Field_Sensitivity_AW_Known_Noise"),
)


def legacy_run_config(experiment_id):
    """旧路由实验摘要端点各自要求的最小合法运行配置。"""
    if experiment_id == "bell-bloom-z-field-calibration":
        return {"experiment_id": experiment_id, "started_at": "1014_120000_charts", "run_tag": "旧路由",
                "completion_status": "completed", "parameters": {"RUN_TAG": "旧路由"}}
    if experiment_id == "mx-y-optimal-control-rf-frequency-response":
        return {"experiment_id": experiment_id, "parameters": {}, "raw_format_version": 1}
    if experiment_id.startswith("noise-spectrum-xy") or experiment_id == "static-sensitivity":
        return {"experiment_id": experiment_id, "parameters": {"RUN_TAG": "旧路由"}}
    # RF 灵敏度新格式资格与真实采集记录一致；known_noise 使用自己的采集方式标识。
    method = "direct_aw_known_noise" if experiment_id.endswith("known-noise") else "direct_aw_x"
    return {
        "experiment_id": experiment_id, "schema_version": 2, "execution_mode": "typed_workflow",
        "acquisition_method": method, "parameters": {"RUN_TAG": "旧路由"},
        "completion_status": "completed", "phase_calibration_status": "completed",
        "xy_phase_calibration": {"converged": True},
    }


@pytest.mark.parametrize(
    "experiment_id, data_type",
    LEGACY_CHART_EXPERIMENTS,
    ids=[experiment_id for experiment_id, _ in LEGACY_CHART_EXPERIMENTS],
)
def test_legacy_route_summary_reads_charts_and_exports_static_files(
    tmp_path, monkeypatch, experiment_id, data_type,
):
    from . import main

    monkeypatch.setattr(main, "ROOT", tmp_path)
    run = tmp_path / "data" / data_type / "1014_120000_charts"
    run.mkdir(parents=True)
    (run / "experiment_config.yaml").write_text(
        yaml.safe_dump(legacy_run_config(experiment_id), allow_unicode=True), encoding="utf-8")
    client = TestClient(main.app)
    try:
        prefix = f"/api/experiments/{experiment_id}"
        empty = client.get(f"{prefix}/runs/{run.name}/summary")
        assert empty.status_code == 200, empty.text
        assert empty.json()["charts"] == {}

        save_chart(run, "response")
        save_chart(run, "preview")
        (run / "results" / "response.png").write_bytes(b"png-result")
        (run / "results" / "response.pdf").write_bytes(b"pdf-result")
        summary = client.get(f"{prefix}/runs/{run.name}/summary")
        assert summary.status_code == 200, summary.text
        charts = summary.json()["charts"]
        assert charts["response"] == {
            "chart_id": "response",
            "title": "response 标题",
            "option": {"xAxis": {"type": "category", "data": ["A", "B"]},
                       "series": [{"type": "line", "data": [1, 2]}]},
            "static_name": "response.png",
            "has_png": True,
            "has_pdf": True,
        }
        assert charts["preview"]["has_png"] is False and charts["preview"]["has_pdf"] is False

        png = client.get(f"{prefix}/runs/{run.name}/charts/response/export?format=png")
        assert png.status_code == 200, png.text
        assert png.content == b"png-result"
        assert png.headers["content-type"].startswith("image/png")
        pdf = client.get(f"{prefix}/runs/{run.name}/charts/response/export?format=pdf")
        assert pdf.status_code == 200, pdf.text
        assert pdf.content == b"pdf-result"

        # 缺静态图、无交互描述文件、非法 chart_id 与不存在的运行都返回 404。
        assert client.get(f"{prefix}/runs/{run.name}/charts/preview/export?format=png").status_code == 404
        assert client.get(f"{prefix}/runs/{run.name}/charts/missing/export?format=png").status_code == 404
        assert client.get(f"{prefix}/runs/{run.name}/charts/bad.id/export?format=png").status_code == 404
        assert client.get(f"{prefix}/runs/missing/charts/response/export?format=png").status_code == 404
        assert client.get(f"{prefix}/runs/{run.name}/charts/response/export").status_code == 422
    finally:
        client.close()
