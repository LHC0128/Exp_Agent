---
experiments: [coil-constant-calibration]
quantities: [K_Hz_per_mA, K_B_nT_per_mA, I0_ma]
---
# 线圈常数与共振中心

用实测电流和共振中心估计线圈常数。当前线圈的 K 待确认。

## 物理图像

在线性近似下，f = |K(I − I₀)|。I₀ 是过零电流，K 是单侧斜率的绝对值，单位 Hz/mA。用 K 除以旋磁比 γ（Hz/nT）得到 nT/mA。

## 分析口径

[拟合方法](../lab_workflows/experiment_modules/coil_constant_calibration/analysis_steps.py)以实测电流为横轴。若设定电流与实测电流不同，先分清驱动偏差与磁响应。

## 下一步

要把 K 用于[脉宽预测](pulse-area.md)，先核对标定对应的系统和线圈。归属不明时保留 K 作为变量。
