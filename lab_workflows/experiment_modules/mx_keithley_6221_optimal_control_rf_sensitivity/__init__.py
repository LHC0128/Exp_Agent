"""归档实验的导入外壳：实现全部位于 old/experiments 同名目录，经 __path__ 解析。

只懒加载 ADAPTER/DEFINITION/参数模型，避免归档 __init__ 的立即导入；在用实验不依赖本包。
"""

from importlib import import_module
from pathlib import Path

__path__.append(str(Path(__file__).resolve().parents[3] / "old/experiments/lab_workflows/experiment_modules" / __name__.rsplit(".", 1)[-1]))


def __getattr__(name: str):
    if name in {"ADAPTER", "DEFINITION"}:
        return getattr(import_module(".definition", __name__), name)
    if name == "MxKeithley6221OptimalControlRFParams":
        return getattr(import_module(".models", __name__), name)
    raise AttributeError(name)
