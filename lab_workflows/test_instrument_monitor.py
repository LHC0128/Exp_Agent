"""仪器状态汇总回归：假驱动 + 注入时钟/上报函数，不访问硬件。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from test_support import scaled_timeout
from hardware_gate import journal
from hardware_gate.journal import journaled
from lab_workflows import instrument_monitor
from lab_workflows.experiment_runtime import PROGRESS_PREFIX, PROGRESS_PROTOCOL_ENV
from lab_workflows.instrument_monitor import MONITOR_ENV, STAGE, InstrumentMonitor
from lab_workflows.steps.acquisition_window import acquisition_window
from lab_workflows.steps.safety_shutdown import ShutdownAction, run_safety_shutdown

ROOT = Path(__file__).resolve().parents[1]


@journaled
class FakeGenerator:
    def __init__(self, resource_string="USB0::GEN::INSTR"):
        self.resource_string = resource_string

    def set_amplitude(self, amplitude, channel=None):
        pass

    def get_amplitude(self, channel=None):
        return 0.25

    def set_output(self, state, channel=None):
        pass

    def apply_wave(self, shape, channel=None, frequency=1.0, amplitude=0.1):
        pass

    def reset(self):
        pass


@journaled
class FakeLockin:
    def __init__(self):
        self.host = "127.0.0.1"
        self.device_id = "dev1"

    def set_double(self, path, value):
        pass

    def get_double(self, path):
        return 1.5


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


@pytest.fixture
def harness():
    payloads: list[dict] = []
    clock = Clock()
    monitor = instrument_monitor.install(InstrumentMonitor(payloads.append, clock=clock))
    try:
        yield monitor, payloads, clock
    finally:
        instrument_monitor.uninstall()


def entries(payloads):
    return [item for payload in payloads for item in payload["entries"]]


def test_set_and_read_pair_by_quantity_and_channel(harness):
    monitor, payloads, _ = harness
    gen = FakeGenerator()
    gen.set_amplitude(0.12, channel=1)
    gen.get_amplitude(channel=1)
    gen.set_amplitude(0.3, channel=2)
    monitor.flush()
    state = {(item["channel"], item["quantity"]): item for item in monitor.snapshot()["entries"]}
    one = state[(1, "amplitude")]
    assert one["set"]["value"] == 0.12 and one["read"]["value"] == 0.25
    assert one["set"]["phase"] == "run" and one["resource"] == "USB0::GEN::INSTR"
    assert state[(2, "amplitude")]["set"]["value"] == 0.3


def test_lockin_path_is_the_quantity_and_device_id_is_kept(harness):
    monitor, _, _ = harness
    lockin = FakeLockin()
    lockin.set_double("/dev1/demods/0/rate", 1000.0)
    lockin.get_double("/dev1/demods/0/rate")
    (item,) = monitor.snapshot()["entries"]
    assert (item["quantity"], item["device_id"], item["resource"]) == (
        "/dev1/demods/0/rate", "dev1", "127.0.0.1")
    assert item["set"]["value"] == 1000.0 and item["read"]["value"] == 1.5


def test_actions_keep_method_name_and_multi_args_become_dict(harness):
    monitor, _, _ = harness
    gen = FakeGenerator()
    gen.apply_wave("SIN", channel=1, frequency=1e3, amplitude=0.2)
    gen.reset()
    state = {item["quantity"]: item for item in monitor.snapshot()["entries"]}
    assert state["apply_wave"]["set"]["value"] == {"shape": "SIN", "frequency": 1e3, "amplitude": 0.2}
    assert state["reset"]["set"]["value"] is None


def test_throttle_sends_deltas_at_most_once_per_interval(harness):
    _, payloads, clock = harness
    gen = FakeGenerator()
    gen.set_amplitude(0.1, channel=1)  # 首条立即上报
    assert len(payloads) == 1
    gen.set_amplitude(0.2, channel=1)
    gen.set_output(True, channel=1)
    assert len(payloads) == 1
    clock.now += 1.0
    instrument_monitor.pump()
    assert len(payloads) == 2
    latest = {item["quantity"]: item["set"]["value"] for item in payloads[1]["entries"]}
    assert latest == {"amplitude": 0.2, "output": True}
    assert [c["value"] for c in payloads[1]["changes"]] == [0.2, True]
    clock.now += 5.0
    instrument_monitor.pump()
    assert len(payloads) == 2  # 没有新内容不上报


def test_deferred_window_holds_reports_until_exit(harness):
    _, payloads, clock = harness
    gen = FakeGenerator()
    toggles = []

    def set_enabled(value):
        toggles.append(value)
        gen.set_output(value, channel=9)

    clock.now += 10
    with acquisition_window(set_enabled, lambda _s: None, 0.0):
        sent = len(payloads)
        assert payloads[-1]["entries"][-1]["set"]["value"] is False  # 进入窗口前已发出温控关闭
        clock.now += 10
        gen.set_amplitude(0.5, channel=1)
        instrument_monitor.pump()
        assert len(payloads) == sent
    assert toggles == [False, True]
    clock.now += 10
    instrument_monitor.pump()
    quantities = {item["quantity"] for item in entries(payloads[sent:])}
    assert {"amplitude", "output"} <= quantities


def test_shutdown_phase_tags_records_and_restores_phase(harness):
    monitor, payloads, _ = harness
    gen = FakeGenerator()
    report = run_safety_shutdown(extra_actions=(
        ShutdownAction("关闭输出失败", lambda: gen.set_output(False, channel=1)),))
    assert report.action_errors == ()
    shutdown = [p for p in payloads if p["phase"] == "shutdown"]
    assert shutdown and shutdown[-1]["entries"][0]["set"]["phase"] == "shutdown"
    assert monitor.snapshot()["phase"] == "run"


def test_shutdown_failure_is_not_masked_by_monitor(harness):
    def boom():
        raise RuntimeError("关不掉")

    report = run_safety_shutdown(extra_actions=(ShutdownAction("关闭失败", boom),))
    assert len(report.action_errors) == 1


def test_report_value_and_emit_failure_do_not_raise():
    def broken(_payload):
        raise OSError("管道已关闭")

    monitor = instrument_monitor.install(InstrumentMonitor(broken))
    try:
        instrument_monitor.report_value("k0", 52.3, "1/s", label="K0")
        FakeGenerator().set_amplitude(0.1)
        assert monitor.emit_failures >= 1
        assert monitor.snapshot()["values"][0]["value"] == 52.3
    finally:
        instrument_monitor.uninstall()


def test_module_api_is_noop_without_monitor():
    assert instrument_monitor.current() is None
    assert journal.set_sink(None) is None
    instrument_monitor.report_value("x", 1)
    instrument_monitor.pump()
    instrument_monitor.flush()
    with instrument_monitor.phase("shutdown"), instrument_monitor.deferred():
        FakeGenerator().set_amplitude(0.1)


def test_install_from_environment_requires_both_flags(monkeypatch):
    monkeypatch.delenv(MONITOR_ENV, raising=False)
    monkeypatch.setenv(PROGRESS_PROTOCOL_ENV, "jsonl")
    assert instrument_monitor.install_from_environment() is None
    monkeypatch.setenv(MONITOR_ENV, "1")
    monkeypatch.delenv(PROGRESS_PROTOCOL_ENV)
    assert instrument_monitor.install_from_environment() is None
    monkeypatch.setenv(PROGRESS_PROTOCOL_ENV, "jsonl")
    try:
        monitor = instrument_monitor.install_from_environment()
        assert monitor is not None and instrument_monitor.install_from_environment() is monitor
    finally:
        instrument_monitor.uninstall()


def test_subprocess_emits_protocol_lines_and_final_flush(tmp_path):
    script = tmp_path / "child.py"
    script.write_text(textwrap.dedent("""
        from hardware_gate.journal import journaled
        from lab_workflows import instrument_monitor

        @journaled
        class Gen:
            resource_string = "USB0::CHILD::INSTR"
            def set_amplitude(self, amplitude, channel=None):
                pass

        instrument_monitor.install_from_environment()
        Gen().set_amplitude(0.1, channel=1)
        Gen().set_amplitude(0.2, channel=1)
        print("普通日志")
    """), encoding="utf-8")
    env = {**os.environ, MONITOR_ENV: "1", PROGRESS_PROTOCOL_ENV: "jsonl", "PYTHONIOENCODING": "utf-8"}
    out = subprocess.run([sys.executable, str(script)], cwd=ROOT, env=env, capture_output=True,
                         text=True, encoding="utf-8", timeout=scaled_timeout(30), check=True).stdout.splitlines()
    events = [json.loads(line[len(PROGRESS_PREFIX):]) for line in out if line.startswith(PROGRESS_PREFIX)]
    assert "普通日志" in out
    assert all(event["stage"] == STAGE for event in events)
    states = [event["data"][STAGE] for event in events]
    assert states[-1]["final"] is True
    assert states[-1]["entries"][0]["set"]["value"] == 0.2


@pytest.mark.parametrize("with_progress", [False, True])
def test_typed_launcher_enables_monitor_only_with_gui_callback(tmp_path, monkeypatch, with_progress):
    from io import StringIO
    from types import SimpleNamespace
    from unittest.mock import Mock

    from lab_workflows.experiment_params import ExperimentParams
    from lab_workflows.experiments import typed

    monkeypatch.setenv(MONITOR_ENV, "1")  # 父进程环境里的旧值不得泄漏到命令行运行
    adapter = typed.TypedWorkflowAdapter("example", "Example", ExperimentParams, __name__, __name__)
    adapter.root = tmp_path
    process = SimpleNamespace(stdout=StringIO(), poll=lambda: 0, wait=Mock(return_value=0))
    launch = Mock(return_value=process)
    monkeypatch.setattr(typed.subprocess, "Popen", launch)
    adapter._execute(adapter.acquisition_module, progress=(lambda _e: None) if with_progress else None)
    environment = launch.call_args.kwargs["env"]
    assert environment.get(MONITOR_ENV) == ("1" if with_progress else None)
