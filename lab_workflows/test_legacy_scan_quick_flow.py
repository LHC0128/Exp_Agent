"""旧调试脚本 quick_test_scan 的假仪器全流程回归：数据路径、扫描产物与安全收尾。

脚本本身仍是「整份 exec 的调试脚本」形态（与 test_lockin_acquisition.py 的既有回归一致），
这里把设备工厂、DAQ、解调与拟合全部替换成假实现，跑完整个采集→拟合→灵敏度流程，锁定：

- 数据根经 lab_workflows.common.data_root()（只写在数据根下，不写 cwd/data）；
- 每个扫描点的 raw/npz/噪声分片产物与汇总记录路径；
- 正常结束、中途失败、协作式取消三种路径都执行 run_safety_shutdown 安全收尾。
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from .common import WorkflowCancelled

SCRIPT = Path(__file__).resolve().parents[1] / "experiments" / "quick_test_scan.py"
EXPERIMENT_TYPE = "Static_Magnetic_Field_Sensitivity"
NOISE_N_AVG = 5
# 每个扫描点先 1 次色散采集、再 NOISE_N_AVG 次噪声采集；第 2 个点的色散采集是第 7 次调用。
POINT1_CALLS = 1 + NOISE_N_AVG
SCAN_VALUES = (9.0, 9.3, 9.6)
_LEGACY_KEYS = ("main_magnetic_field", "Z_magnetic_field", "Pump_laser_power",
                "X_magnetic_field", "Pump_modulation", "Temp_Switch")


class _RecordingDevice:
    """记录每次调用的假仪器；任意方法都返回 None，idn 返回可打印字符串。"""

    def __init__(self, name: str, log: list):
        self._name = name
        self._log = log

    def __getattr__(self, method: str):
        if method.startswith("_"):
            raise AttributeError(method)

        def call(*args, **kwargs):
            self._log.append((self._name, method, args, kwargs))
            return f"FAKE-{self._name}" if method == "idn" else None

        return call


class _FakeDAQ:
    """按 DAQConfig 的网格生成结果；可注入失败或取消。"""

    def __init__(self, calls: list, *, fail_on_call: int | None = None,
                 cancel_on_call: int | None = None):
        self.calls = calls
        self.fail_on_call = fail_on_call
        self.cancel_on_call = cancel_on_call

    def acquire_data(self, instr, *, config=None, demod_idx=None, actual_rate=None,
                     cancellation_check=None, requested_rate=None, timeout=None, **_kwargs):
        self.calls.append(config)
        index = len(self.calls)
        if index == self.fail_on_call:
            raise RuntimeError("DAQ 注入失败")
        if index == self.cancel_on_call:
            assert cancellation_check is not None, "取消注入必须由脚本把取消检查传进采集"
            cancellation_check()
            raise AssertionError("取消检查未抛出")
        count = int(getattr(config, "grid_cols", 1000) or 1000)
        rate = float(actual_rate or requested_rate or 1000.0)
        time = np.arange(count, dtype=float) / rate
        rng = np.random.default_rng(20261213)
        signals = list(getattr(config, "signal_paths", ["sample.y"]))
        return [SimpleNamespace(signal_name=name, values=rng.normal(0.0, 1e-3, count), time=time)
                for name in signals]


def _fake_mapping() -> dict:
    mapping = {key: {"resource": key} for key in _LEGACY_KEYS}
    mapping["lockin_demod0"] = {"model": "HF2", "device_id": "dev0"}
    return mapping


def _fake_demod() -> SimpleNamespace:
    def configure_demodulator(_instr, config, *, for_acquisition: bool = False) -> float:
        rate = float(getattr(config, "rate", 1000))
        return 50000.0 if for_acquisition or rate >= 50000 else 1000.0

    return SimpleNamespace(
        configure_signal_input=lambda _instr, _config: None,
        configure_oscillator=lambda _instr, _config: None,
        configure_demodulator=configure_demodulator,
        auto_calibrate_phase=lambda _instr, **_kwargs: 12.5,
    )


def _fake_fit(_voltage, _signal, *_args, **_kwargs) -> SimpleNamespace:
    return SimpleNamespace(is_valid=True, V0=0.012, slope_V_per_fT=1.0e-3, gamma_nT=50.0,
                           r_squared=0.99, f_larmor_Hz=3500.0, rejection_reasons=[])


def _fake_sensitivity(_psd, _freq, **_kwargs) -> SimpleNamespace:
    return SimpleNamespace(sens_flat=12.3)


@contextmanager
def _legacy_environment(tmp_path: Path, *, fail_on_call: int | None = None,
                        cancel_on_call: int | None = None, cancel_after: int | None = None):
    log: list = []
    devices: dict[str, _RecordingDevice] = {}
    daq_calls: list = []
    records: list = []
    data_root_calls: list = []

    def device(name: str) -> _RecordingDevice:
        return devices.setdefault(name, _RecordingDevice(name, log))

    def create_signal_generator(resource: str, channel: int = 1, **_kwargs):
        return device(resource)

    def create_lockin(_config, **_kwargs):
        return device("lockin")

    def data_root() -> Path:
        data_root_calls.append(True)
        return tmp_path / "labdata"

    def write_run_record(run_dir, params_dict, fit_result, sens_result, *, summary_path=None,
                         timestamp=None, run_tag=None, n_avg=None, freq_resolution_Hz=None):
        records.append(dict(run_dir=Path(run_dir), params=dict(params_dict), fit=fit_result,
                            sens=sens_result, summary_path=Path(summary_path),
                            timestamp=timestamp, run_tag=run_tag, n_avg=n_avg,
                            freq_resolution_Hz=freq_resolution_Hz))

    cancellation_calls = {"count": 0}

    def check_cancelled() -> None:
        cancellation_calls["count"] += 1
        if cancel_after is not None and cancellation_calls["count"] >= cancel_after:
            raise WorkflowCancelled("注入取消")

    with patch("lab_workflows.common.load_mapping", return_value=_fake_mapping()), \
         patch("lab_workflows.common.data_root", data_root), \
         patch("lab_workflows.devices.create_signal_generator", create_signal_generator), \
         patch("lab_workflows.devices.create_lockin", create_lockin), \
         patch("gs200.GS200Instrument", lambda resource: device(resource)), \
         patch("lockin_amplifier.demod", _fake_demod()), \
         patch("lockin_amplifier.daq", _FakeDAQ(daq_calls, fail_on_call=fail_on_call,
                                                cancel_on_call=cancel_on_call)), \
         patch("lockin_amplifier.result_rate", lambda _results, rate: rate), \
         patch("lockin_amplifier.acquisition_metadata", lambda _results: {}), \
         patch("lockin_amplifier.save_acquisition_metadata", lambda _path, _results: None), \
         patch("sensitivity_analysis.fit_dispersive", _fake_fit), \
         patch("sensitivity_analysis.compute_sensitivity", _fake_sensitivity), \
         patch("sensitivity_analysis.write_run_record", write_run_record), \
         patch("time.sleep", lambda _seconds: None), \
         patch("lab_workflows.experiment_runtime.check_cancelled", check_cancelled):
        yield SimpleNamespace(log=log, devices=devices, daq_calls=daq_calls, records=records,
                              data_root_calls=data_root_calls, data_dir=tmp_path / "labdata")


def _exec_script() -> dict:
    source = SCRIPT.read_text(encoding="utf-8-sig")
    namespace = {"__file__": str(SCRIPT)}
    exec(compile(source, str(SCRIPT), "exec"), namespace)
    return namespace


def _run_dirs(data_dir: Path) -> list[Path]:
    base = data_dir / EXPERIMENT_TYPE
    return sorted(path for path in base.iterdir() if path.is_dir())


def _assert_shutdown_performed(env: SimpleNamespace) -> None:
    for expected in (("Z_magnetic_field", "set_sync_state", (False,), {"channel": 1}),
                     ("Z_magnetic_field", "setup_dc", (0.0,), {"channel": 1}),
                     ("Z_magnetic_field", "set_output", (False,), {"channel": 1}),
                     ("Temp_Switch", "setup_dc", (5.0,), {"channel": 2}),
                     ("Temp_Switch", "set_output", (True,), {"channel": 2})):
        assert expected in env.log, expected


def test_full_flow_writes_products_under_data_root_and_shuts_down(tmp_path):
    cwd = Path.cwd()
    with _legacy_environment(tmp_path) as env:
        _exec_script()

    assert env.data_root_calls == [True]
    runs = _run_dirs(env.data_dir)
    assert len(runs) == len(SCAN_VALUES)
    for run_dir in runs:
        assert (run_dir / "raw" / "scan_data.npz").is_file()
        assert (run_dir / "raw" / "noise_data.npz").is_file()
        for index in range(NOISE_N_AVG):
            assert (run_dir / "raw" / "noise_raw" / f"noise_{index:04d}.npy").is_file()
    with np.load(runs[0] / "raw" / "scan_data.npz") as data:
        assert {"sample.y", "sample.y_time", "Z_voltage", "t_norm"} <= set(data.files)
        assert data["Z_voltage"].size == data["sample.y"].size > 0
    with np.load(runs[0] / "raw" / "noise_data.npz") as data:
        assert {"psd_avg", "freq", "fs", "n_avg"} <= set(data.files)

    assert [record["run_tag"] for record in env.records] == [f"mainB_{value}" for value in SCAN_VALUES]
    summary_dir = env.data_dir / EXPERIMENT_TYPE
    assert all(record["summary_path"] == summary_dir / "run_summary.csv" for record in env.records)
    assert all(record["n_avg"] == NOISE_N_AVG for record in env.records)
    assert all(record["freq_resolution_Hz"] > 0 for record in env.records)

    _assert_shutdown_performed(env)
    assert not (cwd / "data").exists(), "数据路径必须经 data_root()，不能写 cwd/data"


def test_failure_mid_scan_keeps_partial_points_and_shuts_down(tmp_path):
    with _legacy_environment(tmp_path, fail_on_call=POINT1_CALLS + 1) as env:
        with pytest.raises(RuntimeError, match="DAQ 注入失败"):
            _exec_script()

    runs = _run_dirs(env.data_dir)
    assert len(runs) == 2, "第 1 点应完整落盘，第 2 点目录已建但未写出扫描数据"
    assert (runs[0] / "raw" / "scan_data.npz").is_file()
    assert not (runs[1] / "raw" / "scan_data.npz").exists()
    assert len(env.records) == 1, "失败点不应写入运行记录"
    _assert_shutdown_performed(env)


def test_cancellation_mid_scan_keeps_partial_points_and_shuts_down(tmp_path):
    with _legacy_environment(tmp_path, cancel_on_call=POINT1_CALLS + 1, cancel_after=1) as env:
        with pytest.raises(WorkflowCancelled, match="注入取消"):
            _exec_script()

    runs = _run_dirs(env.data_dir)
    assert len(runs) == 2
    assert (runs[0] / "raw" / "scan_data.npz").is_file()
    assert not (runs[1] / "raw" / "scan_data.npz").exists()
    _assert_shutdown_performed(env)
