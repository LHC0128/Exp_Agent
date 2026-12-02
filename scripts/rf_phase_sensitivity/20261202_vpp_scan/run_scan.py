"""Mx 脉冲射频相位灵敏度在不同射频场强度下的扫描驱动：逐点跑 rf-phase-sensitivity。

回答的问题：把射频场强度（Y_RF_VPP，MFLI Signal Output 1 经串联大电阻驱动 Y 方向射频线圈的
载波幅度）当唯一变量，从 50 mV 扫到 1 V，其余参数取默认（Y_BIAS_V 0.105、X_BIAS_V 0、
主磁场 −0.028 mA、Z 脉冲 190 mA / 20 Vpp / 9 µs），看 A04 的工作点斜率 K0（V/rad）与 A06
折算的相位灵敏度（µrad/√Hz）如何随射频场强度变化，并与同日同幅度序列的
Mx 标准射频相位灵敏度（不打脉冲）对照。

强度点：50 / 100 / 150 / 200 mVpp，之后 300…1000 mVpp 步进 100 mV，共 12 点，与标准 Mx 那轮
完全相同；每点一轮完整 A01–A06 默认口径（A05 全 37 个调相频点、A06 6 段 × 4 s），单点约 11–12 min。

用法（开发目录，GUI 在运行目录里跑）：
    python scripts/rf_phase_sensitivity/20261202_vpp_scan/run_scan.py --dry-run
    python scripts/rf_phase_sensitivity/20261202_vpp_scan/run_scan.py
    python scripts/rf_phase_sensitivity/20261202_vpp_scan/run_scan.py --resume

失败处理：lab_client 退出码 3（安全收尾异常）或 2（预检/授权拒绝）立即停止整个扫描；
其余失败重试一次，仍失败即计一次上机失败，连续两次上机失败停止。
每点采集结束后在运行目录里跑离线分析（experiments/RfPhaseSensitivity_plot.py），
产出 results/phase_sensitivity_summary.json、phase_noise.csv 与图；分析失败只记录，不回滚已采数据。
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

RUN_DIR = Path(os.environ.get("LAB_RUN_DIR", r"D:\Code\exp_agent_run"))
DATA_SUBDIR = Path("data") / "rf_phase_sensitivity"
ANALYSIS_ENTRY = "experiments/RfPhaseSensitivity_plot.py"

EXPERIMENT = "rf-phase-sensitivity"
# 与标准 Mx 那轮相同的强度序列。
VPP_MV = (50, 100, 150, 200, 300, 400, 500, 600, 700, 800, 900, 1000)
ALLOW_PARAM_VPP = "Y_RF_VPP=0.009:1.05"


def _tag(vpp_mv: int) -> str:
    """运行标签：vpp_0050 … vpp_1000，进入运行目录名。"""
    return f"vpp_{vpp_mv:04d}"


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


def _run_point(vpp_mv: int, timeout_s: int) -> dict:
    tag = _tag(vpp_mv)
    args = [
        str(PYTHON), str(LAB_CLIENT), "run",
        "--allow", EXPERIMENT,
        "--allow-param", ALLOW_PARAM_VPP,
        "--allow-param", f"RUN_TAG={tag}",
        "--param", f"Y_RF_VPP={vpp_mv / 1000.0:g}",
        "--param", f"RUN_TAG={tag}",
        "--timeout", str(timeout_s),
        EXPERIMENT,
    ]
    proc = subprocess.run(args, cwd=str(REPO), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    text = (proc.stdout or "") + "\n" + (proc.stderr or "")
    payload = _last_json(text) or {}
    record = dict(vpp_mv=vpp_mv, tag=tag, exit_code=proc.returncode,
                  run_dir=payload.get("run_dir"), attempts=[])
    run_dir = payload.get("run_dir")
    if run_dir:
        path = Path(run_dir)
        record["run_name"] = path.name
        shutdown = payload.get("safety_shutdown") or {}
        record["safety_shutdown_completed"] = shutdown.get("completed")
        record["safety_errors"] = (shutdown.get("errors") or []) + (shutdown.get("action_errors") or [])
        record["status"] = payload.get("completion_status")
    record["raw_tail"] = text[-1500:]
    return record


def _analyze(record: dict) -> dict:
    """在运行目录里跑离线分析，产出 phase_sensitivity_summary.json、phase_noise.csv 与图。"""
    name = record.get("run_name")
    if not name:
        return dict(exit_code=None, error="没有运行目录名，跳过分析")
    python = RUN_DIR / "agent_exp_env" / "Scripts" / "python.exe"
    target = DATA_SUBDIR / name
    # 本实验的离线入口按共享分析子进程协议运行：目标运行目录只从 LAB_RUN_DIR 读，不看命令行参数。
    env = dict(os.environ, LAB_RUN_DIR=str((RUN_DIR / target).resolve()))
    args = [str(python), ANALYSIS_ENTRY]
    proc = subprocess.run(args, cwd=str(RUN_DIR), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env)
    result = dict(exit_code=proc.returncode,
                  tail=((proc.stdout or "") + (proc.stderr or ""))[-800:])
    summary = RUN_DIR / target / "results" / "phase_sensitivity_summary.json"
    result["summary_exists"] = summary.exists()
    if summary.exists():
        try:
            payload = json.loads(summary.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            result["summary_error"] = str(exc)
        else:
            calibration = payload.get("calibration") or {}
            fit = payload.get("transfer_lorentzian_fit") or {}
            result["quality_passed"] = payload.get("quality_passed")
            result["referral_quality"] = payload.get("referral_quality")
            result["k0_v_per_rad"] = calibration.get("k0_v_per_rad")
            result["lorentzian_chi2_red"] = fit.get("chi2_red")
    return result


def _done_from_run_dirs() -> set[float]:
    """从运行目录反查已完成的强度点（Vpp，单位 V；completed + 有 phase_sensitivity_summary.json）。

    不依赖 manifest：驱动换过 --out 或中断后重跑都会丢条目，磁盘上的运行目录才是依据。
    """
    base = RUN_DIR / DATA_SUBDIR
    done: set[float] = set()
    if not base.is_dir():
        return done
    for run_dir in base.iterdir():
        if not run_dir.is_dir() or not (run_dir / "results" / "phase_sensitivity_summary.json").is_file():
            continue
        values: dict[str, str] = {}
        config = run_dir / "experiment_config.yaml"
        if not config.exists():
            continue
        for line in config.read_text(encoding="utf-8", errors="replace").splitlines():
            key, _, value = line.partition(":")
            values[key.strip()] = value.strip()
        if values.get("completion_status") != "completed":
            continue
        if not values.get("run_tag", "").startswith("vpp_"):
            continue
        try:
            done.add(round(float(values["Y_RF_VPP"]), 6))
        except (KeyError, ValueError):
            continue
    return done


def _points_from_argument(text: str) -> tuple[int, ...]:
    """把 --points-mv 的 "10,20,30" 解析成整数 mVpp 元组；空串返回空元组。"""
    values = [chunk for chunk in text.replace(";", ",").replace(" ", ",").split(",") if chunk]
    return tuple(int(round(float(value))) for value in values)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="射频场强度扫描（Mx 脉冲，完整 A01–A06 口径）")
    parser.add_argument("--timeout", type=int, default=1800, help="单点采集时限（s）")
    parser.add_argument("--out", default=str(Path(__file__).with_name("manifest.json")))
    parser.add_argument("--resume", action="store_true", help="跳过 manifest 里已成功的强度点")
    parser.add_argument("--points-mv", default="",
                        help="覆盖扫描点（mVpp，逗号分隔）；缺省用 VPP_MV 网格")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    points = _points_from_argument(args.points_mv) or VPP_MV
    out = Path(args.out)
    done: set[int] = set()
    manifest = dict(experiment=EXPERIMENT, vpp_mv=list(points), runs=[],
                    started_at=time.strftime("%Y-%m-%d %H:%M:%S"))
    if args.resume:
        done = {int(round(value * 1e3)) for value in _done_from_run_dirs()
                if int(round(value * 1e3)) in set(points)}
        print(f"[resume] 已完成 {sorted(done)} mVpp，跳过这些点", flush=True)

    pending = [v for v in points if v not in done]
    if args.dry_run:
        for vpp in points:
            mark = "skip" if vpp in done else "run "
            print(f"[dry-run] {mark} Y_RF_VPP={vpp / 1000.0:g} Vpp（{vpp} mVpp），RUN_TAG={_tag(vpp)}，"
                  f"完整 A01–A06 默认口径", flush=True)
        print(f"[dry-run] 共 {len(points)} 点、待跑 {len(pending)} 点，"
              f"预计 {len(pending) * 11}–{len(pending) * 13} 分钟", flush=True)
        return 0

    previous_failed = False
    for vpp in pending:
        record = None
        for attempt in (1, 2):
            print(f"=== Y_RF_VPP={vpp / 1000.0:g} Vpp attempt={attempt} ===", flush=True)
            record = _run_point(vpp, args.timeout)
            record["attempts"].append(dict(exit_code=record["exit_code"], run_dir=record["run_dir"]))
            if record["exit_code"] in (2, 3):
                break
            if record["exit_code"] == 0 and record.get("run_name"):
                break
        record["analysis"] = _analyze(record)
        record["compare"] = _refresh_compare()
        manifest["runs"].append(record)
        manifest["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        analysis = record["analysis"]
        print(f"    exit={record['exit_code']} run={record.get('run_name')} "
              f"safety={record.get('safety_shutdown_completed')} summary={analysis.get('summary_exists')} "
              f"quality={analysis.get('quality_passed')} K0={analysis.get('k0_v_per_rad')}", flush=True)

        if record["exit_code"] in (2, 3):
            manifest["aborted"] = f"Vpp={vpp} mV 退出码 {record['exit_code']}，失败即停"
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


def _refresh_compare() -> dict:
    """每点结束后刷新跨点对照表与图，便于中途查看当前趋势。"""
    compare = Path(__file__).with_name("compare.py")
    if not compare.exists():
        return dict(exit_code=None, note="compare.py 尚未就绪")
    args = [str(PYTHON), str(compare), "--data-root", str(RUN_DIR / "data")]
    proc = subprocess.run(args, cwd=str(REPO), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    return dict(exit_code=proc.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
