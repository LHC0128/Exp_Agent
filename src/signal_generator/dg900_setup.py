"""DG900 常用波形一键配置。"""

from typing import Optional

from hardware_gate.journal import journaled

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from signal_generator._host import DG900Host
else:
    DG900Host = object  # 宿主协议只用于类型检查，运行时基类不变


@journaled
class DG900SetupMixin(DG900Host):
    """setup_sine 等一键配置并打开输出的便捷方法。"""

    # ------------------------------------------------------------------
    # 便捷波形与任意波兼容接口
    # ------------------------------------------------------------------

    def setup_sine(self, freq: float, amplitude: float,
                   offset: float = 0.0, phase: float = 0.0,
                   channel: Optional[int] = None) -> None:
        ch = self._ch(channel)
        self.apply_wave("SINusoid", channel=ch, freq=freq, amp=amplitude, offset=offset, phase=phase)
        self.set_output(True, ch)

    def setup_square(self, freq: float, amplitude: float,
                     offset: float = 0.0, dcycle: float = 50.0,
                     phase: float = 0.0,
                     channel: Optional[int] = None) -> None:
        ch = self._ch(channel)
        self.apply_wave("SQUare", channel=ch, freq=freq, amp=amplitude, offset=offset, phase=phase)
        self.set_square_dcycle(dcycle, ch)
        self.set_output(True, ch)

    def setup_ramp(self, freq: float, amplitude: float,
                   offset: float = 0.0, symmetry: float = 50.0,
                   phase: float = 0.0,
                   channel: Optional[int] = None) -> None:
        ch = self._ch(channel)
        self.apply_wave("RAMP", channel=ch, freq=freq, amp=amplitude, offset=offset, phase=phase)
        self.set_ramp_symmetry(symmetry, ch)
        self.set_output(True, ch)

    def setup_pulse(self, freq: float, amplitude: float,
                    offset: float = 0.0, width: Optional[float] = None,
                    channel: Optional[int] = None) -> None:
        ch = self._ch(channel)
        self.apply_wave("PULSe", channel=ch, freq=freq, amp=amplitude, offset=offset)
        if width is not None:
            self.set_pulse_width(width, ch)
        self.set_output(True, ch)

    def setup_noise(self, amplitude: float, offset: float = 0.0,
                    channel: Optional[int] = None) -> None:
        ch = self._ch(channel)
        self.apply_wave("NOISe", channel=ch, amp=amplitude, offset=offset)
        self.set_output(True, ch)
