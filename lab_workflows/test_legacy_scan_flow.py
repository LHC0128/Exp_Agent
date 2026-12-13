"""optimize_scan / optimize_scan_round2 的数据路径与假仪器全流程回归。

整份 exec 旧调试扫描脚本，只替换仪器、采集、拟合与数据根：
正常流程的写盘位置与安全收尾、中途失败与取消时的异常上抛和部分数据保留都在这里覆盖。
"""

from __future__ import annotations

import contextlib
import csv
import io
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import pytest

import sensitivity_analysis

from .common import WorkflowCancelled
from .test_lockin_acquisition import _LEGACY_SCAN_KEYS, _LegacyScanDevice

REPO_ROOT = Path(__file__).resolve().parents[1]
EXPERIMENTS = REPO_ROOT / "experiments"
EXPERIMENT_TYPE = "Static_Magnetic_Field_Sensitivity"
# 脚本内 OPTIMIZE_SEQUENCE 的取值个数；改动序列时这里要同步。
SCRIPT_ITERATIONS = {"optimize_scan.py": 32, "optimize_scan_round2.py": 21}
NOISE_N_AVG = 5
NOISE_FILES = tuple(f"raw/noise_raw/noise_{index:04d}.npy" for index in range(NOISE_N_AVG))
RUN_FILES = frozenset({*NOISE_FILES, "raw/scan_data.npz", "raw/noise_data.npz", "results/analysis.json"})


def _mapping():
    mapping = {key: {"resource": key} for key in _LEGACY_SCAN_KEYS}
    mapping["lockin_demod0"] = {"model": "HF2", "device_id": "dev0"}
    return mapping


def _no_failure(*_args):
    return False


def _daq_result(signal_name, points, rate):
    time_axis = np.arange(points, dtype=float) / rate
    phase = 2 * np.pi * 3.0 * time_axis
    values = {"sample.x": np.sin(phase), "sample.y": np.cos(phase)}.get(
        signal_name, 1.0 + np.cos(phase))
    return SimpleNamespace(
        signal_name=signal_name, values=values * 1e-3, time=time_axis,
        config_snapshot={"actual_rate": rate, "acquisition_module": "daq",
                         "requested_rate": rate, "demod_stream_rate": rate,
                         "actual_duration": points / rate, "time_source": "synthetic_grid"})


class _ScanDaq:
    """按 trigger_type 区分扫描/噪声的假 DAQ；可在指定扫描点或取消检查点抛错。"""

    def __init__(self, log):
        self.log = log
        self.scan_calls = 0
        self.noise_calls = 0
        self.fail_scan_call = None
        self.error = RuntimeError("DAQ 采集失败哨兵")

    def acquire_data(self, instr, config=None, demod_idx=0, actual_rate: float | None = None,
                     timeout=0.0, *, cancellation_check=None,
                     requested_rate: float | None = None, strict_cleanup=False):
        self.log.append(("daq", "acquire_data", (instr,), {"config": config, "demod_idx": demod_idx}))
        assert config is not None
        if cancellation_check is not None:
            cancellation_check()
        rate = float(actual_rate or requested_rate or 1000.0)
        if config.trigger_type == 1:
            self.scan_calls += 1
            if self.fail_scan_call == self.scan_calls:
                raise self.error
        else:
            self.noise_calls += 1
        results = [_daq_result(signal, int(config.grid_cols), rate) for signal in config.signal_paths]
        if cancellation_check is not None:
            cancellation_check()
        return results


class _ScanDemod:
    """假解调配置：返回设备取整后的实际采样率，供脚本继续拼采集网格。

    噪声请求 50 kSa/s 按假设备衰减到 5 kSa/s，让真实 welch 在小数组上运行。
    """

    def __init__(self, log):
        self.log = log

    def configure_signal_input(self, instr, config):
        self.log.append(("demod", "configure_signal_input", (instr, config), {}))

    def configure_oscillator(self, instr, config):
        self.log.append(("demod", "configure_oscillator", (instr, config), {}))

    def configure_demodulator(self, instr, config, *, for_acquisition=False):
        self.log.append(("demod", "configure_demodulator", (instr, config),
                         {"for_acquisition": for_acquisition}))
        return float(min(config.rate, 5000.0))

    def auto_calibrate_phase(self, instr, demod_idx=0, **kwargs):
        self.log.append(("demod", "auto_calibrate_phase", (instr, demod_idx), kwargs))
        return 15.0


