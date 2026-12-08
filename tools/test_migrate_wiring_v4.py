"""接线清单拆分片段的无损性与拆分规则回归；只用临时根目录。"""

from pathlib import Path

import pytest
import yaml

from lab_workflows.wiring import read_wiring
from tools import migrate_wiring_v4 as tool


def link(a: str, b: str, label: str) -> dict:
    return {"a": {"device": a, "port": "出"}, "b": {"device": b, "port": "入"}, "label": label}


OBJECTS = [{"name": name, "ports": ["出", "入"], "settings": [{"name": "档位", "options": ["高", "低"]}]}
           for name in ("钟", "甲", "乙", "丙", "台")]
CLOCK = [link("钟", "甲", "10 MHz"), link("钟", "乙", "10 MHz")]
TRIGGER = link("甲", "乙", "共同外触发")
BENCH = [link("台", "丙", "功放输出 +"), link("丙", "台", "采样电压"), link("台", "甲", "同步触发"), link("甲", "台", "线圈驱动")]


def write(root: Path, targets: dict, **extra) -> None:
    (root / "params").mkdir(exist_ok=True)
    document = {"schema_version": 3, "objects": OBJECTS, "current": {"links": [], "settings": []}, "targets": targets, **extra}
    (root / "params" / "wiring.yaml").write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")


@pytest.fixture
def document(tmp_path):
    write(tmp_path, {
        "rf": {"links": [*CLOCK, TRIGGER, link("乙", "丙", "Y 磁场")], "settings": [{"device": "甲", "item": "档位", "value": "高"}]},
        "cc": {"links": [*CLOCK, TRIGGER, *BENCH], "settings": [{"device": "甲", "item": "档位", "value": "高"}]},
        "bench": {"links": BENCH, "settings": []},
    })
    return read_wiring(tmp_path)


def test_shared_items_split_by_subsystem_and_unique_items_stay_own(document):
    body = tool.migrate(document)
    assert list(body.fragments) == ["时钟分配", "触发与时序", "线圈驱动台", "其他"]
    assert [item.label for item in body.fragments["线圈驱动台"].links] == [item["label"] for item in BENCH]
    assert body.targets["rf"].use == ["时钟分配", "触发与时序", "其他"]
    assert body.targets["bench"].use == ["线圈驱动台"]
    assert [item.label for item in body.targets["rf"].links] == ["Y 磁场"]
    assert body.targets["bench"].links == []


def test_expansion_is_unchanged_and_body_saves(tmp_path, document):
    body = tool.migrate(document)
    for target_id, target in body.targets.items():
        parts = [body.fragments[name] for name in target.use]
        links = [item.key() for part in parts for item in part.links] + [item.key() for item in target.links]
        assert sorted(links, key=repr) == sorted((item.key() for item in document.expanded[target_id].links), key=repr)
    saved = tool.save_wiring(tmp_path, body)
    assert saved.issues == []
    assert saved.expanded.keys() == document.expanded.keys()


def test_single_item_groups_and_colliding_names(tmp_path):
    write(tmp_path, {
        "a": {"links": [*CLOCK, link("丙", "乙", "10 MHz 备用")], "settings": []},
        "b": {"links": [*CLOCK], "settings": []},
        "c": {"links": [link("丙", "乙", "10 MHz 备用"), link("台", "乙", "时钟 2"), link("台", "丙", "时钟 3")], "settings": []},
        "d": {"links": [link("丙", "乙", "10 MHz 备用"), link("台", "乙", "时钟 2"), link("台", "丙", "时钟 3")], "settings": []},
    })
    body = tool.migrate(read_wiring(tmp_path))
    assert list(body.fragments) == ["时钟分配（a、b）", "时钟分配（c、d）"]
    # 只在 a、c、d 中出现的单条连线不拆出片段。
    assert [item.label for item in body.targets["a"].links] == ["10 MHz 备用"]


def test_refuses_documents_that_already_have_fragments(tmp_path):
    write(tmp_path, {"a": {"links": CLOCK, "settings": []}, "b": {"links": CLOCK, "settings": []}})
    body = tool.migrate(read_wiring(tmp_path))
    tool.save_wiring(tmp_path, body)
    with pytest.raises(tool.MigrationError):
        tool.migrate(read_wiring(tmp_path))


def test_cli_writes_cache_only_unless_apply(tmp_path, document):
    source = tmp_path / "params" / "wiring.yaml"
    before = source.read_bytes()
    assert tool.main(["--root", str(tmp_path)]) == 0
    assert source.read_bytes() == before
    output = yaml.safe_load((tmp_path / ".cache" / "wiring-v4" / "wiring.yaml").read_text(encoding="utf-8"))
    assert output["schema_version"] == 4 and "base_revision" not in output
    assert "## 待核对" in (tmp_path / ".cache" / "wiring-v4" / "report.md").read_text(encoding="utf-8")
    assert tool.main(["--root", str(tmp_path), "--apply"]) == 0
    assert yaml.safe_load(source.read_text(encoding="utf-8"))["schema_version"] == 4
    assert (tmp_path / ".cache" / "wiring-v4" / "wiring.yaml.before-v4.bak").read_bytes() == before
