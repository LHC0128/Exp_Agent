---
title: 不同射频场强度下的 Mx 脉冲射频相位灵敏度，以及与标准 Mx 的对照（10 mV–1 V）
conclusion: 测量进行中，结论待补。
data: []
---

# 不同射频场强度下的 Mx 脉冲射频相位灵敏度（含与标准 Mx 的对照）

## 回答的问题

把射频场强度（`Y_RF_VPP`）当唯一变量，在 Mx 脉冲构型（`rf-phase-sensitivity`，取默认参数）
下扫 10 mV–1 V，得到相图/标定斜率 K0 与 A06 折算的相位灵敏度随强度的变化；
再把同幅度序列的标准 Mx（不打脉冲，`mx-standard-rf-phase-sensitivity`）结果叠在一起对照。

## 采集口径

- 强度点（两构型完全相同）：10/20/30/40/50/60/70/80/90/100 mVpp，之后 150/200 mVpp、
  300…1000 mVpp 步进 100 mV，共 20 点。其中 50–1000 mVpp 由 12-02 22:52 起的一轮 12 点扫描覆盖，
  10–90 mVpp 另由 `run_supplementary.py` 补 8 点（10/20/30/40/60/70/80/90，50 与 100 复用）。
- 每点一轮完整 A01–A06 默认口径；只改 `Y_RF_VPP` 与 `RUN_TAG`。
- 脉冲构型默认工作点：`Y_BIAS_V = 0.105`、`X_BIAS_V = 0`、主磁场 −0.028 mA、Z 脉冲 190 mA / 20 Vpp / 9 µs；
  标准构型：`Y_BIAS_V = 0`、`CAL_B_HZ = 279.7`（GS200 0.4257 mA）、Z 链关闭。
  两侧工作点不同，对照的是**强度标度行为**，不是绝对灵敏度。
- 驱动 `run_scan.py`：每点采集 → 离线分析 → 刷新 `compare.py` 表与图。失败即停（退出码 3 或 2），
  其余失败重试一次，连续两点失败停止。
- 合并：`compare.py` 按 `Y_RF_VPP` 汇总本构型（谱图 + K0/分频段图），
  `compare_experiments.py` 把两构型的 `tables/vpp_bands.csv` 叠成一张对照图。

## 结果

待测。数据落在运行目录 `data/rf_phase_sensitivity/<MMDD_HHMMSS>_vpp_*`。

## 上机记录

- 22:52 起跑 12 点（50–1000 mVpp）；10–100 mVpp 的补充 8 点在夜间接着跑，先标准后脉冲。
