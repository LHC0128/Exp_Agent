"""DG4000 任意波下载与易失性存储区操作。"""

import time

from typing import Optional

import numpy as np

from hardware_gate.journal import journaled

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from signal_generator._host import DG4000Host
else:
    DG4000Host = object  # 宿主协议只用于类型检查，运行时基类不变


@journaled
class DG4000ArbMixin(DG4000Host):
    """任意波数据下载、播放参数与易失性存储区访问。"""

    # ==================================================================
    # 任意波 (ARB / TRACe)
    # ==================================================================

    MAX_ARB_POINTS = 16384
    MAX_ARB_POINTS_TOTAL = 512 * 1024
    ARB_DAC_MAX = 0x3FFF

    def send_arbitrary_waveform(self, values, channel: Optional[int] = None):
        """发送自定义波形到易失性存储器（ASCII 格式）.

        将用户定义的波形数据（归一化到 [-1, +1]）写入信号发生器的
        易失性波形存储区。使用 ASCII 逗号分隔、5 位小数格式（用户已验证）。

        参数
        ----------
        values : array-like
            一个周期内的波形数据点，归一化到 [-1, +1]。
        channel : int, optional
            通道号，默认使用实例绑定的通道。
        """
        ch = self._ch(channel)
        pts = list(values)
        n = len(pts)
        if n < 2 or n > self.MAX_ARB_POINTS:
            raise ValueError(
                f"点数需在 2 ~ {self.MAX_ARB_POINTS} 之间，实际为 {n}")

        # DG4162 的浮点 DATA 命令在长波表时容易超过通信输入缓冲区。
        # 使用旧实机验证过的十进制 DAC 路径；仪器手册允许 0..3FFF。
        clipped = [max(-1.0, min(1.0, float(v))) for v in pts]
        dac = np.rint((np.asarray(clipped) + 1.0) * (self.ARB_DAC_MAX / 2.0))
        payload = ",".join(str(int(value)) for value in dac)
        self.write(f":SOURce{ch}:TRACe:DATA:POINts VOLATILE,{n}")
        self.write(f":SOURce{ch}:TRACe:DATA:DAC VOLATILE,{payload}")
        self.wait_for_operation_complete()

    def setup_arbitrary(self, y_values, freq: float = 1000.0,
                        amplitude: float = 5.0, offset: float = 0.0,
                        phase: float = 0.0,
                        channel: Optional[int] = None,
                        output: bool = True) -> None:
        """一键配置自定义波形输出.

        按照 DG4000 的实际工作流程：
        1. 若当前为 DC，应用 SINusoid 退出 DC
        2. 上传波形数据到 VOLATILE 存储区
        3. 用 APPLy:CUSTom 选择易失性任意波并设置参数
        4. 按需打开输出

        DG4162 从 DC 直接发送 APPLy:USER 时会保留 DC 状态；
        CUSTom 才能可靠选择刚上传的 VOLATILE 波形。

        参数
        ----------
        y_values : array-like
            一个周期内的波形数据，归一化到 [-1, +1]。
        freq : float
            波形重复频率 (Hz), 默认 1 kHz。
        amplitude : float
            输出幅度 (Vpp), 默认 5 Vpp。
        offset : float
            DC 偏置 (V), 默认 0 V。
        phase : float
            初始相位 (度, 0-360), 默认 0°。
        channel : int, optional
            通道号，默认使用实例绑定的通道。
        output : bool
            是否在配置完成后打开输出。需要先配置 Burst/触发再开输出时设为 False。
        """
        ch = self._ch(channel)

        # Step 1: 无条件先退出 DC；这是 DG4162 的实机稳定顺序。
        self.set_shape("SINusoid", channel=ch)
        time.sleep(0.05)

        # Step 2: 上传波形数据到 VOLATILE
        self.send_arbitrary_waveform(y_values, channel=ch)

        # DATA:DAC 已切到易失波形；最后显式选择 USER，再写播放参数。
        self.set_shape("USER", channel=ch)
        self.set_frequency(float(freq), channel=ch)
        self.set_amplitude(float(amplitude), channel=ch)
        self.set_offset(float(offset), channel=ch)
        self.set_phase_adjust(float(phase), channel=ch)

        # Step 4: 按需打开输出
        if output:
            self.set_output(True, channel=ch)

    def set_custom_point(self, point: int, value: float,
                         channel: Optional[int] = None) -> None:
        """修改指定通道易失性存储器中某点的 DAC 值 (0 ~ 16383)."""
        ch = self._ch(channel)
        self.write(f":SOURce{ch}:TRACe:DATA:VALue "
                   f"VOLATILE,{int(point)},{int(value)}")

    def get_custom_point(self, point: int,
                         channel: Optional[int] = None) -> int:
        """查询指定通道易失性存储器中某点的 DAC 值."""
        ch = self._ch(channel)
        return self.query_int(
            f":SOURce{ch}:TRACe:DATA:VALue? VOLATILE,{int(point)}")

    def set_arb_points(self, n: int, channel: Optional[int] = None) -> None:
        """设置易失性存储器的初始点数（重置所有点为 0）。

        参数
        ----------
        n : int
            点数，范围 2 ~ 16384。
        channel : int, optional
            通道号，默认使用实例绑定的通道。
        """
        ch = self._ch(channel)
        if n < 2 or n > self.MAX_ARB_POINTS:
            raise ValueError(
                f"点数需在 2 ~ {self.MAX_ARB_POINTS} 之间，实际为 {n}")
        self.write(f":SOURce{ch}:TRACe:DATA:POINts VOLATILE,{n}")

    def get_arb_points(self, channel: Optional[int] = None) -> int:
        """查询指定通道易失性存储器的当前点数."""
        ch = self._ch(channel)
        return self.query_int(f":SOURce{ch}:TRACe:DATA:POINts? VOLATILE")