def _fit_result():
    return SimpleNamespace(
        B0_fT=1234.0, slope_V_per_fT=2.5e-8, gamma_nT=12.5, gamma_fT=12500.0,
        f_larmor_Hz=380.0, rmse=1e-6, r_squared=0.97, is_valid=True,
        gamma_V=3.55e-6, gamma_uncertainty=1e-8, relative_gamma_uncertainty=0.12,
        residual_sign_change_ratio=0.4, rejection_reasons=[])


def _sensitivity_result():
    return SimpleNamespace(sens_flat=42.0, flat_fmin=3.0, flat_fmax=380.0)


class _FlowRun:
    """一次整脚本执行所需的假依赖、调用记录与上抛的异常。"""

    write_record: Mock
    error: BaseException | None

    def __init__(self, script):
        self.script = script
        self.log = []
        self.devices = {}
        self.daq = _ScanDaq(self.log)
        self.demod = _ScanDemod(self.log)
        self.fit_calls = []
        self.fit_error = RuntimeError("色散拟合失败哨兵")
        self.sensitivity_calls = []
        self.save_metadata = []
        self.cancel_error = WorkflowCancelled("测试取消")
        self.cancel_calls = 0
        self.error = None
        self.stdout = ""

    def device(self, name, **attrs):
        return self.devices.setdefault(name, _LegacyScanDevice(name, self.log, _no_failure, attrs))


def _run_script(script, *, data_root_path, fail_scan_call=None, fail_fit_call=None, cancel_after=None):
    """整份 exec 旧调试扫描脚本；设备、采集、拟合换成假实现，返回执行记录。"""
    run = _FlowRun(script)
    run.daq.fail_scan_call = fail_scan_call

    def patched_result_rate(results, fallback: float | None = None):
        if fallback is None:
            return 0.0
        return float(fallback)

    def fake_fit_dispersive(*args, **kwargs):
        run.fit_calls.append((args, kwargs))
        if fail_fit_call is not None and len(run.fit_calls) == fail_fit_call:
            raise run.fit_error
        return _fit_result()

    def fake_compute_sensitivity(*args, **kwargs):
        run.sensitivity_calls.append((args, kwargs))
        return _sensitivity_result()

    def checked_cancelled():
        run.cancel_calls += 1
        if cancel_after is not None and run.cancel_calls == cancel_after:
            raise run.cancel_error

    run.write_record = Mock(wraps=sensitivity_analysis.write_run_record)

    def save_metadata(path, results):
        run.save_metadata.append(Path(path))

    path = EXPERIMENTS / script
    with contextlib.ExitStack() as stack:
        stack.enter_context(patch("lab_workflows.common.load_mapping", return_value=_mapping()))
        stack.enter_context(patch("lab_workflows.common.data_root", return_value=data_root_path))
        # cwd 换成临时目录后仍按仓库根读取 params/safety_limits.yaml。
        stack.enter_context(patch("lab_workflows.common.find_project_root", return_value=REPO_ROOT))
        stack.enter_context(patch(
            "lab_workflows.devices.create_signal_generator",
            lambda config, *, channel=None: run.device(str(config))))
        stack.enter_context(patch(
            "lab_workflows.devices.create_lockin",
            lambda config, *, acquisition_requests=(): run.device("lockin", idn="FAKE-HF2")))
        stack.enter_context(patch("gs200.GS200Instrument", lambda resource: run.device(str(resource))))
        stack.enter_context(patch("lockin_amplifier.demod", run.demod))
        stack.enter_context(patch("lockin_amplifier.daq", run.daq))
        stack.enter_context(patch("lockin_amplifier.result_rate", new=patched_result_rate))
        stack.enter_context(patch("lockin_amplifier.acquisition_metadata", lambda results: {}))
        stack.enter_context(patch("lockin_amplifier.save_acquisition_metadata", new=save_metadata))
        stack.enter_context(patch("sensitivity_analysis.fit_dispersive", new=fake_fit_dispersive))
        stack.enter_context(patch("sensitivity_analysis.compute_sensitivity", new=fake_compute_sensitivity))
        stack.enter_context(patch("sensitivity_analysis.write_run_record", new=run.write_record))
        stack.enter_context(patch("lab_workflows.experiment_runtime.check_cancelled", new=checked_cancelled))
        stack.enter_context(patch("time.sleep", new=lambda *_: None))
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            try:
                exec(compile(path.read_text(encoding="utf-8-sig"), str(path), "exec"),
                     {"__file__": str(path)})
            except BaseException as exc:  # noqa: BLE001 - 测试要如实拿到脚本上抛的异常
                run.error = exc
    run.stdout = stdout.getvalue()
    return run


