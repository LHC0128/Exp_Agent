"""RIGOL DG900 Pro 系列信号发生器 PyVISA 封装.

支持型号: DG912 Pro 等 DG900 Pro 系列。
VISA resource 中含有 "DG9" 标识符（DG4000 系列为 "DG4E"）。

与 DG4000 的核心差异:
    DG4000: :SOURce<n>:FUNCtion:SHAPe DC
    DG900:  :SOURce<n>:APPLy:DC DEF,DEF,<offset>

用法:
    dg = DG900Instrument("USB0::0x1AB1::0x0646::DG9Q280100002::INSTR", channel=2)
    dg.connect()
    dg.setup_dc(0.1)         # CH2 输出 0.1 V DC
    dg.set_output(False)     # 关闭 CH2 输出
    dg.disconnect()
"""

import logging

from typing import Mapping, Optional, cast

import pyvisa
from pyvisa.resources import MessageBasedResource

from signal_generator import _visa
from hardware_gate import require_hardware_access
from hardware_gate.journal import journaled
from signal_generator.dg900_arb import DG900ArbMixin
from signal_generator.dg900_burst import DG900BurstMixin
from signal_generator.dg900_files import DG900FileMixin
from signal_generator.dg900_io import DG900IOMixin
from signal_generator.dg900_modulation import DG900ModMixin
from signal_generator.dg900_output import DG900OutputMixin
from signal_generator.dg900_setup import DG900SetupMixin
from signal_generator.dg900_wave import DG900WaveMixin

from signal_generator.types import (
    BurstMode, ModType, OutputPolarity, VoltageUnit, WaveShape,
    normalize_output_load,
)

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 10000  # ms


