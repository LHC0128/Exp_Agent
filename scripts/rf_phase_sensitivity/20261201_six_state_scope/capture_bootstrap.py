"""capture 的阶段子模块：sys.path 引导（拆分自 capture.py，导入路径行为不变）"""
from __future__ import annotations
import sys
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
_RF_SCRIPT_DIR = _SCRIPT_DIR.parent
_REPO_ROOT = _RF_SCRIPT_DIR.parents[1]
for _path in (str(_REPO_ROOT), str(_RF_SCRIPT_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)
