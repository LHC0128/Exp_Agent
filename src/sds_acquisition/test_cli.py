"""SDS CLI 与可选快速绘图的无硬件回归。"""

from types import SimpleNamespace

import numpy as np

from sds_acquisition.cli import build_parser
from sds_acquisition.plotting import quick_plot


def test_cli_accepts_plot_flag():
    assert build_parser().parse_args(["--plot"]).plot is True


def test_quick_plot_writes_png_and_pdf_without_hardware(tmp_path):
    results = [SimpleNamespace(
        time=np.array([0.0, 1e-3, 2e-3]),
        voltage=np.array([0.0, 1.0, 0.5]),
        channel=1,
    )]
    output = tmp_path / "nested" / "capture.npz"

    quick_plot(results, str(output))

    for suffix in (".png", ".pdf"):
        path = output.parent / f"acquisition_preview{suffix}"
        assert path.is_file()
        assert path.stat().st_size > 0
