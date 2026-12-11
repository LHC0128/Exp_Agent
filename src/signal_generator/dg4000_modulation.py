"""DG4000 调制设置：AM/FM/PM/FSK/PWM 的开关与参数。"""

from typing import Optional

from hardware_gate.journal import journaled
from signal_generator.types import ModType, OutputPolarity, WaveShape

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from signal_generator._host import DG4000Host
else:
    DG4000Host = object  # 宿主协议只用于类型检查，运行时基类不变


@journaled
class DG4000ModMixin(DG4000Host):
    """调制类型、调制源与各调制参数。"""

    # ==================================================================
    # 调制 (MOD)
    # ==================================================================

    def set_mod_type(self, mod_type: ModType,
                     channel: Optional[int] = None) -> None:
        """设置调制类型."""
        self.write(f":SOURce{self._ch(channel)}:MOD:TYPE {mod_type}")

    def get_mod_type(self, channel: Optional[int] = None) -> str:
        return self._expand_scpi_value(
            self.query(f":SOURce{self._ch(channel)}:MOD:TYPE?")
        )

    def set_mod_state(self, state: bool,
                      channel: Optional[int] = None) -> None:
        """打开/关闭调制."""
        self.write(f":SOURce{self._ch(channel)}:MOD:STATe "
                   f"{'ON' if state else 'OFF'}")

    def get_mod_state(self, channel: Optional[int] = None) -> bool:
        return self.query(
            f":SOURce{self._ch(channel)}:MOD:STATe?").upper() in {"1", "ON"}

    def set_mod_source(self, source: str,
                       channel: Optional[int] = None) -> None:
        """设置调制源 (INTernal | EXTernal)，适用于当前调制类型.

        根据当前已选的调制类型 (AM/FM/PM/FSK/PWM)，自动选择对应的
        :SOURce:MOD:<type>:SOURce 命令。
        """
        ch = self._ch(channel)
        mod_type = self.query(f":SOURce{ch}:MOD:TYPe?").strip()
        self.write(f":SOURce{ch}:MOD:{mod_type}:SOURce {source}")

    def get_mod_source(self, channel: Optional[int] = None) -> str:
        ch = self._ch(channel)
        mod_type = self.query(f":SOURce{ch}:MOD:TYPe?").strip()
        return self._expand_scpi_value(
            self.query(f":SOURce{ch}:MOD:{mod_type}:SOURce?")
        )

    # ---- AM ----

    def set_mod_am_depth(self, depth: float,
                         channel: Optional[int] = None) -> None:
        """设置 AM 调制深度 (0-120%)."""
        self.write(f":SOURce{self._ch(channel)}:MOD:AM:DEPTh {depth}")

    def get_mod_am_depth(self, channel: Optional[int] = None) -> float:
        return self.query_float(
            f":SOURce{self._ch(channel)}:MOD:AM:DEPTh?"
        )

    def set_mod_am_source(self, source: str,
                          channel: Optional[int] = None) -> None:
        """设置 AM 调制源 (INTernal | EXTernal)."""
        self.write(f":SOURce{self._ch(channel)}:MOD:AM:SOURce {source}")

    def get_mod_am_source(self, channel: Optional[int] = None) -> str:
        return self._expand_scpi_value(
            self.query(f":SOURce{self._ch(channel)}:MOD:AM:SOURce?")
        )

    def set_mod_am_internal_freq(self, freq: float,
                                 channel: Optional[int] = None) -> None:
        """设置 AM 内部调制频率 (Hz)."""
        self.write(
            f":SOURce{self._ch(channel)}:MOD:AM:INTernal:FREQuency {freq:e}")

    def get_mod_am_internal_freq(self,
                                 channel: Optional[int] = None) -> float:
        return self.query_float(
            f":SOURce{self._ch(channel)}:MOD:AM:INTernal:FREQuency?"
        )

    def set_mod_am_internal_func(self, func: WaveShape,
                                 channel: Optional[int] = None) -> None:
        """设置 AM 内部调制波形."""
        self.write(
            f":SOURce{self._ch(channel)}:MOD:AM:INTernal:FUNCtion {func}")

    def get_mod_am_internal_func(self,
                                 channel: Optional[int] = None) -> str:
        return self._expand_scpi_value(self.query(
            f":SOURce{self._ch(channel)}:MOD:AM:INTernal:FUNCtion?"
        ))

    # ---- FM ----

    def set_mod_fm_deviation(self, deviation: float,
                             channel: Optional[int] = None) -> None:
        """设置 FM 频偏 (Hz)."""
        self.write(
            f":SOURce{self._ch(channel)}:MOD:FM:DEViation {deviation:e}")

    def get_mod_fm_deviation(self, channel: Optional[int] = None) -> float:
        return self.query_float(
            f":SOURce{self._ch(channel)}:MOD:FM:DEViation?"
        )

    def set_mod_fm_source(self, source: str,
                          channel: Optional[int] = None) -> None:
        self.write(f":SOURce{self._ch(channel)}:MOD:FM:SOURce {source}")

    def get_mod_fm_source(self, channel: Optional[int] = None) -> str:
        return self._expand_scpi_value(
            self.query(f":SOURce{self._ch(channel)}:MOD:FM:SOURce?")
        )

    def set_mod_fm_internal_freq(self, freq: float,
                                 channel: Optional[int] = None) -> None:
        self.write(
            f":SOURce{self._ch(channel)}:MOD:FM:INTernal:FREQuency {freq:e}")

    def get_mod_fm_internal_freq(self,
                                 channel: Optional[int] = None) -> float:
        return self.query_float(
            f":SOURce{self._ch(channel)}:MOD:FM:INTernal:FREQuency?"
        )

    def set_mod_fm_internal_func(self, func: WaveShape,
                                 channel: Optional[int] = None) -> None:
        self.write(
            f":SOURce{self._ch(channel)}:MOD:FM:INTernal:FUNCtion {func}")

    def get_mod_fm_internal_func(self,
                                 channel: Optional[int] = None) -> str:
        return self._expand_scpi_value(self.query(
            f":SOURce{self._ch(channel)}:MOD:FM:INTernal:FUNCtion?"
        ))

    # ---- PM ----

    def set_mod_pm_deviation(self, deviation: float,
                             channel: Optional[int] = None) -> None:
        """设置 PM 相偏 (度)."""
        self.write(f":SOURce{self._ch(channel)}:MOD:PM:DEViation {deviation}")

    def get_mod_pm_deviation(self, channel: Optional[int] = None) -> float:
        return self.query_float(
            f":SOURce{self._ch(channel)}:MOD:PM:DEViation?"
        )

    def set_mod_pm_source(self, source: str,
                          channel: Optional[int] = None) -> None:
        self.write(f":SOURce{self._ch(channel)}:MOD:PM:SOURce {source}")

    def get_mod_pm_source(self, channel: Optional[int] = None) -> str:
        return self._expand_scpi_value(
            self.query(f":SOURce{self._ch(channel)}:MOD:PM:SOURce?")
        )

    def set_mod_pm_internal_freq(self, freq: float,
                                 channel: Optional[int] = None) -> None:
        self.write(
            f":SOURce{self._ch(channel)}:MOD:PM:INTernal:FREQuency {freq:e}")

    def get_mod_pm_internal_freq(self,
                                 channel: Optional[int] = None) -> float:
        return self.query_float(
            f":SOURce{self._ch(channel)}:MOD:PM:INTernal:FREQuency?"
        )

    def set_mod_pm_internal_func(self, func: WaveShape,
                                 channel: Optional[int] = None) -> None:
        self.write(
            f":SOURce{self._ch(channel)}:MOD:PM:INTernal:FUNCtion {func}")

    def get_mod_pm_internal_func(self,
                                 channel: Optional[int] = None) -> str:
        return self._expand_scpi_value(self.query(
            f":SOURce{self._ch(channel)}:MOD:PM:INTernal:FUNCtion?"
        ))

    # ---- FSK ----

    def set_mod_fsk_frequency(self, freq: float,
                              channel: Optional[int] = None) -> None:
        """设置 FSK 跳频频率 (Hz)."""
        self.write(
            f":SOURce{self._ch(channel)}:MOD:FSKey:FREQuency {freq:e}")

    def get_mod_fsk_frequency(self, channel: Optional[int] = None) -> float:
        return self.query_float(
            f":SOURce{self._ch(channel)}:MOD:FSKey:FREQuency?"
        )

    def set_mod_fsk_rate(self, rate: float,
                         channel: Optional[int] = None) -> None:
        """设置 FSK 跳频速率 (Hz)."""
        self.write(
            f":SOURce{self._ch(channel)}:MOD:FSKey:INTernal:RATE {rate:e}")

    def get_mod_fsk_rate(self, channel: Optional[int] = None) -> float:
        return self.query_float(
            f":SOURce{self._ch(channel)}:MOD:FSKey:INTernal:RATE?"
        )

    def set_mod_fsk_polarity(self, polarity: OutputPolarity,
                             channel: Optional[int] = None) -> None:
        self.write(f":SOURce{self._ch(channel)}:MOD:FSKey:POLarity {polarity}")

    def get_mod_fsk_polarity(self, channel: Optional[int] = None) -> str:
        return self._expand_scpi_value(self.query(
            f":SOURce{self._ch(channel)}:MOD:FSKey:POLarity?"
        ))

    def set_mod_fsk_source(self, source: str,
                           channel: Optional[int] = None) -> None:
        self.write(f":SOURce{self._ch(channel)}:MOD:FSKey:SOURce {source}")

    def get_mod_fsk_source(self, channel: Optional[int] = None) -> str:
        return self._expand_scpi_value(self.query(
            f":SOURce{self._ch(channel)}:MOD:FSKey:SOURce?"
        ))

    # ---- PWM ----

    def set_mod_pwm_deviation_dcycle(self, percent: float,
                                     channel: Optional[int] = None) -> None:
        """设置 PWM 偏差 (占空比 %)."""
        self.write(
            f":SOURce{self._ch(channel)}:MOD:PWM:DEViation:DCYCle {percent}")

    def get_mod_pwm_deviation_dcycle(self,
                                     channel: Optional[int] = None) -> float:
        return self.query_float(
            f":SOURce{self._ch(channel)}:MOD:PWM:DEViation:DCYCle?"
        )

    def set_mod_pwm_internal_freq(self, freq: float,
                                  channel: Optional[int] = None) -> None:
        self.write(
            f":SOURce{self._ch(channel)}:MOD:PWM:INTernal:FREQuency {freq:e}")

    def get_mod_pwm_internal_freq(self,
                                  channel: Optional[int] = None) -> float:
        return self.query_float(
            f":SOURce{self._ch(channel)}:MOD:PWM:INTernal:FREQuency?"
        )

    def set_mod_pwm_internal_func(self, func: WaveShape,
                                  channel: Optional[int] = None) -> None:
        self.write(
            f":SOURce{self._ch(channel)}:MOD:PWM:INTernal:FUNCtion {func}")

    def get_mod_pwm_internal_func(self,
                                  channel: Optional[int] = None) -> str:
        return self._expand_scpi_value(self.query(
            f":SOURce{self._ch(channel)}:MOD:PWM:INTernal:FUNCtion?"
        ))

    def set_mod_pwm_source(self, source: str,
                           channel: Optional[int] = None) -> None:
        self.write(f":SOURce{self._ch(channel)}:MOD:PWM:SOURce {source}")

    def get_mod_pwm_source(self, channel: Optional[int] = None) -> str:
        return self._expand_scpi_value(self.query(
            f":SOURce{self._ch(channel)}:MOD:PWM:SOURce?"
        ))
