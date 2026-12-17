"""共享 Mx 相位灵敏度族 v1 原始帧的离线 NPZ 解码与字段核对。"""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from zipfile import BadZipFile

import numpy as np


def read_v1_frame(path: str | Path, label: str, kind: str, fields_by_kind: Mapping[str, Sequence[str]]):
    """按 v1 帧类型解码 NPZ。路径和物理量校验由实验模块负责。"""
    try:
        with np.load(path, allow_pickle=False) as archive:
            fields = fields_by_kind.get(kind)
            if fields is None or set(archive.files) != {"metadata", *fields}:
                raise ValueError(f"{label} 原始帧字段不符合 v1")
            meta = json.loads(archive["metadata"].item())
            arrays = {key: archive[key] for key in fields}
    except (OSError, BadZipFile, EOFError, TypeError, ValueError) as exc:
        raise ValueError(f"{label} 原始帧无法读取：{exc}") from exc
    return meta, arrays
