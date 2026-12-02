---
title: 不同射频场强度下的 Mx 标准射频相位灵敏度（50 mV–1 V，12 点，完整 A01–A06）
conclusion: 测量进行中，结论待补。
data: []
---

# 不同射频场强度下的 Mx 标准射频相位灵敏度

## 回答的问题

把射频场强度（`Y_RF_VPP`，MFLI Signal Output 1 经串联大电阻驱动 Y 方向射频线圈的载波幅度）
当唯一变量，从 50 mV 扫到 1 V，其余工作点不动（Y 静态偏置保持默认 0），看 A04 的工作点斜率
（相图半径 K0，mV/rad）与 A06 折算的相位灵敏度（µrad/√Hz）如何随射频场强度变化。

## 采集口径

- 实验：`mx-standard-rf-phase-sensitivity`，每点一轮**完整默认口径**：A05 全 37 个调相频点、
  A06 4 段 × 4 s。
- 强度点：50 / 100 / 150 / 200 mVpp 步进 50 mV，之后 300…1000 mVpp 步进 100 mV，共 12 点。
- 工作点：默认参数文件 `CAL_B_HZ = 279.7`（标定截距 + 60 Hz，Larmor 比 5 kHz 载波低 60 Hz），
  对应 GS200 0.4257 mA；`Y_BIAS_V = 0`、`X_BIAS_V = 0`。
- 驱动 `run_scan.py`：逐点 `lab_client run`，每点采集后在运行目录里跑离线分析
  （`experiments/MxStandardRfPhaseSensitivity_plot.py`），再刷新 `compare.py` 的对照表与图。
  失败即停：退出码 3 或 2 立即停止；其余失败重试一次，连续两点失败停止。
- 对照 `compare.py`：按 `CAL_B_HZ` 与 `RUN_TAG` 前缀 `vpp_` 过滤运行目录，给出 K0、四个分频段
  中位、`ASD × K0`（若 AM 噪声 ∝ 信号则该积近似不变）、频响拟合与质量标记。

## 结果

待测。数据落在运行目录 `data/mx_standard_rf_phase_sensitivity/<MMDD_HHMMSS>_vpp_*`。

## 上机记录

- 两点极值（0.05、1.0 Vpp）GUI 预检通过；1.0 Vpp 对应信号输出 0.5 Vpk，远在
  `mfli_dev30661_signal_output_0` ±10 V 限值内。
