"""只读知识索引与实验、记录的关联契约。"""

from pathlib import Path

import pytest

from .experiments import catalog, list_experiments
from .knowledge import knowledge
from .setups import SETUP_ENV_VAR

ROOT = Path(__file__).resolve().parents[1]


def test_notes_and_sources():
    index = knowledge(ROOT)
    assert {"coil-calibration", "pulse-area", "mx-phase", "shot-noise"} <= {card["id"] for card in index["items"]}
    ids = {item.id for item in list_experiments()}
    for card in index["items"]:
        assert "text" not in card and "sources" not in card
        assert set(card["experiments"]) <= ids
        detail, = knowledge(ROOT, topic=card["id"], detail=True)["items"]
        assert detail["text"] and detail["sources"]
        for reference in detail["sources"]:
            assert reference.startswith(("research/", "lab_workflows/", "scripts/", "docs/experiments/"))
            assert (ROOT / reference).is_file()


def test_method_is_readme_section_and_only_on_index_queries():
    method = knowledge(ROOT)["method"]
    assert (method["title"], method["path"]) == ("先估量级", "research/README.md")
    readme = (ROOT / "research" / "README.md").read_text(encoding="utf-8")
    assert method["text"] in readme and method["text"].startswith("回答物理问题")
    assert all(f"{step}. " in method["text"] for step in (1, 2, 3)) and "\n## " not in method["text"]
    assert len(method["text"].encode()) < 1500
    assert knowledge(ROOT, query="线圈")["method"] == method
    assert "method" not in knowledge(ROOT, topic="mx-phase")


def test_runs_live_in_evidence_notes():
    """运行目录与脚本链接写在带「实验记录」小节的笔记里。"""
    for card in knowledge(ROOT, detail=True)["items"]:
        if "evidence" not in card["categories"]:
            assert not card["runs"]
            assert not any(link.startswith("scripts/") for link in card["sources"])


def test_manual_record_is_local_to_its_note_and_section(tmp_path):
    directory = tmp_path / "research"
    directory.mkdir()
    (directory / "coil-calibration.md").write_text(
        "---\nexperiments: [coil-constant-calibration]\nquantities: [K_Hz_per_mA]\n"
        "runs:\n  coil-constant-calibration: [synthetic_run]\n---\n"
        "# 标定\n\n仅用于测试。\n\n## 物理图像\n\n参考线性模型。\n\n"
        "## 实验记录\n\n测试台甲，测试线圈乙，[合成记录](synthetic.md)。\n",
        encoding="utf-8",
    )
    (directory / "synthetic.md").write_text("仅测试", encoding="utf-8")
    record, = knowledge(tmp_path, query="synthetic_run", category="evidence", detail=True)["items"]
    assert record["runs"] == {"coil-constant-calibration": ["synthetic_run"]}
    assert "测试线圈乙" in record["text"]
    assert record["sources"] == ["research/synthetic.md"]
    theory, = knowledge(tmp_path, category="theory", detail=True)["items"]
    assert theory["sources"] == [] and "测试线圈乙" not in theory["text"]


def test_match_filters_and_page():
    assert knowledge(ROOT, offset=1, limit=1)["items"] == knowledge(ROOT)["items"][1:2]
    assert knowledge(ROOT, experiment_id="photon-shot-noise", query="K_Hz_per_mA")["total"] == 0
    assert knowledge(ROOT, query="K_Hz_per_mA")["items"][0]["id"] == "coil-calibration"
    mx, = knowledge(ROOT, category="theory", detail=True, query="DEFAULT_RESPONSE_FC_HZ")["items"]
    assert "实测带宽" in mx["text"] and "1.240" not in mx["text"]


def test_curated_notes_only_and_archived_label(tmp_path, monkeypatch):
    (tmp_path / "research").mkdir()
    (tmp_path / "research/private.md").write_text("内部草稿", encoding="utf-8")
    assert knowledge(tmp_path)["items"] == []
    archive = tmp_path / "catalog.yaml"
    archive.write_text("archived_experiments: [coil-constant-calibration]", encoding="utf-8")
    monkeypatch.setattr(catalog, "catalog_path", lambda: archive)
    cards = knowledge(ROOT, experiment_id="coil-constant-calibration")["items"]
    assert cards and all(card["archived_experiments"] == ["coil-constant-calibration"] for card in cards)


