"""横向静态场补平的假仪器回归：参数、网格写盘顺序、取消保留与复平面零点回收。

所有用例只用假仪器与临时目录，不连接任何硬件。
"""
from __future__ import annotations

import csv
import json
import math
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import yaml

from ... import common
from ...steps.field_drive import MfliOutputDrive
from ..z_chain_common.drive_fixtures import y_on_lockin_file
from . import acquisition, analysis_steps, models, preparation, run_format, stages

ACQUISITION_CASES = {
    "bperp-null": {
        "mode": "grouped",
        "cases": {
            "order": ["AcquisitionTest::test_grid_writes_after_temperature_restore"],
            "slow_disk": ["AcquisitionTest::test_grid_writes_after_temperature_restore"],
            "group_change": ["AcquisitionTest::test_grid_writes_after_temperature_restore"],
            "last_group": ["AcquisitionTest::test_grid_writes_after_temperature_restore"],
            "cancel": ["AcquisitionTest::test_cancel_keeps_completed_points"],
            "acquire_failure": ["AcquisitionTest::test_bad_point_data_retried_in_place",
                                "AcquisitionTest::test_bad_point_data_exhausted_keeps_completed_points",
                                "PointReadTest::test_nonfinite_samples_raise_point_data_error"],
        },
        "sources": ["lab_workflows/experiment_modules/bperp_null/acquisition.py",
                    "lab_workflows/experiment_modules/bperp_null/preparation.py",
                    "lab_workflows/experiment_modules/bperp_null/workflow.py"],
    },
}
REGRESSION_CASES = {
    "bperp-null": {
        "analysis": {
            "sources": ["lab_workflows/experiment_modules/bperp_null/analysis_steps.py"],
            "tests": ["AnalysisTest::test_plane_fit_recovers_null",
                      "AnalysisTest::test_next_run_yaml_written"],
        },
        "parameters": {
            "sources": ["lab_workflows/experiment_modules/bperp_null/models.py",
                        "params/experiments/bperp-null.yaml"],
            "tests": ["ParamsTest::test_grid_from_start_stop_step",
                      "ParamsTest::test_width_over_half_period_rejected",
                      "ParamsTest::test_empty_grid_rejected"],
        },
    },
}


class FakeSignals:
    def __init__(self):
        self.events = []

    def set_output(self, state, channel=None):
        self.events.append(("output", channel, state))

    def setup_dc(self, value, channel=None):
        self.events.append(("dc", channel, value))


class FakeDirectory:
    def __init__(self, root):
        self.root = Path(root)
        self.raw = self.root / "raw"
        self.results = self.root / "results"
        self.updates = []

    def update_config(self, **kwargs):
        self.updates.append(dict(kwargs))


def _ctx(tmp):
    params = models.BperpNullParams(x_scan_start_mv=-20, x_scan_stop_mv=20, x_scan_step_mv=20,
                                    y_scan_start_mv=-20, y_scan_stop_mv=20, y_scan_step_mv=20,
                                    n_repeat=2, temp_group_size=2)
    signals = FakeSignals()
    return SimpleNamespace(params=params, directory=FakeDirectory(tmp), root=common.find_project_root(),
                           devices={"signals": signals, "hf2": SimpleNamespace(device_id="dev_fake"), "channels": {"z": 1, "x": 2, "y": 3, "trigger": 4, "temp": 5}},
                           state={"actual_rates": {"demod0_Sa_s": 10000.0}, "data_files": []}, outputs={}, mapping={})


