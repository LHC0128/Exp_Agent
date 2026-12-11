"""ruff 只减不增基线：比较逻辑，以及仓库当前没有新增违规。"""

from tools import ruff_ratchet as ratchet


def test_compare_reports_increase_new_file_and_reduction():
    baseline = {"a.py": {"F401": 2, "BLE001": 1}, "gone.py": {"F841": 1}}
    current = {"a.py": {"F401": 1, "BLE001": 2}, "new.py": {"S110": 1}}
    added, reduced = ratchet.compare(baseline, current)
    assert added == ["a.py BLE001 1→2", "new.py S110 0→1"]
    assert reduced == ["a.py F401 2→1", "gone.py F841 1→0"]


def test_update_refuses_to_loosen_and_tightens(tmp_path, monkeypatch, capsys):
    path = tmp_path / "baseline.json"
    monkeypatch.setattr(ratchet, "BASELINE", path)
    monkeypatch.setattr(ratchet, "ROOT", tmp_path)
    monkeypatch.setattr(ratchet, "ruff_version", lambda: "9.9.9")
    ratchet.write_baseline({"a.py": {"F401": 2}}, "9.9.9", path)

    monkeypatch.setattr(ratchet, "current_counts", lambda: {"a.py": {"F401": 3}})
    assert ratchet.main(["--update"]) == 1
    assert ratchet.load_baseline(path)["counts"] == {"a.py": {"F401": 2}}

    monkeypatch.setattr(ratchet, "current_counts", lambda: {"a.py": {"F401": 1}})
    assert ratchet.main(["--update"]) == 0
    assert ratchet.load_baseline(path)["counts"] == {"a.py": {"F401": 1}}


def test_version_mismatch_requires_rebuild(tmp_path, monkeypatch):
    path = tmp_path / "baseline.json"
    monkeypatch.setattr(ratchet, "BASELINE", path)
    monkeypatch.setattr(ratchet, "ruff_version", lambda: "9.9.9")
    monkeypatch.setattr(ratchet, "current_counts", lambda: {})
    ratchet.write_baseline({}, "0.0.1", path)
    assert ratchet.main([]) == 1


def test_repository_has_no_new_ruff_violations():
    baseline = ratchet.load_baseline()
    assert baseline["ruff"] == ratchet.ruff_version(), "ruff 版本与基线不符，确认后运行 python -m tools.ruff_ratchet --rebuild"
    added, _ = ratchet.compare(baseline["counts"], ratchet.current_counts())
    assert not added, ("新增 ruff 违规（静默吞错或死代码），修掉后重跑：\n" + "\n".join(added))
