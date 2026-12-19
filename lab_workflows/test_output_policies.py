"""信号发生器负载和时序收尾策略的无硬件回归检查。"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from . import devices
from .common import load_mapping
from .devices import ChannelRecord, DeviceRecord, signal_generator_load_policy
from .steps.safety_shutdown import DGChannelShutdown, run_safety_shutdown


class _FakeGenerator:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    def set_burst_state(self, state: bool, *, channel: int) -> None:
        self.calls.append(("burst", channel))

    def set_mod_state(self, state: bool, *, channel: int) -> None:
        self.calls.append(("mod", channel))

    def setup_dc(self, value: float, *, channel: int) -> None:
        self.calls.append(("dc", channel))

    def set_output(self, state: bool, *, channel: int) -> None:
        self.calls.append(("output", channel))


class _FakeDriver:
    def __init__(self, resource: str, **kwargs) -> None:
        self.resource = resource
        self.kwargs = kwargs


class OutputPolicyTests(unittest.TestCase):
    def test_factory_passes_policy_to_every_generator_resource(self) -> None:
        mapping = load_mapping()
        resources = {
            config["resource"]: config
            for config in mapping.values()
            if config.get("instrument") == "signal_generator"
        }
        for resource, config in resources.items():
            model = str(config["model"]).upper()
            with self.subTest(resource=resource):
                with patch.dict(devices.SIGNAL_GENERATOR_DRIVERS, {model: _FakeDriver}):
                    generator = devices.create_signal_generator(resource, channel=1)
                self.assertEqual(
                    generator.kwargs["load_policy"],
                    signal_generator_load_policy(resource),
                )

    def test_load_policy(self) -> None:
        mapping = load_mapping()
        pump_resource = mapping["Pump_modulation"]["resource"]
        z_resource = mapping["Z_magnetic_field"]["resource"]
        self.assertEqual(
            signal_generator_load_policy(pump_resource),
            {1: 50.0, 2: "INF"},
        )
        self.assertEqual(
            signal_generator_load_policy(z_resource),
            {1: "INF", 2: "INF"},
        )
        probe_resource = mapping["Probe_AOM_Carrier"]["resource"]
        for mapping_key in (None, "Probe_AOM_Carrier"):
            with self.subTest(mapping_key=mapping_key):
                self.assertEqual(
                    signal_generator_load_policy(probe_resource, mapping_key),
                    {1: "INF", 2: "INF"},
                )

    def test_timing_channels_are_not_touched_by_shutdown(self) -> None:
        timing = _FakeGenerator()
        z_field = _FakeGenerator()
        report = run_safety_shutdown(
            dg_channels=(
                DGChannelShutdown(timing, 2, "Time_sequence_2", "共同触发"),
                DGChannelShutdown(z_field, 1, "Z_magnetic_field", "Z 场"),
            )
        )
        self.assertEqual(timing.calls, [])
        self.assertEqual(
            z_field.calls,
            [("burst", 1), ("mod", 1), ("dc", 1), ("output", 1)],
        )
        self.assertIn("Time_sequence_2", report.preserved_outputs)

    def test_explicit_timing_shutdown_overrides_preservation(self) -> None:
        timing = _FakeGenerator()
        report = run_safety_shutdown(
            dg_channels=(DGChannelShutdown(timing, 2, "Time_sequence_2", "共同触发"),),
            preserved_outputs=("Time_sequence_2",),
            shutdown_timing_outputs=("Time_sequence_2",),
        )
        self.assertEqual(timing.calls, [("burst", 2), ("mod", 2), ("dc", 2), ("output", 2)])
        self.assertNotIn("Time_sequence_2", report.preserved_outputs)
        self.assertIn("Time_sequence", report.preserved_outputs)

    def test_unregistered_key_does_not_block_zeroing_shutdown(self) -> None:
        zeroed = _FakeGenerator()
        report = run_safety_shutdown(
            dg_channels=(DGChannelShutdown(zeroed, 1, "retired_output", "未登记通道"),)
        )
        self.assertEqual(zeroed.calls, [("burst", 1), ("mod", 1), ("dc", 1), ("output", 1)])
        self.assertEqual(report.errors, ())

    def test_role_policy_keeps_other_nonoverlapping_carrier_channel_load(self) -> None:
        resource = "TCPIP0::192.0.2.33::INSTR"
        mapping = {key: {"instrument": "signal_generator", "resource": resource, "channel": channel}
                   for key, channel in (("Z_magnetic_field", 1), ("Pump_modulation", 2))}
        with patch.object(devices, "load_mapping", return_value=mapping), \
             patch("lab_workflows.instrument_config.load_mapping_document", return_value={"constraints": {
                 "colocation_groups": {}, "shared_channel_groups": {}}}):
            self.assertEqual(signal_generator_load_policy(resource, "Z_magnetic_field"), {1: "INF", 2: 50.0})
            self.assertEqual(signal_generator_load_policy(resource, "Pump_modulation"), {1: "INF", 2: 50.0})


class OutputOffOnErrorTests(unittest.TestCase):
    """写入失败后按 output_off_on_error 关输出；关断本身失败必须上报，不能静默吞掉。"""

    KEY = "test_voltage"

    def setUp(self) -> None:
        from . import instrument_control as control

        self.control = control
        self.instrument = Mock()
        self.record = DeviceRecord("fake", "DG900", "假信号源", "fake", "fake",
                                   channels=[ChannelRecord(2, self.KEY, "测试电压")])
        self.endpoint = SimpleNamespace(kind="channel", index=2)
        for module, name, kwargs in (
            (control.base, "load_safety_limits", {"return_value": {self.KEY: {"output_off_on_error": True}}}),
            (control.apply, "_connect", {"return_value": self.instrument}),
            (control.apply, "find_device", {"return_value": self.record}),
            (control.targets, "_connect", {"return_value": self.instrument}),
            (control.targets, "_resolve_control_target", {"return_value": (
                {"kind": "generator", "mapping_key": self.KEY}, self.record, self.endpoint)}),
            (control.targets, "_target_record", {"return_value": self.record}),
        ):
            patcher = patch.object(module, name, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)
        for module in (control.apply, control.targets):
            patcher = patch.object(module, "_apply_generator_connected", side_effect=ValueError("写入被拒"))
            patcher.start()
            self.addCleanup(patcher.stop)

    def _entries(self):
        yield "apply_generator_channel", lambda: self.control.apply_generator_channel("fake", 2, {"amplitude": 0.1})
        yield "apply_control_target_generator", lambda: self.control.apply_control_target_generator(
            self.KEY, "lib", "map", {"amplitude": 0.1})

    def test_output_is_switched_off_and_original_error_kept(self) -> None:
        for name, entry in self._entries():
            with self.subTest(entry=name):
                self.instrument.reset_mock()
                with self.assertRaisesRegex(ValueError, "写入被拒"):
                    entry()
                self.instrument.set_output.assert_called_once_with(False, 2)
                self.instrument.disconnect.assert_called_once()

    def test_failed_switch_off_is_reported_not_swallowed(self) -> None:
        self.instrument.set_output.side_effect = OSError("VISA 超时")
        for name, entry in self._entries():
            with self.subTest(entry=name):
                self.instrument.reset_mock(side_effect=False)
                with self.assertRaises(self.control.base.OutputShutdownFailed) as raised:
                    entry()
                message = str(raised.exception)
                for fragment in ("写入被拒", "关闭输出失败", "输出可能仍开启", "VISA 超时", self.KEY, "CH2"):
                    self.assertIn(fragment, message)
                self.assertIsInstance(raised.exception.__cause__, ValueError)
                self.instrument.disconnect.assert_called_once()

    def test_rule_without_switch_off_leaves_output_alone(self) -> None:
        self.control.base.load_safety_limits.return_value = {self.KEY: {}}
        for name, entry in self._entries():
            with self.subTest(entry=name):
                self.instrument.reset_mock()
                with self.assertRaisesRegex(ValueError, "写入被拒"):
                    entry()
                self.instrument.set_output.assert_not_called()


if __name__ == "__main__":
    unittest.main()
