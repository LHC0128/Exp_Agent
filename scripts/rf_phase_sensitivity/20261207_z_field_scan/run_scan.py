"""主磁场（GS200）电流扫描：在固定射频幅度下逐点跑 rf-phase-sensitivity，找较优工作点。

每点只改 MAIN_FIELD_CURRENT_MA 与 RUN_TAG，X/Y 偏置固定（默认 X=0、Y=+105 mV），
A05 用快速口径（3 频点 × 1.2 s），A06 保持 6 段 × 4 s；每点采集后立即离线分析，
指标取底噪（1 Hz 合并后 1–1000 Hz 最低 100 个频点的中位数）与 A04 的 K0。

用法（开发目录）：
    python scripts/rf_phase_sensitivity/20261207_z_field_scan/run_scan.py --dry-run
    python scripts/rf_phase_sensitivity/20261207_z_field_scan/run_scan.py --resume
    python scripts/rf_phase_sensitivity/20261207_z_field_scan/run_scan.py --currents -0.068,-0.058,-0.048
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_RUN_DIR = Path(os.environ.get("LAB_RUN_DIR", r"D:\Code\exp_agent_run"))
_SHARED = _REPO_ROOT / "scripts" / "_shared"
if str(_SHARED) not in sys.path:
    sys.path.insert(0, str(_SHARED))

import rf_amplitude_scan_common as common  # noqa: E402

PYTHON = _REPO_ROOT / "agent_exp_env" / "Scripts" / "python.exe"
RUNTIME_PYTHON = _RUN_DIR / "agent_exp_env" / "Scripts" / "python.exe"
LAB_CLIENT = _REPO_ROOT / "tools" / "lab_client.py"
CHECK_DEVICES = _RUN_DIR / "tools" / "check_devices.py"
SCRIPT_DIR = Path(__file__).resolve().parent
EXPERIMENT = "rf-phase-sensitivity"
ANALYSIS_PROGRAM = common.spec("pulsed")["analysis_program"]

DEFAULT_CURRENTS_MA = (round(-0.068 + 0.01 * index, 3) for index in range(9))  # -0.068 … +0.012
DEFAULT_VPP_MV = 150
DEFAULT_X_MV = 0
DEFAULT_Y_MV = 105
PM_FREQUENCIES = "[10,103,203]"
PM_TONE_DURATION_S = "1.2"
RETRY_DELAY_S = 90
MAX_ATTEMPTS = 3
SECONDS_PER_POINT = 6.3 * 60


def _tag(current_ma: float) -> str:
    milli = int(round(current_ma * 1000))
    return f"zf_{'m' if milli < 0 else 'p'}{abs(milli):03d}"


def _last_json(text: str) -> dict | None:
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
    return payloads[-1] if payloads else None


def _run_point(current_ma: float, vpp_mv: int, x_mv: int, y_mv: int, timeout_s: int) -> dict:
    tag = _tag(current_ma)
    args = [
        str(PYTHON), str(LAB_CLIENT), "run",
        "--allow", EXPERIMENT,
        "--allow-param", "X_BIAS_V=-0.02:0.02",
        "--allow-param", "Y_BIAS_V=0.08:0.135",
        "--allow-param", "Y_RF_VPP=0.005:1.2",
        "--allow-param", "MAIN_FIELD_CURRENT_MA=-1:1",
        "--allow-param", f"RUN_TAG={tag}",
        "--allow-param", "PM_FREQUENCIES_HZ=1:10000",
        "--allow-param", "PM_TONE_DURATION_S=0.5:12",
        "--param", f"Y_RF_VPP={vpp_mv / 1000.0:.6g}",
        "--param", f"X_BIAS_V={x_mv / 1000.0:.6g}",
        "--param", f"Y_BIAS_V={y_mv / 1000.0:.6g}",
        "--param", f"MAIN_FIELD_CURRENT_MA={current_ma:.6g}",
        "--param", f"RUN_TAG={tag}",
        "--param", "PM_FREQUENCIES_HZ=" + PM_FREQUENCIES,
        "--param", "PM_TONE_DURATION_S=" + PM_TONE_DURATION_S,
        "--timeout", str(timeout_s),
        EXPERIMENT,
    ]
    started = time.time()
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(args, cwd=str(_REPO_ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env)
    text = (proc.stdout or "") + "\n" + (proc.stderr or "")
    payload = _last_json(text) or {}
    record = dict(current_ma=float(current_ma), vpp_mv=int(vpp_mv), x_mv=int(x_mv), y_mv=int(y_mv),
                  tag=tag, exit_code=proc.returncode, run_dir=payload.get("run_dir"),
                  elapsed_s=round(time.time() - started, 1),
                  status=payload.get("status"), message=payload.get("message") or payload.get("error"))
    shutdown = payload.get("safety_shutdown") or {}
    record["safety_shutdown_completed"] = shutdown.get("completed")
    if record["run_dir"]:
        record["run_status"] = common.read_config(Path(record["run_dir"])).get("completion_status")
    record["raw_tail"] = text[-600:]
    return record


def _point_ok(record: dict | None) -> bool:
    if not record:
        return False
    return (record.get("exit_code") == 0 and bool(record.get("run_dir"))
            and record.get("run_status") == "completed")


def _analyze(run_dir: str) -> dict:
    path = Path(run_dir)
    summary = path / "results" / common.spec("pulsed")["summary_name"]
    existing = summary.stat().st_mtime if summary.exists() else 0.0
    env = dict(os.environ)
    env["LAB_RUN_DIR"] = str(path)
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("LAB_DATA_ROOT", str(_RUN_DIR / "data"))
    proc = subprocess.run([str(RUNTIME_PYTHON), ANALYSIS_PROGRAM, str(path.relative_to(_RUN_DIR))],
                          cwd=str(_RUN_DIR), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env)
    return dict(exit_code=proc.returncode,
                summary_written=summary.exists() and summary.stat().st_mtime > existing)


def _metrics(run_dir: str) -> dict:
    row = common.load(Path(run_dir), "pulsed")
    return dict(floor_urad=row["floor_median"], floor_se=row["floor_se"],
                k0_mv_per_rad=row["k0_mv_per_rad"], h0_over_k0=row["h0_over_k0"],
                chi2_red=row["chi2_red"], quality=row["quality"],
                bands={name: row["bands"][name] for name in common.BAND_ORDER})


def _probe_lockin() -> bool:
    proc = subprocess.run([str(RUNTIME_PYTHON), str(CHECK_DEVICES), "--key", "lockin_demod1"],
                          cwd=str(_RUN_DIR), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    return proc.returncode == 0


def _recover() -> bool:
    print(f"   等待 {RETRY_DELAY_S}s 让设备释放", flush=True)
    time.sleep(RETRY_DELAY_S)
    if _probe_lockin():
        return True
    subprocess.run(["powershell", "-NoProfile", "-Command", "Restart-Service ziService -Force"],
                   capture_output=True)
    time.sleep(45)
    return _probe_lockin()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="GS200 主磁场电流扫描")
    parser.add_argument("--currents", default=None, help="电流列表（mA，逗号分隔）")
    parser.add_argument("--vpp", type=int, default=DEFAULT_VPP_MV, help="射频幅度 mVpp")
    parser.add_argument("--x", type=int, default=DEFAULT_X_MV, help="X 偏置 mV")
    parser.add_argument("--y", type=int, default=DEFAULT_Y_MV, help="Y 偏置 mV")
    parser.add_argument("--timeout", type=int, default=1200, help="单点采集时限（s）")
    parser.add_argument("--manifest", default=str(SCRIPT_DIR / "manifest.json"))
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    currents = ([float(part) for part in args.currents.split(",")] if args.currents
                else list(DEFAULT_CURRENTS_MA))
    manifest_path = Path(args.manifest)

    if args.dry_run:
        for current in currents:
            print(f"[dry-run] MAIN_FIELD_CURRENT_MA={current:+.3f} mA → {_tag(current)}", flush=True)
        print(f"[dry-run] 共 {len(currents)} 点 × 约 {SECONDS_PER_POINT/60:.1f} min ≈ "
              f"{len(currents) * SECONDS_PER_POINT / 3600:.1f} h；Vpp={args.vpp} mV，X={args.x}，Y={args.y}", flush=True)
        return 0

    manifest = dict(experiment=EXPERIMENT, vpp_mv=args.vpp, x_mv=args.x, y_mv=args.y,
                    pm_frequencies=PM_FREQUENCIES, pm_tone_duration_s=PM_TONE_DURATION_S,
                    runs=[], started_at=time.strftime("%Y-%m-%d %H:%M:%S"))
    done: dict[float, dict] = {}
    if args.resume and manifest_path.exists():
        previous = json.loads(manifest_path.read_text(encoding="utf-8"))
        for record in previous.get("runs", []):
            if _point_ok(record) and record.get("metrics"):
                done[round(float(record["current_ma"]), 6)] = record
        manifest["runs"] = list(previous.get("runs", []))
        print(f"[resume] 已有 {len(done)} 个成功点", flush=True)

    consecutive = 0
    for current in currents:
        key = round(float(current), 6)
        if key in done:
            continue
        record = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            print(f"--- {current:+.3f} mA attempt={attempt} ---", flush=True)
            record = _run_point(current, args.vpp, args.x, args.y, args.timeout)
            record["attempts"] = attempt
            if record["exit_code"] in (2, 3):
                manifest["runs"].append(record)
                manifest["aborted"] = f"退出码 {record['exit_code']} 立即停止"
                manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
                print(f"  退出码 {record['exit_code']}，停止", flush=True)
                return 1
            if _point_ok(record):
                break
            if attempt < MAX_ATTEMPTS and not _recover():
                print("   设备未恢复，记失败", flush=True)
                break
        if _point_ok(record):
            record["analysis"] = _analyze(record["run_dir"])
            if record["analysis"]["exit_code"] == 0:
                try:
                    record["metrics"] = _metrics(record["run_dir"])
                except Exception as exc:  # noqa: BLE001
                    record["metrics_error"] = str(exc)
            consecutive = 0
        else:
            consecutive += 1
            record = record or {}
        manifest["runs"].append(record)
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        metrics = (record or {}).get("metrics") or {}
        print(f"    exit={record.get('exit_code')} floor={metrics.get('floor_urad')} "
              f"k0={metrics.get('k0_mv_per_rad')}", flush=True)
        if consecutive >= 2:
            manifest["aborted"] = "连续两次上机失败"
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            print("连续两次上机失败，停止", flush=True)
            return 1
    print("扫描完成", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