def _relative_files(root):
    return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}


def _read_summary(data_root):
    path = data_root / EXPERIMENT_TYPE / "run_summary.csv"
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def _run_directories(data_root):
    return sorted(path for path in (data_root / EXPERIMENT_TYPE).iterdir() if path.is_dir())


def _last_acquisition(log):
    return max(index for index, call in enumerate(log) if call[:2] == ("daq", "acquire_data"))


def _assert_safety_shutdown(log, start):
    # 收尾第一步是关闭 Z 扫描通道 Burst；扫描流程本身不调用它，用它锚定收尾段。
    tail = log[start + 1:]
    burst = ("Z_magnetic_field", "set_burst_state", (False,), {"channel": 1})
    assert burst in tail, "安全收尾未执行：没有关闭 Z 扫描 Burst"
    shutdown = tail[tail.index(burst):]
    expected = (
        ("Z_magnetic_field", "set_sync_state", (False,), {"channel": 1}),
        ("Z_magnetic_field", "setup_dc", (0.0,), {"channel": 1}),
        ("Z_magnetic_field", "set_output", (False,), {"channel": 1}),
        ("Temp_Switch", "setup_dc", (5.0,), {"channel": 2}),
        ("Temp_Switch", "set_output", (True,), {"channel": 2}),
    )
    positions = []
    for entry in expected:
        position = next((index for index, call in enumerate(shutdown) if call == entry), None)
        assert position is not None, f"安全收尾缺少 {entry[:2]}"
        positions.append(position)
    assert positions == sorted(positions)
    assert {call[0] for call in shutdown} == {"Z_magnetic_field", "Temp_Switch"}


@pytest.mark.parametrize(("script", "iterations"), SCRIPT_ITERATIONS.items())
def test_full_flow_writes_under_data_root_and_restores_outputs(tmp_path, monkeypatch, script, iterations):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    data_root = tmp_path / "data_root"
    monkeypatch.chdir(cwd)

    run = _run_script(script, data_root_path=data_root)

    assert run.error is None
    # 脚本真正跑到底：打印完成汇总并执行收尾提示，而不是只 exec 到连接处。
    assert ("OPTIMIZATION COMPLETE" if script == "optimize_scan.py" else "R2 COMPLETE") in run.stdout
    assert "Cleanup done" in run.stdout
    # 写盘只落在 patched data_root/<EXPERIMENT_TYPE>/<ts>_<tag>/ 下，每个扫描点一个目录。
    assert [path.name for path in data_root.iterdir()] == [EXPERIMENT_TYPE]
    run_dirs = _run_directories(data_root)
    assert len(run_dirs) == iterations
    for run_dir in run_dirs:
        assert re.fullmatch(r"\d{4}_\d{4}_.+", run_dir.name), run_dir.name
        assert _relative_files(run_dir) == set(RUN_FILES)
    with np.load(run_dirs[0] / "raw" / "scan_data.npz") as scan:
        assert {"sample.r", "sample.x", "sample.y", "Z_voltage", "t_norm"} <= set(scan.files)
        assert scan["sample.y"].shape == (1000,)
    with np.load(run_dirs[0] / "raw" / "noise_data.npz") as noise:
        assert {"psd_avg", "freq", "fs", "n_avg"} <= set(noise.files)
    # 汇总 CSV 也在 data_root 下，行数与运行目录一致。
    rows = _read_summary(data_root)
    assert len(rows) == iterations
    # 每条记录都用 patched data_root 的汇总路径，运行目录位于 data_root 下。
    assert len(run.write_record.call_args_list) == iterations
    for call in run.write_record.call_args_list:
        assert call.kwargs["summary_path"] == data_root / EXPERIMENT_TYPE / "run_summary.csv"
        assert Path(call.args[0]).parent == data_root / EXPERIMENT_TYPE
    # 噪声旁文件写的是每个运行目录的 noise_raw。
    assert len(run.save_metadata) == iterations * NOISE_N_AVG
    assert all(path.parent.name == "noise_raw" for path in run.save_metadata)
    # 完整跑完每个扫描点的扫描 + 5 次噪声采集，取消检查点在每次采集前后都经过。
    assert run.daq.scan_calls == iterations
    assert run.daq.noise_calls == iterations * NOISE_N_AVG
    assert run.cancel_calls == 2 * iterations * (1 + NOISE_N_AVG)
    # 没有任何文件写进 cwd。
    assert not list(cwd.rglob("*"))
    # 安全收尾在最后一次采集之后执行：Z 扫描通道关闭、温控开关恢复开启。
    _assert_safety_shutdown(run.log, _last_acquisition(run.log))
    assert set(run.devices) == {
        "main_magnetic_field", "Z_magnetic_field", "Pump_laser_power",
        "X_magnetic_field", "Pump_modulation", "Temp_Switch", "lockin"}


