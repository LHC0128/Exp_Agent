"""共享 v1 原始帧读取的无硬件测试：新旧帧兼容、坏包、字段/时间轴校验与路径越界。"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from ..mx_sine_control_rf_phase_sensitivity import run_format as sine_format
from ..mx_standard_rf_phase_sensitivity import run_format as standard_format

FORMATS = [
    pytest.param(standard_format, id="standard"),
    pytest.param(sine_format, id="sine"),
]
LABEL = "probe_00"
RATE_HZ = 1000.0
TIME = np.arange(16) / RATE_HZ
BASE_META = {"rate_sa_s": RATE_HZ, "time_source": "module_timestamp", "lockin": {"phase_deg": 0.0}}


def _meta(label=LABEL, **updates):
    return {"label": label, "kind": "xy", **BASE_META, **updates}


def _arrays():
    return {"time_s": TIME.copy(), "x_v": np.arange(TIME.size), "y_v": -np.arange(TIME.size)}


def _save_manual_frame(run_dir, *, meta=None, metadata=None, label=LABEL, **arrays):
    raw = Path(run_dir) / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    payload = metadata if metadata is not None else json.dumps(meta or _meta(label), ensure_ascii=False)
    np.savez(raw / f"{label}.npz", metadata=np.asarray(payload), **(arrays or _arrays()))


@pytest.mark.parametrize("run_format", FORMATS)
@pytest.mark.parametrize("style", ["current", "legacy"])
def test_read_frame_accepts_current_and_legacy_v1_frames(run_format, tmp_path, style):
    """当前 write_frame 的帧与历史手写 v1 帧（仅必需元数据）都按 v1 读回。"""
    expected = _meta(frequency_hz=5000.0, phase_pk_rad=0.0349) if style == "current" else _meta()
    if style == "current":
        (tmp_path / "raw").mkdir()
        run_format.write_frame(tmp_path, LABEL, "xy", expected, **_arrays())
    else:
        _save_manual_frame(tmp_path, meta=expected)
    meta, arrays = run_format.read_frame(tmp_path, LABEL, "xy")
    assert meta == expected
    assert set(arrays) == {"time_s", "x_v", "y_v"}
    for key, expected_values in _arrays().items():
        np.testing.assert_array_equal(arrays[key], expected_values)


@pytest.mark.parametrize("run_format", FORMATS)
@pytest.mark.parametrize("payload", [pytest.param(b"not a zip archive", id="garbage"),
                                     pytest.param(b"", id="empty")])
def test_read_frame_wraps_bad_archives(run_format, tmp_path, payload):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / f"{LABEL}.npz").write_bytes(payload)
    with pytest.raises(ValueError, match=f"{LABEL} 原始帧无法读取："):
        run_format.read_frame(tmp_path, LABEL, "xy")


@pytest.mark.parametrize("run_format", FORMATS)
def test_read_frame_wraps_corrupt_metadata_json(run_format, tmp_path):
    _save_manual_frame(tmp_path, metadata="{not-json")
    with pytest.raises(ValueError, match=f"{LABEL} 原始帧无法读取："):
        run_format.read_frame(tmp_path, LABEL, "xy")


@pytest.mark.parametrize("run_format", FORMATS)
@pytest.mark.parametrize("mutation", ["missing_y", "extra_array"])
def test_read_frame_rejects_wrong_v1_field_set(run_format, tmp_path, mutation):
    arrays = _arrays()
    if mutation == "missing_y":
        arrays.pop("y_v")
    else:
        arrays["extra"] = np.zeros(TIME.size)
    _save_manual_frame(tmp_path, meta=_meta(), **arrays)
    with pytest.raises(ValueError, match="原始帧无法读取：.*字段不符合 v1") as error:
        run_format.read_frame(tmp_path, LABEL, "xy")
    assert isinstance(error.value.__cause__, ValueError)


@pytest.mark.parametrize("run_format", FORMATS)
def test_read_frame_rejects_unknown_kind(run_format, tmp_path):
    _save_manual_frame(tmp_path, meta=_meta())
    with pytest.raises(ValueError, match="原始帧无法读取：.*字段不符合 v1") as error:
        run_format.read_frame(tmp_path, LABEL, "not-a-kind")
    assert isinstance(error.value.__cause__, ValueError)


@pytest.mark.parametrize("run_format", FORMATS)
def test_invalid_kind_keeps_decode_error_chain(run_format, tmp_path):
    _save_manual_frame(tmp_path)
    with pytest.raises(ValueError, match="原始帧无法读取") as error:
        run_format.read_frame(tmp_path, LABEL, [])
    assert isinstance(error.value.__cause__, TypeError)


@pytest.mark.parametrize("run_format", FORMATS)
def test_read_frame_keeps_allow_pickle_false(run_format, tmp_path):
    arrays = _arrays()
    arrays["x_v"] = np.array([0.0] * TIME.size, dtype=object)
    _save_manual_frame(tmp_path, meta=_meta(), **arrays)
    with pytest.raises(ValueError, match=f"{LABEL} 原始帧无法读取："):
        run_format.read_frame(tmp_path, LABEL, "xy")


@pytest.mark.parametrize("run_format", FORMATS)
@pytest.mark.parametrize("case", ["missing_lockin", "nonuniform_time"])
def test_read_frame_preserves_metadata_and_time_axis_validation(run_format, tmp_path, case):
    meta, arrays = _meta(), _arrays()
    if case == "missing_lockin":
        meta.pop("lockin")
        expected = "缺少锁相回读或仪器时间戳"
    else:
        arrays["time_s"][8:] += 0.002
        expected = "时间轴不连续或与实际采样率不一致"
    _save_manual_frame(tmp_path, meta=meta, **arrays)
    with pytest.raises(ValueError) as error:
        run_format.read_frame(tmp_path, LABEL, "xy")
    assert str(error.value) == f"{LABEL} {expected}"


@pytest.mark.parametrize("run_format", FORMATS)
@pytest.mark.parametrize("label", ["../escape", "sub/dir", "x" * 81])
def test_read_frame_rejects_invalid_labels(run_format, tmp_path, label):
    with pytest.raises(ValueError, match="原始帧标签无效"):
        run_format.read_frame(tmp_path, label, "xy")
