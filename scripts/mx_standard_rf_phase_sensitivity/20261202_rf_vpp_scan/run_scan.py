"""Mx 标准射频相位灵敏度在不同射频场强度下的扫描驱动：逐点跑 mx-standard-rf-phase-sensitivity。

回答的问题：保持 Y 静态偏置为 0（默认）、其余工作点不变，只把射频场强度
（Y_RF_VPP，MFLI Signal Output 1 的载波幅度）从 50 mV 扫到 1 V，看 A04 的工作点斜率
（圆半径 K0，mV/rad）与 A06 折算的相位灵敏度（µrad/√Hz）如何随射频场强度变化。

强度点：50/100/150/200 mV 步进 50 mV，之后 300…1000 mV 步进 100 mV，共 12 点。
每点跑一轮完整 A01–A06 默认口径（A05 全 37 个调相频点、A06 4×4 s），单点约 11–13 min。

工作点：默认参数文件 CAL_B_HZ = 279.7（标定截距 + 60 Hz，Larmor 比载波低 60 Hz），
对应 GS200 0.4257 mA；Y_BIAS_V 保持默认 0。脚本每点只改 Y_RF_VPP 与 RUN_TAG。

用法（开发目录，GUI 在运行目录里跑）：
    python scripts/mx_standard_rf_phase_sensitivity/20261202_rf_vpp_scan/run_scan.py --dry-run
    python scripts/mx_standard_rf_phase_sensitivity/20261202_rf_vpp_scan/run_scan.py
    python scripts/mx_standard_rf_phase_sensitivity/20261202_rf_vpp_scan/run_scan.py --resume

失败处理：lab_client 退出码 3（安全收尾异常）或 2（预检/授权拒绝）立即停止整个扫描；
其余失败重试一次，仍失败即计一次上机失败，连续两次上机失败停止。
每点采集结束后在运行目录里跑离线分析（experiments/MxStandardRfPhaseSensitivity_plot.py），
再刷新跨点对照表与图；分析失败只记录，不回滚已采数据。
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
# 射频场强度（Vpp）：50–200 mV 步进 50，之后 300–1000 mV 步进 100。
VPP = (0.05, 0.10, 0.15, 0.20, 0.30, 0.40, 0.50, 0.60, 0.70, 0.80, 0.90, 1.00)
ALLOW_PARAM_VPP = "Y_RF_VPP=0.009:1.05"
# 只认 −60 Hz 工作点的数据。
EXPECTED_CAL_B_HZ = 279.7


def _tag(vpp: float) -> str:
    """运行标签：vpp_0050 / vpp_1000 形式（毫伏四位），进入运行目录名。"""
    return f"vpp_{round(vpp * 1000):04d}"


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


def _run_point(vpp: float, timeout_s: int) -> dict:
    tag = _tag(vpp)
    args = [
        str(PYTHON), str(LAB_CLIENT), "run",
        "--allow", EXPERIMENT,
        "--allow-param", ALLOW_PARAM_VPP,
        "--allow-param", f"RUN_TAG={tag}",
        "--param", f"Y_RF_VPP={vpp:g}",
        "--param", f"RUN_TAG={tag}",
        "--timeout", str(timeout_s),
        EXPERIMENT,
    ]
    proc = subprocess.run(args, cwd=str(REPO), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    text = (proc.stdout or "") + "\n" + (proc.stderr or "")
    payload = _last_json(text) or {}
    record = dict(vpp=vpp, tag=tag, exit_code=proc.returncode,
                  run_dir=payload.get("run_dir"), attempts=[])
    run_dir = payload.get("run_dir")
    if run_dir:
        path = Path(run_dir)
        record["run_name"] = path.name
        record["cal_b_hz"] = _read_config_value(path, "CAL_B_HZ")
        shutdown = payload.get("safety_shutdown") or {}
        record["safety_shutdown_completed"] = shutdown.get("completed")
        record["safety_errors"] = (shutdown.get("errors") or []) + (shutdown.get("action_errors") or [])
        steps = payload.get("step_states")
        if isinstance(steps, dict):
            record["steps"] = {key: (value or {}).get("status")
                               if isinstance(value, dict) else value for key, value in steps.items()}
        record["status"] = payload.get("completion_status")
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
            circle = payload.get("circle_fit") or {}
            result["quality_passed"] = payload.get("quality_passed")
            result["referral_quality"] = payload.get("referral_quality")
            result["band_3_50_urad"] = band.get("y_over_slope_rad_per_sqrt_hz")
            result["k0_v_per_rad"] = circle.get("radius_v")
            fit = payload.get("transfer_lorentzian_fit") or {}
            result["lorentzian_chi2_red"] = fit.get("chi2_red")
    return result


def _done_from_run_dirs() -> set[float]:
    """从运行目录反查已完成的强度点（completed + 有 results/summary.json）。

    不依赖 manifest：中途换过 --out、或驱动被中断后重跑，manifest 都可能丢条目；
    磁盘上的运行目录才是依据，compare.py 也按它取数。
    """
    base = RUN_DIR / DATA_SUBDIR
    done: set[float] = set()
    if not base.is_dir():
        return done
    for run_dir in base.iterdir():
        if not run_dir.is_dir() or not (run_dir / "results" / "summary.json").is_file():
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
            done.add(round(float(values["Y_RF_VPP"]), 4))
        except (KeyError, ValueError):
            continue
    return done


def _refresh_compare() -> dict:
    """每点结束后刷新跨点对照表与两张图，便于中途查看当前趋势。"""
    args = [str(PYTHON), str(Path(__file__).with_name("compare.py")),
            "--data-root", str(RUN_DIR / "data")]
    proc = subprocess.run(args, cwd=str(REPO), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    text = (proc.stdout or "") + (proc.stderr or "")
    return dict(exit_code=proc.returncode, tail=text[-900:])


def _points_from_argument(text: str) -> tuple[float, ...]:
    """把 --points-mv 的 "10,20,30" 解析成 Vpp 小数元组；空串返回空元组。"""
    values = [chunk for chunk in text.replace(";", ",").replace(" ", ",").split(",") if chunk]
    return tuple(float(value) / 1e3 for value in values)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="射频场强度扫描（完整 A01–A06 口径）")
    parser.add_argument("--timeout", type=int, default=1800, help="单点采集时限（s）")
    parser.add_argument("--out", default=str(Path(__file__).with_name("manifest.json")))
    parser.add_argument("--resume", action="store_true", help="跳过 manifest 里已成功的强度点")
    parser.add_argument("--points-mv", default="",
                        help="覆盖扫描点（mVpp，逗号分隔）；缺省用 VPP 网格")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    points = _points_from_argument(args.points_mv) or VPP
    out = Path(args.out)
    done: set[float] = set()
    manifest = dict(experiment=EXPERIMENT, cal_b_hz=EXPECTED_CAL_B_HZ, vpp=list(points),
                    runs=[], started_at=time.strftime("%Y-%m-%d %H:%M:%S"))
    if args.resume:
        done = {value for value in _done_from_run_dirs() if round(value, 4) in
                {round(point, 4) for point in points}}
        print(f"[resume] 已完成 {sorted(done)}，跳过这些点", flush=True)

    pending = [v for v in points if round(v, 4) not in done]
    if args.dry_run:
        for vpp in points:
            mark = "skip" if round(vpp, 4) in done else "run "
            print(f"[dry-run] {mark} Y_RF_VPP={vpp:g} Vpp，RUN_TAG={_tag(vpp)}，"
                  f"CAL_B_HZ={EXPECTED_CAL_B_HZ}，完整 A01–A06 默认口径", flush=True)
        print(f"[dry-run] 共 {len(points)} 点、待跑 {len(pending)} 点，"
              f"预计 {len(pending) * 12 // 60}h{len(pending) * 12 % 60:02d}m–"
              f"{len(pending) * 14 // 60}h{len(pending) * 14 % 60:02d}m", flush=True)
        return 0

    previous_failed = False
    for vpp in pending:
        record = None
        for attempt in (1, 2):
            print(f"=== Y_RF_VPP={vpp:g} Vpp attempt={attempt} ===", flush=True)
            record = _run_point(vpp, args.timeout)
            record["attempts"].append(dict(exit_code=record["exit_code"], run_dir=record["run_dir"]))
            if record["exit_code"] in (2, 3):
                break
            if record["exit_code"] == 0 and record.get("run_name"):
                break
        record["analysis"] = _analyze(record)
        record["compare"] = _refresh_compare()
        if record["compare"].get("exit_code") == 0:
            print(record["compare"].get("tail", ""), flush=True)
        manifest["runs"].append(record)
        manifest["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        analysis = record["analysis"]
        print(f"    exit={record['exit_code']} run={record.get('run_name')} "
              f"cal_b={record.get('cal_b_hz')} safety={record.get('safety_shutdown_completed')} "
              f"summary={analysis.get('summary_exists')} quality={analysis.get('quality_passed')} "
              f"K0={analysis.get('k0_v_per_rad')} 3-50Hz={analysis.get('band_3_50_urad')}", flush=True)

        if record["exit_code"] in (2, 3):
            manifest["aborted"] = f"Y_RF_VPP={vpp:g} 退出码 {record['exit_code']}，失败即停"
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
