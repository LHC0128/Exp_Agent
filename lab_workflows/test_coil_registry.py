"""线圈台账：条目校验、映射标注、运行快照与参数适用性。"""

import datetime as dt
from pathlib import Path

import pytest
import yaml

from .coil_registry import (
    applicability,
    coil_snapshot,
    load_coil_registry,
    mapping_connections,
    unknown_references,
)
from .setups import all_setup_mapping_paths

ROOT = Path(__file__).resolve().parents[1]

REGISTRY = {
    "schema_version": 1,
    "coils": {
        "z14": {"label": "Z 小线圈", "axis": "z", "turns": 14, "description": "测试线圈",
                "design_K": {"value": 610, "unit": "Hz/mA"}},
        "hh-z": {"label": "亥姆霍兹 z", "axis": "z", "description": "测试线圈"},
    },
    "loops": {
        "z-a": {"label": "直驱 A", "series": [{"name": "采样电阻", "ohm": 10}, {"name": "串联电阻", "ohm": None}],
                "status": "recalled", "since": "2026-12-18", "note": "额定值"},
    },
}


def write_registry(root: Path, payload=REGISTRY) -> None:
    (root / "params").mkdir(exist_ok=True)
    (root / "params" / "coils.yaml").write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")


def test_repository_registry_and_every_setup_mapping_agree():
    registry = load_coil_registry(ROOT)
    assert registry is not None and registry["coils"]
    for setup_id, path in all_setup_mapping_paths(ROOT).items():
        mappings = yaml.safe_load(path.read_text(encoding="utf-8"))["mapping"]
        assert unknown_references(mapping_connections(mappings), registry) == [], setup_id


@pytest.mark.parametrize("patch, message", [
    ({"coils": {"Z14": {"label": "x", "axis": "z", "description": "x"}}}, "ID"),
    ({"coils": {"z14": {"label": "x", "axis": "w", "description": "x"}}}, "axis"),
    ({"coils": {"z14": {"label": "x", "axis": "z", "description": "x", "turns": 0}}}, "turns"),
    ({"loops": {"z-a": {"label": "x", "series": [], "status": "recalled", "since": "2026-12-18"}}}, "note"),
    ({"loops": {"z-a": {"label": "x", "series": [{"name": "R", "ohm": -1}], "status": "recorded",
                        "since": "2026-12-18"}}}, "ohm"),
    ({"loops": {"z-a": {"label": "x", "series": [], "status": "recorded", "since": "12-18"}}}, "since"),
    # YAML 会把没加引号的日期、数字读成别的类型。
    ({"loops": {"z-a": {"label": "x", "series": [], "status": "recorded", "since": "2026-12-18", "note": 72.8}}}, "note"),
    ({"coils": {"z14": {"label": "x", "axis": "z", "description": "x", "design_K": {
        "value": 1, "unit": "Hz/mA", "note": dt.date(2026, 12, 19)}}}}, "design_K.note"),
    ({"coils": {"z14": {"label": "x", "axis": "z", "description": "x", "geometry": [1]}}}, "geometry"),
    ({"coils": {"z14": {"label": "x", "axis": "z", "description": "x", "geometry": {"wire_angles_deg": 30}}}},
     "wire_angles_deg"),
])
def test_registry_rejects_malformed_entries(tmp_path, patch, message):
    write_registry(tmp_path, {**REGISTRY, **patch})
    with pytest.raises(ValueError, match=message):
        load_coil_registry(tmp_path)


def test_missing_registry_reads_as_none(tmp_path):
    assert load_coil_registry(tmp_path) is None


def test_mapping_marks_single_id_as_confirmed_and_list_as_candidates():
    connections = mapping_connections({
        "main_magnetic_field": {"coil": "z14"},
        "Z_magnetic_field": {"coil": ["z14", "hh-z"], "loop": "z-a"},
        "Pump_laser_power": {"description": "不是线圈"},
    })
    assert connections == {
        "main_magnetic_field": {"coil": "z14", "loop": None, "confirmed": True},
        "Z_magnetic_field": {"coil": ["z14", "hh-z"], "loop": "z-a", "confirmed": False},
    }


@pytest.mark.parametrize("entry, message", [
    ({"loop": "z-a"}, "没写 coil"),
    ({"coil": []}, "非空"),
    ({"coil": ["z14", "z14"]}, "重复"),
    ({"coil": "z14", "loop": "Z A"}, "ID"),
])
def test_mapping_rejects_malformed_coil_fields(entry, message):
    with pytest.raises(ValueError, match=message):
        mapping_connections({"Z_magnetic_field": entry})


def test_snapshot_copies_referenced_entries(tmp_path):
    write_registry(tmp_path)
    snapshot = coil_snapshot({"Z_magnetic_field": {"coil": ["z14", "hh-z"], "loop": "z-a"}}, tmp_path)
    assert snapshot["error"] is None
    assert set(snapshot["coils"]) == {"z14", "hh-z"}
    assert snapshot["loops"]["z-a"]["series"][0] == {"name": "采样电阻", "ohm": 10}
    assert snapshot["loops"]["z-a"]["since"] == "2026-12-18"


def test_snapshot_records_registry_problems_without_raising(tmp_path):
    mappings = {"Z_magnetic_field": {"coil": "z99", "loop": "z-a"}}
    assert "缺少 params/coils.yaml" in coil_snapshot(mappings, tmp_path)["error"]
    write_registry(tmp_path)
    snapshot = coil_snapshot(mappings, tmp_path)
    assert "z99" in snapshot["error"] and snapshot["loops"] == {"z-a": snapshot["loops"]["z-a"]}
    write_registry(tmp_path, {**REGISTRY, "coils": {"z14": {"label": "x", "axis": "w", "description": "x"}}})
    broken = coil_snapshot(mappings, tmp_path)
    assert "axis" in broken["error"] and broken["connections"]["Z_magnetic_field"]["coil"] == "z99"


def test_applicability_follows_connected_coil_and_loop():
    connections = {"Z_magnetic_field": {"coil": ["z14", "hh-z"], "loop": "z-a", "confirmed": False}}
    assert applicability("z14", None, connections) == (True, None)
    assert applicability(["z14", "hh-z"], "z-a", connections) == (True, None)
    applicable, reason = applicability("z14", "z-old", connections)
    assert not applicable and "回路已改" in reason
    applicable, reason = applicability("main", None, connections)
    assert not applicable and "当前未接" in reason
