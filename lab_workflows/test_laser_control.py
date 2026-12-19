"""DLC pro 写入路径：真实限值文件与驱动，通信用假客户端。"""

import pytest

from lab_workflows.common import load_safety_limits
from lab_workflows.instrument_control import targets
from toptica_laser import DLCProInstrument

TARGET = "probe_laser"
LASER = "laser1:"
CURRENT, TEMPERATURE, PZT = LASER + "dl:cc:current-set", LASER + "dl:tc:temp-set", LASER + "scan:offset"


class FakeClient:
    """2026-12-19 真机只读回读到的状态；没列出的参数返回 0。"""

    def __init__(self):
        self.values = {
            "serial-number": "DLC PRO_53043", LASER + "dl:serial-number": "24105",
            "emission": True, LASER + "dl:cc:current-clip": 392.0, CURRENT: 229.28464997316897, TEMPERATURE: 29.9,
            PZT: 69.11462611667463, LASER + "scan:amplitude": 4.2510502332409175, LASER + "scan:enabled": False,
        }
        self.writes = []

    def get(self, name):
        return self.values.get(name, 0)

    def set(self, name, value):
        self.writes.append(name)
        self.values[name] = value

    def close(self):
        pass


@pytest.fixture
def client(monkeypatch):
    fake = FakeClient()

    def connect(record):
        instrument = DLCProInstrument("192.0.2.1")
        instrument._client = fake
        return instrument

    monkeypatch.setattr(targets, "_connect", connect)
    return fake


def apply_from_page(client, **changes):
    """页面把五项设定一起提交，没改的项是回读值。"""
    catalog = targets.list_control_targets()
    return targets.apply_control_target_laser(TARGET, catalog["device_library_revision"], catalog["physical_mapping_revision"], {
        "current_set_ma": client.values[CURRENT], "temperature_set_c": client.values[TEMPERATURE], "pzt_voltage_v": client.values[PZT],
        "scan_amplitude_vpp": client.values[LASER + "scan:amplitude"], "scan_enabled": client.values[LASER + "scan:enabled"], **changes,
    })


def test_driver_limits_match_the_safety_file():
    rules = load_safety_limits()
    driver = DLCProInstrument
    assert {key: (rules[key]["min"], rules[key]["max"]) for key in rules if key.startswith("probe_laser_")} == {
        "probe_laser_current": (driver.CURRENT_MIN_MA, driver.CURRENT_MAX_MA),
        "probe_laser_temperature": (driver.TEMPERATURE_MIN_C, driver.TEMPERATURE_MAX_C),
        "probe_laser_pzt_voltage": (driver.PZT_MIN_V, driver.PZT_MAX_V),
        "probe_laser_scan_amplitude": (driver.SCAN_AMPLITUDE_MIN_VPP, driver.SCAN_AMPLITUDE_MAX_VPP),
    }


def test_changing_only_the_pzt_works_at_the_present_operating_point(client):
    apply_from_page(client, pzt_voltage_v=70.0)
    assert (client.values[PZT], client.values[TEMPERATURE]) == (70.0, 29.9)


@pytest.mark.parametrize("temperature", [20.3, 28.9, 31.1])
def test_temperature_outside_the_limit_writes_nothing(client, temperature):
    with pytest.raises(ValueError, match="probe_laser_temperature"):
        apply_from_page(client, pzt_voltage_v=70.0, temperature_set_c=temperature)
    assert client.writes == []