@journaled
class DG900Instrument(
    DG900IOMixin, DG900WaveMixin, DG900ModMixin, DG900BurstMixin,
    DG900OutputMixin, DG900SetupMixin, DG900ArbMixin, DG900FileMixin,
):
    """RIGOL DG900 Pro 系列 PyVISA 封装."""

    MOD_TYPES = ("AM", "FM", "PM", "FSKey", "PWM")
    MIN_ARB_POINTS = 32
    MAX_ARB_POINTS = 16 * 1024 * 1024
    MAX_ARB_CHUNK_BYTES = 20_000
    DEFAULT_ARB_POINTS = 16_384
    MIN_SAMPLE_RATE = 1e-6
    MAX_SAMPLE_RATE = 312.5e6

    _SHAPE_NAMES = {
        "SIN": "SINusoid",
        "SQU": "SQUare",
        "RAMP": "RAMP",
        "PULS": "PULSe",
        "NOIS": "NOISe",
        "DC": "DC",
        "HARM": "HARMonic",
        "ARB": "ARBitrary",
        "SEQ": "SEQuence",
    }

    _VALUE_NAMES = {
        "INT": "INTernal",
        "EXT": "EXTernal",
        "NORM": "NORMal",
        "INV": "INVerted",
        "TRIG": "TRIGgered",
        "GAT": "GATed",
        "IMM": "IMMediate",
        "BUS": "BUS",
        "TIM": "TIMer",
        "POS": "POSitive",
        "NEG": "NEGative",
        "INF": "INFinity",
        "SIN": "SINusoid",
        "SQU": "SQUare",
        "TRI": "TRIangle",
        "RAMP": "RAMP",
        "NRAM": "NRAMp",
        "NOIS": "NOISe",
        "ARB": "ARBitrary",
    }

    def __init__(self, resource_string: str, timeout: int = DEFAULT_TIMEOUT,
                 channel: int = 1,
                 load_policy: Mapping[int, float | str] | None = None):
        self.resource_string = resource_string
        self.timeout = timeout
        self.channel = channel
        self._load_policy = dict(load_policy or {})
        self._rm: Optional[pyvisa.ResourceManager] = None
        self._inst: Optional[MessageBasedResource] = None
        self._selected_mod_types: dict[int, str] = {}
        self._arb_file_points: dict[str, int] = {}

    @property
    def load_policy(self) -> dict[int, float | str]:
        """连接时待应用的通道负载策略。"""
        return dict(self._load_policy)

    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------

    def _ch(self, channel: Optional[int]) -> int:
        """解析通道号: 优先用传入值，否则用实例默认通道."""
        return channel if channel is not None else self.channel

    def _ensure_connected(self) -> None:
        """若未连接则自动连接."""
        if self._inst is None:
            self.connect()

    # ------------------------------------------------------------------
    # 连接管理
    # ------------------------------------------------------------------

    def connect(self) -> None:
        """打开 PyVISA 资源。"""
        require_hardware_access(f"DG900 {self.resource_string}")
        self._rm = pyvisa.ResourceManager()
        # 本驱动只打开 INSTR/SOCKET 资源，均为基于消息的 VISA 会话。
        self._inst = inst = cast(MessageBasedResource, self._rm.open_resource(self.resource_string))
        inst.timeout = self.timeout
        if self.resource_string.upper().endswith("::SOCKET"):
            # 流式 Socket 没有 EOI，使用 LF 判断回读消息结束。
            inst.read_termination = "\n"
            inst.write_termination = "\n"
        try:
            idn = self.idn()
            for channel, load in self._load_policy.items():
                self.set_output_load(load, channel=channel)
        except Exception:
            self.disconnect()
            raise
        logger.info("已连接 DG900: %s", idn)

    def disconnect(self) -> None:
        """关闭 PyVISA 资源."""
        if self._inst:
            try:
                self._inst.close()
            except Exception:
                pass
            self._inst = None
        if self._rm:
            # pyvisa-py 的后端是进程级单例，rm.close() 会摧毁其他设备的会话
            self._rm = None

    def __enter__(self) -> "DG900Instrument":
        self.connect()
        return self

    def __exit__(self, *args) -> None:
        self.disconnect()

    def idn(self) -> str:
        """查询设备标识."""
        return self.query("*IDN?")

    def all_off(self) -> None:
        for channel in (1, 2):
            self.set_output(False, channel)

    def set_counter(self, enable=True):
        """打开或关闭频率计。"""
        self.write(f":COUNter:STATe {'ON' if enable else 'OFF'}")

    def get_counter_measure(self):
        """返回频率计的原始测量字符串。"""
        self._ensure_connected()
        return cast(MessageBasedResource, self._inst).query(":COUNter:MEASure?")  # _ensure_connected 失败即抛异常

    def get_screenshot(self, format="BMP", save_path=None, timeout_ms=15000):
        """完整读取 BMP/PNG 图片，保存后仍返回图片字节。"""
        return _visa.get_screenshot(self, format, save_path, timeout_ms, supports_png=True)

    def recover_connection(self, drain_reads=3):
        """清理通信队列并返回身份，不复位仪器。"""
        return _visa.recover_connection(self, drain_reads)

    def recover_connection_with_reset(self, wait_seconds=8.0):
        """显式复位仪器并返回身份，会恢复仪器默认设置。"""
        if wait_seconds is None:
            raise ValueError("wait_seconds 必须是有限的非负数")
        self._selected_mod_types.clear()
        return _visa.recover_connection(self, 3, wait_seconds=wait_seconds)

    @classmethod
    def reset_stuck_resource(cls, resource_string, wait_seconds=8.0):
        """无需预先连接即可显式复位资源，操作后关闭临时连接。"""
        device = cls(resource_string)
        try:
            return device.recover_connection_with_reset(wait_seconds)
        finally:
            device.disconnect()

    def set_mod_am_dssc(self, state, channel=None):
        """设置 AM 载波抑制，不改变调制开关。"""
        self._set_mod_value("AM", "DSSC", "ON" if state else "OFF", channel)