@pytest.mark.parametrize(("script", "iterations"), SCRIPT_ITERATIONS.items())
@pytest.mark.parametrize("failure", ["daq", "fit"])
def test_mid_flow_failure_propagates_and_keeps_partial_data(tmp_path, monkeypatch, script, iterations, failure):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    data_root = tmp_path / "data_root"
    monkeypatch.chdir(cwd)

    run = _run_script(
        script, data_root_path=data_root,
        fail_scan_call=2 if failure == "daq" else None,
        fail_fit_call=2 if failure == "fit" else None)

    # 异常原样上抛，不包装、不吞掉。
    assert run.error is (run.daq.error if failure == "daq" else run.fit_error)
    assert run.daq.scan_calls == 2
    assert run.daq.noise_calls == NOISE_N_AVG
    assert len(run.fit_calls) == (1 if failure == "daq" else 2)
    # 第一个扫描点完整保留；第二个点按失败阶段保留扫描数据或空目录。
    run_dirs = _run_directories(data_root)
    assert len(run_dirs) == 2
    assert _relative_files(run_dirs[0]) == set(RUN_FILES)
    assert _relative_files(run_dirs[1]) == (set() if failure == "daq" else {"raw/scan_data.npz"})
    assert len(_read_summary(data_root)) == 1
    # 失败后安全收尾仍执行，且没有任何文件写进 cwd。
    _assert_safety_shutdown(run.log, _last_acquisition(run.log))
    assert not list(cwd.rglob("*"))


@pytest.mark.parametrize(("script", "iterations"), SCRIPT_ITERATIONS.items())
def test_cancellation_propagates_and_keeps_partial_data(tmp_path, monkeypatch, script, iterations):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    data_root = tmp_path / "data_root"
    monkeypatch.chdir(cwd)

    run = _run_script(script, data_root_path=data_root, cancel_after=7)

    # 第 7 次取消检查落在第一个扫描点的第 3 次噪声采集之前。
    assert run.cancel_calls == 7
    assert run.error is run.cancel_error
    assert isinstance(run.error, WorkflowCancelled)
    run_dirs = _run_directories(data_root)
    assert len(run_dirs) == 1
    files = _relative_files(run_dirs[0])
    assert "raw/scan_data.npz" in files
    assert {"raw/noise_raw/noise_0000.npy", "raw/noise_raw/noise_0001.npy"} <= files
    assert "raw/noise_raw/noise_0002.npy" not in files
    assert "raw/noise_data.npz" not in files
    assert "results/analysis.json" not in files
    assert not (data_root / EXPERIMENT_TYPE / "run_summary.csv").exists()
    # 取消后安全收尾仍执行，且没有任何文件写进 cwd。
    _assert_safety_shutdown(run.log, _last_acquisition(run.log))
    assert not list(cwd.rglob("*"))
