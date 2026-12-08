"""射频幅度扫描驱动：按强度序列逐点跑一轮完整 A01–A06，并逐点出分析。

用法（开发目录，GUI 在运行目录里跑）：
    python scripts/_shared/rf_amplitude_scan.py --configuration pulsed --dry-run
    python scripts/_shared/rf_amplitude_scan.py --configuration pulsed
    python scripts/_shared/rf_amplitude_scan.py --configuration standard --vpp 150,160,170
    python scripts/_shared/rf_amplitude_scan.py --configuration pulsed --force --vpp 50

默认强度序列：10–100 mVpp 步进 10，150、200，再 300–1000 mVpp 步进 100（共 20 点）。
`--resume` 为默认行为：已跑完（有完整分析产物、同一 CAL_B 工作点、同一 RUN_TAG 前缀）的强度点直接跳过，
判断依据是运行目录本身，不依赖 manifest；`--force` 强制重跑。

每点采集结束后在运行目录里跑离线分析（构型对应的 _plot 入口，子进程强制带 LAB_RUN_DIR），
再刷新 compare.py 的表与图。失败处理：lab_client 退出码 2（预检/授权拒绝）或 3（安全收尾异常）
立即停止；其余失败重试一次，连续两点失败停止。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
# 脚本位于 scripts/_shared 两层之下：仓库根是 parents[1]（parents[2] 会落到 D:\Code）。
_REPO_ROOT = _SCRIPT_DIR.parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import rf_amplitude_scan_common as common  # noqa: E402
from rf_amplitude_compare import resolve_data_root  # noqa: E402

PYTHON = _REPO_ROOT / "agent_exp_env" / "Scripts" / "python.exe"
LAB_CLIENT = _REPO_ROOT / "tools" / "lab_client.py"
RUN_DIR = Path(os.environ.get("LAB_RUN_DIR", r"D:\Code\exp_agent_run"))
DEFAULT_VPP_MV = (10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 150, 200,
                  300, 400, 500, 600, 700, 800, 900, 1000)


def _tag(vpp_mv: int) -> str:
    return f"vpp_{vpp_mv:04d}"


def _last_json(text: str) -> dict | None:
    """取输出里最后一个含 run_dir 的 JSON 对象（lab_client 结束时整块打印会话报告）。"""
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


def _run_point(configuration_spec: dict, vpp_mv: int, timeout_s: int) -> dict:
    tag = _tag(vpp_mv)
    vpp = vpp_mv / 1000.0
    args = [
        str(PYTHON), str(LAB_CLIENT), "run",
        "--allow", configuration_spec["experiment_id"],
        "--allow-param", f"Y_RF_VPP={vpp * 0.9:.6g}:{vpp * 1.1:.6g}",
        "--allow-param", f"RUN_TAG={tag}",
        "--param", f"Y_RF_VPP={vpp:.6g}",
        "--param", f"RUN_TAG={tag}",
        "--timeout", str(timeout_s),
        configuration_spec["experiment_id"],
    ]
    proc = subprocess.run(args, cwd=str(_REPO_ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    text = (proc.stdout or "") + "\n" + (proc.stderr or "")
    payload = _last_json(text) or {}
    record = dict(vpp_mv=vpp_mv, tag=tag, exit_code=proc.returncode,
                  run_dir=payload.get("run_dir"))
    if record["run_dir"]:
        path = Path(record["run_dir"])
        record["run_name"] = path.name
        shutdown = payload.get("safety_shutdown") or {}
        record["safety_shutdown_completed"] = shutdown.get("completed")
        record["safety_errors"] = (shutdown.get("errors") or []) + (shutdown.get("action_errors") or [])
    record["raw_tail"] = text[-1200:]
    return record


def _analyze(configuration_spec: dict, record: dict) -> dict:
    """在运行目录里跑该构型的离线分析；子进程显式带 LAB_RUN_DIR。"""
    name = record.get("run_name")
    data_type = configuration_spec["data_type"]
    target = Path("data") / data_type / name
    summary = RUN_DIR / "data" / data_type / name / "results" / configuration_spec["summary_name"]
    existing = 0.0
    if summary.exists():
        existing = summary.stat().st_mtime
    env = dict(os.environ)
    # 离线分析入口用 LAB_RUN_DIR 定位待分析的运行目录（runtime_run_dir()），不是数据根。
    env["LAB_RUN_DIR"] = str(RUN_DIR / target)
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("LAB_DATA_ROOT", str(RUN_DIR / "data"))
    args = [str(RUN_DIR / "agent_exp_env" / "Scripts" / "python.exe"),
            configuration_spec["analysis_program"], str(target)]
    proc = subprocess.run(args, cwd=str(RUN_DIR), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env)
    result = dict(exit_code=proc.returncode,
                  tail=((proc.stdout or "") + (proc.stderr or ""))[-600:])
    result["summary_written"] = summary.exists() and summary.stat().st_mtime > existing
    if summary.exists():
        try:
            payload = json.loads(summary.read_text(encoding="utf-8"))
            result["quality_passed"] = payload.get("quality_passed")
            result["referral_quality"] = payload.get("referral_quality")
        except json.JSONDecodeError as exc:
            result["summary_error"] = str(exc)
    return result


def _refresh_compare(configuration: str, tags: str, data_root: Path) -> dict:
    """刷新该构型的对照表与图。"""
    args = [str(PYTHON), str(_SCRIPT_DIR / "rf_amplitude_compare.py"), "--configuration", configuration,
            "--data-root", str(data_root), "--tag-prefix", tags]
    proc = subprocess.run(args, cwd=str(_REPO_ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    return dict(exit_code=proc.returncode, tail=((proc.stdout or "") + (proc.stderr or ""))[-1200:])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="射频幅度扫描驱动")
    parser.add_argument("--configuration", required=True, help="standard 或 pulsed（也接受实验 ID）")
    parser.add_argument("--vpp", default=None, help="强度列表（mVpp，逗号分隔）；缺省用 20 点默认序列")
    parser.add_argument("--tag-prefix", default="vpp_", help="运行标签前缀（默认 vpp_）")
    parser.add_argument("--force", action="store_true", help="已完成的强度点也重跑")
    parser.add_argument("--timeout", type=int, default=1800, help="单点采集时限（s）")
    parser.add_argument("--analysis-timeout", type=int, default=900, help="单点离线分析时限（s，仅记录）")
    parser.add_argument("--no-refresh", action="store_true", help="每点后不刷新对照表与图")
    parser.add_argument("--manifest", default=None, help="进度记录 JSON 路径")
    parser.add_argument("--data-root", default=None,
                        help="运行目录 data/；缺省用 LAB_RUN_DIR 下的 data（判断哪些强度点已完成）")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划，不跑")
    args = parser.parse_args(argv)

    configuration_spec = common.spec(args.configuration)
    configuration = "standard" if configuration_spec is common.CONFIGURATIONS["standard"] else "pulsed"
    values = DEFAULT_VPP_MV if not args.vpp else tuple(int(float(part)) for part in args.vpp.split(","))
    data_root = Path(args.data_root) if args.data_root else RUN_DIR / "data"
    done = {} if args.force else common.discover(data_root, configuration, args.tag_prefix,
                                                configuration_spec["default_cal_b_hz"])
    pending = [vpp for vpp in values if round(vpp / 1000.0, 6) not in done]

    manifest_path = Path(args.manifest) if args.manifest else (
        _SCRIPT_DIR / "manifests" / f"{configuration}_{args.tag_prefix.rstrip('_')}.json")
    manifest = dict(configuration=configuration,
                    experiment_id=configuration_spec["experiment_id"],
                    tag_prefix=args.tag_prefix, vpp_mv=list(values), runs=[],
                    started_at=time.strftime("%Y-%m-%d %H:%M:%S"))

    if args.dry_run:
        for vpp in values:
            mark = "skip" if vpp not in pending else "run "
            print(f"[dry-run] {mark} {vpp:4d} mVpp → RUN_TAG={_tag(vpp)}", flush=True)
        print(f"[dry-run] 共 {len(values)} 点、待跑 {len(pending)} 点，"
              f"预计 {len(pending) * 12}–{len(pending) * 14} 分钟", flush=True)
        return 0

    previous_failed = False
    for vpp in pending:
        record = None
        for attempt in (1, 2):
            print(f"=== {vpp} mVpp attempt={attempt} ===", flush=True)
            record = _run_point(configuration_spec, vpp, args.timeout)
            record["attempts"] = attempt
            if record["exit_code"] in (2, 3):
                break
            if record["exit_code"] == 0 and record.get("run_name"):
                break
        record["analysis"] = _analyze(configuration_spec, record) if record.get("run_name") else {}
        manifest["runs"].append(record)
        manifest["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        analysis = record["analysis"]
        print(f"    exit={record['exit_code']} run={record.get('run_name')} "
              f"safety={record.get('safety_shutdown_completed')} "
              f"summary={analysis.get('summary_written')} quality={analysis.get('quality_passed')}",
              flush=True)

        if record["exit_code"] in (2, 3):
            manifest["aborted"] = f"{vpp} mVpp 退出码 {record['exit_code']}，失败即停"
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"退出码 {record['exit_code']}：停止扫描并报告", flush=True)
            return 1
        failed = record["exit_code"] != 0 or not record.get("run_name")
        if failed and previous_failed:
            manifest["aborted"] = "连续两点上机失败，停止扫描"
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            print("连续两次上机失败：停止扫描并报告", flush=True)
            return 1
        previous_failed = failed

        if not args.no_refresh:
            refreshed = _refresh_compare(configuration, args.tag_prefix, data_root)
            record["compare"] = refreshed
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            tail = [line for line in refreshed["tail"].splitlines() if line.strip()]
            print("    --- 已完成点的对照 ---", flush=True)
            for line in tail[:6]:
                print("   ", line, flush=True)

    manifest["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print("扫描完成：", manifest_path, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
