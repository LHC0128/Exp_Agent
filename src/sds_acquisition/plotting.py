"""SDS 采集结果的独立快速绘图；不依赖实验工作流层。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from matplotlib.typing import RcKeyType

logger = logging.getLogger(__name__)

_PAPER_COLORS = [
    "#0072B2", "#D55E00", "#009E73", "#CC79A7",
    "#E69F00", "#56B4E9", "#999999",
]

_PAPER_STYLE: dict[RcKeyType, Any] = {
    "font.family": "sans-serif",
    "font.sans-serif": ["Arial", "Helvetica", "DejaVu Sans"],
    "font.size": 8,
    "axes.labelsize": 8,
    "xtick.labelsize": 8,
    "ytick.labelsize": 8,
    "legend.fontsize": 8,
    "axes.linewidth": 0.8,
    "axes.grid": False,
    "lines.linewidth": 1.3,
    "legend.frameon": False,
    "pdf.fonttype": 42,
    "ps.fonttype": 42,
    "axes.formatter.use_mathtext": True,
    "axes.unicode_minus": True,
    "savefig.bbox": None,
}


def quick_plot(results, output_dir: str) -> None:
    """生成采集数据的快速预览图；Matplotlib 缺失时跳过绘图。"""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.rcsetup import cycler
    except ImportError:
        logger.warning("matplotlib 未安装，跳过绘图")
        return

    out_dir = Path(output_dir) if Path(output_dir).is_dir() else Path(output_dir).parent
    out_dir.mkdir(parents=True, exist_ok=True)

    style: dict[RcKeyType, Any] = {**_PAPER_STYLE, "axes.prop_cycle": cycler(color=_PAPER_COLORS)}
    with matplotlib.rc_context(style):
        fig, ax = plt.subplots(figsize=(7.0, 65 / 25.4), constrained_layout=True)
        for result in results:
            ax.plot(result.time * 1e3, result.voltage, label=f"CH{result.channel}", lw=0.8)
        ax.set_xlabel("Time (ms)")
        ax.set_ylabel("Voltage (V)")
        ax.legend()
        ax.grid(False)
        for suffix in (".png", ".pdf"):
            fig.savefig(out_dir / f"acquisition_preview{suffix}", dpi=300)
        plt.close(fig)

    logger.info("预览图已保存: %s", out_dir / "acquisition_preview.png")
