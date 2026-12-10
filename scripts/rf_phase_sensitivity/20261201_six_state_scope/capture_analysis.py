"""capture 的阶段子模块：离线统计、波形/PSD 图与 README（拆分自 capture.py）。"""
from __future__ import annotations
import csv
import json
import math
from pathlib import Path
from typing import Any
import numpy as np
from lab_workflows.experiment_modules.rf_phase_sensitivity import run_format
from lab_workflows.plotting import COLOR_GRAY, new_figure, plot_style_context, style_legend
import noise_breakdown_6states as nb
from capture_common import MAINS_HZ, PSD_MAX_HZ


# ---------------------------------------------------------------- 离线分析


def _read_config(study_dir: Path) -> dict[str, Any]:
    path = Path(study_dir) / "study_config.yaml"
    if not path.is_file():
        raise FileNotFoundError(f"找不到研究配置：{path}")
    return run_format.read_config(path) or {}


def _frame_path(study_dir: Path, item: dict[str, Any]) -> Path:
    return Path(study_dir) / str(item["path"])


def _load_frame(study_dir: Path, item: dict[str, Any]) -> dict[str, Any]:
    with np.load(_frame_path(study_dir, item), allow_pickle=False) as data:
        return dict(
            time_s=np.asarray(data["time_s"], float),
            ch1=np.asarray(data["ch1_detector_v"], float),
            ch2=np.asarray(data["ch2_control_v"], float),
            ch3=np.asarray(data["ch3_trigger_v"], float),
            rate_sa_s=float(data["rate_sa_s"]),
            window_s=float(data["window_s"]),
        )


def _sine_amplitude(time_s: np.ndarray, values: np.ndarray, freq_hz: float) -> float | None:
    t = np.asarray(time_s, float)
    v = np.asarray(values, float)
    if t.size < 8:
        return None
    basis = np.column_stack((np.ones_like(t), t - t[0],
                             np.sin(2 * np.pi * freq_hz * t), np.cos(2 * np.pi * freq_hz * t)))
    coef, *_ = np.linalg.lstsq(basis, v, rcond=None)
    return float(math.hypot(coef[2], coef[3]))


def _stats_row(study_dir: Path, state: dict[str, Any], item: dict[str, Any],
               channels: dict[str, Any]) -> dict[str, Any]:
    frame = _load_frame(study_dir, item)
    row: dict[str, Any] = dict(
        state_id=state["state_id"], heater=item["heater"], timebase_us=float(item["timebase_us"]),
        window_s=frame["window_s"], rate_sa_s=frame["rate_sa_s"], points=len(frame["time_s"]),
    )
    for key, values in (("ch1", frame["ch1"]), ("ch2", frame["ch2"]), ("ch3", frame["ch3"])):
        row[f"{key}_mean_v"] = float(np.mean(values))
        row[f"{key}_rms_v"] = float(np.sqrt(np.mean(values * values)))
        row[f"{key}_p2p_v"] = float(np.percentile(values, 99.5) - np.percentile(values, 0.5))
        row[f"{key}_min_v"] = float(np.min(values))
        row[f"{key}_max_v"] = float(np.max(values))
        channel_number = int(key[-1])
        info = channels.get(channel_number) or channels.get(str(channel_number)) or {}
        if "error" not in info:
            upper = float(info.get("offset", 0.0)) + 4.0 * float(info.get("scale", 1.0))
            lower = float(info.get("offset", 0.0)) - 4.0 * float(info.get("scale", 1.0))
            row[f"{key}_clipped"] = bool(np.max(values) > 0.98 * upper or np.min(values) < 0.98 * lower)
    if frame["window_s"] >= 0.1:
        row["amp_50hz_ch1_v"] = _sine_amplitude(frame["time_s"], frame["ch1"], MAINS_HZ)
        row["amp_50hz_ch2_v"] = _sine_amplitude(frame["time_s"], frame["ch2"], MAINS_HZ)
        row["amp_50hz_ch3_v"] = _sine_amplitude(frame["time_s"], frame["ch3"], MAINS_HZ)
    return row


