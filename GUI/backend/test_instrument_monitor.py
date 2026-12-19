"""仪器监控接口：假任务 + 子进程同格式的增量，只读真实设备库/映射做标签解析，不连仪器。"""

from __future__ import annotations

import logging
from time import monotonic, sleep

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lab_workflows.common import ProgressEvent
from lab_workflows.instrument_config import MAPPING_KEY_ALIASES, load_device_definitions, public_physical_mappings
from lab_workflows.instrument_monitor import STAGE
from lab_workflows.test_lockin_output_control import DEMOD0, X_ON_DG, Y_ON_MFLI, write_root

from test_support import scaled_timeout

from . import jobs as jobs_module, main
from .instrument_monitor import InstrumentSnapshot, build_view, create_router
from .job_ledger import JobLedger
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


# ---------------------------------------------------------------- 最近值存盘


class Gui:
    """一次 GUI 进程：同一台账目录、可切换的当前装置。"""

    def __init__(self, root, setup="setup-a"):
        self.root, self.setup = root, setup
        self.jobs = JobManager(ledger=JobLedger(root / "tmp" / "gui_jobs" / "jobs.sqlite3"), setup_resolver=lambda: self.setup)
        app = FastAPI()
        app.include_router(create_router(self.jobs, lambda: root))
        self.client = TestClient(app)

    @property
    def directory(self):
        return self.root / "tmp" / "gui_jobs" / "instrument_snapshots"

    def run(self, runner, *, kind="experiment:fake", hardware=True):
        job = self.jobs.create(kind, runner, hardware_required=hardware)
        deadline = monotonic() + scaled_timeout(10.0)
        while monotonic() < deadline:
            # 工作线程退出后存盘才算完成，终态早于存盘。
            with self.jobs.jobs_lock:
                self.jobs._prune_workers_locked()
                if not self.jobs._workers:
                    return job
            sleep(0.01)
        raise AssertionError("任务未在限定时间内结束")

    def report(self, value, **kwargs):
        return self.run(lambda job: self.jobs.event(job, state_event(
            [entry("USB0::A", "amplitude", value, channel=1)], final=True)), **kwargs)

    def view(self):
        return self.client.get("/api/instrument-monitor").json()


def shown(view):
    return [item["set"]["value"] for device in view["devices"] for item in device["entries"]]


def test_snapshot_is_restored_after_restart_until_new_report(tmp_path):
    gui = Gui(tmp_path)
    job = gui.report(0.2)
    live = gui.view()
    assert live["restored"] is False and shown(live) == [0.2]
    assert [path.name for path in gui.directory.iterdir()] == ["setup-a.json"]

    restarted = Gui(tmp_path)
    view = restarted.view()
    assert view["restored"] is True and shown(view) == [0.2]
    assert view["job"] == live["job"] and view["job"]["id"] == job.id and view["job"]["status"] == "completed"
    assert view["updated_at"] == live["updated_at"] and view["final"] is True

    # 没有仪器上报的任务（离线分析）不覆盖存盘记录。
    restarted.run(lambda job: None, kind="analysis", hardware=False)
    assert restarted.view()["restored"] is True
    restarted.report(0.5)
    view = restarted.view()
    assert view["restored"] is False and shown(view) == [0.5]
    assert shown(Gui(tmp_path).view()) == [0.5]


def test_failed_job_is_saved_after_terminal_state_and_hardware_release(tmp_path, monkeypatch):
    gui = Gui(tmp_path)
    seen = []
    original = jobs_module.save_snapshot

    def record(directory, job):
        seen.append((job.status, gui.jobs.hardware_lock.locked()))
        original(directory, job)

    monkeypatch.setattr(jobs_module, "save_snapshot", record)

    def runner(job):
        gui.jobs.event(job, state_event([entry("USB0::A", "output", True, channel=1)]))
        assert not gui.directory.exists()  # 运行中不写盘
        raise RuntimeError("采集失败")

    gui.run(runner)
    assert seen == [("failed", False)]
    view = Gui(tmp_path).view()
    assert view["job"]["status"] == "failed" and shown(view) == [True]


def test_snapshots_are_kept_per_setup(tmp_path):
    gui = Gui(tmp_path)
    gui.report(0.1)
    gui.setup = "setup-b"
    gui.report(0.9)
    assert sorted(path.name for path in gui.directory.iterdir()) == ["setup-a.json", "setup-b.json"]
    assert shown(Gui(tmp_path, "setup-a").view()) == [0.1]
    assert shown(Gui(tmp_path, "setup-b").view()) == [0.9]
    empty = Gui(tmp_path, "setup-c").view()
    assert empty["restored"] is False and empty["job"] is None and empty["devices"] == []


@pytest.mark.parametrize("content", [
    b"", b"{", b"\xff\xfe", b"[]", b"null", b'{"job": {}, "snapshot": {}}', b'{"job": null, "snapshot": null}',
    b'{"job": {"id": "a", "kind": "k", "status": "completed", "stage": "", "setup_id": null, "started_at": null,'
    b' "finished_at": null}, "snapshot": {"entries": [], "updated_at": "x"}}',
])
def test_damaged_snapshot_counts_as_no_record_and_logs_once(tmp_path, caplog, content):
    gui = Gui(tmp_path)
    gui.directory.mkdir(parents=True)
    (gui.directory / "setup-a.json").write_bytes(content)
    with caplog.at_level(logging.WARNING):
        views = [gui.view() for _ in range(3)]
    assert all(view["restored"] is False and view["job"] is None and view["devices"] == [] for view in views)
    assert len([record for record in caplog.records if "按没有记录处理" in record.message]) == 1
    gui.report(0.3)
    assert shown(Gui(tmp_path).view()) == [0.3]


def test_save_failure_is_logged_and_keeps_terminal_state(tmp_path, monkeypatch, caplog):
    def fail(*_args):
        raise OSError("磁盘已满")

    monkeypatch.setattr(jobs_module, "save_snapshot", fail)
    gui = Gui(tmp_path)
    with caplog.at_level(logging.WARNING):
        job = gui.report(0.2)
    assert job.status == "completed" and any("存盘失败" in record.message for record in caplog.records)
    assert gui.view()["restored"] is False


def test_manager_without_ledger_neither_saves_nor_restores(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    manager = JobManager()
    job = Job(id="j", kind="k", status="completed")
    manager.event(job, state_event([entry("A", "q", 1)]))
    manager._save_instrument_snapshot(job)
    assert manager.restored_instrument_source() == (None, None) and list(tmp_path.iterdir()) == []
