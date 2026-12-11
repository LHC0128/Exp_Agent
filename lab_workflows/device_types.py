"""仪器角色的类型别名：实验代码按角色标注设备，不绑定具体型号。

同一角色有多个可选型号时取驱动类的联合：调用某个方法，类型检查要求每个型号都提供它，
与 ``create_signal_generator()`` / ``create_lockin()`` 按映射选型的运行时行为一致。
测试里的假仪器不在 pyright 检查范围内，不需要满足这些类型。
"""

from __future__ import annotations

from typing import TypeAlias

from aigtek_1200b import Aigtek1200BInstrument
from dho900 import DHO900Instrument
from gs200 import GS200Instrument
from keithley_6221 import Keithley6221Instrument
from lockin_amplifier.base import LockinInstrument
from sds_acquisition import SDSInstrument
from signal_generator import DG4000Instrument, DG900Instrument
from tec_controller import TECInstrument
from toptica_laser import DLCProInstrument

Lockin: TypeAlias = LockinInstrument
SignalGenerator: TypeAlias = "DG4000Instrument | DG900Instrument"
CurrentSource: TypeAlias = "GS200Instrument | Keithley6221Instrument"
TemperatureController: TypeAlias = TECInstrument
Laser: TypeAlias = DLCProInstrument
Oscilloscope: TypeAlias = "DHO900Instrument | SDSInstrument"
PowerAmplifier: TypeAlias = Aigtek1200BInstrument

__all__ = ["CurrentSource", "Laser", "Lockin", "Oscilloscope", "PowerAmplifier",
           "SignalGenerator", "TemperatureController"]