def _write_stats_csv(study_dir: Path, rows: list[dict[str, Any]], results_dir: Path) -> Path:
    path = results_dir / "scope_stats.csv"
    fields: list[str] = []
    for row in rows:
        for key in row:
            if key not in fields:
                fields.append(key)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: (f"{value:.6g}" if isinstance(value, float) else value)
                             for key, value in row.items()})
    return path


def _state_plot_order(states: dict[str, Any], order: list[str]) -> list[dict[str, Any]]:
    return [states[state_id] for state_id in order if state_id in states]


def _write_waveform_figure(study_dir: Path, states: dict[str, Any], order: list[str],
                           timebase_us: float, heater: str, results_dir: Path) -> Path | None:
    items = []
    for state in _state_plot_order(states, order):
        for item in state.get("frames") or ():
            if item["heater"] == heater and math.isclose(float(item["timebase_us"]), float(timebase_us),
                                                         rel_tol=1e-9):
                items.append((state, item))
    if not items:
        return None
    first = _load_frame(study_dir, items[0][1])
    window_s = first["window_s"]
    scale = 1e3 if window_s >= 3e-3 else 1e6
    unit = "ms" if scale == 1e3 else "us"
    path = results_dir / f"scope_waveforms_{heater}_tb{int(round(timebase_us)):d}us.png"
    with plot_style_context("paper"):
        fig, axes = new_figure(figsize=(7.8, 8.0), nrows=3, ncols=1, constrained_layout=True)
        titles = ("CH1  balanced detector readout", "CH2  control field", "CH3  control-pulse trigger")
        for axis, title, key in zip(axes, titles, ("ch1", "ch2", "ch3")):
            for state, item in items:
                frame = _load_frame(study_dir, item)
                axis.plot(frame["time_s"] * scale, frame[key], color=state.get("color", COLOR_GRAY),
                          linestyle=state.get("linestyle", "-"), linewidth=1.0,
                          label=nb.SHORT_LABELS.get(state["state_id"], state["state_id"]))
            axis.set(title=title, ylabel="Voltage (V)")
            axis.grid(alpha=0.22)
        axes[-1].set_xlabel(f"Time ({unit}, trigger at 0)")
        style_legend(axes[0], loc="upper right", fontsize=6.4, ncol=2, framealpha=0.92)
        fig.suptitle(f"Six-state scope waveforms | heater {heater} | {timebase_us:g} us/div "
                     f"(window {window_s*1e3:g} ms)", fontsize=9.0)
        fig.savefig(path, dpi=240)
    return path


def _write_psd_figure(study_dir: Path, states: dict[str, Any], order: list[str],
                      heater: str, results_dir: Path) -> Path | None:
    from lab_workflows.experiment_modules.rf_phase_sensitivity import analysis_steps

    items = []
    for state in _state_plot_order(states, order):
        frames = [item for item in state.get("frames") or () if item["heater"] == heater]
        if not frames:
            continue
        longest = max(frames, key=lambda item: float(item["window_s"]))
        if float(longest["window_s"]) < 0.1:
            continue
        items.append((state, longest))
    if not items:
        return None
    path = results_dir / f"scope_psd_{heater}.png"
    with plot_style_context("paper"):
        fig, axes = new_figure(figsize=(7.8, 8.0), nrows=3, ncols=1, constrained_layout=True)
        titles = ("CH1  balanced detector", "CH2  control field", "CH3  control-pulse trigger")
        for axis, title, key in zip(axes, titles, ("ch1", "ch2", "ch3")):
            for state, item in items:
                frame = _load_frame(study_dir, item)
                freq, psd, _ = analysis_steps.welch_segmented(
                    [(frame["time_s"], frame[key], frame["rate_sa_s"])], frame["window_s"])
                keep = (freq >= 1.0) & (freq <= PSD_MAX_HZ) & (psd > 0)
                axis.loglog(freq[keep], psd[keep], color=state.get("color", COLOR_GRAY),
                            linestyle=state.get("linestyle", "-"), linewidth=1.0,
                            label=nb.SHORT_LABELS.get(state["state_id"], state["state_id"]))
            axis.axvline(MAINS_HZ, color=COLOR_GRAY, linestyle=":", linewidth=0.9, zorder=1)
            axis.axvspan(10.0, 100.0, color="#DDDDDD", alpha=0.45, lw=0)
            axis.set(title=title, ylabel="PSD (V$^2$/Hz)")
            axis.grid(True, which="both", alpha=0.2)
        axes[-1].set_xlabel("Frequency (Hz)")
        style_legend(axes[0], loc="lower left", fontsize=6.2, ncol=2, framealpha=0.92)
        fig.suptitle(f"Six-state scope PSD | heater {heater} | longest window "
                     f"(dotted line = 50 Hz)", fontsize=9.0)
        fig.savefig(path, dpi=240)
    return path


