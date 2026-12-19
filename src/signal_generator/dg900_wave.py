"""DG900 基础波形与直流输出设置。"""

from typing import Optional

from hardware_gate.journal import journaled
from signal_generator.types import WaveShape

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from signal_generator._host import DG900Host
else:
    DG900Host = object  # 宿主协议只用于类型检查，运行时基类不变


@journaled
class DG900WaveMixin(DG900Host):
    """基础波形参数、DC 输出与 APPLy 解析。"""

    # ------------------------------------------------------------------
    # 基础波形
    # ------------------------------------------------------------------

    def query_apply(self, channel: Optional[int] = None) -> str:
        """查询当前基础波形参数的原始响应。"""
        return self.query(f":SOURce{self._ch(channel)}:APPLy?")

    def get_wave_parameters(self, channel: Optional[int] = None) -> dict:
        """返回基础波形参数；幅度与偏置和面板一致，幅度按当前显示单位。

        APPLy? 的电压不按输出负载换算：2026-12-19 实测 50 Ω 负载下面板 180 mVpp、APPLy? 返回 0.36。
        所以非 DC 波形的幅度、偏置改由 VOLTage? 与 VOLTage:OFFSet? 读取。DC 电平沿用 APPLy?，
        现用 DC 通道都是高阻，两种读法一致。
        """
        parameters = self._read_apply(channel)
        if parameters["shape"] != "DC":
            parameters["amplitude"] = self.get_amplitude(channel)
            parameters["offset"] = self.get_offset(channel)
        return parameters

    def _read_apply(self, channel: Optional[int] = None) -> dict:
        """解析 APPLy? 响应；电压为未按负载换算的原始值。"""
        response = self.query_apply(channel).strip().strip('"')
        fields = [item.strip().strip('"') for item in response.split(",")]
        if len(fields) != 5:
            raise ValueError(f"无法解析 DG900 APPLy? 响应: {response!r}")

        def number(value: str) -> Optional[float]:
            return None if value.upper() == "DEF" else float(value)

        shape = self._SHAPE_NAMES.get(fields[0].upper(), fields[0])
        return {
            "shape": shape,
            "frequency": number(fields[1]),
            "amplitude": number(fields[2]),
            "offset": number(fields[3]),
            "phase": number(fields[4]),
        }

    def apply_wave(self, shape, channel=None, **kwargs):
        """使用 DG4000 的 freq/amp/offset/phase 参数配置波形。"""
        unknown = kwargs.keys() - {"freq", "amp", "offset", "phase", "delay"}
        if unknown:
            raise TypeError(f"未知 APPLy 参数 {sorted(unknown)}；旧 frequency/amplitude 请迁移为 freq/amp")
        if kwargs.get("delay") is not None:
            raise ValueError("DG912 Pro APPLy 不支持 DG4000 的脉冲延时参数 delay")
        if shape == "PULSe" and kwargs.get("phase") is not None:
            raise ValueError("共同 APPLy 脉冲接口不包含相位，请单独调用 set_phase_adjust()")
        ch = self._ch(channel)
        native_shape = {"CUSTom": "ARBitrary", "USER": "ARBitrary"}.get(shape, shape)
        if native_shape not in {"SINusoid", "SQUare", "RAMP", "PULSe", "NOISe", "DC", "ARBitrary"}:
            raise ValueError(f"DG912 Pro 不支持此 APPLy 波形: {shape}")
        params: list[str] = []
        if shape == "NOISe":
            if kwargs.get("amp") is not None:
                params = ["DEF", str(kwargs["amp"])]
                if kwargs.get("offset") is not None:
                    params.append(str(kwargs["offset"]))
        else:
            for name in ("freq", "amp", "offset", "phase"):
                if kwargs.get(name) is None:
                    break
                params.append(str(kwargs[name]))
        suffix = f" {','.join(params)}" if params else ""
        self.write(f":SOURce{ch}:APPLy:{native_shape}{suffix}")

    def set_shape(self, shape: WaveShape, channel: Optional[int] = None) -> None:
        native_shape = {"CUSTom": "ARBitrary", "USER": "ARBitrary"}.get(shape, shape)
        self.write(f":SOURce{self._ch(channel)}:FUNCtion {native_shape}")

    def get_shape(self, channel: Optional[int] = None) -> str:
        return self._read_apply(channel)["shape"]

    def set_frequency(self, freq: float,
                      channel: Optional[int] = None) -> None:
        self.write(f":SOURce{self._ch(channel)}:FREQuency {freq:e}")

    def get_frequency(self, channel: Optional[int] = None) -> float:
        return self.query_float(f":SOURce{self._ch(channel)}:FREQuency?")

    def set_amplitude(self, amplitude: float,
                      channel: Optional[int] = None) -> None:
        self.write(f":SOURce{self._ch(channel)}:VOLTage {amplitude:e}")

    def get_amplitude(self, channel: Optional[int] = None) -> float:
        return self.query_float(f":SOURce{self._ch(channel)}:VOLTage?")

    def set_offset(self, offset: float,
                   channel: Optional[int] = None) -> None:
        self.write(f":SOURce{self._ch(channel)}:VOLTage:OFFSet {offset:e}")

    def get_offset(self, channel: Optional[int] = None) -> float:
        return self.query_float(f":SOURce{self._ch(channel)}:VOLTage:OFFSet?")

    def set_phase(self, phase: float,
                  channel: Optional[int] = None) -> None:
        self.write(f":SOURce{self._ch(channel)}:PHASe {phase}")

    def get_phase(self, channel: Optional[int] = None) -> float:
        return self.query_float(f":SOURce{self._ch(channel)}:PHASe?")

    def set_phase_adjust(self, angle: float,
                         channel: Optional[int] = None) -> None:
        """兼容 DG4000 的相位方法名。"""
        self.set_phase(angle, channel)

    def get_phase_adjust(self, channel: Optional[int] = None) -> float:
        return self.get_phase(channel)

    def phase_init(self, channel: Optional[int] = None) -> None:
        """执行 DG900 Pro 原生同相位操作。"""
        self.write(f":SOURce{self._ch(channel)}:PHASe:SYNChronize")

    def set_square_dcycle(self, percent: float,
                          channel: Optional[int] = None) -> None:
        self.write(
            f":SOURce{self._ch(channel)}:FUNCtion:SQUare:DCYCle {percent}"
        )

    def get_square_dcycle(self, channel: Optional[int] = None) -> float:
        return self.query_float(
            f":SOURce{self._ch(channel)}:FUNCtion:SQUare:DCYCle?"
        )

    def set_ramp_symmetry(self, percent: float,
                          channel: Optional[int] = None) -> None:
        self.write(
            f":SOURce{self._ch(channel)}:FUNCtion:RAMP:SYMMetry {percent}"
        )

    def get_ramp_symmetry(self, channel: Optional[int] = None) -> float:
        return self.query_float(
            f":SOURce{self._ch(channel)}:FUNCtion:RAMP:SYMMetry?"
        )

    def set_pulse_width(self, width: float,
                        channel: Optional[int] = None) -> None:
        self.write(f":SOURce{self._ch(channel)}:FUNCtion:PULSe:WIDTh {width:e}")

    def get_pulse_width(self, channel: Optional[int] = None) -> float:
        return self.query_float(
            f":SOURce{self._ch(channel)}:FUNCtion:PULSe:WIDTh?"
        )

    def set_pulse_dcycle(self, percent: float,
                         channel: Optional[int] = None) -> None:
        self.write(
            f":SOURce{self._ch(channel)}:FUNCtion:PULSe:DCYCle {percent}"
        )

    def get_pulse_dcycle(self, channel: Optional[int] = None) -> float:
        return self.query_float(
            f":SOURce{self._ch(channel)}:FUNCtion:PULSe:DCYCle?"
        )

    # ------------------------------------------------------------------
    # DC 输出（核心）
    # ------------------------------------------------------------------

    def set_dc_voltage(self, voltage: float,
                       channel: Optional[int] = None) -> None:
        """设置 DC 波形电平，不改变输出开关。"""
        ch = self._ch(channel)
        self.write(f":SOURce{ch}:APPLy:DC DEF,DEF,{voltage}")

    def setup_dc(self, voltage: float,
                 channel: Optional[int] = None) -> None:
        """设置 DC 电平并打开输出.

        DG900 Pro 使用 :SOURce:APPLy:DC 命令（不同于 DG4000 的
        :SOURce:FUNCtion:SHAPe DC），此命令自动配置波形为 DC、
        设置偏置电压并开启输出。
        """
        ch = self._ch(channel)
        self.set_dc_voltage(voltage, channel=ch)
        self.set_output(True, ch)

    def get_dc_voltage(self, channel: Optional[int] = None) -> float:
        """读取 DC 输出电平。"""
        value = self._read_apply(channel)["offset"]
        if value is None:
            raise ValueError("DG900 DC 偏置回读为 DEF")
        return value
