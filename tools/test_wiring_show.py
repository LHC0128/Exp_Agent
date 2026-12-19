"""wiring_show 的标准接线与端口表；只用临时根目录。"""

from pathlib import Path

import pytest
import yaml

from tools import wiring_show


PROFILES = {"schema_version": 1, "devices": [{
    "id": "device-source", "name": "信号源", "model": "DG4000", "device_library_id": "lib-source",
    "ports": [
        {"id": f"p-{name}", "name": name, "group": "ch1", "signal_type": "electrical", "connector": "BNC",
         "purpose": "", "direction": direction, "modes": [], "selected_mode": None}
        for name, direction in (("CH1 Output", "out"), ("CH1 External", "in"))
    ],
}]}
OBJECTS = [
    {"name": "线圈", "ports": ["驱动输入"], "settings": [{"name": "档位", "options": ["高", "低"]}]},
    {"name": "电阻", "ports": ["A", "B"], "settings": []},
]


def link(device_a: str, port_a: str, device_b: str, port_b: str, label: str = "") -> dict:
    return {"a": {"device": device_a, "port": port_a}, "b": {"device": device_b, "port": port_b}, "label": label}


def write(root: Path, fragments: dict) -> None:
    (root / "params").mkdir(exist_ok=True)
    (root / "params" / "device_ports.yaml").write_text(
        yaml.safe_dump(PROFILES, allow_unicode=True, sort_keys=False), encoding="utf-8")
    document = {
        "schema_version": 4, "objects": OBJECTS, "fragments": fragments,
        "current": {"links": [], "settings": []},
        "targets": {"demo": {"use": list(fragments)[:1], "links": [], "settings": []}},
    }
    (root / "params" / "wiring.yaml").write_text(
        yaml.safe_dump(document, allow_unicode=True, sort_keys=False), encoding="utf-8")


CLEAN = {
    "小场线圈": {"links": [link("信号源", "CH1 Output", "线圈", "驱动输入", "X 磁场")],
             "settings": [{"device": "线圈", "item": "档位", "value": "高"}]},
    "回路": {"links": [link("电阻", "B", "线圈", "驱动输入", "回路"),
                     link("线圈", "驱动输入", "信号源", "ch1 / CH1 Output", "重复")], "settings": []},
}
CONFLICT = {
    "小场线圈": {"links": [link("信号源", "CH1 Output", "线圈", "驱动输入", "X 磁场")], "settings": []},
    "线圈驱动台": {"links": [link("信号源", "CH1 Output", "电阻", "A", "直驱")], "settings": []},
}


def run(root: Path, *args: str) -> int:
    return wiring_show.main(["--root", str(root), *args])


def test_standard_prints_merged_plan_without_conflicts(tmp_path, capsys):
    write(tmp_path, CLEAN)
    assert run(tmp_path, "--standard") == 0
    out = capsys.readouterr().out
    assert "合并片段：小场线圈、回路" in out
    assert "标准接线：2 条连线，1 项设置" in out
    assert "冲突：无" in out


def test_ports_prints_markdown_table(tmp_path, capsys):
    write(tmp_path, CLEAN)
    assert run(tmp_path, "--ports") == 0
    out = capsys.readouterr().out
    assert "## 信号源" in out
    assert "| ch1 / CH1 Output | 线圈 · 驱动输入 | X 磁场 | □ |" in out
    assert "| ch1 / CH1 External | —（未接） |  | □ |" in out
    assert "| 电阻 · B | 线圈 · 驱动输入 | 回路 | □ |" in out
    assert "冲突" not in out


def test_conflicts_are_listed(tmp_path, capsys):
    write(tmp_path, CONFLICT)
    conflict = "端口 信号源 / ch1 / CH1 Output 在不同片段连到不同对端：线圈 / 驱动输入（小场线圈）；电阻 / A（线圈驱动台）"
    assert run(tmp_path, "--standard") == 0
    out = capsys.readouterr().out
    assert "冲突 1 项" in out and conflict in out
    assert run(tmp_path, "--ports") == 0
    out = capsys.readouterr().out
    assert "## 冲突（待裁决）" in out and conflict in out


@pytest.mark.parametrize("extra", [["demo"], ["--diff"]])
def test_standard_modes_reject_experiment_arguments(tmp_path, extra):
    write(tmp_path, CLEAN)
    with pytest.raises(SystemExit) as exit_info:
        run(tmp_path, "--ports", *extra)
    assert exit_info.value.code == 2
