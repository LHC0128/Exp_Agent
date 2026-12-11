"""pyright 只减不增基线：报告解析、比较逻辑与基线收紧；不运行 pyright 本身（全仓分析过慢）。"""

from tools import pyright_ratchet as ratchet


def test_parse_report_counts_errors_by_file_and_rule(tmp_path):
    source = tmp_path / "pkg" / "mod.py"
    report = {"generalDiagnostics": [
        {"file": str(source), "severity": "error", "rule": "reportArgumentType"},
        {"file": str(source), "severity": "error", "rule": "reportArgumentType"},
        {"file": str(source), "severity": "error"},
        {"file": str(source), "severity": "warning", "rule": "reportUnusedExpression"},
    ]}
    assert ratchet.parse_report(report, tmp_path) == {
        "pkg/mod.py": {"reportArgumentType": 2, ratchet.UNNAMED_RULE: 1}}


def test_compare_reports_increase_new_file_and_reduction():
    baseline = {"a.py": {"reportCallIssue": 2, "reportIndexIssue": 1}, "gone.py": {"reportReturnType": 1}}
    current = {"a.py": {"reportCallIssue": 1, "reportIndexIssue": 2}, "new.py": {"reportArgumentType": 1}}
    added, reduced = ratchet.compare(baseline, current)
    assert added == ["a.py reportIndexIssue 1→2", "new.py reportArgumentType 0→1"]
    assert reduced == ["a.py reportCallIssue 2→1", "gone.py reportReturnType 1→0"]


def test_update_refuses_to_loosen_and_tightens(tmp_path, monkeypatch):
    path = tmp_path / "baseline.json"
    monkeypatch.setattr(ratchet, "BASELINE", path)
    monkeypatch.setattr(ratchet, "ROOT", tmp_path)
    monkeypatch.setattr(ratchet, "pyright_version", lambda: "9.9.9")
    ratchet.write_baseline({"a.py": {"reportCallIssue": 2}}, "9.9.9", path)

    monkeypatch.setattr(ratchet, "current_counts", lambda: {"a.py": {"reportCallIssue": 3}})
    assert ratchet.main(["--update"]) == 1
    assert ratchet.load_baseline(path)["counts"] == {"a.py": {"reportCallIssue": 2}}

    monkeypatch.setattr(ratchet, "current_counts", lambda: {"a.py": {"reportCallIssue": 1}})
    assert ratchet.main(["--update"]) == 0
    assert ratchet.load_baseline(path) == {"pyright": "9.9.9", "total": 1, "counts": {"a.py": {"reportCallIssue": 1}}}


def test_version_mismatch_requires_rebuild(tmp_path, monkeypatch):
    path = tmp_path / "baseline.json"
    monkeypatch.setattr(ratchet, "BASELINE", path)
    monkeypatch.setattr(ratchet, "pyright_version", lambda: "9.9.9")
    monkeypatch.setattr(ratchet, "current_counts", lambda: {})
    ratchet.write_baseline({}, "0.0.1", path)
    assert ratchet.main([]) == 1


def test_baseline_matches_locked_pyright_version():
    assert ratchet.load_baseline()["pyright"] == ratchet.pyright_version(), (
        "pyright 版本与基线不符，确认后运行 python -m tools.pyright_ratchet --rebuild")
