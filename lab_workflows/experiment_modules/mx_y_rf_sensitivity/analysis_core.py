"""Mx Y-RF 灵敏度实验的纯数值分析。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

import numpy as np
from scipy import signal
from scipy.optimize import curve_fit
from scipy.stats import theilslopes

from sensitivity_analysis.fitting import LARMOR_PER_NT

from .analysis_curves import (
    FitResult,
    _quality,
    absolute_dispersive_response,
    dispersive_response,
    fit_absolute_dispersive_response,
    fit_lorentzian_response,
    lorentzian_response,
)
from .analysis_flat_band import (
    _detect_flat_band_variant,
    _fit_nonnegative_hinges,
    detect_flat_sensitivity_band,
)
from .analysis_linear import (
    adaptive_zero_point_absolute_linear_fit,
    central_absolute_linear_fit,
)
from .analysis_psd import (
    amplitude_gamma_to_hz,
    average_welch_psd,
    sensitivity_spectrum,
)
