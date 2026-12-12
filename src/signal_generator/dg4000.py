"""RIGOL DG4000 系列函数/任意波形发生器 PyVISA 封装。"""

import logging

from typing import Mapping, Optional, cast

import pyvisa
from pyvisa.resources import MessageBasedResource

from signal_generator import _visa
from hardware_gate import require_hardware_access
from hardware_gate.journal import journaled
from signal_generator.dg4000_arb import DG4000ArbMixin
from signal_generator.dg4000_io import DG4000IOMixin
from signal_generator.dg4000_modulation import DG4000ModMixin
from signal_generator.dg4000_output import DG4000OutputMixin
from signal_generator.dg4000_setup import DG4000SetupMixin
from signal_generator.dg4000_sweep_burst import DG4000SweepBurstMixin
from signal_generator.dg4000_wave import DG4000WaveMixin

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 10000  # ms

# ---------------------------------------------------------------------------
# 共有参数类型
# ---------------------------------------------------------------------------

from signal_generator.types import (
    BurstMode, ModType, OutputPolarity, PulseTransition, SweepSpacing,
    SyncPolarity, VoltageUnit, WaveShape, normalize_output_load,
)


@journaled
class DG4000Instrument(
    DG4000IOMixin, DG4000WaveMixin, DG4000OutputMixin, DG4000ModMixin,
    DG4000SweepBurstMixin, DG4000ArbMixin, DG4000SetupMixin,
):
    """RIGOL DG4000 系列函数/任意波形发生器 PyVISA 封装.

    支持型号: DG4162, DG4202 等 DG4000 系列。

    可通过 channel 参数绑定实例到固定通道:

        ch1 = DG4000Instrument("USB0::...", channel=1)  # 默认 CH1
        ch2 = DG4000Instrument("USB0::...", channel=2)  # 默认 CH2
        ch1.set_frequency(1000)   # 操作 CH1
        ch2.set_frequency(2000)   # 操作 CH2
    """

    def __init__(self, resource_string: str, timeout: int = DEFAULT_TIMEOUT,
                 channel: int = 1,
                 load_policy: Mapping[int, float | str] | None = None):
        self.resource_string = resource_string
        self.timeout = timeout
        self.channel = channel      # 实例默认通道
        self._load_policy = dict(load_policy or {})
        self._rm: Optional[pyvisa.ResourceManager] = None
        self._inst: Optional[MessageBasedResource] = None

    @property
    def load_policy(self) -> dict[int, float | str]:
        """连接时待应用的通道负载策略。"""
        return dict(self._load_policy)

    def _ch(self, channel: Optional[int]) -> int:
        """解析通道号: 优先使用调用者传入的值，否则回退到实例默认通道."""
        return channel if channel is not None else self.channel

    # ==================================================================
    # 连接管理
    # ==================================================================

    def connect(self) -> None:
        require_hardware_access(f"DG4000 {self.resource_string}")
        self._rm = pyvisa.ResourceManager()
        # 本驱动只打开 INSTR/SOCKET 资源，均为基于消息的 VISA 会话。
        self._inst = inst = cast(MessageBasedResource, self._rm.open_resource(self.resource_string))
        inst.timeout = self.timeout
        idn = self.idn()
        for channel, load in self._load_policy.items():
            self.set_output_load(load, channel=channel)
        logger.info("已连接: %s", idn)

    def disconnect(self) -> None:
        if self._inst:
            try:
                self._inst.close()
            except Exception:
                pass
            self._inst = None
        if self._rm:
            # pyvisa-py 的后端是进程级单例，rm.close() 会摧毁其他设备的会话
            self._rm = None

    def __enter__(self) -> "DG4000Instrument":
        self.connect()
        return self

    def __exit__(self, *args) -> None:
        self.disconnect()

    # ==================================================================
    # 系统 (SYSTem)
    # ==================================================================

    def set_ref_clock_source(self, source: str) -> None:
        """设置参考时钟源: INTernal (内部 10 MHz) | EXTernal (外部).

        使用 EXTernal 时，需从后面板 [10MHz In/Out] 接口注入外部 10 MHz 时钟。
        可用于多台仪器同步。

        参数
        ----------
        source : str
            "INTernal" — 内部 10 MHz 参考时钟（默认）
            "EXTernal" — 外部参考时钟（需注入 10 MHz 信号）
        """
        self.write(f":SYSTem:ROSCillator:SOURce {source}")

    def get_ref_clock_source(self) -> str:
        """查询当前参考时钟源: INTernal | EXTernal."""
        return self.query(":SYSTem:ROSCillator:SOURce?")

    def system_error(self) -> str:
        """查询并清除系统错误队列."""
        return self.query(":SYSTem:ERRor?")

    def system_version(self) -> str:
        """查询 SCPI 版本."""
        return self.query(":SYSTem:VERSion?")

    def wait_for_operation_complete(self) -> None:
        """等待波形上传和设置完成。"""
        if self.query("*OPC?").strip() not in {"1", "+1"}:
            raise RuntimeError("DG4000 未确认操作完成")

    def raise_for_errors(self, *, max_errors: int = 20) -> None:
        """读取错误队列，避免将命令被拒绝误报为配置成功。"""
        errors = []
        for _ in range(max_errors):
            response = self.system_error().strip()
            try:
                code = int(response.split(",", 1)[0])
            except ValueError:
                raise RuntimeError(f"DG4000 错误队列响应无效：{response}")
            if code == 0:
                break
            errors.append(response)
        else:
            errors.append("错误队列未清空")
        if errors:
            raise RuntimeError("DG4000：" + "；".join(errors))

    def system_preset(self) -> None:
        """恢复出厂预设."""
        self.write(":SYSTem:PRESet")

    def system_beep(self) -> None:
        """发出蜂鸣声."""
        self.write(":SYSTem:BEEPer:IMMediate")

    def all_off(self) -> None:
        """关闭所有通道输出."""
        self.set_output(False, channel=1)
        self.set_output(False, channel=2)

    def set_counter(self, enable=True):
        """打开或关闭频率计。"""
        self.write(f":COUNter:STATe {'ON' if enable else 'OFF'}")

    def get_counter_measure(self):
        """返回频率计的原始测量字符串。"""
        self._ensure_connected()
        return cast(MessageBasedResource, self._inst).query(":COUNter:MEASure?")  # _ensure_connected 失败即抛异常

    def get_screenshot(self, format="BMP", save_path=None, timeout_ms=15000):
        """完整读取 BMP 图片，保存后仍返回图片字节。"""
        return _visa.get_screenshot(self, format, save_path, timeout_ms, supports_png=False)

    def recover_connection(self, drain_reads=3):
        """清理通信队列并返回身份，不复位仪器。"""
        return _visa.recover_connection(self, drain_reads)

    def recover_connection_with_reset(self, wait_seconds=8.0):
        """显式复位仪器并返回身份，会恢复仪器默认设置。"""
        if wait_seconds is None:
            raise ValueError("wait_seconds 必须是有限的非负数")
        return _visa.recover_connection(self, 3, wait_seconds=wait_seconds)

    @classmethod
    def reset_stuck_resource(cls, resource_string, wait_seconds=8.0):
        """无需预先连接即可显式复位资源，操作后关闭临时连接。"""
        device = cls(resource_string)
        try:
            return device.recover_connection_with_reset(wait_seconds)
        finally:
            device.disconnect()
