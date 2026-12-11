"""DG4000 常用波形一键配置。"""

from typing import Optional

from hardware_gate.journal import journaled

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from signal_generator._host import DG4000Host
else:
    DG4000Host = object  # 宿主协议只用于类型检查，运行时基类不变


@journaled
class DG4000SetupMixin(DG4000Host):
    """setup_sine 等一键配置并打开输出的便捷方法。"""

    # ==================================================================
    # 便捷方法: 一键配置常用波形
    # ==================================================================

    def setup_sine(self, freq: float, amplitude: float,
                   offset: float = 0.0, phase: float = 0.0,
                   channel: Optional[int] = None) -> None:
        """一键配置正弦波并打开输出.

        Parameters
        ----------
        phase : float
            初始相位 (度, 0-360).
        """
        ch = self._ch(channel)
        self.apply_wave("SINusoid", channel=ch,
                        freq=freq, amp=amplitude,
                        offset=offset, phase=phase)
        self.set_output(True, channel=ch)

    def setup_square(self, freq: float, amplitude: float,
                     offset: float = 0.0, dcycle: float = 50.0,
                     phase: float = 0.0,
                     channel: Optional[int] = None) -> None:
        """一键配置方波并打开输出.

        Parameters
        ----------
        phase : float
            初始相位 (度, 0-360).
        """
        ch = self._ch(channel)
        self.apply_wave("SQUare", channel=ch,
                        freq=freq, amp=amplitude,
                        offset=offset, phase=phase)
        self.set_square_dcycle(dcycle, channel=ch)
        self.set_output(True, channel=ch)

    def setup_ramp(self, freq: float, amplitude: float,
                   offset: float = 0.0, symmetry: float = 50.0,
                   phase: float = 0.0,
                   channel: Optional[int] = None) -> None:
        """一键配置斜波并打开输出.

        Parameters
        ----------
        phase : float
            初始相位 (度, 0-360).
        """
        ch = self._ch(channel)
        self.apply_wave("RAMP", channel=ch,
                        freq=freq, amp=amplitude,
                        offset=offset, phase=phase)
        self.set_ramp_symmetry(symmetry, channel=ch)
        self.set_output(True, channel=ch)

    def setup_pulse(self, freq: float, amplitude: float,
                    offset: float = 0.0, width: Optional[float] = None,
                    channel: Optional[int] = None) -> None:
        """一键配置脉冲并打开输出."""
        ch = self._ch(channel)
        self.apply_wave("PULSe", channel=ch,
                        freq=freq, amp=amplitude, offset=offset)
        if width is not None:
            self.set_pulse_width(width, channel=ch)
        self.set_output(True, channel=ch)

    def setup_dc(self, voltage: float,
                 channel: Optional[int] = None) -> None:
        """选择 DC，通过 APPLy:USER 配置电平并打开输出。"""
        ch = self._ch(channel)
        self.set_shape("DC", channel=ch)
        self.set_dc_voltage(voltage, channel=ch)
        self.set_output(True, channel=ch)

    def setup_noise(self, amplitude: float, offset: float = 0.0,
                    channel: Optional[int] = None) -> None:
        """一键配置噪声输出并打开."""
        ch = self._ch(channel)
        self.apply_wave("NOISe", channel=ch, amp=amplitude, offset=offset)
        self.set_output(True, channel=ch)
