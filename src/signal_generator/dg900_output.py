"""DG900 输出通道、负载归一化与参考时钟。"""

import math

from typing import Optional

from hardware_gate.journal import journaled
from signal_generator.types import VoltageUnit, normalize_output_load

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from signal_generator._host import DG900Host
else:
    DG900Host = object  # 宿主协议只用于类型检查，运行时基类不变


@journaled
class DG900OutputMixin(DG900Host):
    """输出开关、负载、同步与时钟源。"""

    # ------------------------------------------------------------------
    # 输出开关 / 时钟
    # ------------------------------------------------------------------

    def set_output(self, state: bool,
                   channel: Optional[int] = None) -> None:
        """打开/关闭指定通道输出."""
        ch = self._ch(channel)
        self.write(f":OUTPut{ch}:STATe {'ON' if state else 'OFF'}")

    def get_output(self, channel: Optional[int] = None) -> bool:
        """读取指定通道输出状态。"""
        ch = self._ch(channel)
        value = self.query(f":OUTPut{ch}:STATe?").strip().upper()
        return value in {"1", "ON"}

    def set_output_load(self, ohms: float | str,
                        channel: Optional[int] = None) -> None:
        """设置负载并回读验证；高阻使用 INF，避免长参数拼写差异。"""
        value = normalize_output_load(ohms)
        expected = None if value == "INF" else float(value)
        self.write(f":OUTPut{self._ch(channel)}:LOAD {value}")
        actual = float(self.get_output_load(channel))
        matches = actual >= 9e37 if expected is None else math.isclose(actual, expected, rel_tol=1e-6)
        if not matches:
            target = "High-Z" if expected is None else f"{expected:g} Ω"
            raise RuntimeError(
                f"DG900 CH{self._ch(channel)} 负载设置失败：期望 {target}，实际 {actual:g} Ω"
            )

    def get_output_load(self, channel: Optional[int] = None) -> str:
        return self.query(f":OUTPut{self._ch(channel)}:LOAD?")

    def set_voltage_unit(self, unit: VoltageUnit,
                         channel: Optional[int] = None) -> None:
        normalized = str(unit).upper()
        if normalized not in {"VPP", "VRMS", "DBM"}:
            raise ValueError("幅度单位必须为 VPP、VRMS 或 DBM")
        self.write(f":SOURce{self._ch(channel)}:VOLTage:UNIT {normalized}")

    def get_voltage_unit(self, channel: Optional[int] = None) -> str:
        return self.query(
            f":SOURce{self._ch(channel)}:VOLTage:UNIT?"
        ).strip().upper()

    def set_sync_state(self, state: bool,
                       channel: Optional[int] = None) -> None:
        self.write(
            f":OUTPut{self._ch(channel)}:SYNC {'ON' if state else 'OFF'}"
        )

    def get_sync_state(self, channel: Optional[int] = None) -> bool:
        return self.query_bool(f":OUTPut{self._ch(channel)}:SYNC?")

    def set_ref_clock_source(self, source: str) -> None:
        """设置参考时钟源 (INTernal / EXTernal)."""
        self.write(f":SYSTem:ROSCillator:SOURce {source}")

    def get_ref_clock_source(self) -> str:
        """读取参考时钟源。"""
        return self.query(":SYSTem:ROSCillator:SOURce?")
