"""能力发现入口的只读契约测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from lab_workflows import steps
from lab_workflows.experiments import catalog, list_experiments
from lab_workflows.capabilities import discover

ROOT = Path(__file__).resolve().parents[1]


def _visible_ids():
    registered = {item.id: item.category for item in list_experiments()}
    return set(registered).difference(catalog.load_catalog(registered)["archived_experiments"])


def test_overview_is_compact_and_counts_are_live():
    result = discover()
    assert set(result) == {"categories"}
    categories = result["categories"]
    assert [item["category"] for item in categories] == [
        "experiments", "instruments", "components", "development", "scripts",
    ]
    for item in categories:
        assert item["title"]
        assert item["count"] > 0
        assert item["purpose"]
        assert (ROOT / item["development_entry"]).exists()
        assert (ROOT / item["research_entry"]).exists()
    counts = {item["category"]: item["count"] for item in categories}
    assert counts["experiments"] == len(_visible_ids())
    assert counts["instruments"] == 7
    assert counts["components"] == len(steps.__all__)


def test_experiments_entries_have_real_paths_similar_and_search():
    result = discover(category="experiments", limit=50)
    assert result["total"] == len(_visible_ids())
    items = {item["id"]: item for page in range(0, result["total"], 50)
             for item in discover(category="experiments", limit=50, offset=page)["items"]}
    assert set(items) == _visible_ids()
    assert "noise-spectrum-xy-demod3-r" not in items
    coil = items["coil-constant-calibration"]
    assert coil["category"] == "experiments"
    assert coil["definition"] and (ROOT / coil["definition"]).is_file()
    assert coil["documentation"] and (ROOT / coil["documentation"]).is_file()
    assert coil["analysis"] and (ROOT / coil["analysis"]).is_file()
    assert "coil-drive-characterization" in coil["similar"]
    assert coil["can_analyze"] is True
    assert all((ROOT / item["definition"]).is_file() for item in result["items"])

    zh = discover(category="experiments", query="线圈", limit=50)
    assert any(item["id"] == "coil-constant-calibration" for item in zh["items"])
    en = discover(category="experiments", query="pi width", limit=50)
    assert [item["id"] for item in en["items"]][:1] == ["pi-width-scan"]
    assert discover(category="experiments", query="demod3")["total"] == 0


def test_instruments_roles_models_and_factories_are_real():
    result = discover(category="instruments")
    assert result["total"] == 7
    lockin = discover(category="instruments", query="锁相")["items"]
    assert [item["id"] for item in lockin] == ["lockin_amplifier"]
    assert set(lockin[0]["models"]) == {"HF2", "MFLI"}
    assert lockin[0]["factory"] == "lab_workflows.devices.create_lockin"
    for driver in lockin[0]["drivers"]:
        assert driver["path"] and (ROOT / driver["path"]).is_file()
    by_id = {item["id"]: item for item in result["items"]}
    assert set(by_id["current_source"]["models"]) == {"GS200", "6221"}
    assert {"SDS", "DHO900"} <= set(by_id["oscilloscope"]["models"])
    gs200 = discover(category="instruments", query="GS200")["items"]
    assert [item["id"] for item in gs200] == ["current_source"]


def test_components_come_from_steps_and_expose_location_signature_tests():
    result = discover(category="components", query="锁相采集", limit=20)
    ids = [item["id"] for item in result["items"]]
    assert "initialize_lockin_inputs" in ids
    item = next(item for item in result["items"] if item["id"] == "initialize_lockin_inputs")
    assert item["module"] == "lab_workflows.steps.lockin"
    assert item["path"] == "lab_workflows/steps/lockin.py"
    assert isinstance(item["line"], int) and item["line"] > 0
    assert "instrument" in item["signature"]
    assert item["tests"]
    assert all((ROOT / path).is_file() for path in item["tests"])
    assert any(path.endswith("test_lockin.py") for path in item["tests"])

    window = discover(category="components", query="acquisition window", limit=20)["items"]
    window = next(item for item in window if item["id"] == "acquisition_window")
    assert window["path"] == "lab_workflows/steps/acquisition_window.py"
    assert window["line"] and (ROOT / window["path"]).is_file()

    uploaded = discover(category="components", query="upload_arbitrary", limit=20)["items"]
    assert [item["id"] for item in uploaded][0] == "upload_arbitrary"
    assert "ArbitraryWaveformSpec" in uploaded[0]["signature"]

    all_components = discover(category="components", limit=50)
    assert all_components["total"] == len(steps.__all__)
    for entry in all_components["items"]:
        assert entry["summary"] and entry["module"].startswith("lab_workflows.steps")
        assert entry["path"] and (ROOT / entry["path"]).is_file()


def test_development_entries_filter_real_paths_and_mark_local_agents():
    result = discover(category="development", limit=50)
    by_id = {item["id"]: item for item in result["items"]}
    assert {"exploration-scripts", "formal-experiment", "analysis", "shared-steps", "validation", "examples"} <= set(by_id)
    for item in result["items"]:
        assert item["paths"] and all((ROOT / path).exists() for path in item["paths"])
        assert all((ROOT / path).exists() for path in item["examples"])
        if any(path.startswith(".agents/") for path in item["paths"] + item["examples"]) or any(
            ".agents" in command for command in item["commands"]
        ):
            assert item["local_only"] is True
            assert ".agents" in item["summary"] and "仅本机" in item["summary"]
        else:
            assert item["local_only"] is False
    assert "tools.lab_scaffold script" in by_id["exploration-scripts"]["commands"][0]
    if (ROOT / ".agents/skills/expcodegen/scripts/scaffold_experiment.py").is_file():
        assert "tools.lab_scaffold experiment" in by_id["formal-experiment"]["commands"][0]
    validation = by_id["validation"]
    assert "python -m tools.check" in validation["commands"]
    assert "python -m tools.agent_check --changed --json" in validation["commands"]
    assert (ROOT / validation["paths"][0]).is_file()

    templates = discover(category="development", query="模板", limit=10)["items"]
    if (ROOT / ".agents").is_dir():
        assert [item["id"] for item in templates] == ["templates"]
        assert templates[0]["local_only"] is True
    else:
        assert "templates" not in by_id


def test_scripts_reuse_index_without_opening_scripts_and_support_bilingual_search():
    result = discover(category="scripts", limit=10)
    assert result["total"] > 20
    overview = next(item for item in discover()["categories"] if item["category"] == "scripts")
    assert result["total"] == overview["count"]

    coil = discover(category="scripts", query="coil", limit=50)["items"]
    assert any(item["group"] == "Coil_Constant_Calibration" for item in coil)
    zh = discover(category="scripts", query="线圈", limit=50)["items"]
    assert any(item["group"] == "Coil_Constant_Calibration" for item in zh)
    assert all(item["path"].startswith("scripts/") for item in coil)
    assert all((ROOT / item["path"]).exists() for item in coil)

    hardware = discover(category="scripts", query="gs200_wangwan", limit=10)["items"]
    assert hardware and hardware[0]["hardware_required"] is True
    offline = discover(category="scripts", query="rf_amplitude_compare", limit=10)["items"]
    assert offline and offline[0]["hardware_required"] is False


def test_pagination_and_bad_inputs():
    all_components = discover(category="components", limit=50)
    total = all_components["total"]
    page = discover(category="components", limit=5, offset=2)
    assert page["total"] == total
    assert page["limit"] == 5 and page["offset"] == 2
    assert [item["id"] for item in page["items"]] == [
        item["id"] for item in all_components["items"][2:7]
    ]
    beyond = discover(category="components", limit=5, offset=999)
    assert beyond["items"] == [] and beyond["total"] == total

    cross = discover(query="coil")
    assert cross["total"] > 0 and len(cross["items"]) <= 10
    assert any(item["category"] == "experiments" for item in cross["items"])
    assert any(item["category"] == "scripts" for item in cross["items"])
    assert all("category" in item for item in cross["items"])

    invalid = [
        {"category": "unknown"},
        {"category": ""},
        {"category": 1},
        {"query": ""},
        {"query": "   "},
        {"query": 1},
        {"limit": 0},
        {"limit": 51},
        {"limit": True},
        {"limit": "10"},
        {"offset": -1},
        {"offset": True},
        {"offset": "0"},
    ]
    for kwargs in invalid:
        with pytest.raises(ValueError):
            discover(**kwargs)


def test_study_discovery_keeps_paths_without_publishing_old_results():
    records = discover(category="scripts", query="coil_constant_diagnostics")["items"]
    assert any(item["path"].endswith("coil_constant_diagnostics/README.md") for item in records)
    assert all("待核对" in item["summary"] and "653.73" not in item["summary"] for item in records)
    assert discover(category="scripts", query="653.73")["total"] == 0
    assert discover(query="1116_181213_coil_const_fine")["total"] == 0
