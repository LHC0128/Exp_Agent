"""按显式测点列表运行 Y 偏置 K0 扫描，逐点分析并在首次失败时停止。

测点来自同目录 plan.json；每点调用运行目录 GUI 的已注册 rf-phase-sensitivity，
不直接连接仪器。成功判据：lab_client 退出码 0、运行目录 completion_status=completed、
安全收尾完成、离线分析产出 K0。失败或安全收尾异常立即停止，不自动重试。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = Path(__file__).resolve().parent
RUN_DIR = Path(os.environ.get("LAB_RUN_DIR", r"D:\Code\exp_agent_run"))
PYTHON = REPO_ROOT / "agent_exp_env" / "Scripts" / "python.exe"
RUNTIME_PYTHON = RUN_DIR / "agent_exp_env" / "Scripts" / "python.exe"
LAB_CLIENT = REPO_ROOT / "tools" / "lab_client.py"
EXPERIMENT = "rf-phase-sensitivity"

sys.path.insert(0, str(REPO_ROOT / "scripts" / "_shared"))
import rf_amplitude_scan_common as common  # noqa: E402


def last_json(text: str) -> dict:
    decoder = json.JSONDecoder()
    payloads = []
    index = text.find("{")
    while index != -1:
        try:
            payload, end = decoder.raw_decode(text[index:])
        except json.JSONDecodeError:
            index = text.find("{", index + 1)
            continue
        if isinstance(payload, dict):
            payloads.append(payload)
        index = text.find("{", index + max(end, 1))
    return payloads[-1] if payloads else {}


def run_point(vpp_mv: int, x_mv: int, y_mv: int, stage: str, timeout_s: int) -> dict:
    tag = f"k0_v{vpp_mv:04d}_x{x_mv:+04d}_y{y_mv:+04d}_{stage}"
    args = [str(PYTHON), str(LAB_CLIENT), "run", "--allow", EXPERIMENT,
            "--allow-param", "X_BIAS_V=-0.02:0.02",
            "--allow-param", f"Y_BIAS_V={y_mv / 1000:.6g}:{y_mv / 1000:.6g}",
            "--allow-param", "Y_RF_VPP=0.005:4.0",
            "--allow-param", f"RUN_TAG={tag}",
            "--allow-param", "PM_FREQUENCIES_HZ=1:10000",
            "--allow-param", "PM_TONE_DURATION_S=0.5:12",
            "--param", f"Y_RF_VPP={vpp_mv / 1000:.6g}",
            "--param", f"X_BIAS_V={x_mv / 1000:.6g}",
            "--param", f"Y_BIAS_V={y_mv / 1000:.6g}",
            "--param", f"RUN_TAG={tag}",
            "--param", "PM_FREQUENCIES_HZ=[10,103,203]",
            "--param", "PM_TONE_DURATION_S=1.2",
            "--param", "DEMOD0_DYNAMIC_RATE=20000",
            "--allow-param", "DEMOD0_DYNAMIC_RATE=20000:20000",
            "--timeout", str(timeout_s), EXPERIMENT]
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    started = time.time()
    proc = subprocess.run(args, cwd=REPO_ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env)
    text = (proc.stdout or "") + "\n" + (proc.stderr or "")
    payload = last_json(text)
    run_dir = payload.get("run_dir")
    shutdown = payload.get("safety_shutdown") or {}
    record = dict(vpp_mv=vpp_mv, x_mv=x_mv, y_mv=y_mv, stage=stage, tag=tag,
                  exit_code=proc.returncode, run_dir=run_dir,
                  elapsed_s=round(time.time() - started, 1),
                  safety_completed=shutdown.get("completed"),
                  safety_errors=(shutdown.get("errors") or []) + (shutdown.get("action_errors") or []),
                  raw_tail=text[-1200:])
    if run_dir:
        record["run_status"] = common.read_config(Path(run_dir)).get("completion_status")
        summary = Path(run_dir) / "results" / "phase_sensitivity_summary.json"
        before = summary.stat().st_mtime if summary.exists() else 0
        target = Path(run_dir).relative_to(RUN_DIR)
        analysis_env = dict(env, LAB_RUN_DIR=str(Path(run_dir)),
                            LAB_DATA_ROOT=str(RUN_DIR / "data"))
        analysis = subprocess.run([str(RUNTIME_PYTHON), common.spec("pulsed")["analysis_program"], str(target)],
                                  cwd=RUN_DIR, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", env=analysis_env)
        record["analysis_exit_code"] = analysis.returncode
        record["analysis_tail"] = ((analysis.stdout or "") + (analysis.stderr or ""))[-800:]
        record["summary_updated"] = summary.exists() and summary.stat().st_mtime > before
        if analysis.returncode == 0:
            row = common.load(Path(run_dir), "pulsed")
            record["metrics"] = dict(k0_mv_per_rad=row["k0_mv_per_rad"],
                                     floor_urad=row["floor_median"],
                                     bands=row["bands"])
    return record


def ok(record: dict) -> bool:
    return (record.get("exit_code") == 0 and record.get("run_status") == "completed"
            and record.get("safety_completed") is True and not record.get("safety_errors")
            and record.get("analysis_exit_code") == 0
            and isinstance((record.get("metrics") or {}).get("k0_mv_per_rad"), (int, float))
            and math.isfinite(record["metrics"]["k0_mv_per_rad"])
            and isinstance((record.get("metrics") or {}).get("floor_urad"), (int, float))
            and math.isfinite(record["metrics"]["floor_urad"]))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", default=str(SCRIPT_DIR / "plan.json"))
    parser.add_argument("--manifest", default=str(SCRIPT_DIR / "manifest.json"))
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--timeout", type=int, default=1200)
    args = parser.parse_args()
    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    points = plan["points"]
    if args.dry_run:
        for point in points:
            print(point)
        print(f"共 {len(points)} 点，预计 {len(points) * 6.3 / 60:.1f} h")
        return 0
    manifest_path = Path(args.manifest)
    runs = []
    done = set()
    if args.resume and manifest_path.exists():
        old = json.loads(manifest_path.read_text(encoding="utf-8"))
        runs = old.get("runs", [])
        done = {(r["vpp_mv"], r["x_mv"], r["y_mv"], r["stage"]) for r in runs if ok(r)}
    for point in points:
        key = (point["vpp_mv"], point["x_mv"], point["y_mv"], point["stage"])
        if key in done:
            print(f"跳过已完成 {key}", flush=True)
            continue
        print(f"开始 {key}", flush=True)
        record = run_point(point["vpp_mv"], point["x_mv"], point["y_mv"], point["stage"], args.timeout)
        record["ok"] = ok(record)
        runs.append(record)
        manifest = dict(plan=plan, runs=runs, updated_at=time.strftime("%Y-%m-%d %H:%M:%S"))
        tmp = manifest_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, manifest_path)
        print(json.dumps({k: record.get(k) for k in ("ok", "vpp_mv", "x_mv", "y_mv", "run_dir", "metrics")},
                         ensure_ascii=False), flush=True)
        if not record["ok"]:
            print("首次失败，停止；不自动重试。", flush=True)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