class AcquisitionTest(unittest.TestCase):
    def _run(self, tmp, fail_at=None, bad_reads=()):
        ctx = _ctx(tmp)
        calls = {"reads": 0}

        def fake_acquire(_ctx, _config, _rate):
            calls["reads"] += 1
            if fail_at is not None and calls["reads"] == fail_at:
                raise RuntimeError("模拟采集失败")
            if calls["reads"] in bad_reads:
                ctx.devices["signals"].events.append(("bad_read", calls["reads"]))
                raise acquisition.PointDataError("MFLI 解调信号 (0, 'x') 含非有限值")
            return {"x0": 0.001, "y0": 0.0, "x0_sem": 1e-5, "y0_sem": 1e-5,
                    "x1": 0.002, "y1": 0.001, "x1_sem": 2e-5, "y1_sem": 2e-5}

        def fake_temp(signals, enabled, channel=None):
            ctx.devices["signals"].events.append(("temp", enabled))

        with patch.object(acquisition, "_acquire_point", fake_acquire), \
             patch.object(acquisition, "set_temperature_switch", fake_temp), \
             patch.object(acquisition, "configure_fixed_dc_field", lambda *args: args[-1]), \
             patch.object(acquisition.preparation, "arm_pulse", lambda _ctx: None), \
             patch.object(acquisition.preparation, "sleep", lambda _s: None):
            acquisition.measure_grid(ctx)
        return ctx, calls

    def test_grid_writes_after_temperature_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx, calls = self._run(Path(tmp))
            rows = list(csv.DictReader((Path(tmp) / "raw" / "bias_grid.csv").open(encoding="utf-8")))
            self.assertEqual(len(rows), 9 * 2)
            self.assertEqual(calls["reads"], 18)
            # 最后一次读数前温控必须已恢复，文件在恢复后落盘。
            self.assertEqual(ctx.devices["signals"].events[-1], ("temp", True))
            self.assertEqual(ctx.state["scan_reads_completed"], 18)

    def test_cancel_keeps_completed_points(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(RuntimeError):
                self._run(Path(tmp), fail_at=3)
            rows = list(csv.DictReader((Path(tmp) / "raw" / "bias_grid.csv").open(encoding="utf-8")))
            self.assertGreaterEqual(len(rows), 2)
            self.assertLess(len(rows), 18)


    def test_bad_point_data_retried_in_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx, calls = self._run(Path(tmp), bad_reads={3, 4})
            rows = list(csv.DictReader((Path(tmp) / "raw" / "bias_grid.csv").open(encoding="utf-8")))
            self.assertEqual(len(rows), 18)
            self.assertEqual(calls["reads"], 20)
            self.assertEqual(ctx.state["scan_point_retries"], 2)
            self.assertEqual(len(ctx.state["scan_point_retry_reasons"]), 2)
            # 重采发生在同一关温控窗口内：坏读数与重采之间没有温控切换，也不改偏置。
            events = ctx.devices["signals"].events
            first_bad = events.index(("bad_read", 3))
            self.assertNotIn(("temp", True), events[first_bad:first_bad + 2])
            self.assertEqual(events[-1], ("temp", True))

    def test_bad_point_data_exhausted_keeps_completed_points(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = {3 + i for i in range(acquisition.POINT_RETRIES + 1)}
            with self.assertRaises(acquisition.PointDataError):
                self._run(Path(tmp), bad_reads=bad)
            rows = list(csv.DictReader((Path(tmp) / "raw" / "bias_grid.csv").open(encoding="utf-8")))
            self.assertEqual(len(rows), 2)


class PointReadTest(unittest.TestCase):
    def test_nonfinite_samples_raise_point_data_error(self):
        ctx = _ctx(tempfile.gettempdir())
        values = np.ones(16)
        values[5] = np.nan

        class FakeCollector:
            def __init__(self, _mfli):
                pass

            def configure(self, _config):
                pass

            def subscribe(self, _paths, _demod):
                pass

            def execute(self):
                pass

            def wait(self, *_args, **_kwargs):
                pass

            def read(self):
                return {f"/dev_fake/demods/{d}/sample.{c}": [{"value": values if (d, c) == (0, "x") else np.ones(16)}]
                        for d in (0, 1) for c in ("x", "y")}

            def close(self, strict=True):
                pass

        with patch.object(acquisition, "DAQCollector", FakeCollector):
            with self.assertRaises(acquisition.PointDataError):
                acquisition._acquire_point(ctx, None, 10000.0)


class WriteRetryTest(unittest.TestCase):
    def setUp(self):
        self.sleeps = []
        patcher = patch.object(acquisition.preparation, "sleep", self.sleeps.append)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_transient_failure_retries_then_returns(self):
        calls = []
        def action():
            calls.append(1)
            if len(calls) < 3:
                raise OSError("VISA 写超时")
            return "ok"
        self.assertEqual(acquisition._write_retry(action), "ok")
        self.assertEqual(len(calls), 3)
        self.assertEqual(self.sleeps, [0.2, 0.2])

    def test_exhausted_retries_raise_last_original_error(self):
        errors = [OSError("第 1 次"), OSError("第 2 次"), OSError("第 3 次")]
        def action():
            raise errors.pop(0)
        with self.assertRaises(OSError) as caught:
            acquisition._write_retry(action)
        self.assertEqual(str(caught.exception), "第 3 次")
        self.assertEqual(self.sleeps, [0.2, 0.2])

    def test_non_positive_attempts_rejected_without_calling_action(self):
        calls = []
        with self.assertRaisesRegex(ValueError, "attempts 必须为正整数"):
            acquisition._write_retry(lambda: calls.append(1), attempts=0)
        self.assertEqual(calls, [])


class AnalysisTest(unittest.TestCase):
    def _make_run(self, tmp, null=(-12.0, 5.0), bias=(0.0, 0.0), noise=0.0):
        root = Path(tmp)
        (root / "raw").mkdir(parents=True)
        params = models.BperpNullParams(x_scan_start_mv=-40, x_scan_stop_mv=40, x_scan_step_mv=10,
                                        y_scan_start_mv=-40, y_scan_stop_mv=40, y_scan_step_mv=10,
                                        n_repeat=3, x_bias_mv=bias[0] * 1000.0, y_bias_mv=bias[1] * 1000.0)
        config = dict(experiment_id=run_format.EXPERIMENT_ID, data_type=run_format.DATA_TYPE,
                      raw_format_version=run_format.RAW_FORMAT_VERSION, completion_status="completed",
                      schema_version=1, parameters=params.to_external())
        (root / "experiment_config.yaml").write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
        rng = np.random.default_rng(3)
        # 模型零点在 null（mV），斜率复数为 (b, c)。
        b, c = 2e-3 + 1e-3j, -1e-3 + 0.5e-3j
        with (root / "raw" / "bias_grid.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(run_format.GRID_FIELDS))
            writer.writeheader()
            for x in params.x_offsets_mv():
                for y in params.y_offsets_mv():
                    value2 = b * (x - null[0]) + c * (y - null[1])
                    value1 = 0.5 * value2 + 0.02
                    for repeat in range(params.n_repeat):
                        noise2 = noise * (rng.standard_normal() + 1j * rng.standard_normal())
                        v2, v1 = value2 + noise2, value1 + noise2 * 0.5
                        writer.writerow({"width_us": "6.6", "x_offset_mv": f"{x:g}", "y_offset_mv": f"{y:g}",
                                         "x_bias_v": f"{bias[0]}", "y_bias_v": f"{bias[1]}", "repeat": repeat,
                                         "x2_v": f"{v2.real:.9g}", "y2_v": f"{v2.imag:.9g}",
                                         "x1_v": f"{v1.real:.9g}", "y1_v": f"{v1.imag:.9g}",
                                         "temp_c": "40", "timestamp": "2026-11-18T12:00:00+08:00"})
        return root, params

    def test_plane_fit_recovers_null(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, params = self._make_run(tmp, noise=0.0)
            summary = analysis_steps.scan_report(root, params)
            offset = summary["c2"]["null"]["offset_mv"]
            self.assertAlmostEqual(offset[0], -12.0, places=6)
            self.assertAlmostEqual(offset[1], 5.0, places=6)
            self.assertTrue(summary["c2"]["signal_ok"])
            # 复平面与残差是单/双面板数据图，另有同源 chart；热图零点图只落静态图。
            for name in ("complex_plane", "residuals"):
                chart = json.loads((root / "results" / f"{name}.chart.json").read_text(encoding="utf-8"))
                self.assertEqual(chart["schema_version"], 1)
                self.assertEqual(chart["chart_id"], name)
                self.assertEqual(chart["static_name"], name + ".png")
                self.assertTrue((root / "results" / chart["static_name"]).is_file())
                self.assertTrue(chart["option"]["series"])
            for name in ("null_map", "null_map_1f", "component_maps"):
                self.assertFalse((root / "results" / f"{name}.chart.json").exists())

    def test_next_run_yaml_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, params = self._make_run(tmp, noise=1e-5)
            analysis_steps.scan_report(root, params)
            payload = yaml.safe_load((root / "results" / "next_run.yaml").read_text(encoding="utf-8"))
            self.assertIn("X_BIAS_MV", payload)
            self.assertGreater(payload["X_SCAN_STOP_MV"], 0)
            summary = json.loads((root / "results" / "null_summary.json").read_text(encoding="utf-8"))
            self.assertIn("c1", summary)


class ParamsTest(unittest.TestCase):
    def test_grid_from_start_stop_step(self):
        params = models.BperpNullParams()
        self.assertEqual(params.x_offsets_mv(), [-40.0, -20.0, 0.0, 20.0, 40.0])
        self.assertEqual(len(params.scan_voltages()), 25)

    def test_width_over_half_period_rejected(self):
        params = models.BperpNullParams(z_pulse_width_us=150.0)
        self.assertTrue(any("半个脉冲周期" in item for item in params.validate_model()))

    def test_empty_grid_rejected(self):
        params = models.BperpNullParams(x_scan_start_mv=10.0, x_scan_stop_mv=-10.0)
        self.assertTrue(any("X 扫描网格为空" in item for item in params.validate_model()))

    def test_schema_2_snapshot_drops_amplifier_keys_and_uses_direct_drive(self):
        """1200B 拆除后 v2 快照的功放设置删掉；Vpp = 2·I·(采样 + 阻尼 + 线圈 + DG 50 Ω)。"""
        legacy = {"AMPLIFIER_GAIN_DB": 20.0, "AMPLIFIER_INPUT_IMPEDANCE_OHM": 1e6,
                  "AMPLIFIER_OUTPUT_IMPEDANCE_OHM": 50.0, "AMPLIFIER_WRITE_SETTINGS": True,
                  "Z_PEAK_CURRENT_MA": 130.0}
        params = models.BperpNullParams.from_external(legacy, schema_version=2)
        self.assertNotIn("AMPLIFIER_GAIN_DB", params.to_external())
        self.assertAlmostEqual(params.loop_resistance_ohm, 72.0)
        self.assertAlmostEqual(params.pulse_vpp, 2 * 0.13 * 72.0)
        self.assertNotIn("coil_drive_amplifier", run_format.REQUIRED_MAPPING_KEYS)
        self.assertIs(run_format.initial_metadata(params)["predicted"]["z_drive_amplifier_enabled"], False)

    def test_peak_beyond_dg_high_z_rejected(self):
        """150 mA × 72 Ω × 2 = 21.6 Vpp，超过 DG 高阻档 20 Vpp。"""
        errors = models.BperpNullParams(z_peak_current_ma=150.0).validate_model()
        self.assertTrue(any("20 Vpp" in item for item in errors), errors)


class _RecordingSignals:
    """记录每次调用（方法名、参数、通道）的路由信号源替身。"""

    def __init__(self):
        self.events = []

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.events.append((name, args, kwargs.get("channel")))
        return call

    def iter_physical_routes(self):
        return []


class _NodeLockin:
    """按节点路径读写的基础版 MFLI 替身（无 MF-MD/MF-MOD，单解调器），未写节点读回 0。"""

    model, device_id = "MFLI", "dev32501"
    capabilities = {"model": "MFLI", "options": [], "demodulators": 1, "oscillators": 1}

    def __init__(self):
        self.values = {}

    def set_int(self, path, value):
        self.values[path] = int(value)

    def set_double(self, path, value):
        self.values[path] = float(value)

    def get_int(self, path):
        return int(self.values.get(path, 0))

    def get_double(self, path):
        return float(self.values.get(path, 0.0))

    def sync(self):
        pass


class YOnLockinTest(unittest.TestCase):
    """Y 接 MFLI Signal Output 1：直流偏置经驱动层写 offset，收尾关输出归零；补偿波形仍要求 DG。"""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        shutil.copytree(common.find_project_root() / "params", self.root / "params")
        # 本实验要两路解调器同时 DAQ：临时设备库把读出 MFLI 声明为带 MF-MD 的四解调器版本。
        mapping = yaml.safe_load((self.root / "params/mapping.yaml").read_text(encoding="utf-8"))
        library_id = mapping["mapping"]["lockin_demod0"]["device_id"]
        devices_path = self.root / "params/devices.yaml"
        devices = yaml.safe_load(devices_path.read_text(encoding="utf-8"))
        devices["devices"][library_id]["capabilities"].update(channels=[0, 1, 2, 3], options=["MF-MD"])
        devices_path.write_text(yaml.safe_dump(devices, allow_unicode=True, sort_keys=False), encoding="utf-8")
        y_on_lockin_file(self.root / "params")

    def test_preflight_accepts_dc_only_and_rejects_tail_on_y(self):
        _params, mapping = preparation.preflight(models.BperpNullParams(), self.root)
        self.assertEqual(mapping[run_format.Y_KEY]["signal_output_idx"], 0)
        with self.assertRaisesRegex(ValueError, "Y_magnetic_field"):
            preparation.preflight(models.BperpNullParams(xy_tail_comp_enabled=True, xy_tail_y_mv=1.0),
                                  self.root)

    def test_dc_bias_and_shutdown_through_drive(self):
        lockin = _NodeLockin()
        entry = {"instrument": "lockin_amplifier", "model": "MFLI", "device_id": lockin.device_id,
                 "device_library_id": "mfli_dev30661", "signal_output_idx": 0}
        drive = MfliOutputDrive(run_format.Y_KEY, entry, lockin, capabilities=frozenset({"dc", "sine"}),
                                needs=frozenset({"dc"}), root=None)
        signals = _RecordingSignals()
        params = models.BperpNullParams(y_scan_start_mv=-20, y_scan_stop_mv=20, y_scan_step_mv=20)
        channels = {"z": 1, "x": 2, "temp": 4, "trigger": 5}
        ctx = SimpleNamespace(params=params, state={}, outputs={}, main_field_state=None, root=None,
                              devices={"signals": signals, "channels": channels,
                                       "drives": {run_format.Y_KEY: drive}})
        with patch.object(preparation, "configure_fixed_dc_field", lambda dev, ch, key, v: v):
            preparation.configure_bias(ctx)
        out = f"/{lockin.device_id}/sigouts/0/"
        self.assertAlmostEqual(lockin.values[out + "offset"], params.y_bias_v)
        self.assertEqual(lockin.values.get(out + "on", 0), int(params.y_bias_v != 0.0))
        self.assertEqual(preparation.write_dc_bias(ctx, "y", 0.004), 0.004)
        self.assertAlmostEqual(lockin.values[out + "offset"], 0.004)
        self.assertEqual(lockin.values[out + "on"], 1)
        self.assertFalse(any(channel == 3 for _name, _args, channel in signals.events))
        action_errors, disconnect_errors = preparation.shutdown(ctx)
        self.assertEqual((list(action_errors), list(disconnect_errors)), ([], []))
        self.assertEqual(lockin.values[out + "on"], 0)
        self.assertEqual(lockin.values[out + "offset"], 0.0)


class DirectDriveChainTest(unittest.TestCase):
    CHANNELS = {"z": 1, "x": 2, "y": 3, "temp": 4, "trigger": 5}

    def test_configure_chain_sets_z_high_z_without_amplifier(self):
        signals = _RecordingSignals()
        ctx = SimpleNamespace(params=models.BperpNullParams(), state={}, outputs={},
                              devices={"signals": signals, "channels": self.CHANNELS})
        preparation.configure_chain(ctx)
        z_events = [(name, args) for name, args, channel in signals.events if channel == 1]
        self.assertEqual(z_events[0], ("set_output", (False,)))
        self.assertIn(("set_output_load", ("INF",)), z_events)
        self.assertIs(ctx.state["amplifier"]["enabled"], False)
        self.assertAlmostEqual(ctx.state["amplifier"]["loop_resistance_ohm"], 72.0)
        self.assertNotIn("功放", ctx.outputs)

    def test_shutdown_cuts_z_drive_before_xy_and_restore(self):
        signals = _RecordingSignals()
        ctx = SimpleNamespace(params=models.BperpNullParams(), state={}, outputs={}, main_field_state=None,
                              devices={"signals": signals, "channels": self.CHANNELS})
        action_errors, disconnect_errors = preparation.shutdown(ctx)
        self.assertEqual((list(action_errors), list(disconnect_errors)), ([], []))
        touched = [channel for _name, _args, channel in signals.events if channel is not None]
        z_off = max(i for i, (name, args, channel) in enumerate(signals.events)
                    if (name, args, channel) == ("set_output", (False,), 1))
        self.assertTrue(all(channel == 1 for channel in touched[:touched.index(2)]))
        self.assertLess(z_off, next(i for i, event in enumerate(signals.events) if event[2] in (2, 3)))
        self.assertNotIn("功放", ctx.outputs)
