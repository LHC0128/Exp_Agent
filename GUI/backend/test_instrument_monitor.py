"""仪器监控接口：假任务 + 子进程同格式的增量，只读真实设备库/映射做标签解析，不连仪器。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from lab_workflows.common import ProgressEvent
from lab_workflows.instrument_config import MAPPING_KEY_ALIASES, load_device_definitions, public_physical_mappings
from lab_workflows.instrument_monitor import STAGE
from lab_workflows.test_lockin_output_control import DEMOD0, X_ON_DG, Y_ON_MFLI, write_root

from . import main
from .instrument_monitor import InstrumentSnapshot, build_view
from .jobs import Job, JobManager


def state_event(entries=(), *, phase="run", changes=(), values=(), final=False):
    return ProgressEvent(STAGE, "", None, "info", {STAGE: {
        "phase": phase, "final": final, "entries": list(entries), "values": list(values),
        "changes": list(changes), "changes_dropped": 0, "journal_dropped": 0,
    }})


def entry(resource, quantity, value, *, channel=None, device_id=None, device_type="DG4000Instrument",
          read=None, phase="run"):
    return {"device_type": device_type, "resource": resource, "device_id": device_id,
            "channel": channel, "quantity": quantity,
            "set": {"value": value, "method": f"set_{quantity}", "timestamp": 1.0, "phase": phase},
            "read": None if read is None else {"value": read, "method": f"get_{quantity}", "timestamp": 2.0}}


def test_state_events_bypass_job_log_and_progress():
    manager = JobManager()
    job = Job(id="j1", kind="experiment:x", status="running", stage="scan", message="第 3 点")
    manager.event(job, state_event([entry("USB0::A", "amplitude", 0.1, channel=1)]))
    manager.event(job, state_event([entry("USB0::A", "amplitude", 0.2, channel=1, read=0.19)]))
    assert job.events == [] and (job.stage, job.message) == ("scan", "第 3 点")
    (item,) = job.instrument.public()["entries"]
    assert item["set"]["value"] == 0.2 and item["read"]["value"] == 0.19


def test_merge_skips_malformed_items_and_bounds_changes():
    snapshot = InstrumentSnapshot()
    snapshot.merge(None)
    snapshot.merge({"entries": [None, {"quantity": 3}, {"resource": "x"}], "values": [{"key": 1}]})
    assert snapshot.public()["entries"] == [] and snapshot.public()["values"] == []
    change = {"quantity": "output", "value": True, "resource": "USB0::A"}
    snapshot.merge({"changes": [change] * 400, "changes_dropped": 7, "journal_dropped": 2})
    snapshot.merge({"changes_dropped": 3, "journal_dropped": 2, "final": True})
    public = snapshot.public()
    assert len(public["changes"]) == 300
    assert (public["changes_dropped"], public["journal_dropped"], public["final"]) == (10, 2, True)


def test_source_prefers_running_job_then_latest_recorded():
    manager = JobManager()
    old = Job(id="old", kind="k", status="completed")
    live = Job(id="live", kind="k", status="running")
    newest = Job(id="newest", kind="k", status="failed")
    for job in (old, live, newest):
        manager.jobs[job.id] = job
    assert manager.instrument_source() == (None, None)
    manager.event(old, state_event([entry("A", "q", 1)]))
    manager.event(newest, state_event([entry("B", "q", 1)]))
    assert manager.instrument_source()[0] is newest
    manager.event(live, state_event([entry("C", "q", 1)]))
    assert manager.instrument_source()[0] is live


@pytest.fixture
def api_job():
    job = Job(id="monitor-test", kind="experiment:fake", status="running")
    main.manager.jobs[job.id] = job
    try:
        yield job
    finally:
        main.manager.jobs.pop(job.id, None)


def _mapped(kind):
    """从当前映射里挑一个指定端点类型的物理量，返回 (mapping_key, 配置, 设备)。"""
    devices = load_device_definitions(main.ROOT)
    for key, config in public_physical_mappings(main.ROOT)["mapping"].items():
        endpoint = config.get("endpoint") or {}
        device = devices.get(str(config.get("device_id", "")))
        if key not in MAPPING_KEY_ALIASES and endpoint.get("kind") == kind and device is not None:
            return key, config, device
    pytest.skip(f"当前映射没有 {kind} 端点")


def test_api_resolves_device_labels_and_mapping_keys(api_job):
    gen_key, gen_config, gen_device = _mapped("channel")
    lock_key, lock_config, lock_device = _mapped("demod")
    channel = gen_config["endpoint"]["index"]
    demod = lock_config["endpoint"]["index"]
    lockin_id = lock_device.connection["device_id"]
    main.manager.event(api_job, state_event([
        entry(gen_device.resource, "amplitude", 0.12, channel=channel, read=0.12),
        entry(lock_device.connection.get("host", ""), f"/{lockin_id}/demods/{demod}/rate", 1000.0,
              device_id=lockin_id, device_type="MFLIInstrument"),
        entry("USB0::UNKNOWN::INSTR", "output", True, channel=1),
    ], changes=[{"timestamp": 1.0, "device_type": "DG4000Instrument", "resource": gen_device.resource,
                 "channel": channel, "quantity": "amplitude", "value": 0.12, "phase": "run"}],
       values=[{"key": "k0", "value": 52.1, "unit": "1/s", "label": "K0", "timestamp": 3.0}]))
    body = TestClient(main.app).get("/api/instrument-monitor").json()
    assert body["job"]["id"] == "monitor-test" and body["mapping_error"] is None
    devices = {device["key"]: device for device in body["devices"]}
    gen = devices[gen_device.device_id]
    assert gen["known"] and gen["label"] == gen_device.label
    assert {m["key"] for m in gen["entries"][0]["mappings"]} >= {gen_key}
    lock = devices[lock_device.device_id]
    assert [m["key"] for m in lock["entries"][0]["mappings"]] == [lock_key]
    unknown = next(device for device in body["devices"] if not device["known"])
    assert unknown["resource"] == "USB0::UNKNOWN::INSTR" and unknown["entries"][0]["mappings"] == []
    assert body["changes"][0]["device_label"] == gen_device.label
    assert body["values"][0]["value"] == 52.1


def test_api_is_available_while_hardware_lock_is_held(api_job):
    main.manager.event(api_job, state_event([entry("USB0::A", "output", True, channel=1)]))
    with main.manager.hardware_lock:
        response = TestClient(main.app).get("/api/instrument-monitor")
    assert response.status_code == 200 and response.json()["devices"]


def test_signal_output_nodes_label_y_and_alias_is_merged(tmp_path):
    """Y 在 MFLI Signal Output 上：sigouts 节点标为 Y，旧映射里的 rf_coil 别名不单列。"""
    rf_coil = dict(Y_ON_MFLI, label="RF 线圈 (Y方向)")
    write_root(tmp_path, {"X_magnetic_field": X_ON_DG, "Y_magnetic_field": Y_ON_MFLI, "rf_coil": rf_coil,
                          "lockin_demod0": DEMOD0},
               constraints={"shared_channel_groups": {"y_field_rf": ["Y_magnetic_field", "rf_coil"]}})
    snapshot = InstrumentSnapshot()
    snapshot.merge({"entries": [
        entry("192.0.2.163", "/dev32501/sigouts/0/on", 1, device_id="dev32501", device_type="MFLIInstrument"),
        entry("192.0.2.163", "/dev32501/sigouts/0/offset", 0.2, device_id="dev32501", device_type="MFLIInstrument"),
        entry("192.0.2.163", "/dev32501/demods/0/rate", 1000.0, device_id="dev32501", device_type="MFLIInstrument"),
    ]})
    view = build_view(None, snapshot.public(), tmp_path)
    assert view["mapping_error"] is None
    (device,) = view["devices"]
    assert device["key"] == "mfli_lab"
    assert sorted(m["key"] for m in device["mappings"]) == ["Y_magnetic_field", "lockin_demod0"]
    labels = {item["quantity"]: [m["key"] for m in item["mappings"]] for item in device["entries"]}
    assert labels == {"/dev32501/sigouts/0/on": ["Y_magnetic_field"],
                      "/dev32501/sigouts/0/offset": ["Y_magnetic_field"],
                      "/dev32501/demods/0/rate": ["lockin_demod0"]}
