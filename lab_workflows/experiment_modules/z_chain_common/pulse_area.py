"""Z 脉冲等效面积模型，时间单位为微秒，转角以 π 为单位。"""


def predicted_width_us(
    angle_pi: float, *, coil_constant_hz_per_ma: float, peak_current_ma: float, edge_us: float,
) -> float:
    """按 θ/π = 2 K I τ 反求总宽度。两段对称升余弦沿合计损失一个沿宽。"""
    area_us = angle_pi / (2.0 * coil_constant_hz_per_ma * peak_current_ma) * 1e6
    return area_us + edge_us
