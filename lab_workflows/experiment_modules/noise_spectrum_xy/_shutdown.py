"""沿用本实验明确的安全收尾声明。"""
from ...steps import (DGChannelShutdown, DisconnectTarget, STANDARD_PRESERVED_OUTPUTS, ShutdownAction,
                      TemperatureSwitchRestore, run_safety_shutdown)


def safe_scan_outputs_off(devices, drives=None):
    """声明本实验需要关闭和保留的输出，交给共享安全步骤执行。

    Z 只关断、不进路由：经驱动 ``safe_off()`` 按映射端点归零关闭，排在温控恢复之前。
    """
    z_drive = (drives or {}).get("Z_magnetic_field")
    return run_safety_shutdown(
        dg_channels=(
            DGChannelShutdown(devices.get("dg_comp"), 1, "X_magnetic_field", "X 正弦控制"),
            DGChannelShutdown(devices.get("dg_comp"), 2, "Y_magnetic_field", "Y 正弦控制"),
            DGChannelShutdown(devices.get("dg_sweep"), 2, "Time_sequence_2", "X/Y 共用触发"),
        ),
        extra_actions=() if z_drive is None else (ShutdownAction("Z 场归零关闭失败", z_drive.safe_off),),
        temperature_switch=TemperatureSwitchRestore(devices.get("dg_temp"), 2),
        disconnect_targets=(DisconnectTarget("TEC", devices.get("tec")),),
        preserved_outputs=(*STANDARD_PRESERVED_OUTPUTS, "Time_sequence"),
    )
