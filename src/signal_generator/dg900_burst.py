"""DG900 脉冲串设置。"""

from typing import Optional

from hardware_gate.journal import journaled
from signal_generator.types import BurstMode

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from signal_generator._host import DG900Host
else:
    DG900Host = object  # 宿主协议只用于类型检查，运行时基类不变


@journaled
class DG900BurstMixin(DG900Host):
    """脉冲串模式、周期数与触发参数。"""

    # ------------------------------------------------------------------
    # Burst
    # ------------------------------------------------------------------

    def set_burst_state(self, state: bool,
                        channel: Optional[int] = None) -> None:
        self.write(
            f":SOURce{self._ch(channel)}:BURSt:STATe "
            f"{'ON' if state else 'OFF'}"
        )

    def get_burst_state(self, channel: Optional[int] = None) -> bool:
        return self.query_bool(f":SOURce{self._ch(channel)}:BURSt:STATe?")

    def set_burst_mode(self, mode: BurstMode,
                       channel: Optional[int] = None) -> None:
        ch = self._ch(channel)
        if str(mode).upper().startswith("INF"):
            self.write(f":SOURce{ch}:BURSt:MODE TRIGgered")
            self.set_burst_ncycles("INFinity", ch)
            return
        self.write(f":SOURce{ch}:BURSt:MODE {mode}")

    def get_burst_mode(self, channel: Optional[int] = None) -> str:
        ch = self._ch(channel)
        mode = self._expand_value(
            self.query(f":SOURce{ch}:BURSt:MODE?")
        )
        if mode == "TRIGgered":
            try:
                if self.get_burst_ncycles(ch) == "INFinity":
                    return "INFinity"
            except Exception:
                pass
        return mode

    def set_burst_ncycles(self, n,
                          channel: Optional[int] = None) -> None:
        self.write(f":SOURce{self._ch(channel)}:BURSt:NCYCles {n}")

    def get_burst_ncycles(self, channel: Optional[int] = None):
        value = self.query(f":SOURce{self._ch(channel)}:BURSt:NCYCles?")
        numeric = None if value.strip().upper().startswith("INF") else float(value)
        return "INFinity" if numeric is None or numeric >= 9e37 else int(numeric)

    def set_burst_phase(self, angle: float,
                        channel: Optional[int] = None) -> None:
        self.write(f":SOURce{self._ch(channel)}:BURSt:PHASe {angle}")

    def get_burst_phase(self, channel: Optional[int] = None) -> float:
        return self.query_float(f":SOURce{self._ch(channel)}:BURSt:PHASe?")

    def set_burst_period(self, seconds: float,
                         channel: Optional[int] = None) -> None:
        self.write(
            f":SOURce{self._ch(channel)}:BURSt:INTernal:PERiod {seconds:e}"
        )

    def get_burst_period(self, channel: Optional[int] = None) -> float:
        return self.query_float(
            f":SOURce{self._ch(channel)}:BURSt:INTernal:PERiod?"
        )

    def set_burst_delay(self, seconds: float,
                        channel: Optional[int] = None) -> None:
        self.write(f":TRIGger{self._ch(channel)}:DELay {seconds:e}")

    def get_burst_delay(self, channel: Optional[int] = None) -> float:
        return self.query_float(f":TRIGger{self._ch(channel)}:DELay?")

    def set_burst_trigger_source(self, source: str,
                                 channel: Optional[int] = None) -> None:
        self.write(f":TRIGger{self._ch(channel)}:SOURce {source}")

    def get_burst_trigger_source(self, channel: Optional[int] = None) -> str:
        return self._expand_value(
            self.query(f":TRIGger{self._ch(channel)}:SOURce?")
        )

    def set_burst_trigger_slope(self, slope: str,
                                channel: Optional[int] = None) -> None:
        self.write(f":TRIGger{self._ch(channel)}:SLOPe {slope}")

    def get_burst_trigger_slope(self, channel: Optional[int] = None) -> str:
        return self._expand_value(
            self.query(f":TRIGger{self._ch(channel)}:SLOPe?")
        )

    def burst_trigger(self, channel: Optional[int] = None) -> None:
        self.write(f":TRIGger{self._ch(channel)}:IMMediate")
