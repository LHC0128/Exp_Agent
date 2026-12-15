"""射频扫描计划与单点参数测试，不连接设备。"""
import pytest

from .models import MxRfAmplitudeSensitivityScanParams as Params


def test_pair_plan_and_conversion():
    p = Params(standard_fc_hz=101.0, sine_fc_hz=140.0)
    assert not p.validate()
    assert Params.from_external(p.to_external()) == p
    points = p.plan()
    assert len(points) == 40
    assert [x.mode for x in points[:4]] == ["standard", "sine", "sine", "standard"]
    for i, point in enumerate(points):
        q = p.for_point(point)
        assert not q.validate()
        assert (point.index, point.prefix) == (i, f"p{i:04d}")
        assert q.y_rf_vpp == point.vpp == p.amplitudes_vpp[i // 2]
        assert q.y_output_envelope() == (-point.vpp / 2, point.vpp / 2)
        assert q.main_field_current_ma == point.current_ma
        assert q.skip_frequency_response and q.demod_idx == 0 and not q.set_tec_target
        if point.mode == "standard":
            assert q.main_field_current_ma == pytest.approx((5000 - 279.7) / 11089)
            assert q.default_response_fc_hz == 101.0
        else:
            assert q.main_field_current_ma == -0.0252
            assert q.default_response_fc_hz == 140.0


def test_scan_axes_and_order():
    assert Params(scan_type="quick").amplitudes() == [0.01, 0.03, 0.05, 0.1, 0.2, 0.5, 1.0]
    assert Params(scan_type="linear", point_count=3).amplitudes() == pytest.approx([0.01, 0.505, 1.0])
    assert Params(scan_type="log", point_count=3).amplitudes() == pytest.approx([0.01, 0.1, 1.0])
    for mode in ("standard", "sine"):
        p = Params(mode=mode, amplitudes_vpp=[0.7, 0.1], repeats=2)
        assert [(x.mode, x.vpp, x.repeat) for x in p.plan()] == [
            (mode, 0.7, 0), (mode, 0.1, 0), (mode, 0.7, 1), (mode, 0.1, 1)]
        q = Params(pair_order=mode + "_first", amplitudes_vpp=[0.1], repeats=2)
        assert [x.mode for x in q.plan()[::2]] == [mode, mode]


@pytest.mark.parametrize("kwargs", [
    dict(amplitudes_vpp=[]), dict(amplitudes_vpp=[True]), dict(amplitudes_vpp=[float("nan")]),
    dict(amplitudes_vpp=[0.1, 0.1]), dict(scan_type="log", start_vpp=0), dict(cal_k_hz_per_ma=0),
    dict(mode="pulsed"), dict(repeats=0), dict(sine_current_ma=float("inf")), dict(y_bias_v=10),
    dict(band_min_hz=60), dict(floor_points=1000), dict(noise_segments=1), dict(fit_max_vpp=0.001),
    dict(resume_run_dir=".."), dict(resume_run_dir="a/b"), dict(resume_run_dir="C:\\x"),
    dict(noise_duration_s=1), dict(sine_fc_hz=0), dict(standard_fc_hz=float("nan")),
])
def test_invalid_schedule(kwargs):
    assert Params(**kwargs).validate()
