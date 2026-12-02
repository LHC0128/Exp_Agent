"""Mx 标准射频相位灵敏度在不同 Y 静态偏置下的扫描驱动：逐点跑 mx-standard-rf-phase-sensitivity。

回答的问题：保持其余工作点不变，只把 Y 静态偏置（Y_BIAS_V，MFLI Signal Output 1 的
载波直流偏置）从 -50 扫到 +50 mV，看 A06 折算的相位灵敏度（µrad/√Hz）是否与 Y 偏置有关。

偏置点：-50/-30/-10/0/+10/+30/+50 mV（共 7 点，含 0；步进 20 不落在 0 上，按用户要求补 0）。
每点跑一轮完整 A01–A06 默认口径（A05 全 37 个调相频点、A06 4×4 s），单点约 11–13 min。

工作点：默认参数文件已把 CAL_B_HZ 改为 279.7（标定截距 + 60 Hz，Larmor 比载波低 60 Hz），
对应 GS200 0.4257 mA；零失谐 219.7 处 A05 频响是双极点，√Lorentzian 拟合 chi2_red ≈ 80，
−60 Hz 处才拟合成单极点（chi2_red ≈ 0.58）。脚本每点只改 Y_BIAS_V 与 RUN_TAG。

用法（开发目录，GUI 在运行目录里跑）：
    python scripts/mx_standard_rf_phase_sensitivity/20261202_y_bias_scan/run_scan.py --dry-run
    python scripts/mx_standard_rf_phase_sensitivity/20261202_y_bias_scan/run_scan.py
    python scripts/mx_standard_rf_phase_sensitivity/20261202_y_bias_scan/run_scan.py --resume

失败处理：lab_client 退出码 3（安全收尾异常）或 2（预检/授权拒绝）立即停止整个扫描；
其余失败重试一次，仍失败即计一次上机失败，连续两次上机失败停止。
每点采集结束后在运行目录里跑离线分析（experiments/MxStandardRfPhaseSensitivity_plot.py），
产出 results/summary.json 与四张图；分析失败只记录，不回滚已采数据。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
PYTHON = REPO / "agent_exp_env" / "Scripts" / "python.exe"
LAB_CLIENT = REPO / "tools" / "lab_client.py"

# 运行目录：GUI 与真实数据都在这台机器上；开发目录只放代码与离线分析。
RUN_DIR = Path(os.environ.get("LAB_RUN_DIR", r"D:\Code\exp_agent_run"))
DATA_SUBDIR = Path("data") / "mx_standard_rf_phase_sensitivity"

EXPERIMENT = "mx-standard-rf-phase-sensitivity"
Y_MV = (-50, -30, -10, 0, 10, 30, 50)
ALLOW_PARAM_Y = "Y_BIAS_V=-0.055:0.055"
# 只认 −60 Hz 工作点的数据；早期 219.7 的试点运行留在同一数据目录里，靠这个值区分。
EXPECTED_CAL_B_HZ = 279.7


def _tag(y_mv: int) -> str:
    """运行标签：yb_m050 / yb_000 / yb_p050 形式，进入运行目录名。"""
    if y_mv == 0:
        return "yb_000"
    return f"yb_{'m' if y_mv < 0 else 'p'}{abs(y_mv):03d}"


def _last_json(text: str) -> dict | None:
    """取输出里最后一个含 run_dir 的 JSON 对象（lab_client 结束时会整块打印会话报告）。"""
    decoder = json.JSONDecoder()
    best = None
    index = 0
    while True:
        start = text.find("{", index)
        if start < 0:
            return best
        try:
            obj, end = decoder.raw_decode(text[start:])
        except json.JSONDecodeError:
            index = start + 1
            continue
        if isinstance(obj, dict) and "run_dir" in obj:
            best = obj
        index = start + max(end, 1)


def _read_config_value(run_path: Path, key: str) -> float | None:
    """从 experiment_config.yaml 读一个顶层参数值。"""
    config = run_path / "experiment_config.yaml"
    if not config.exists():
        return None
    for line in config.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if stripped.startswith(key + ":"):
            try:
                return float(stripped.split(":", 1)[1].strip())
            except ValueError:
                return None
    return None


def _run_point(y_mv: int, timeout_s: int) -> dict:
    tag = _tag(y_mv)
    args = [
        str(PYTHON), str(LAB_CLIENT), "run",
        "--allow", EXPERIMENT,
        "--allow-param", ALLOW_PARAM_Y,
        "--allow-param", f"RUN_TAG={tag}",
        "--param", f"Y_BIAS_V={y_mv / 1000.0:g}",
        "--param", f"RUN_TAG={tag}",
        "--timeout", str(timeout_s),
        EXPERIMENT,
    ]
    proc = subprocess.run(args, cwd=str(REPO), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    text = (proc.stdout or "") + "\n" + (proc.stderr or "")
    payload = _last_json(text) or {}
    record = dict(y_mv=y_mv, tag=tag, exit_code=proc.returncode,
                  run_dir=payload.get("run_dir"), attempts=[])
    run_dir = payload.get("run_dir")
    if run_dir:
        # 采集已经跑完，解析失败不能吞掉这一点的结果：逐项取，出错只记 parse_error。
        try:
            path = Path(run_dir)
            record["run_name"] = path.name
            record["cal_b_hz"] = _read_config_value(path, "CAL_B_HZ")
            shutdown = payload.get("safety_shutdown") or {}
            record["safety_shutdown_completed"] = shutdown.get("completed")
            record["safety_errors"] = (shutdown.get("errors") or []) + (shutdown.get("action_errors") or [])
            # lab_client 的会话报告里 step_states 是 {步骤: {status, ...}} 字典，job 的 steps 是列表。
            step_states = payload.get("step_states")
            if not isinstance(step_states, dict):
                raw_steps = payload.get("steps")
                step_states = raw_steps if isinstance(raw_steps, dict) else {}
            record["steps"] = {key: (value.get("status") if isinstance(value, dict) else None)
                               for key, value in step_states.items()}
            record["status"] = payload.get("completion_status") or payload.get("status")
        except Exception as exc:  # noqa: BLE001 - 解析异常不得掩盖已完成的采集
            record["parse_error"] = f"{type(exc).__name__}: {exc}"
    record["raw_tail"] = text[-1500:]
    return record


def _analyze(record: dict) -> dict:
    """在运行目录里跑离线分析，产出 results/summary.json 与四张图。"""
    name = record.get("run_name")
    if not name:
        return dict(exit_code=None, error="没有运行目录名，跳过分析")
    python = RUN_DIR / "agent_exp_env" / "Scripts" / "python.exe"
    target = DATA_SUBDIR / name
    args = [str(python), "experiments/MxStandardRfPhaseSensitivity_plot.py", str(target)]
    proc = subprocess.run(args, cwd=str(RUN_DIR), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    result = dict(exit_code=proc.returncode,
                  tail=((proc.stdout or "") + (proc.stderr or ""))[-800:])
    summary = RUN_DIR / target / "results" / "summary.json"
    result["summary_exists"] = summary.exists()
    if summary.exists():
        try:
            payload = json.loads(summary.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            result["summary_error"] = str(exc)
        else:
            band = payload.get("band_3_50_hz") or {}
            result["quality_passed"] = payload.get("quality_passed")
            result["referral_quality"] = payload.get("referral_quality")
            result["band_3_50_urad"] = band.get("y_over_slope_rad_per_sqrt_hz")
            fit = payload.get("transfer_lorentzian_fit") or {}
            result["lorentzian_chi2_red"] = fit.get("chi2_red")
    return result


def _compare() -> dict:
    """每点之后刷新一次跨点对照（表 + 两张图），让已完成偏置的趋势立刻可见。"""
    args = [str(PYTHON), str(Path(__file__).with_name("compare.py")),
            "--data-root", str(RUN_DIR / "data")]
    proc = subprocess.run(args, cwd=str(REPO), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    text = (proc.stdout or "") + (proc.stderr or "")
    return dict(exit_code=proc.returncode, table=text[-1200:])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Y 静态偏置扫描（完整 A01–A06 口径）")
    parser.add_argument("--timeout", type=int, default=1800, help="单点采集时限（s）")
    parser.add_argument("--analysis-timeout", type=int, default=900, help="单点离线分析时限（s）")
    parser.add_argument("--out", default=str(Path(__file__).with_name("manifest.json")))
    parser.add_argument("--resume", action="store_true", help="跳过 manifest 里已成功的偏置点")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    out = Path(args.out)
    done: set[int] = set()
    manifest = dict(experiment=EXPERIMENT, cal_b_hz=EXPECTED_CAL_B_HZ, y_mv=list(Y_MV),
                    runs=[], started_at=time.strftime("%Y-%m-%d %H:%M:%S"))
    if args.resume and out.exists():
        previous = json.loads(out.read_text(encoding="utf-8"))
        for item in previous.get("runs") or []:
            if item.get("exit_code") == 0 and (item.get("analysis") or {}).get("summary_exists"):
                done.add(int(item["y_mv"]))
        manifest["runs"] = [item for item in previous.get("runs") or []
                            if int(item["y_mv"]) in done]
        print(f"[resume] 已完成 {sorted(done)}，跳过这些点", flush=True)

    pending = [y for y in Y_MV if y not in done]
    if args.dry_run:
        for y in Y_MV:
            mark = "skip" if y in done else "run "
            print(f"[dry-run] {mark} Y_BIAS_V={y / 1000.0:+g} V（{y:+d} mV），RUN_TAG={_tag(y)}，"
                  f"CAL_B_HZ={EXPECTED_CAL_B_HZ}，完整 A01–A06 默认口径", flush=True)
        print(f"[dry-run] 共 {len(Y_MV)} 点、待跑 {len(pending)} 点，"
              f"预计 {len(pending) * 12}–{len(pending) * 14} 分钟", flush=True)
        return 0

    previous_failed = False
    for y in pending:
        record = None
        for attempt in (1, 2):
            print(f"=== Y={y:+d} mV attempt={attempt} ===", flush=True)
            record = _run_point(y, args.timeout)
            record["attempts"].append(dict(exit_code=record["exit_code"], run_dir=record["run_dir"]))
            if record["exit_code"] in (2, 3):
                break
            if record["exit_code"] == 0 and record.get("run_name"):
                break
        record["analysis"] = _analyze(record)
        record["compare"] = _compare()
        manifest["runs"].append(record)
        manifest["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        analysis = record["analysis"]
        print(f"    exit={record['exit_code']} run={record.get('run_name')} "
              f"cal_b={record.get('cal_b_hz')} safety={record.get('safety_shutdown_completed')} "
              f"summary={analysis.get('summary_exists')} quality={analysis.get('quality_passed')} "
              f"3-50Hz={analysis.get('band_3_50_urad')}", flush=True)
        print("    --- 已完成点的对照 ---", flush=True)
        print(record["compare"].get("table") or "", flush=True)

        if record["exit_code"] in (2, 3):
            manifest["aborted"] = f"Y={y:+d} mV 退出码 {record['exit_code']}，失败即停"
            manifest["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"退出码 {record['exit_code']}：停止扫描并报告", flush=True)
            return 1
        failed = record["exit_code"] != 0 or not record.get("run_name")
        if failed and previous_failed:
            manifest["aborted"] = "连续两点上机失败，停止扫描"
            manifest["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            print("连续两次上机失败：停止扫描并报告", flush=True)
            return 1
        previous_failed = failed

    manifest["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print("扫描完成：", out, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
