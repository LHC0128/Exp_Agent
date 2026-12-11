"""采集与离线分析共用的原子 NPZ 写入，不依赖仪器。"""
import numpy as np
from ...common import atomic_write


def save_npz(path, **values):
    """写完刷盘再替换；失败时保留上一份完整文件。"""
    atomic_write(path, lambda stream: np.savez(stream, **values))