def test_current_card_is_returned_with_sources():
    card = knowledge(ROOT)["current"]
    ids = {item.id for item in list_experiments()}
    assert card["path"] == "research/current.yaml" and card["updated"]
    assert card["focus"] and card["anchors"]
    for item in card["focus"]:
        assert set(item["experiments"]) <= ids
    for item in card["parameters"]:
        assert item["status"] in {"confirmed", "recorded", "recalled"}
        if item["status"] == "recalled":
            assert item["note"]
        else:
            assert item["source_run"] and item["date"]
        if "coil" in item:
            assert isinstance(item["applicable"], bool)
            assert item["applicable"] or item["inapplicable_reason"]
    assert card["coils"]["path"] == "params/coils.yaml" and card["coils"]["coils"]
    assert {item["basis"] for item in card["anchors"]} <= {"theory", "historical", "measured"}
    # 主线 focus.now 的核心数值都有两批幅扫作来源。
    sources = {item["id"]: item.get("source_run") for item in card["parameters"]}
    for name in ("standard_floor_min", "sine_floor_4vpp", "sine_slope_4vpp", "sine_band_plateau"):
        assert sources[f"mx_amp_scan_{name}"] == [
            f"mx_rf_amplitude_sensitivity_scan/{run}" for run in ("1216_162300_mx_rf_amp", "1215_203941_mx_rf_amp")]
    # 按主题查笔记默认不重复附事实卡，with_card 才附。
    assert "current" not in knowledge(ROOT, topic="pulse-area")
    assert knowledge(ROOT, topic="pulse-area", with_card=True)["current"] == card


def _card(tmp_path, text):
    (tmp_path / "research").mkdir(exist_ok=True)
    (tmp_path / "research/current.yaml").write_text(text, encoding="utf-8")


def test_query_narrows_card_and_keeps_one_hop_relations(tmp_path):
    _card(tmp_path, """updated: 2026-12-18
focus:
  - {id: sine-main, question: 正弦控制提高相位灵敏度, experiments: [], since: 2026-12-14}
  - {id: pulse, question: π 脉冲拖尾, experiments: [], since: 2026-11-18}
parameters:
  - {id: beta_per_vpp, quantity: 正弦控制 β 标定, value: 0.655, unit: 1/Vpp, status: recalled, note: J₁ 零点原位标定}
  - {id: loop_r, quantity: 回路电阻, value: 72.8, unit: Ω, status: recalled, note: 按 beta_per_vpp 反推 K 不闭合}
  - {id: fc, quantity: 响应截止, value: 130, unit: Hz, status: recalled, note: 用户口径}
anchors:
  - {name: gamma, value: 7, unit: Hz/nT, use: 换算, basis: theory}
""")
    full = knowledge(tmp_path)["current"]
    assert "omitted" not in full and len(full["parameters"]) == 3
    card = knowledge(tmp_path, query="正弦控制")["current"]
    # loop_r 字面不含「正弦控制」，但说明里引用了命中的 beta_per_vpp，一跳关联带上。
    assert [item["id"] for item in card["parameters"]] == ["beta_per_vpp", "loop_r"]
    assert [item["id"] for item in card["focus"]] == ["sine-main"]
    assert card["anchors"] == [] and card["omitted"] == {"focus": 1, "parameters": 1, "anchors": 1}
    # 按主题查笔记时附的事实卡同样随 query 收窄。
    assert knowledge(tmp_path, query="正弦控制", topic="x", with_card=True)["current"] == card


@pytest.mark.parametrize("parameter, message", [
    ("{id: a, quantity: q, value: 1.0, unit: Hz, status: recorded}", "source_run"),
    ("{id: a, quantity: q, value: 1.0, unit: Hz, status: recalled}", "note"),
    ("{id: a, quantity: q, value: 1.0, unit: Hz, status: guessed}", "status"),
    ("{id: a, quantity: q, value: about 1, unit: Hz, status: recalled, note: n}", "数值"),
    ("{id: a, quantity: q, value: 1.0, unit: Hz, status: recorded, source_run: [], date: 2026-12-17}", "source_run"),
    ("{id: a, quantity: q, value: 1.0, unit: Hz, status: recorded, source_run: [r, ''], date: 2026-12-17}", "source_run"),
])
def test_card_rejects_entries_without_provenance(tmp_path, parameter, message):
    _card(tmp_path, f"updated: 2026-12-17\nparameters:\n  - {parameter}\n")
    with pytest.raises(ValueError, match=message):
        knowledge(tmp_path)


def test_new_note_is_discovered_without_code_change(tmp_path):
    _card(tmp_path, "updated: 2026-12-17\nanchors:\n  - {name: g, value: 7.0, unit: Hz/nT, basis: theory, use: 换算}\n"
                    "parameters:\n  - {id: a, quantity: q, value: 1.0, unit: Hz, status: recorded,"
                    " source_run: [t/r1, t/r2], date: 2026-12-17}\n")
    (tmp_path / "research/new-topic.md").write_text(
        "---\nexperiments: []\nquantities: [x]\nupdated: 2026-12-17\n---\n# 新课题\n\n摘要。\n\n## 物理图像\n\n一句话。\n",
        encoding="utf-8",
    )
    page = knowledge(tmp_path)
    assert [item["id"] for item in page["items"]] == ["new-topic"]
    assert page["items"][0]["updated"] == "2026-12-17"
    assert page["current"]["anchors"][0]["value"] == 7.0
    assert page["current"]["parameters"][0]["source_run"] == ["t/r1", "t/r2"]


