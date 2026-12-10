"""measure 的阶段子模块：sys.path 引导（拆分自 measure.py，导入路径行为不变）"""
from __future__ import annotations
from pathlib import Path
import sys

try:
    import hardware_gate as _hg  # noqa: F401
except ImportError:
    _REPO_ROOT = Path(__file__).resolve().parents[3]
    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))

# 同分组共享模块（_rf_scope_*) 位于上一级 rf_phase_sensitivity 目录。
_RF_SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(_RF_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_RF_SCRIPT_DIR))
