"""rf_phase_response 三个 run_*_scan.py 扫描驱动共用的逐点执行、校验、日志与记录原语。"""
from __future__ import annotations
import argparse
import csv
import json
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable


def log(handle: Any, text: str) -> None:
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {text}"
    print(line, flush=True)
    handle.write(line + "\n")
    handle.flush()


def load_list(list_path: Path) -> list[dict[str, str]]:
    with list_path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    return sorted(rows, key=lambda row: int(row["order"]))


def direction_of(row: dict[str, str]) -> str:
    return str(row.get("direction") or "Y").upper()


def bounds(frozen: dict[str, float], ranges: dict[str, str]) -> dict[str, str]:
    """冻结参数取单点允许区间，本清单扫描量取清单内最小/最大值。"""
    out = {name: f"{value:g}:{value:g}" for name, value in frozen.items()}
    out.update(ranges)
    return out


def command(python: str, experiment: str, values: dict[str, Any], limits: dict[str, str]) -> list[str]:
    cmd = [python, "-m", "tools.lab_client", "run", experiment, "--allow", experiment]
    for name in values:
        cmd += ["--allow-param", f"{name}={limits[name]}"]
    for name in values:
        cmd += ["--param", f"{name}={values[name]}"]
    return cmd + ["--timeout", "600"]


def dry_run(handle: Any, cmd: list[str], *, repo: Path) -> bool:
    probe = cmd[:cmd.index("--timeout")] + ["--dry-run"]
    proc = subprocess.run(probe, cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        log(handle, f"预检失败退出码 {proc.returncode}: {(proc.stdout or proc.stderr)[-500:]}")
        return False
    log(handle, "预检通过")
    return True


def rows_of(run_dir: str | Path) -> int:
    path = Path(run_dir) / "raw" / "phase_response.csv"
    return sum(1 for _ in path.open(encoding="utf-8")) if path.is_file() else 0


def analyse_common(run_dir: str | Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """离线分析一轮 36 点相位响应，返回公共记录字段与完整 summary。"""
    from lab_workflows.experiment_modules.rf_phase_response.analysis import analyze

    summary = analyze(Path(run_dir))
    components = summary["components"]
    c0 = components["c0"]
    record = {
        "S_mV_per_deg": float(summary["sensitivity_max_v_per_deg"]) * 1e3,
        "c0_re_mV": c0["re_v"] * 1e3, "c0_im_mV": c0["im_v"] * 1e3, "c0_abs_mV": c0["abs_v"] * 1e3,
        "c1_mV": components["c_plus1"]["abs_v"] * 1e3, "cm1_mV": components["c_minus1"]["abs_v"] * 1e3,
        "fit_quality": summary.get("fit_quality"),
        "c0_arg_deg": c0["arg_deg"],
        "r_peak_v": max(point["R_mean_v"] for point in summary["points"]),
        "residual_mV": float(summary["residual_rms_v"]) * 1e3,
    }
    return record, summary


def run_scan(
    args: argparse.Namespace,
    *,
    repo: Path,
    python: str,
    experiment: str,
    process_dir: Path,
    result_dir: Path,
    log_dir: Path,
    title: str,
    point_values: Callable[[dict[str, str]], dict[str, Any]],
    limits_for: Callable[[list[dict[str, str]]], dict[str, str]],
    describe: Callable[[dict[str, str]], str],
    analyse: Callable[[str, Any], dict[str, Any]],
    record_extra: Callable[[dict[str, str]], dict[str, Any]],
) -> int:
    """按 runlist 逐点跑实验、校验产物、离线分析并追加 JSONL；首点失败即停不重试。"""
    log_dir.mkdir(parents=True, exist_ok=True)
    list_path = result_dir / "runlists" / f"{args.runlist}.csv"
    jsonl = process_dir / f"{args.runlist}_runs.jsonl"
    rows = load_list(list_path)
    limits = limits_for(rows)
    with (log_dir / f"{args.runlist}.log").open("a", encoding="utf-8") as handle:
        log(handle, f"===== {title} {args.runlist} 开始，共 {len(rows)} 点，从 order={args.start_order}")
        pending = [row for row in rows if int(row["order"]) >= args.start_order]
        if not dry_run(handle, command(python, experiment, point_values(pending[0]), limits), repo=repo):
            return 2

        for row in pending:
            started = datetime.now()
            log(handle, f"--- {describe(row)}")
            proc = subprocess.run(command(python, experiment, point_values(row), limits), cwd=repo,
                                  capture_output=True, text=True, encoding="utf-8", errors="replace")
            try:
                report = json.loads(proc.stdout)
            except ValueError:
                report = {}
            if proc.returncode != 0:
                log(handle, f"FAILED {row['tag']} 退出码 {proc.returncode}: {(proc.stdout or proc.stderr)[-400:]}")
                return 1
            run_dir = report.get("run_dir")
            if not run_dir:
                log(handle, f"FAILED {row['tag']} 报告缺 run_dir")
                return 1
            count = rows_of(run_dir)
            if count < 37:
                log(handle, f"FAILED {row['tag']} raw 只有 {count} 行")
                return 1
            try:
                result = analyse(run_dir, handle)
            except Exception as exc:
                log(handle, f"FAILED {row['tag']} 离线分析 {type(exc).__name__}: {exc}")
                return 1
            record = dict(result, order=int(row["order"]), tag=row["tag"], role=row["role"],
                          **record_extra(row), run_dir=str(run_dir), raw_rows=count,
                          status=report.get("status"),
                          safety_shutdown=(report.get("safety_shutdown") or {}).get("completed"),
                          started_at=started.isoformat(timespec="seconds"),
                          finished_at=datetime.now().isoformat(timespec="seconds"))
            with jsonl.open("a", encoding="utf-8") as out:
                out.write(json.dumps(record, ensure_ascii=False) + "\n")
            log(handle, f"OK {row['tag']} 用时 {int((datetime.now() - started).total_seconds())} s")
            time.sleep(2)
        log(handle, f"===== {title} {args.runlist} 完成 {len(pending)} 点")
    return 0
