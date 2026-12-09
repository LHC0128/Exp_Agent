"""主磁场写入接口：只写不快照、限值先于写入、回读不符即中止，以及 configure_main_field 行为不变。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from lab_workflows.experiment_modules.z_chain_common import prep
from lab_workflows.steps import snapshot_main_field_state
from lab_workflows.steps.coil_drive_chain import SafetyAbort

ROOT = Path(__file__).resolve().parents[3]


class FakeGS200:
    """记录写入序列的 GS200；``stuck_current_a`` 模拟输出电流不跟随设定。"""

    def __init__(self, *, current_a=0.0, output=False, stuck_current_a=None):
        self.source_function = "CURR"
        self.current_a = current_a
        self.output = output
        self.current_range_a = 0.01
        self.current_limit_a = 0.2
        self.stuck_current_a = stuck_current_a
        self.writes: list[tuple[str, object]] = []

    def get_source_function(self):
        return self.source_function

    def get_current(self):
        return self.current_a if self.stuck_current_a is None else self.stuck_current_a

    def get_output(self):
        return self.output

    def get_current_range(self):
        return self.current_range_a

    def get_current_limit(self):
        return self.current_limit_a

    def set_output(self, value):
        self.writes.append(("output", bool(value)))
        self.output = bool(value)

    def set_source_function(self, value):
        self.writes.append(("source_function", value))
        self.source_function = value

    def set_current_limit(self, value):
        self.writes.append(("current_limit", float(value)))
        self.current_limit_a = float(value)

    def set_current_range(self, value):
        self.writes.append(("current_range", float(value)))
        self.current_range_a = float(value)

    def set_current(self, value):
        self.writes.append(("current", float(value)))
        self.current_a = float(value)


def _context(gs200):
    return SimpleNamespace(root=ROOT, devices={"gs200": gs200}, state={}, outputs={}, main_field_state=None,
                           mapping={"main_magnetic_field": {"resource": "ASRL1::INSTR", "source_function": "CURR"}})


def test_write_keeps_the_pre_run_snapshot():
    gs200 = FakeGS200(current_a=-2.8e-5, output=True)
    ctx = _context(gs200)
    prep.configure_main_field(ctx, -0.028)
    before = ctx.main_field_state
    for current_ma in (-0.068, -0.058, 0.012):
        readback = prep.write_main_field_current(ctx, current_ma)
        assert readback == pytest.approx(current_ma)
        assert gs200.output is True and gs200.current_a == pytest.approx(current_ma / 1000.0)
    assert ctx.main_field_state is before
    assert before.current_a == pytest.approx(-2.8e-5) and before.output_on is True


def test_write_zero_holds_zero_amps_with_output_on():
    gs200 = FakeGS200(current_a=1e-5, output=True)
    ctx = _context(gs200)
    assert prep.write_main_field_current(ctx, 0.0) == 0.0
    assert gs200.output is True and gs200.current_a == 0.0


def test_write_over_limit_is_rejected_before_any_write():
    gs200 = FakeGS200(output=True)
    ctx = _context(gs200)
    with pytest.raises(ValueError, match="安全"):
        prep.write_main_field_current(ctx, 21.0)
    assert gs200.writes == []


def test_write_readback_mismatch_aborts():
    gs200 = FakeGS200(stuck_current_a=0.0)
    ctx = _context(gs200)
    with pytest.raises(SafetyAbort, match="回读不符"):
        prep.write_main_field_current(ctx, -0.028)


def test_write_requires_mapped_resource():
    gs200 = FakeGS200()
    ctx = _context(gs200)
    ctx.mapping["main_magnetic_field"]["resource"] = ""
    with pytest.raises(ValueError, match="resource"):
        prep.write_main_field_current(ctx, -0.028)
    assert gs200.writes == []


def test_configure_main_field_write_sequence_is_unchanged():
    """拆分前后 configure_main_field 对 GS200 的写入序列与状态记录一致。"""
    gs200 = FakeGS200(current_a=0.0, output=False)
    ctx = _context(gs200)
    prep.configure_main_field(ctx, -0.0655)
    assert gs200.writes == [("output", False), ("source_function", "CURR"), ("current", pytest.approx(-6.55e-5)),
                            ("output", True)]
    assert ctx.main_field_state == snapshot_main_field_state(FakeGS200(current_a=0.0, output=False))
    assert ctx.state["main_field"]["before"]["output_on"] is False
    assert ctx.state["main_field"]["current_after_ma"] == pytest.approx(-0.0655)
    assert ctx.outputs["主磁场"] == "ON -0.066 mA（已回读）"


def test_configure_main_field_zero_still_turns_output_off():
    gs200 = FakeGS200(current_a=1e-5, output=True)
    ctx = _context(gs200)
    prep.configure_main_field(ctx, 0.0)
    assert gs200.writes == [("output", False)]
    assert ctx.state["main_field"]["output_after"] is False
