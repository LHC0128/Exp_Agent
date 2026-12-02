---
title: 不同 Y 静态偏置下的 Mx 标准射频相位灵敏度（−50…+50 mV，7 点，完整 A01–A06）
conclusion: 测量进行中，结论待补。
data: []
---

# 不同 Y 静态偏置下的 Mx 标准射频相位灵敏度

## 回答的问题

把 Y 方向静态偏置（`Y_BIAS_V`，MFLI Signal Output 1 的载波直流偏置）当唯一变量，
从 −50 mV 扫到 +50 mV（步进 20 mV，另补 0 mV，共 7 点），其余工作点不动，看 A06 折算的
相位灵敏度（µrad/√Hz）是否随 Y 偏置变化，并与圆半径 K0 的趋势对照。

## 采集口径

- 实验：`mx-standard-rf-phase-sensitivity`（A01 准备、A02 时钟与主场、A03 整周相图、
  A04 工作点细扫、A05 基带频响、A06 无调制噪声），每点跑一轮**完整默认口径**：
  A05 全 37 个调相频点（3–203 Hz 每 10 Hz、250–1000 Hz 每 50 Hz）、A06 4 段 × 4 s。
- 工作点：默认参数文件 `CAL_B_HZ = 279.7`（标定截距 219.7 + 60 Hz，Larmor 比 5 kHz 载波低 60 Hz），
  对应 GS200 0.4257 mA。零失谐处 A05 频响是双极点（√Lorentzian 拟合 chi²_red ≈ 80），
  −60 Hz 处拟合成单极点（chi²_red ≈ 0.58、fc ≈ 55 Hz），全频段 √Lorentzian 回补才成立。
- 只改 `Y_BIAS_V` 与 `RUN_TAG`；载波 5 kHz / 0.5 Vpp、X 偏置 0、窄带读出 TC 1 ms / 5 kSa/s、
  宽带档 TC 1 µs / 50 kSa/s 全部保持默认。
- 驱动：`run_scan.py` 串行调 `lab_client run`，每点采集后在运行目录里跑离线分析
  （`experiments/MxStandardRfPhaseSensitivity_plot.py`），产出 `results/summary.json` 与四张图。
  失败即停：退出码 3（安全收尾异常）或 2（预检/授权拒绝）立即停止；其余失败重试一次，
  连续两点失败停止。
- 对照分析：`compare.py` 按 `CAL_B_HZ` 过滤运行目录（只认 279.7），给出 3–50 / 10–100 /
  3–203 / 100–203 Hz 分频段中位、K0 与频响拟合。驱动每测完一个偏置点就自动跑一次，
  表写 `tables/y_bias_bands.csv`、图写 `figures/`，已完成的偏置趋势立刻可见。

## 结果

待测。数据落在运行目录 `data/mx_standard_rf_phase_sensitivity/<MMDD_HHMMSS>_yb_*`。

## 上机记录

- 17:20–17:44 先用零失谐（CAL_B_HZ 219.7）跑了 −50、−30 mV 两点，随后按用户要求把默认工作点
  改到 −60 Hz 失谐，这两轮作废、不进入本轮对照（`manifest_calb219.json` 保留记录）。
- 正式扫描从 −50 mV 开始，7 点串行。
