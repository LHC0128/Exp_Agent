"""驱动调用记录回归：只用假驱动类，不访问硬件。"""

import importlib
import unittest

from hardware_gate import journal
from hardware_gate.journal import JournalEntry, journaled, set_sink


@journaled
class FakeSource:
    def __init__(self, resource_string="USB0::FAKE::INSTR", channel=1):
        self.resource_string = resource_string
        self.channel = channel
        self.writes = []
        self._level = 0.0

    def set_amplitude(self, amplitude, channel=None):
        self.writes.append(("amp", amplitude, channel))

    def apply_wave(self, shape, channel=None, frequency=1.0):
        self.set_amplitude(1.0, channel=channel)
        self.set_frequency(frequency, channel=channel)

    def set_frequency(self, frequency, channel=None):
        self.writes.append(("freq", frequency, channel))

    def set_shape(self, shape, channel=None, **options):
        self.writes.append(("shape", shape, channel, options))

    def set_output(self, state, channel=None):
        if state == "boom":
            raise RuntimeError("驱动写入失败")
        self.writes.append(("out", state, channel))

    def upload_points(self, points):
        self.writes.append(("upload", len(points)))

    def get_level(self):
        return self._level

    def get_trace(self):
        return [1.0, 2.0]

    def query(self, command):
        return "raw"

    def _set_private(self, value):
        return value


@journaled
class FakeChild(FakeSource):
    def set_offset(self, offset):
        self.writes.append(("offset", offset))


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.entries: list[JournalEntry] = []
        self.previous = set_sink(None)

    def tearDown(self):
        set_sink(self.previous)

    def record(self):
        set_sink(self.entries.append)

    def test_without_sink_calls_pass_through_unchanged(self):
        source = FakeSource()
        source.set_amplitude(0.5, channel=2)
        self.assertEqual(source.writes, [("amp", 0.5, 2)])
        self.assertEqual(self.entries, [])

    def test_records_set_with_explicit_or_default_channel(self):
        self.record()
        source = FakeSource(channel=2)
        source.set_amplitude(0.12, channel=1)
        source.set_amplitude(0.3)
        first, second = self.entries
        self.assertEqual((first.device_type, first.resource, first.method, first.kind), (
            "FakeSource", "USB0::FAKE::INSTR", "set_amplitude", "set"))
        self.assertEqual((first.channel, first.args), (1, {"amplitude": 0.12}))
        self.assertEqual((second.channel, second.args), (2, {"amplitude": 0.3}))
        self.assertGreater(first.timestamp, 0)

    def test_failed_call_raises_and_is_not_recorded(self):
        self.record()
        source = FakeSource()
        with self.assertRaisesRegex(RuntimeError, "驱动写入失败"):
            source.set_output("boom")
        self.assertEqual(self.entries, [])
        source.set_output(True)
        self.assertEqual([e.args for e in self.entries], [{"state": True}])

    def test_nested_driver_calls_record_only_outer_call(self):
        self.record()
        source = FakeSource()
        source.apply_wave("SIN", channel=2, frequency=1000.0)
        self.assertEqual([e.method for e in self.entries], ["apply_wave"])
        self.assertEqual(self.entries[0].args, {"shape": "SIN", "frequency": 1000.0})
        self.assertEqual(len(source.writes), 2)
        source.set_frequency(5.0)
        self.assertEqual([e.method for e in self.entries], ["apply_wave", "set_frequency"])

    def test_keyword_options_are_recorded_one_by_one(self):
        self.record()
        FakeSource().set_shape("PULS", channel=2, freq=120e3, offset=2.5, points=[1, 2])
        self.assertEqual(self.entries[0].args, {"shape": "PULS", "freq": 120e3, "offset": 2.5, "points": "<2 values>"})
        self.assertEqual(self.entries[0].channel, 2)

    def test_reads_keep_scalars_and_skip_bulk_results(self):
        self.record()
        source = FakeSource()
        source._level = 3.5
        self.assertEqual(source.get_level(), 3.5)
        self.assertEqual(source.get_trace(), [1.0, 2.0])
        self.assertEqual(source.query("*IDN?"), "raw")
        self.assertEqual([(e.method, e.kind, e.value) for e in self.entries], [("get_level", "read", 3.5)])

    def test_sequence_arguments_are_summarized(self):
        self.record()
        FakeSource().upload_points(list(range(1000)))
        self.assertEqual(self.entries[0].args, {"points": "<1000 values>"})

    def test_sink_failure_is_counted_and_does_not_affect_driver(self):
        def broken(_entry):
            raise ValueError("接收端故障")

        set_sink(broken)
        before = journal.dropped_count()
        source = FakeSource()
        source.set_amplitude(0.2)
        self.assertEqual(source.writes, [("amp", 0.2, None)])
        self.assertEqual(journal.dropped_count(), before + 1)

    def test_private_and_unmatched_methods_are_not_wrapped(self):
        self.assertFalse(hasattr(FakeSource.query, "__journaled__"))
        self.assertFalse(hasattr(FakeSource._set_private, "__journaled__"))
        self.assertEqual(FakeSource.set_output.__journaled__, "set")
        self.assertEqual(FakeSource.get_level.__journaled__, "read")
        self.assertEqual(FakeSource.set_amplitude.__name__, "set_amplitude")

    def test_serial_drivers_are_identified_by_port(self):
        @journaled
        class FakeSerial:
            port = "COM13"

            def set_enable(self, enable, channel=1):
                pass

        self.record()
        FakeSerial().set_enable(True)
        self.assertEqual((self.entries[0].resource, self.entries[0].channel), ("COM13", 1))

    def test_subclass_inherits_wrapping_without_double_records(self):
        self.record()
        child = FakeChild()
        child.set_offset(0.1)
        child.set_amplitude(0.2)
        self.assertEqual([(e.device_type, e.method) for e in self.entries],
                         [("FakeChild", "set_offset"), ("FakeChild", "set_amplitude")])