@pytest.mark.parametrize("text, message", [
    ("updated: 2026-12-17\nparameters:\n  - {id: a, quantity: q, value: .nan, unit: Hz, status: recalled, note: n}\n", "有限"),
    ("updated: 2026-12-17\nparameters:\n  - {id: a, quantity: q, value: 1, unit: Hz, status: recorded, source_run: r, date: soon}\n", "日期"),
    ("updated: yesterday\n", "日期"),
    ("updated: 2026-12-17\nfocus:\n  - {id: f, question: '  ', experiments: [], since: 2026-12-17}\n", "question"),
    ("updated: 2026-12-17\nanchors:\n  - {name: g, value: 7, unit: 3, use: u}\n", "unit"),
    ("updated: 2026-12-17\nanchors:\n  - {name: g, value: 7, unit: Hz, use: u}\n", "basis"),
    ("updated: 2026-12-17\nanchors:\n  - {name: g, value: 7, unit: Hz, basis: guess, use: u}\n", "basis"),
    ("updated: [2026-12-17\n", "YAML"),
])
def test_card_rejects_malformed_values(tmp_path, text, message):
    _card(tmp_path, text)
    with pytest.raises(ValueError, match=message):
        knowledge(tmp_path)


_COIL_CARD = (
    "updated: 2026-12-18\nparameters:\n"
    "  - {id: k, quantity: K, value: 610, unit: Hz/mA, status: recalled, note: n, coil: z14}\n"
    "  - {id: beta, quantity: β, value: 0.655, unit: 1/Vpp, status: recalled, note: n, coil: [z14, hh-z], loop: z-a}\n"
    "  - {id: fc, quantity: fc, value: 130, unit: Hz, status: recalled, note: n}\n"
)


def _coil_setup(tmp_path, connection):
    _card(tmp_path, _COIL_CARD)
    params = tmp_path / "params"
    params.mkdir(exist_ok=True)
    (params / "coils.yaml").write_text(
        "schema_version: 1\ncoils:\n"
        "  z14: {label: Z 小线圈, axis: z, turns: 14, description: d, design_K: {value: 610, unit: Hz/mA, note: n}}\n"
        "  hh-z: {label: 亥姆霍兹 z, axis: z, description: d}\n"
        "  hh-x: {label: 亥姆霍兹 x, axis: x, description: d}\n"
        "loops:\n"
        "  z-a: {label: 直驱 A, series: [{name: 采样电阻, ohm: 10}], status: recorded, since: 2026-12-18}\n"
        "  z-b: {label: 直驱 B, series: [{name: 采样电阻, ohm: 20}], status: recorded, since: 2026-12-19}\n",
        encoding="utf-8")
    (params / "mapping.yaml").write_text(
        f"mapping:\n  Z_magnetic_field: {{device_id: dg, {connection}}}\n", encoding="utf-8")
    return knowledge(tmp_path)["current"]


def test_card_marks_parameters_by_connected_coil_and_loop(tmp_path, monkeypatch):
    monkeypatch.delenv(SETUP_ENV_VAR, raising=False)
    card = _coil_setup(tmp_path, "coil: [z14, hh-z], loop: z-a")
    k, beta, fc = card["parameters"]
    assert (k["applicable"], beta["applicable"]) == (True, True) and "applicable" not in fc
    assert card["coils"]["connections"] == {
        "Z_magnetic_field": {"coil": ["z14", "hh-z"], "loop": "z-a", "confirmed": False}}
    assert card["coils"]["coils"]["z14"] == {"label": "Z 小线圈", "axis": "z", "turns": 14,
                                              "design_K": {"value": 610, "unit": "Hz/mA"}}
    assert set(card["coils"]["loops"]) == {"z-a"}

    k, beta, _ = _coil_setup(tmp_path, "coil: z14, loop: z-b")["parameters"]
    assert k["applicable"] and not beta["applicable"] and "回路已改" in beta["inapplicable_reason"]
    k, beta, _ = _coil_setup(tmp_path, "coil: hh-x, loop: z-a")["parameters"]
    assert not k["applicable"] and "当前未接" in k["inapplicable_reason"] and not beta["applicable"]


def test_card_rejects_coil_references_missing_from_registry(tmp_path):
    _coil_setup(tmp_path, "coil: z14, loop: z-a")
    _card(tmp_path, _COIL_CARD.replace("coil: z14}", "coil: z99}"))
    with pytest.raises(ValueError, match="z99"):
        knowledge(tmp_path)
    _card(tmp_path, _COIL_CARD)
    (tmp_path / "params/coils.yaml").unlink()
    with pytest.raises(ValueError, match="缺少 params/coils.yaml"):
        knowledge(tmp_path)


@pytest.mark.parametrize("note, message", [
    ("---\nexperiments: [\n---\n# t\n\ns\n", "YAML"),
    ("---\nexperiments: []\nquantities: []\n---\n没有标题\n", "标题"),
])
def test_malformed_note_is_value_error(tmp_path, note, message):
    (tmp_path / "research").mkdir()
    (tmp_path / "research/bad-note.md").write_text(note, encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        knowledge(tmp_path)
