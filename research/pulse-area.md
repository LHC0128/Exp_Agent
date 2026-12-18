---
experiments: [pi-width-scan, pi-pulse-calibration, bperp-null, z-chain-stability]
quantities: [COIL_CONSTANT_HZ_PER_MA, TARGET_ANGLE_PI, predicted_width_us, pulse_angle_pi]
---
# 从脉冲面积估计转角

用面积关系估计转角。π 脉冲现在是论文附录的对照，主线已改用正弦控制，见[周期控制](periodic-control.md)。

## 物理图像

设 K 以 Hz/mA 计，峰值电流 I 以 mA 计，等效时间 τ 以 s 计，则 θ/π = 2 K I τ。对这里的对称升余弦沿，[预测函数](../lab_workflows/experiment_modules/z_chain_common/pulse_area.py)将等效时间换算为 μs 后加回一个沿宽。

## 分析口径

若已有实测电流积分 q（A·s），[积分法](../lab_workflows/experiment_modules/z_chain_stability/processing.py)用 θ/π = 2 K × 1000 q。积分已经包含沿形。

## 下一步

转角有偏差时，先比较预测面积与实测面积，再核对[线圈标定](coil-calibration.md)。
