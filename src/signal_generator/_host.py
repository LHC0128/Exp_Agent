"""DG4000 / DG900 驱动 mixin 的宿主协议：只在类型检查时作为 mixin 基类。

各 mixin 调用的 ``write``、``_ch`` 等成员由组合后的驱动类（DG4000Instrument、DG900Instrument）
或其他 mixin 提供。mixin 写成::

    if TYPE_CHECKING:
        from signal_generator._host import DG4000Host
    else:
        DG4000Host = object

    class DG4000WaveMixin(DG4000Host): ...

运行时基类是 ``object``，MRO 与方法解析不变；类型检查时按下列签名核对 mixin 内的调用。
签名须与实现逐字一致，否则 pyright 报覆盖不兼容。
"""

from __future__ import annotations

from typing import Literal, Optional, Protocol, overload

import numpy as np
import pyvisa
from pyvisa.resources import MessageBasedResource

from signal_generator.types import WaveShape


class _SignalGeneratorHost(Protocol):
    resource_string: str
    timeout: int
    channel: int
    _rm: Optional[pyvisa.ResourceManager]
    _inst: Optional[MessageBasedResource]

    def _ch(self, channel: Optional[int]) -> int: ...
    def connect(self) -> None: ...
    def write(self, command: str) -> None: ...
    def query(self, command: str) -> str: ...
    def query_float(self, command: str) -> float: ...
    def wait_for_operation_complete(self) -> None: ...
    def raise_for_errors(self, *, max_errors: int = 20) -> None: ...
    def set_shape(self, shape: WaveShape, channel: Optional[int] = None) -> None: ...
    def set_frequency(self, freq: float, channel: Optional[int] = None) -> None: ...
    def set_amplitude(self, amplitude: float, channel: Optional[int] = None) -> None: ...
    def set_offset(self, offset: float, channel: Optional[int] = None) -> None: ...
    def set_phase_adjust(self, angle: float, channel: Optional[int] = None) -> None: ...
    def set_square_dcycle(self, percent: float, channel: Optional[int] = None) -> None: ...
    def set_ramp_symmetry(self, percent: float, channel: Optional[int] = None) -> None: ...
    def set_pulse_width(self, width: float, channel: Optional[int] = None) -> None: ...
    def set_dc_voltage(self, voltage: float, channel: Optional[int] = None) -> None: ...
    def set_output(self, state: bool, channel: Optional[int] = None) -> None: ...
    def get_output(self, channel: Optional[int] = None) -> bool: ...


class DG4000Host(_SignalGeneratorHost, Protocol):
    def query_int(self, command: str) -> int: ...

    @staticmethod
    def _expand_scpi_value(value: str) -> str: ...

    @overload
    def apply_wave(self, shape: Literal["SINusoid", "SQUare", "RAMP", "CUSTom", "HARMonic", "USER"],
                   channel: Optional[int] = None, *,
                   freq: Optional[float] = None,
                   amp: Optional[float] = None, offset: Optional[float] = None,
                   phase: Optional[float] = None) -> None: ...
    @overload
    def apply_wave(self, shape: Literal["PULSe"],
                   channel: Optional[int] = None, *,
                   freq: Optional[float] = None,
                   amp: Optional[float] = None, offset: Optional[float] = None,
                   delay: Optional[float] = None) -> None: ...
    @overload
    def apply_wave(self, shape: Literal["NOISe"],
                   channel: Optional[int] = None, *,
                   amp: Optional[float] = None,
                   offset: Optional[float] = None) -> None: ...


class DG900Host(_SignalGeneratorHost, Protocol):
    MOD_TYPES: tuple[str, ...]
    MIN_ARB_POINTS: int
    MAX_ARB_POINTS: int
    MAX_ARB_CHUNK_BYTES: int
    DEFAULT_ARB_POINTS: int
    MIN_SAMPLE_RATE: float
    MAX_SAMPLE_RATE: float
    _SHAPE_NAMES: dict[str, str]
    _VALUE_NAMES: dict[str, str]
    _selected_mod_types: dict[int, str]
    _arb_file_points: dict[str, int]

    def _ensure_connected(self) -> None: ...
    def query_bool(self, command: str) -> bool: ...
    def clear_status(self) -> None: ...
    def apply_wave(self, shape, channel=None, **kwargs): ...

    @classmethod
    def _expand_value(cls, value: str) -> str: ...

    @staticmethod
    def _arb_codes(values) -> np.ndarray: ...

    def _arb_chunks(self, codes: np.ndarray) -> list[str]: ...
