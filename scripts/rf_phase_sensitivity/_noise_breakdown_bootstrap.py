"""noise_breakdown_6states 的阶段子模块：sys.path 引导（导入路径行为不变）"""
from __future__ import annotations
from pathlib import Path
import sys

try:
    import hardware_gate as _hg  # noqa: F401
except ImportError:
    _REPO_ROOT = Path(__file__).resolve().parents[2]
    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))