#: 所有真实仪器驱动类都必须挂上记录装饰器，新增驱动时在此登记。
DRIVER_CLASSES = (
    ("signal_generator.dg4000", "DG4000Instrument"),
    ("signal_generator.dg900", "DG900Instrument"),
    ("gs200.instrument", "GS200Instrument"),
    ("keithley_6221.instrument", "Keithley6221Instrument"),
    ("tec_controller.instrument", "TECInstrument"),
    ("toptica_laser.instrument", "DLCProInstrument"),
    ("lockin_amplifier.base", "LockinInstrument"),
    ("sds_acquisition.instrument", "SDSInstrument"),
    ("dho900.instrument", "DHO900Instrument"),
    ("aigtek_1200b.instrument", "Aigtek1200BInstrument"),
)


class DriverRegistrationTests(unittest.TestCase):
    def test_every_driver_class_is_journaled(self):
        for module_name, class_name in DRIVER_CLASSES:
            with self.subTest(driver=class_name):
                cls = getattr(importlib.import_module(module_name), class_name)
                self.assertTrue(vars(cls).get("__journaled_class__"), f"{class_name} 未挂 @journaled")
                setters = [name for name, member in vars(cls).items()
                           if journal.method_kind(name) == "set" and callable(member)]
                self.assertTrue(setters, f"{class_name} 没有可记录的设置方法")
                for name in setters:
                    self.assertEqual(getattr(cls, name).__journaled__, "set", f"{class_name}.{name}")

    def test_connect_and_raw_io_are_never_wrapped(self):
        for module_name, class_name in DRIVER_CLASSES:
            cls = getattr(importlib.import_module(module_name), class_name)
            for name in ("connect", "disconnect", "write", "query", "read_raw", "poll"):
                member = vars(cls).get(name)
                if member is not None:
                    self.assertFalse(hasattr(member, "__journaled__"), f"{class_name}.{name}")


if __name__ == "__main__":
    unittest.main()
