"""DG4000 频率扫描与脉冲串设置。"""

from typing import Optional

from hardware_gate.journal import journaled
from signal_generator.types import BurstMode, SweepSpacing

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from signal_generator._host import DG4000Host
else:
    DG4000Host = object  # 宿主协议只用于类型检查，运行时基类不变


@journaled
class DG4000SweepBurstMixin(DG4000Host):
    """扫描参数、脉冲串参数与手动触发。"""

    # ==================================================================
    # 扫描 (SWEep)
    # ==================================================================

    def set_sweep_state(self, state: bool,
                        channel: Optional[int] = None) -> None:
        """打开/关闭扫描."""
        self.write(f":SOURce{self._ch(channel)}:SWEep:STATe "
                   f"{'ON' if state else 'OFF'}")

    def set_sweep_time(self, seconds: float,
                       channel: Optional[int] = None) -> None:
        """设置扫描时间 (s)."""
        self.write(f":SOURce{self._ch(channel)}:SWEep:TIME {seconds:e}")

    def set_sweep_spacing(self, spacing: SweepSpacing,
                          channel: Optional[int] = None) -> None:
        """设置扫描间隔模式: LINear / LOGarithmic."""
        self.write(f":SOURce{self._ch(channel)}:SWEep:SPACing {spacing}")

    def set_sweep_start_freq(self, freq: float,
                             channel: Optional[int] = None) -> None:
        """设置扫描起始频率 (Hz)."""
        self.write(f":SOURce{self._ch(channel)}:SWEep:STARt {freq:e}")

    def set_sweep_stop_freq(self, freq: float,
                            channel: Optional[int] = None) -> None:
        """设置扫描终止频率 (Hz)."""
        self.write(f":SOURce{self._ch(channel)}:SWEep:STOP {freq:e}")

    def set_sweep_center_freq(self, freq: float,
                              channel: Optional[int] = None) -> None:
        """设置扫描中心频率 (Hz)."""
        self.write(f":SOURce{self._ch(channel)}:FREQuency:CENTer {freq:e}")

    def set_sweep_span(self, span: float,
                       channel: Optional[int] = None) -> None:
        """设置扫描频率跨度 (Hz)."""
        self.write(f":SOURce{self._ch(channel)}:FREQuency:SPAN {span:e}")

    def sweep_trigger(self, channel: Optional[int] = None) -> None:
        """触发一次扫描."""
        self.write(f":SOURce{self._ch(channel)}:SWEep:TRIGger:IMMediate")

    # ==================================================================
    # 脉冲串 (BURSt)
    # ==================================================================

    def set_burst_state(self, state: bool,
                        channel: Optional[int] = None) -> None:
        """打开/关闭脉冲串模式."""
        self.write(f":SOURce{self._ch(channel)}:BURSt:STATe "
                   f"{'ON' if state else 'OFF'}")

    def get_burst_state(self, channel: Optional[int] = None) -> bool:
        return self.query(
            f":SOURce{self._ch(channel)}:BURSt:STATe?").upper() in {"1", "ON"}

    def set_burst_mode(self, mode: BurstMode,
                       channel: Optional[int] = None) -> None:
        """设置脉冲串模式: TRIGgered / GATed."""
        self.write(f":SOURce{self._ch(channel)}:BURSt:MODE {mode}")

    def get_burst_mode(self, channel: Optional[int] = None) -> str:
        return self._expand_scpi_value(
            self.query(f":SOURce{self._ch(channel)}:BURSt:MODE?")
        )

    def set_burst_ncycles(self, n,
                          channel: Optional[int] = None) -> None:
        """设置脉冲串周期数 (1-50000)."""
        self.write(f":SOURce{self._ch(channel)}:BURSt:NCYCles {n}")

    def get_burst_ncycles(self, channel: Optional[int] = None):
        value = self.query(f":SOURce{self._ch(channel)}:BURSt:NCYCles?")
        numeric = None if value.upper().startswith("INF") else float(value)
        return "INFinity" if numeric is None or numeric >= 9e37 else int(numeric)

    def set_burst_phase(self, angle: float,
                        channel: Optional[int] = None) -> None:
        """设置脉冲串起始相位 (度)."""
        self.write(f":SOURce{self._ch(channel)}:BURSt:PHASe {angle}")

    def get_burst_phase(self, channel: Optional[int] = None) -> float:
        return self.query_float(f":SOURce{self._ch(channel)}:BURSt:PHASe?")

    def set_burst_period(self, seconds: float,
                         channel: Optional[int] = None) -> None:
        """设置脉冲串周期 (s)."""
        self.write(
            f":SOURce{self._ch(channel)}:BURSt:INTernal:PERiod {seconds:e}")

    def get_burst_period(self, channel: Optional[int] = None) -> float:
        return self.query_float(
            f":SOURce{self._ch(channel)}:BURSt:INTernal:PERiod?"
        )

    def set_burst_delay(self, seconds: float,
                        channel: Optional[int] = None) -> None:
        """设置脉冲串延迟 (s)."""
        self.write(f":SOURce{self._ch(channel)}:BURSt:TDELay {seconds:e}")

    def get_burst_delay(self, channel: Optional[int] = None) -> float:
        return self.query_float(
            f":SOURce{self._ch(channel)}:BURSt:TDELay?"
        )

    def set_burst_trigger_source(self, source: str,
                                 channel: Optional[int] = None) -> None:
        """设置脉冲串触发源: INTernal | EXTernal | MANual."""
        self.write(
            f":SOURce{self._ch(channel)}:BURSt:TRIGger:SOURce {source}")

    def get_burst_trigger_source(self,
                                 channel: Optional[int] = None) -> str:
        return self._expand_scpi_value(self.query(
            f":SOURce{self._ch(channel)}:BURSt:TRIGger:SOURce?"
        ))

    def set_burst_trigger_slope(self, slope: str,
                                channel: Optional[int] = None) -> None:
        """设置脉冲串触发边沿: POSitive | NEGative."""
        self.write(
            f":SOURce{self._ch(channel)}:BURSt:TRIGger:SLOPe {slope}")

    def get_burst_trigger_slope(self,
                                channel: Optional[int] = None) -> str:
        return self._expand_scpi_value(self.query(
            f":SOURce{self._ch(channel)}:BURSt:TRIGger:SLOPe?"
        ))

    def burst_trigger(self, channel: Optional[int] = None) -> None:
        """手动触发一次脉冲串."""
        self.write(f":SOURce{self._ch(channel)}:BURSt:TRIGger:IMMediate")
