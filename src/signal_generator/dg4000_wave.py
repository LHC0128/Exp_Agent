"""DG4000 基础波形参数：APPLy、FUNCtion、频率、电平、相位、脉冲与谐波。"""

from typing import Literal, Optional, overload

from hardware_gate.journal import journaled
from signal_generator.types import PulseTransition, VoltageUnit, WaveShape

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from signal_generator._host import DG4000Host
else:
    DG4000Host = object  # 宿主协议只用于类型检查，运行时基类不变


@journaled
class DG4000WaveMixin(DG4000Host):
    """基础波形与脉冲参数设置。"""

    # ==================================================================
    # 波形快速设置 — APPLy
    # ==================================================================

    # 重载与实现读取的关键字一致：脉冲第四个参数是 delay，其余波形是 phase。
    @overload
    def apply_wave(self, shape: Literal["SINusoid", "SQUare", "RAMP", "CUSTom", "HARMonic", "USER"],
                   channel: Optional[int] = None, *,
                   freq: Optional[float] = None,
                   amp: Optional[float] = None, offset: Optional[float] = None,
                   phase: Optional[float] = None) -> None:
        ...

    @overload
    def apply_wave(self, shape: Literal["PULSe"],
                   channel: Optional[int] = None, *,
                   freq: Optional[float] = None,
                   amp: Optional[float] = None, offset: Optional[float] = None,
                   delay: Optional[float] = None) -> None:
        ...

    @overload
    def apply_wave(self, shape: Literal["NOISe"],
                   channel: Optional[int] = None, *,
                   amp: Optional[float] = None,
                   offset: Optional[float] = None) -> None:
        ...

    def apply_wave(self, shape, channel=None, **kwargs):
        """快速配置并输出标准波形.

        参数
        ----------
        shape : str
            波形类型: SINusoid, SQUare, RAMP, PULSe, NOISe, CUSTom, HARMonic, USER
        channel : int, optional
            通道号 (1 或 2), 默认使用实例绑定的通道
        **kwargs : 可选参数
            freq : float — 频率 (Hz), 默认 1 kHz
            amp : float — 幅度 (Vpp), 默认 5 Vpp
            offset : float — DC 偏置 (V), 默认 0 V
            phase : float — 初始相位 (度, 0-360), 默认 0°
            delay : float — 脉冲延迟 (秒, 仅 PULSe)
        """
        ch = self._ch(channel)
        prefix = f":SOURce{ch}:APPLy:{shape}"

        # APPLy 命令格式: <keyword> <val1>,<val2>,<val3>,...
        # 参数间用逗号分隔，命令与第一个参数间用空格分隔
        params: list[str] = []

        if shape == "NOISe":
            if kwargs.get("amp") is not None:
                params.append(str(kwargs["amp"]))
                if kwargs.get("offset") is not None:
                    params.append(str(kwargs["offset"]))
        elif shape == "PULSe":
            if kwargs.get("freq") is not None:
                params.append(str(kwargs["freq"]))
                if kwargs.get("amp") is not None:
                    params.append(str(kwargs["amp"]))
                    if kwargs.get("offset") is not None:
                        params.append(str(kwargs["offset"]))
                        if kwargs.get("delay") is not None:
                            params.append(str(kwargs["delay"]))
        else:
            if kwargs.get("freq") is not None:
                params.append(str(kwargs["freq"]))
                if kwargs.get("amp") is not None:
                    params.append(str(kwargs["amp"]))
                    if kwargs.get("offset") is not None:
                        params.append(str(kwargs["offset"]))
                        if kwargs.get("phase") is not None:
                            params.append(str(kwargs["phase"]))

        if params:
            self.write(f"{prefix} {','.join(params)}")
        else:
            self.write(prefix)

    def query_apply(self, channel: Optional[int] = None) -> str:
        """查询当前 APPLy 设置."""
        return self.query(f":SOURce{self._ch(channel)}:APPLy?")

    # ==================================================================
    # 波形选择 — FUNCtion
    # ==================================================================

    def set_shape(self, shape: WaveShape, channel: Optional[int] = None) -> None:
        """选择输出波形类型."""
        self.write(f":SOURce{self._ch(channel)}:FUNCtion:SHAPe {shape}")

    def get_shape(self, channel: Optional[int] = None) -> str:
        """查询当前波形类型."""
        return self.query(f":SOURce{self._ch(channel)}:FUNCtion:SHAPe?")

    def set_square_dcycle(self, percent: float,
                          channel: Optional[int] = None) -> None:
        """设置方波占空比 (%)."""
        self.write(f":SOURce{self._ch(channel)}:FUNCtion:SQUare:DCYCle {percent}")

    def get_square_dcycle(self, channel: Optional[int] = None) -> float:
        """读取方波占空比。"""
        return self.query_float(
            f":SOURce{self._ch(channel)}:FUNCtion:SQUare:DCYCle?"
        )

    def set_ramp_symmetry(self, percent: float,
                          channel: Optional[int] = None) -> None:
        """设置斜波对称度 (%)."""
        self.write(f":SOURce{self._ch(channel)}:FUNCtion:RAMP:SYMMetry {percent}")

    def get_ramp_symmetry(self, channel: Optional[int] = None) -> float:
        """读取斜波对称度。"""
        return self.query_float(
            f":SOURce{self._ch(channel)}:FUNCtion:RAMP:SYMMetry?"
        )

    # ==================================================================
    # 频率 / 周期
    # ==================================================================

    def set_frequency(self, freq: float, channel: Optional[int] = None) -> None:
        """设置输出频率 (Hz)."""
        self.write(f":SOURce{self._ch(channel)}:FREQuency:FIXed {freq:e}")

    def get_frequency(self, channel: Optional[int] = None) -> float:
        """查询输出频率 (Hz)."""
        return self.query_float(f":SOURce{self._ch(channel)}:FREQuency:FIXed?")

    def set_period(self, period: float, channel: Optional[int] = None) -> None:
        """设置输出周期 (s)."""
        self.write(f":SOURce{self._ch(channel)}:PERiod:FIXed {period:e}")

    def get_period(self, channel: Optional[int] = None) -> float:
        """查询输出周期 (s)."""
        return self.query_float(f":SOURce{self._ch(channel)}:PERiod:FIXed?")

    # ==================================================================
    # 幅度 / 偏置 / 高-低电平
    # ==================================================================

    def set_amplitude(self, amplitude: float,
                      channel: Optional[int] = None) -> None:
        """设置输出幅度 (默认单位 Vpp)."""
        ch = self._ch(channel)
        self.write(f":SOURce{ch}:VOLTage:LEVel:IMMediate:AMPLitude {amplitude:e}")

    def get_amplitude(self, channel: Optional[int] = None) -> float:
        """查询输出幅度."""
        return self.query_float(
            f":SOURce{self._ch(channel)}:VOLTage:LEVel:IMMediate:AMPLitude?")

    def set_offset(self, offset: float, channel: Optional[int] = None) -> None:
        """设置 DC 偏置电压 (V)."""
        ch = self._ch(channel)
        self.write(f":SOURce{ch}:VOLTage:LEVel:IMMediate:OFFSet {offset:e}")

    def get_offset(self, channel: Optional[int] = None) -> float:
        """查询 DC 偏置电压 (V)."""
        return self.query_float(
            f":SOURce{self._ch(channel)}:VOLTage:LEVel:IMMediate:OFFSet?")

    def set_high_level(self, voltage: float,
                       channel: Optional[int] = None) -> None:
        """设置高电平电压 (V)."""
        ch = self._ch(channel)
        self.write(f":SOURce{ch}:VOLTage:LEVel:IMMediate:HIGH {voltage:e}")

    def get_high_level(self, channel: Optional[int] = None) -> float:
        """查询高电平电压 (V)."""
        return self.query_float(
            f":SOURce{self._ch(channel)}:VOLTage:LEVel:IMMediate:HIGH?")

    def set_low_level(self, voltage: float,
                      channel: Optional[int] = None) -> None:
        """设置低电平电压 (V)."""
        ch = self._ch(channel)
        self.write(f":SOURce{ch}:VOLTage:LEVel:IMMediate:LOW {voltage:e}")

    def set_dc_voltage(self, voltage: float,
                       channel: Optional[int] = None) -> None:
        """设置已选中的 DC 波形电平 (V)，不改变输出开关。

        调用前必须选择 DC。编程手册规定此时 APPLy:USER 只使用偏移
        参数，丢弃频率、幅度和相位；无需清零之前波形的幅度。
        """
        self.write(
            f":SOURce{self._ch(channel)}:APPLy:USER 0,0,{float(voltage):e},0"
        )

    def get_low_level(self, channel: Optional[int] = None) -> float:
        """查询低电平电压 (V)."""
        return self.query_float(
            f":SOURce{self._ch(channel)}:VOLTage:LEVel:IMMediate:LOW?")

    def get_dc_voltage(self, channel: Optional[int] = None) -> float:
        """查询仪器报告的 DC OFFSET 设置值 (V).

        DG4162 固件 00.01.14 的内部查询值可能不随物理输出同步，不能把
        此结果当作示波器意义上的实际输出电压。
        """
        return self.get_offset(channel=channel)

    def set_voltage_unit(self, unit: VoltageUnit,
                         channel: Optional[int] = None) -> None:
        """设置幅度单位: VPP, VRMS, DBM."""
        self.write(f":SOURce{self._ch(channel)}:VOLTage:UNIT {unit}")

    def get_voltage_unit(self, channel: Optional[int] = None) -> str:
        """查询幅度单位."""
        return self.query(f":SOURce{self._ch(channel)}:VOLTage:UNIT?")

    # ==================================================================
    # 相位
    # ==================================================================

    def set_phase_adjust(self, angle: float,
                         channel: Optional[int] = None) -> None:
        """设置相位 (度, 0-360)."""
        self.write(f":SOURce{self._ch(channel)}:PHASe:ADJust {angle}")

    def get_phase_adjust(self, channel: Optional[int] = None) -> float:
        """查询相位 (度)."""
        return self.query_float(
            f":SOURce{self._ch(channel)}:PHASe:ADJust?")

    def phase_init(self, channel: Optional[int] = None) -> None:
        """将相位初始化为 0°."""
        self.write(f":SOURce{self._ch(channel)}:PHASe:INITiate")

    # ==================================================================
    # 脉冲参数 (PULSe)
    # ==================================================================

    def set_pulse_period(self, period: float,
                         channel: Optional[int] = None) -> None:
        """设置脉冲周期 (s)."""
        self.write(f":SOURce{self._ch(channel)}:PULSe:PERiod {period:e}")

    def set_pulse_width(self, width: float,
                        channel: Optional[int] = None) -> None:
        """设置脉冲宽度 (s).

        DG4162 真机行为（固件 00.01.14 实测）：脉冲边沿时间上限约为周期的 1/512
        （50 Hz→39.06 µs、20 kHz→97.66 ns），最小脉宽约为边沿的 1.6 倍（50 Hz→62.5 µs、
        20 kHz→156 ns）。请求小于该下限的脉宽会被静默钳位，错误队列仍是 0，回读才知道
        真实值；要写更短的脉宽必须先提高重复频率。设置后请用 get_pulse_width() 核对。
        """
        self.write(f":SOURce{self._ch(channel)}:PULSe:WIDTh {width:e}")

    def get_pulse_width(self, channel: Optional[int] = None) -> float:
        return self.query_float(
            f":SOURce{self._ch(channel)}:PULSe:WIDTh?")

    def get_pulse_leading(self, channel: Optional[int] = None) -> float:
        """回读脉冲上升沿时间 (s)。"""
        return self.query_float(
            f":SOURce{self._ch(channel)}:PULSe:TRANsition:LEADing?")

    def get_pulse_trailing(self, channel: Optional[int] = None) -> float:
        """回读脉冲下降沿时间 (s)。"""
        return self.query_float(
            f":SOURce{self._ch(channel)}:PULSe:TRANsition:TRAiling?")

    def set_pulse_dcycle(self, percent: float,
                         channel: Optional[int] = None) -> None:
        """设置脉冲占空比 (%)."""
        self.write(f":SOURce{self._ch(channel)}:PULSe:DCYCle {percent}")

    def set_pulse_delay(self, delay: float,
                        channel: Optional[int] = None) -> None:
        """设置脉冲延迟 (s)."""
        self.write(f":SOURce{self._ch(channel)}:PULSe:DELay {delay:e}")

    def get_pulse_delay(self, channel: Optional[int] = None) -> float:
        """读取脉冲延迟。"""
        return self.query_float(
            f":SOURce{self._ch(channel)}:PULSe:DELay?"
        )

    def set_pulse_leading(self, seconds: PulseTransition,
                          channel: Optional[int] = None) -> None:
        """设置脉冲上升沿时间 (s)，也可使用设备关键字 MINimum/MAXimum。"""
        value = seconds if isinstance(seconds, str) else f"{seconds:e}"
        self.write(
            f":SOURce{self._ch(channel)}:PULSe:TRANsition:LEADing {value}")

    def set_pulse_trailing(self, seconds: PulseTransition,
                           channel: Optional[int] = None) -> None:
        """设置脉冲下降沿时间 (s)，也可使用设备关键字 MINimum/MAXimum。"""
        value = seconds if isinstance(seconds, str) else f"{seconds:e}"
        self.write(
            f":SOURce{self._ch(channel)}:PULSe:TRANsition:TRAiling {value}")

    def set_pulse_hold(self, hold: str,
                       channel: Optional[int] = None) -> None:
        """设置脉冲保持模式: WIDTh | DCYCle."""
        self.write(f":SOURce{self._ch(channel)}:PULSe:HOLD {hold}")

    # ==================================================================
    # 谐波 (HARMonic)
    # ==================================================================

    def set_harmonic_type(self, harmonic_type: str,
                          channel: Optional[int] = None) -> None:
        """设置谐波类型: EVEN | ODD | ALL | USER."""
        self.write(f":SOURce{self._ch(channel)}:HARMonic:TYPe {harmonic_type}")

    def set_harmonic_order(self, order: int,
                           channel: Optional[int] = None) -> None:
        """设置谐波阶次."""
        self.write(f":SOURce{self._ch(channel)}:HARMonic:ORDEr {order}")

    def set_harmonic_amplitude(self, amplitude: float,
                               channel: Optional[int] = None) -> None:
        """设置谐波幅度."""
        self.write(
            f":SOURce{self._ch(channel)}:HARMonic:AMPL {amplitude:e}")

    def set_harmonic_phase(self, angle: float,
                           channel: Optional[int] = None) -> None:
        """设置谐波相位 (度)."""
        self.write(f":SOURce{self._ch(channel)}:HARMonic:PHASe {angle}")
