"""原子 NPZ 保存；正常写盘失败时保留单独抢救文件。"""
from pathlib import Path
import numpy as np
from ...common import atomic_write


def save_npz(path, **values):
    atomic_write(path, lambda stream: np.savez(stream, **values), fsync=False)


def save_shot(path, **values):
    try:
        save_npz(path, **values)
    except Exception as error:
        path = Path(path)
        try:
            save_npz(path.with_name("recovery_"+path.name), **values)
        except Exception as rescue:
            if hasattr(error, "add_note"):
                error.add_note(f"抢救保存亦失败：{rescue}")
        raise
