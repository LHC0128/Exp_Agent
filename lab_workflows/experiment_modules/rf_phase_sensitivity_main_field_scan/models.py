"""Mx 脉冲射频相位灵敏度主场扫描的参数：在单点测量之上只增加扫描轴与主场等待。

单点测量直接复用 ``rf-phase-sensitivity`` 的参数模型与默认值；本模型覆盖该实验要求固定的
几项默认值（射频幅度、X/Y 偏置、基带频率表与单音时长），并把主磁场电流由单值改成列表。
``MAIN_FIELD_CURRENT_MA`` 只用于保留父实验的参数键集，实际写入以电流列表为准。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import ClassVar

from ...experiment_params import parameter
from ..rf_phase_sensitivity.models import DEFAULT_RESPONSE_FC_HZ, RfPhaseSensitivityParams

# 默认扫描轴：−0.068 mA 到 +0.012 mA，步长 0.01 mA，共 9 点。
DEFAULT_MAIN_FIELD_CURRENTS_MA = tuple(round(-0.068 + 0.01 * index, 6) for index in range(9))
MAX_SCAN_POINTS = 64


def default_main_field_currents_ma() -> list[float]:
    return [float(value) for value in DEFAULT_MAIN_FIELD_CURRENTS_MA]


@dataclass
class RfPhaseSensitivityMainFieldScanParams(RfPhaseSensitivityParams):
    schema_version: ClassVar[int] = 1

    run_tag: str = parameter(default="main_field_phase_scan", external_name="RUN_TAG", label="运行标签",
                            group="basic")
    main_field_current_ma: float = parameter(
        default=DEFAULT_MAIN_FIELD_CURRENTS_MA[0], external_name="MAIN_FIELD_CURRENT_MA", unit="mA",
        label="主磁场电流（兼容键）", read_only=True, visible=False,
        description="扫描轴由 MAIN_FIELD_CURRENTS_MA 给出；本键只用于保留 rf-phase-sensitivity 的参数键集，"
                    "每点写入的电流以电流列表为准。")
    main_field_currents_ma: list[float] = parameter(
        default_factory=default_main_field_currents_ma, external_name="MAIN_FIELD_CURRENTS_MA",
        label="主磁场电流列表", unit="mA", group="basic",
        description="按列表顺序逐点测量；每点先按限值校验再写 GS200，点内重做整周扫描、局部 K₀、"
                    "基带频响与无调制噪声。电流互不相同，最多 64 点。")
    main_field_settle_s: float = parameter(
        default=1.0, external_name="MAIN_FIELD_SETTLE_S", label="主场换点稳定等待", unit="s",
        minimum=0.0, maximum=60.0, group="basic",
        description="GS200 回读确认后、整周扫描开始前的固定等待；0 表示不等待。")
    # 本实验要求每点固定的默认值。
    y_rf_vpp: float = parameter(default=0.150, external_name="Y_RF_VPP", label="Y 射频幅度",
                                unit="Vpp", minimum=0.001, maximum=20.0, group="basic",
                                description="由 MFLI Signal Output 1（MF-MOD 载波）按峰值 Vpk = Vpp / 2 输出。")
    x_bias_v: float = parameter(default=0.0, external_name="X_BIAS_V", label="X 静态偏置", unit="V",
                                group="basic")
    y_bias_v: float = parameter(default=0.105, external_name="Y_BIAS_V", label="Y 正弦直流偏置", unit="V",
                                group="basic",
                                description="叠加在 MFLI Signal Output 1 的直流偏置（sigouts/0/offset）。")
    pm_frequencies_hz: list[float] = parameter(
        default_factory=lambda: [10.0, 103.0, 203.0], external_name="PM_FREQUENCIES_HZ",
        label="基带调相频率列表", unit="Hz", group="basic",
        description="严格递增；每点按列表顺序单次扫描，点内频响与折算共用同一张表。")
    pm_tone_duration_s: float = parameter(default=1.2, external_name="PM_TONE_DURATION_S",
                                          label="每档 MFLI 音调采集时长", unit="s", minimum=0.5, maximum=12.)

    @property
    def scan_points(self) -> int:
        return len(self.main_field_currents_ma)

    def point_params(self, current_ma: float) -> RfPhaseSensitivityParams:
        """按本轮其它设置生成本点使用的 rf-phase-sensitivity 参数快照。"""
        values = self.to_external()
        values["MAIN_FIELD_CURRENT_MA"] = float(current_ma)
        return RfPhaseSensitivityParams.from_external(
            {key: values[key] for key in RfPhaseSensitivityParams.external_names()},
            schema_version=RfPhaseSensitivityParams.schema_version,
        )

    @classmethod
    def migrate_external(cls, values: dict, schema_version: int) -> dict:
        """新实验没有历史快照：只拒绝超前版本；旧快照缺跳过键时按实测 A05 补齐。"""
        if schema_version > cls.schema_version:
            raise ValueError(
                f"配置 schema_version={schema_version} 高于程序支持版本 {cls.schema_version}")
        migrated = dict(values)
        # 旧点/整轮快照没有跳过键时按「实测 A05」读取，和当时的行为一致。
        migrated.setdefault("SKIP_FREQUENCY_RESPONSE", False)
        migrated.setdefault("DEFAULT_RESPONSE_FC_HZ", DEFAULT_RESPONSE_FC_HZ)
        return migrated

    def validate_model(self) -> list[str]:
        errors = super().validate_model()
        currents = self.main_field_currents_ma
        if not 1 <= len(currents) <= MAX_SCAN_POINTS:
            errors.append(f"MAIN_FIELD_CURRENTS_MA 须含 1–{MAX_SCAN_POINTS} 个电流点")
        elif any(not isinstance(value, float) or not math.isfinite(value) for value in currents):
            errors.append("MAIN_FIELD_CURRENTS_MA 必须是有限数值列表")
        elif len(set(currents)) != len(currents):
            errors.append("MAIN_FIELD_CURRENTS_MA 不能含重复电流")
        if not math.isfinite(self.main_field_settle_s) or self.main_field_settle_s < 0:
            errors.append("MAIN_FIELD_SETTLE_S 必须是非负有限秒数")
        return errors


__all__ = ["DEFAULT_MAIN_FIELD_CURRENTS_MA", "MAX_SCAN_POINTS", "RfPhaseSensitivityMainFieldScanParams",
           "default_main_field_currents_ma"]
