"""信号源型号预检的无硬件回归。"""

import pytest

from lab_workflows.devices import require_signal_generator_model

MAPPING = {
    "gate": {"instrument": "signal_generator", "model": "DG900"},
    "carrier": {"instrument": "signal_generator", "model": "DG4000"},
}


def test_required_model_passes_and_other_model_is_rejected_with_reason():
    require_signal_generator_model(MAPPING, ("carrier",), "DG4000", methods=("set_high_level",))
    with pytest.raises(ValueError, match=r"gate 映射到 DG900.*DG4000 专有命令（set_high_level、set_sync_polarity）"):
        require_signal_generator_model(MAPPING, ("carrier", "gate"), "DG4000",
                                       methods=("set_high_level", "set_sync_polarity"))


def test_method_absent_from_required_driver_is_rejected():
    with pytest.raises(ValueError, match="DG4000 驱动没有方法：upload_arb_wave"):
        require_signal_generator_model(MAPPING, ("carrier",), "DG4000", methods=("upload_arb_wave",))


def test_non_signal_generator_mapping_is_rejected():
    with pytest.raises(ValueError, match="not a signal_generator"):
        require_signal_generator_model({"x": {"instrument": "gs200"}}, ("x",), "DG4000", methods=())
