"""脉冲构型：射频幅度 × X/Y 静态偏置的二维扫描驱动。

回答的问题：把 Y 射频幅度固定在灵敏度扫描的 20 点序列中的若干个（默认 6 个），在每个幅度下
扫 X/Y 静态偏置的小网格（5×5、步进 5 mV），看热图谷底（底噪最小处）随射频幅度怎么移动。
每个幅度跑完后再判一次「谷底是否贴边」，贴边就把窗口中心平移到该边点重跑一次（每个幅度最多一次）。

口径：
- 采集：rf-phase-sensitivity 的完整 A01–A06，但 A05 用快速口径（3 个频点 × 1.2 s，仅作 A06 前置），
  A06 仍默认 6 段 × 4 s，单点实测约 6 min。
- 指标：底噪 = 相位灵敏度谱按 1 Hz 一格合并后，1–1000 Hz 内最低 100 个频点的中位数
  （与 rf_amplitude_scan_common.floor_median 同一口径）；K0 取 A04 标定。
- 偏置窗口默认 X = −10…+10 mV、Y = +95…+115 mV，步进 5 mV，围绕现有最优 (0, +105)。

用法（开发目录）：
    python scripts/rf_phase_sensitivity/20261204_rf_vpp_xy_bias_scan/driver.py --dry-run
    python scripts/rf_phase_sensitivity/20261204_rf_vpp_xy_bias_scan/driver.py
    python scripts/rf_phase_sensitivity/20261204_rf_vpp_xy_bias_scan/driver.py --resume
    python scripts/rf_phase_sensitivity/20261204_rf_vpp_xy_bias_scan/driver.py --amplitudes 10,100,1000

失败处理：lab_client 退出码 3（安全收尾异常）或 2（预检/授权拒绝）立即停止；其余失败重试一次，
连续两次上机失败停止。每点采集后在运行目录里跑离线分析，分析失败只记录、不回滚已采数据。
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
SCRIPT_DIR = Path(__file__).resolve().parent
EXPERIMENT = "rf-phase-sensitivity"
ANALYSIS_PROGRAM = common.spec("pulsed")["analysis_program"]

# 灵敏度扫描的 20 点里先取的 6 个代表幅度（mVpp）：两端 + 交叉点 + 平台段。
DEFAULT_AMPLITUDES_MV = (10, 50, 150, 300, 600, 1000)
STEP_MV = 5
HALF_SPAN_MV = 10  # 5 点/轴，步进 5 mV
CENTER_X_MV = 0
CENTER_Y_MV = 105
# 窗口最多平移一次；平移后仍要留在授权范围内。
X_LIMIT_MV = (-20, 20)
Y_LIMIT_MV = (85, 130)
# 快速口径：A05 只留 3 个频点、每点 1.2 s（仅作 A06 的前置步骤）。
PM_FREQUENCIES = "[10,103,203]"
PM_TONE_DURATION_S = "1.2"
# A05/A06 的动态采样率：50 kSa/s 在这台机器上会丢数据（LabOne 报数据丢失、A05 时间戳非法），
# 降到 20 kSa/s 仍满足"至少 10 倍最高调相频率 1 kHz"的要求，实测可稳定跑完。
DYNAMIC_RATE = 20000
SECONDS_PER_POINT = 6.3 * 60

# 失败恢复：上一次运行失败后设备释放慢，短间隔重试会级联失败，所以先等再探，必要时重启 LabOne。
RETRY_DELAY_S = 90
SERVICE_SETTLE_S = 60
# 周期重启默认关闭：ziService 就是网页 UI 共用的那台数据服务器，重启会掐断网页会话。
# 只在失败恢复分支里、探测确认设备仍打不开时才重启一次。
DEFAULT_RESTART_EVERY = 0
CHECK_DEVICES = _RUN_DIR / "tools" / "check_devices.py"


def _probe_lockin() -> tuple[bool, str]:
    """只读探测 MFLI 能否打开（连接后立即断开），用于判断设备是否已释放。"""
    proc = subprocess.run([str(RUNTIME_PYTHON), str(CHECK_DEVICES), "--key", "lockin_demod1"],
                          cwd=str(_RUN_DIR), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    text = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode == 0, text.strip().splitlines()[-1][:200] if text.strip() else ""


def _restart_labone() -> bool:
    """重启本机 LabOne 服务，清掉数据服务器里的 DAQ 会话状态。"""
    proc = subprocess.run(["powershell", "-NoProfile", "-Command", "Restart-Service ziService -Force"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    return proc.returncode == 0


def _recover_lockin() -> bool:
    """失败后恢复：等释放 → 探测 → 仍不行就重启 LabOne 再探测。"""
    print(f"   等待 {RETRY_DELAY_S}s 让上一轮会话释放设备", flush=True)
    time.sleep(RETRY_DELAY_S)
    ok, detail = _probe_lockin()
    if ok:
        return True
    print(f"   设备探测失败（{detail}），重启 LabOne 服务", flush=True)
    restarted = _restart_labone()
    print(f"   LabOne 重启{'成功' if restarted else '失败'}，等待 {SERVICE_SETTLE_S}s", flush=True)
    time.sleep(SERVICE_SETTLE_S)
    ok, detail = _probe_lockin()
    print(f"   复查：{'正常' if ok else '仍失败（' + detail + '）'}", flush=True)
    return ok


def _save_manifest(path: Path, manifest: dict) -> None:
    """先写临时文件再替换：读图脚本同时读 manifest 时也不会写失败。"""
    text = json.dumps(manifest, ensure_ascii=False, indent=2)
    tmp = path.with_name(path.name + ".tmp")
    last: OSError | None = None
    for _ in range(8):
        try:
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, path)
            return
        except OSError as exc:
            last = exc
            time.sleep(0.4)
    raise last if last else OSError("manifest 写入失败")


def _axis(center_mv: int) -> list[int]:
    return [center_mv + STEP_MV * offset for offset in range(-2, 3)]


def _tag(value_mv: int) -> str:
    sign = "m" if value_mv < 0 else "p"
    return f"{sign}{abs(value_mv):03d}"


def _last_json(text: str) -> dict | None:
    """取输出里最后一个完整的 JSON 对象；lab_client 的结果是多行缩进打印的。"""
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


def _run_point(vpp_mv: int, x_mv: int, y_mv: int, timeout_s: int) -> dict:
    """跑一个 (幅度, X, Y) 点。"""
    tag = f"xy_v{vpp_mv:04d}_x{_tag(x_mv)}_y{_tag(y_mv)}"
    args = [
        str(PYTHON), str(LAB_CLIENT), "run",
        "--allow", EXPERIMENT,
        "--allow-param", "X_BIAS_V=-0.02:0.02",
        "--allow-param", "Y_BIAS_V=0.08:0.145",
        "--allow-param", "Y_RF_VPP=0.005:1.2",
        "--allow-param", f"RUN_TAG={tag}",
        "--allow-param", "PM_FREQUENCIES_HZ=1:10000",
        "--allow-param", "PM_TONE_DURATION_S=0.5:12",
        "--param", f"Y_RF_VPP={vpp_mv / 1000.0:.6g}",
        "--param", f"X_BIAS_V={x_mv / 1000.0:.6g}",
        "--param", f"Y_BIAS_V={y_mv / 1000.0:.6g}",
        "--param", f"RUN_TAG={tag}",
        "--param", "PM_FREQUENCIES_HZ=" + PM_FREQUENCIES,
        "--param", "PM_TONE_DURATION_S=" + PM_TONE_DURATION_S,
        "--allow-param", f"DEMOD0_DYNAMIC_RATE={DYNAMIC_RATE}:{DYNAMIC_RATE}",
        "--param", f"DEMOD0_DYNAMIC_RATE={DYNAMIC_RATE}",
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
    record = dict(vpp_mv=int(vpp_mv), x_mv=int(x_mv), y_mv=int(y_mv), tag=tag,
                  exit_code=proc.returncode, run_dir=payload.get("run_dir"),
                  elapsed_s=round(time.time() - started, 1),
                  status=payload.get("status"),
                  message=payload.get("message") or payload.get("error"))
    shutdown = payload.get("safety_shutdown") or {}
    record["safety_shutdown_completed"] = shutdown.get("completed")
    record["safety_errors"] = (shutdown.get("errors") or []) + (shutdown.get("action_errors") or [])
    # lab_client 对“会话内部失败”的退出码仍是 0，以运行目录里回存的 completion_status 为准。
    if record["run_dir"]:
        record["run_status"] = common.read_config(Path(record["run_dir"])).get("completion_status")
    record["raw_tail"] = text[-600:]
    return record


def _point_ok(record: dict | None) -> bool:
    """一个点算成功：退出码 0、拿到运行目录、且该目录标为 completed。"""
    if not record:
        return False
    return (record.get("exit_code") == 0 and bool(record.get("run_dir"))
            and record.get("run_status") == "completed")


def _analyze(run_dir: str) -> dict:
    """在运行目录里跑离线分析，产出 results/phase_noise.csv 与 summary。"""
    path = Path(run_dir)
    data_type = common.spec("pulsed")["data_type"]
    target = path.relative_to(_RUN_DIR) if path.is_absolute() else path
    summary = path / "results" / common.spec("pulsed")["summary_name"]
    existing = summary.stat().st_mtime if summary.exists() else 0.0
    env = dict(os.environ)
    env["LAB_RUN_DIR"] = str(path)
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("LAB_DATA_ROOT", str(_RUN_DIR / "data"))
    proc = subprocess.run([str(RUNTIME_PYTHON), ANALYSIS_PROGRAM, str(target)],
                          cwd=str(_RUN_DIR), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env)
    return dict(exit_code=proc.returncode,
                summary_written=summary.exists() and summary.stat().st_mtime > existing,
                tail=((proc.stdout or "") + (proc.stderr or ""))[-400:])


def _metrics(run_dir: str) -> dict:
    """从分析产物里取底噪、K0 与分频段中位。"""
    row = common.load(Path(run_dir), "pulsed")
    return dict(floor_urad=row["floor_median"], floor_se=row["floor_se"],
                k0_mv_per_rad=row["k0_mv_per_rad"],
                bands={name: row["bands"][name] for name in common.BAND_ORDER})


def _grid_floor(grid: list[tuple[int, int]], done: dict) -> list[dict]:
    cells = []
    for x_mv, y_mv in grid:
        record = done.get((x_mv, y_mv)) or {}
        cells.append(dict(x_mv=x_mv, y_mv=y_mv,
                          floor_urad=(record.get("metrics") or {}).get("floor_urad")))
    return cells


def _min_cell(cells: list[dict]) -> dict | None:
    valid = [cell for cell in cells if isinstance(cell["floor_urad"], (int, float))]
    return min(valid, key=lambda cell: cell["floor_urad"]) if valid else None


def _on_boundary(cell: dict, grid: list[tuple[int, int]]) -> bool:
    xs = sorted({x for x, _ in grid})
    ys = sorted({y for _, y in grid})
    return cell["x_mv"] in (xs[0], xs[-1]) or cell["y_mv"] in (ys[0], ys[-1])


def _inside_limits(x_mv: int, y_mv: int) -> bool:
    return X_LIMIT_MV[0] <= x_mv <= X_LIMIT_MV[1] and Y_LIMIT_MV[0] <= y_mv <= Y_LIMIT_MV[1]


def _window_inside_limits(center_mv: list[int]) -> bool:
    xs, ys = _axis(center_mv[0]), _axis(center_mv[1])
    return _inside_limits(xs[0], ys[0]) and _inside_limits(xs[-1], ys[-1])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="射频幅度 × X/Y 偏置二维扫描（快速口径）")
    parser.add_argument("--amplitudes", default=None,
                        help=f"幅度列表（mVpp，逗号分隔）；缺省 {','.join(map(str, DEFAULT_AMPLITUDES_MV))}")
    parser.add_argument("--center", default=f"{CENTER_X_MV},{CENTER_Y_MV}",
                        help="窗口中心 X,Y（mV），缺省 0,105")
    parser.add_argument("--timeout", type=int, default=1200, help="单点采集时限（s）")
    parser.add_argument("--restart-every", type=int, default=DEFAULT_RESTART_EVERY,
                        help=f"每完成 N 点重启一次 LabOne 清 DAQ 状态（0 关闭，缺省 {DEFAULT_RESTART_EVERY}）")
    parser.add_argument("--manifest", default=str(SCRIPT_DIR / "manifest.json"))
    parser.add_argument("--resume", action="store_true", help="跳过已有成功记录与分析的combinations")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划")
    args = parser.parse_args(argv)

    amplitudes = ([int(float(part)) for part in args.amplitudes.split(",")]
                  if args.amplitudes else list(DEFAULT_AMPLITUDES_MV))
    center_x, center_y = (int(float(part)) for part in args.center.split(","))
    xs, ys = _axis(center_x), _axis(center_y)
    grid = [(x, y) for y in ys for x in xs]
    manifest_path = Path(args.manifest)

    if args.dry_run:
        total = len(amplitudes) * len(grid)
        for vpp in amplitudes:
            print(f"[dry-run] {vpp:4d} mVpp：X={xs[0]:+d}…{xs[-1]:+d} mV，Y={ys[0]:+d}…{ys[-1]:+d} mV，"
                  f"{len(grid)} 点", flush=True)
        print(f"[dry-run] 共 {len(amplitudes)} 个幅度 × {len(grid)} 点 = {total} 轮，"
              f"预计 {total * SECONDS_PER_POINT / 3600:.1f} 小时（不含分析开销）", flush=True)
        return 0

    manifest = dict(experiment=EXPERIMENT, pm_frequencies=PM_FREQUENCIES,
                    pm_tone_duration_s=PM_TONE_DURATION_S, amplitudes_mv=amplitudes,
                    step_mv=STEP_MV, center=[center_x, center_y], grids=[], runs=[],
                    started_at=time.strftime("%Y-%m-%d %H:%M:%S"))
    done: dict[tuple[int, int, int], dict] = {}
    if args.resume and manifest_path.exists():
        previous = json.loads(manifest_path.read_text(encoding="utf-8"))
        for record in previous.get("runs", []):
            if not _point_ok(record) or not record.get("metrics"):
                continue
            key = (int(record["vpp_mv"]), int(record["x_mv"]), int(record["y_mv"]))
            done[key] = record
        manifest["runs"] = list(previous.get("runs", []))
        print(f"[resume] 已有 {len(done)} 个成功点", flush=True)

    consecutive_failures = 0
    since_restart = 0
    for vpp in amplitudes:
        window_center = [center_x, center_y]
        attempts = 0
        while True:
            attempts += 1
            xs, ys = _axis(window_center[0]), _axis(window_center[1])
            grid = [(x, y) for y in ys for x in xs]
            print(f"=== {vpp} mVpp 第 {attempts} 轮：X={xs[0]:+d}…{xs[-1]:+d}，"
                  f"Y={ys[0]:+d}…{ys[-1]:+d} ===", flush=True)
            for x_mv, y_mv in grid:
                key = (vpp, x_mv, y_mv)
                if key in done:
                    continue
                record = None
                for attempt in (1, 2):
                    print(f"--- vpp={vpp} X={x_mv:+d} Y={y_mv:+d} attempt={attempt} ---", flush=True)
                    record = _run_point(vpp, x_mv, y_mv, args.timeout)
                    record["attempts"] = attempt
                    if record["exit_code"] in (2, 3):
                        record["analysis"] = None
                        manifest["runs"].append(record)
                        manifest["aborted"] = f"退出码 {record['exit_code']} 立即停止：{record.get('message')}"
                        _save_manifest(manifest_path, manifest)
                        print(f"  退出码 {record['exit_code']}，停止扫描：{record.get('message')}", flush=True)
                        return 1
                    if _point_ok(record):
                        break
                    if attempt == 1 and not _recover_lockin():
                        print("   设备未恢复，该点按失败记录", flush=True)
                if _point_ok(record):
                    record["analysis"] = _analyze(record["run_dir"])
                    if record["analysis"]["exit_code"] == 0:
                        try:
                            record["metrics"] = _metrics(record["run_dir"])
                        except Exception as exc:  # noqa: BLE001 - 指标缺失不应中断整轮
                            record["metrics_error"] = str(exc)
                    consecutive_failures = 0
                else:
                    consecutive_failures += 1
                    record = record or {}
                if record:
                    manifest["runs"].append(record)
                manifest["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                _save_manifest(manifest_path, manifest)
                metrics = (record or {}).get("metrics") or {}
                print(f"    exit={(record or {}).get('exit_code')} "
                      f"floor={metrics.get('floor_urad')} k0={metrics.get('k0_mv_per_rad')}", flush=True)
                if _point_ok(record) and args.restart_every:
                    since_restart += 1
                    if since_restart >= args.restart_every:
                        print(f"   已连续完成 {since_restart} 点，重启 LabOne 服务清理 DAQ 状态", flush=True)
                        _restart_labone()
                        time.sleep(SERVICE_SETTLE_S)
                        since_restart = 0
                if consecutive_failures >= 2:
                    manifest["aborted"] = "连续两次上机失败"
                    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                                             encoding="utf-8")
                    print("连续两次上机失败，停止扫描", flush=True)
                    return 1
                if key in done:  # 重跑覆盖
                    done[key] = record
                elif _point_ok(record):
                    done[key] = record

            cells = _grid_floor(grid, {(x, y): done.get((vpp, x, y), {}) for x, y in grid})
            worst = _min_cell(cells)
            record_grid = dict(vpp_mv=vpp, attempt=attempts, center=list(window_center),
                               xs=list(xs), ys=list(ys), cells=cells,
                               min_cell=worst)
            manifest["grids"].append(record_grid)
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
            if worst is None:
                print(f"   {vpp} mVpp 没有任何可用指标，停止", flush=True)
                manifest["aborted"] = f"{vpp} mVpp 无指标"
                _save_manifest(manifest_path, manifest)
                return 1
            print(f"   谷底 X={worst['x_mv']:+d} Y={worst['y_mv']:+d} floor={worst['floor_urad']:.1f}", flush=True)
            if not _on_boundary(worst, grid) or attempts >= 2:
                break
            new_center = [worst["x_mv"], worst["y_mv"]]
            if not _window_inside_limits(new_center):
                print("   谷底贴边但平移后超出授权范围，保留当前窗口", flush=True)
                break
            print(f"   谷底贴边，窗口中心移到 ({new_center[0]:+d}, {new_center[1]:+d}) 重跑该幅度", flush=True)
            window_center = new_center

    manifest["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print("扫描完成：", manifest_path, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