def _write_study_readme(study_dir: Path, summary: dict[str, Any]) -> None:
    lines = [
        "# 六态示波器时域波形（DHO900）",
        "",
        "示波器三通道：CH1 = 平衡探测器读出，CH2 = 控制场，CH3 = 控制脉冲触发。",
        "六态与六态噪声脚本一致：全开、仅 Y 射频、仅 Z 控制、关泵浦、GS200 常数 Z + 射频开/关。",
        "每个状态在多个时基下各拍温控开、关两种条件；关温控只覆盖冻结瞬间，读回在恢复温控之后。",
        "",
        "## 产物",
        "",
        "- 原始三通道波形：raw/<state>_<heater>_tb<timebase>us.npz（time_s / ch1_detector_v / ch2_control_v / ch3_trigger_v）",
        "- 每个时基的六态对照图：results/scope_waveforms_<heater>_tb<...>us.png",
        "- 最慢时基三通道 PSD：results/scope_psd_<heater>.png",
        "- 统计表：results/scope_stats.csv；汇总：results/summary.json",
        "",
        f"研究目录：{study_dir}",
    ]
    (study_dir / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def analyze_study(study_dir: Path) -> dict[str, Any]:
    study_dir = Path(study_dir).resolve()
    config = _read_config(study_dir)
    block = config.get("six_state_scope") or {}
    states = block.get("states") or {}
    order = list(block.get("order") or states)
    scope_info = config.get("scope") or {}
    channels = scope_info.get("channels") or {}
    results_dir = study_dir / "results"
    results_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    for state in _state_plot_order(states, order):
        for item in state.get("frames") or ():
            rows.append(_stats_row(study_dir, state, item, channels))

    timebases_us = sorted({float(item["timebase_us"]) for state in states.values()
                           for item in state.get("frames") or ()})
    heater_modes = sorted({str(item["heater"]) for state in states.values()
                           for item in state.get("frames") or ()})
    figures: list[str] = []
    for heater in heater_modes:
        for tb_us in timebases_us:
            png = _write_waveform_figure(study_dir, states, order, tb_us, heater, results_dir)
            if png is not None:
                figures.append(png.relative_to(study_dir).as_posix())
        psd_png = _write_psd_figure(study_dir, states, order, heater, results_dir)
        if psd_png is not None:
            figures.append(psd_png.relative_to(study_dir).as_posix())

    csv_path = _write_stats_csv(study_dir, rows, results_dir)
    warnings: list[str] = []
    for row in rows:
        for key in ("ch1_clipped", "ch2_clipped", "ch3_clipped"):
            if row.get(key):
                warnings.append(f"{row['state_id']} {row['heater']} tb{int(row['timebase_us'])}us "
                                f"{key.removesuffix('_clipped')} 可能削顶（超出当前档位的 4 格）")
    summary = dict(
        study_dir=str(study_dir),
        scope=dict(device_id=scope_info.get("device_id"),
                   timebases_us=block.get("timebases_us"),
                   points=block.get("points"),
                   trigger=block.get("trigger"),
                   channel_roles=block.get("channel_roles"),
                   channels=channels),
        order=order,
        temp=dict(off_settle_s=block.get("temp_off_settle_s"),
                  recover_s=block.get("temp_recover_s")),
        frame_count=len(rows),
        figures=figures,
        stats_table=csv_path.relative_to(study_dir).as_posix(),
        rows=rows,
        warnings=warnings,
    )
    (results_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_study_readme(study_dir, summary)
    return summary
