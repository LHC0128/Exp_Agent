"""DG4000 输出通道控制：输出开关、负载归一化、极性与同步。"""

import math

from typing import Optional

from hardware_gate.journal import journaled
from signal_generator.types import (
    OutputPolarity, SyncPolarity, VoltageUnit, normalize_output_load,
)

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from signal_generator._host import DG4000Host
else:
    DG4000Host = object  # 宿主协议只用于类型检查，运行时基类不变


@journaled
class DG4000OutputMixin(DG4000Host):
    """输出通道、负载与同步控制。"""

    # ==================================================================
    # 输出通道控制
    # ==================================================================

    def set_output(self, state: bool, channel: Optional[int] = None) -> None:
        """打开/关闭指定通道输出."""
        self.write(f":OUTPut{self._ch(channel)}:STATe "
                   f"{'ON' if state else 'OFF'}")

    def get_output(self, channel: Optional[int] = None) -> bool:
        """查询指定通道输出状态."""
        return self.query(f":OUTPut{self._ch(channel)}:STATe?") == "ON"

    def set_output_load(self, ohms: float | str,
                        channel: Optional[int] = None) -> None:
        """设置输出负载阻抗 (Ω)，高阻关键字和数值回读统一写为 INFinity。"""
        ch = self._ch(channel)
        value = normalize_output_load(ohms)
        expected = None if value == "INF" else float(value)
        self.write(f":OUTPut{ch}:LOAD {value if expected is not None else 'INFinity'}")
        actual = float(self.get_output_load(channel))
        matches = actual >= 9e37 if expected is None else math.isclose(actual, expected, rel_tol=1e-6)
        if not matches:
            target = "High-Z" if expected is None else f"{expected:g} Ω"
            raise RuntimeError(
                f"DG4000 CH{ch} 负载设置失败：期望 {target}，实际 {actual:g} Ω"
            )

    def get_output_load(self, channel: Optional[int] = None) -> str:
        """查询输出负载阻抗."""
        return self.query(f":OUTPut{self._ch(channel)}:LOAD?")

    def set_output_polarity(self, polarity: OutputPolarity,
                            channel: Optional[int] = None) -> None:
        """设置输出极性 (NORMal | INVerted)."""
        self.write(f":OUTPut{self._ch(channel)}:POLarity {polarity}")

    def set_sync_state(self, state: bool,
                       channel: Optional[int] = None) -> None:
        """打开/关闭同步信号输出.

        DG4000 真机行为（DG4162 固件 00.01.14 实测）：同步发生器只在「主输出 OFF→ON 边沿、
        且边沿时同步已使能」的情况下起振。输出已开启时写 ON 只更新状态位，同步口没有信号
        （同步通道实测仅 0.13 V 噪声）；补一次输出 OFF→ON 边沿后才出现 0→3.5 V TTL，无论
        边沿与写 ON 之间是否等待。APPLy 重绘波形既不产生也不破坏已锁存的同步，输出保持开启
        时后续重绘无需再次使能。DC 波形下没有同步输出。状态位回读（get_sync_state）不代表
        物理同步一定存在，需要确认同步信号时应直接测量同步通道幅度。
        """
        self.write(f":OUTPut{self._ch(channel)}:SYNC:STATe "
                   f"{'ON' if state else 'OFF'}")

    def get_sync_state(self, channel: Optional[int] = None) -> bool:
        """回读同步使能状态位；不代表物理同步一定输出（见 set_sync_state 说明）."""
        return self.query(f":OUTPut{self._ch(channel)}:SYNC:STATe?").strip().upper() in {"1", "ON"}

    def set_sync_polarity(self, polarity: SyncPolarity,
                          channel: Optional[int] = None) -> None:
        """设置同步信号极性."""
        self.write(f":OUTPut{self._ch(channel)}:SYNC:POLarity {polarity}")
