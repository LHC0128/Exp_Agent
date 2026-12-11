"""DG900 调制设置：类型选择、开关与各调制参数。"""

from typing import Optional

from hardware_gate.journal import journaled
from signal_generator.types import ModType, OutputPolarity

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from signal_generator._host import DG900Host
else:
    DG900Host = object  # 宿主协议只用于类型检查，运行时基类不变


@journaled
class DG900ModMixin(DG900Host):
    """调制类型、调制源与各调制参数。"""

    # ------------------------------------------------------------------
    # 调制
    # ------------------------------------------------------------------

    def set_mod_type_state(self, mod_type: str, state: bool,
                           channel: Optional[int] = None) -> None:
        self.write(
            f":SOURce{self._ch(channel)}:{mod_type}:STATe "
            f"{'ON' if state else 'OFF'}"
        )

    def get_mod_type_state(self, mod_type: str,
                           channel: Optional[int] = None) -> bool:
        return self.query_bool(
            f":SOURce{self._ch(channel)}:{mod_type}:STATe?"
        )

    def get_active_mod_type(self, channel: Optional[int] = None) -> Optional[str]:
        """返回当前启用的调制类型；全部关闭时返回 None。"""
        for mod_type in self.MOD_TYPES:
            if self.get_mod_type_state(mod_type, channel):
                return mod_type
        return None

    def set_mod_type(self, mod_type: ModType,
                     channel: Optional[int] = None) -> None:
        """选择兼容接口后续 ``set_mod_state`` 使用的调制类型。"""
        if mod_type not in self.MOD_TYPES:
            raise ValueError(f"DG900 不支持调制类型: {mod_type}")
        self._selected_mod_types[self._ch(channel)] = mod_type

    def get_mod_type(self, channel: Optional[int] = None) -> str:
        ch = self._ch(channel)
        return (
            self.get_active_mod_type(ch)
            or self._selected_mod_types.get(ch, "AM")
        )

    def set_mod_state(self, state: bool,
                      channel: Optional[int] = None) -> None:
        ch = self._ch(channel)
        if not state:
            self.disable_all_mod(ch)
            return
        mod_type = (
            self._selected_mod_types.get(ch)
            or self.get_active_mod_type(ch)
            or "AM"
        )
        self.disable_all_mod(ch)
        self.set_mod_type_state(mod_type, True, ch)

    def get_mod_state(self, channel: Optional[int] = None) -> bool:
        return self.get_active_mod_type(channel) is not None

    def disable_all_mod(self, channel: Optional[int] = None) -> None:
        """关闭当前启用的调制，避免向不兼容波形写入无效状态命令."""
        for mod_type in self.MOD_TYPES:
            if self.get_mod_type_state(mod_type, channel):
                self.set_mod_type_state(mod_type, False, channel)

    def _set_mod_value(self, mod_type: str, suffix: str, value,
                       channel: Optional[int]) -> None:
        self.write(
            f":SOURce{self._ch(channel)}:{mod_type}:{suffix} {value}"
        )

    def _get_mod_float(self, mod_type: str, suffix: str,
                       channel: Optional[int]) -> float:
        return self.query_float(
            f":SOURce{self._ch(channel)}:{mod_type}:{suffix}?"
        )

    def _get_mod_text(self, mod_type: str, suffix: str,
                      channel: Optional[int]) -> str:
        return self._expand_value(self.query(
            f":SOURce{self._ch(channel)}:{mod_type}:{suffix}?"
        ))

    def set_mod_am_depth(self, depth: float, channel: Optional[int] = None) -> None:
        self._set_mod_value("AM", "DEPTh", depth, channel)

    def get_mod_am_depth(self, channel: Optional[int] = None) -> float:
        return self._get_mod_float("AM", "DEPTh", channel)

    def set_mod_fm_deviation(self, deviation: float,
                             channel: Optional[int] = None) -> None:
        self._set_mod_value("FM", "DEViation", deviation, channel)

    def get_mod_fm_deviation(self, channel: Optional[int] = None) -> float:
        return self._get_mod_float("FM", "DEViation", channel)

    def set_mod_pm_deviation(self, deviation: float,
                             channel: Optional[int] = None) -> None:
        self._set_mod_value("PM", "DEViation", deviation, channel)

    def get_mod_pm_deviation(self, channel: Optional[int] = None) -> float:
        return self._get_mod_float("PM", "DEViation", channel)

    def set_mod_fsk_frequency(self, freq: float,
                              channel: Optional[int] = None) -> None:
        self._set_mod_value("FSKey", "FREQuency", freq, channel)

    def get_mod_fsk_frequency(self, channel: Optional[int] = None) -> float:
        return self._get_mod_float("FSKey", "FREQuency", channel)

    def set_mod_fsk_rate(self, rate: float,
                         channel: Optional[int] = None) -> None:
        self._set_mod_value("FSKey", "INTernal:RATE", rate, channel)

    def get_mod_fsk_rate(self, channel: Optional[int] = None) -> float:
        return self._get_mod_float("FSKey", "INTernal:RATE", channel)

    def set_mod_fsk_polarity(self, polarity: OutputPolarity,
                             channel: Optional[int] = None) -> None:
        self._set_mod_value("FSKey", "POLarity", polarity, channel)

    def get_mod_fsk_polarity(self, channel: Optional[int] = None) -> str:
        return self._get_mod_text("FSKey", "POLarity", channel)

    def set_mod_pwm_deviation_dcycle(self, percent: float,
                                     channel: Optional[int] = None) -> None:
        self._set_mod_value("PWM", "DEViation:DCYCle", percent, channel)

    def get_mod_pwm_deviation_dcycle(self,
                                     channel: Optional[int] = None) -> float:
        return self._get_mod_float("PWM", "DEViation:DCYCle", channel)

    def set_mod_source(self, source: str,
                       channel: Optional[int] = None) -> None:
        ch = self._ch(channel)
        mod_type = self._selected_mod_types.get(ch) or self.get_mod_type(ch)
        self._set_mod_value(mod_type, "SOURce", source, channel)

    def get_mod_source(self, channel: Optional[int] = None) -> str:
        return self._get_mod_text(self.get_mod_type(channel), "SOURce", channel)

    def set_mod_internal_frequency(self, mod_type: str, value: float,
                                   channel: Optional[int] = None) -> None:
        suffix = "INTernal:RATE" if mod_type == "FSKey" else "INTernal:FREQuency"
        self._set_mod_value(mod_type, suffix, value, channel)

    def get_mod_internal_frequency(self, mod_type: str,
                                   channel: Optional[int] = None) -> float:
        suffix = "INTernal:RATE" if mod_type == "FSKey" else "INTernal:FREQuency"
        return self._get_mod_float(mod_type, suffix, channel)

    def set_mod_internal_function(self, mod_type: str, value: str,
                                  channel: Optional[int] = None) -> None:
        self._set_mod_value(mod_type, "INTernal:FUNCtion", value, channel)

    def get_mod_internal_function(self, mod_type: str,
                                  channel: Optional[int] = None) -> str:
        return self._get_mod_text(mod_type, "INTernal:FUNCtion", channel)
