---
title: 不同射频场强度下的 Mx 标准射频相位灵敏度（10 mV–1 V，18 点，完整 A01–A06）
conclusion: 射频越大越好不成立。K0 从 10 mVpp 的 29.4 mV/rad 单调升到 150 mVpp 的 158.7（100 mVpp 后开始饱和），再随幅度下降，1 Vpp 只剩 54.0；相位灵敏度严格按 1/K0 走，四段的 ASD×K0 都是 5.2–5.7 µV/√Hz、散布 <5%（100 倍幅度范围内不变），说明解调噪声底与射频幅度无关。最优点 150 mVpp（3–50 Hz 33.4 µrad/√Hz）；50 mVpp 以下明显变差（50 mVpp 44.6、10 mVpp 184.6）。80/90 mVpp 两点因 MFLI 掉线未测到。
data:
  - mx_standard_rf_phase_sensitivity/1203_012208_vpp_0010
  - mx_standard_rf_phase_sensitivity/1203_013331_vpp_0020
  - mx_standard_rf_phase_sensitivity/1203_014524_vpp_0030
  - mx_standard_rf_phase_sensitivity/1203_015729_vpp_0040
  - mx_standard_rf_phase_sensitivity/1202_194707_vpp_0050
  - mx_standard_rf_phase_sensitivity/1203_020900_vpp_0060
  - mx_standard_rf_phase_sensitivity/1203_022053_vpp_0070
  - mx_standard_rf_phase_sensitivity/1202_195845_vpp_0100
  - mx_standard_rf_phase_sensitivity/1202_201022_vpp_0150
  - mx_standard_rf_phase_sensitivity/1202_202208_vpp_0200
  - mx_standard_rf_phase_sensitivity/1202_203345_vpp_0300
  - mx_standard_rf_phase_sensitivity/1202_204532_vpp_0400
  - mx_standard_rf_phase_sensitivity/1202_205722_vpp_0500
  - mx_standard_rf_phase_sensitivity/1202_210949_vpp_0600
  - mx_standard_rf_phase_sensitivity/1202_212311_vpp_0700
  - mx_standard_rf_phase_sensitivity/1202_213638_vpp_0800
  - mx_standard_rf_phase_sensitivity/1202_215201_vpp_0900
  - mx_standard_rf_phase_sensitivity/1202_220537_vpp_1000
---

# 不同射频场强度下的 Mx 标准射频相位灵敏度

## 回答的问题

把射频场强度（`Y_RF_VPP`，MFLI Signal Output 1 经串联大电阻驱动 Y 方向射频线圈的载波幅度）
当唯一变量，从 10 mV 扫到 1 V，其余工作点不动（Y 静态偏置保持默认 0），看 A04 的工作点斜率
（相图半径 K0，mV/rad）与 A06 折算的相位灵敏度（µrad/√Hz）如何随射频场强度变化。

## 采集口径

- 实验：`mx-standard-rf-phase-sensitivity`，每点一轮**完整默认口径**：A05 全 37 个调相频点、
  A06 4 段 × 4 s；单点约 12 min。
- 强度点：10/20/30/40 mVpp 步进 10 mV，50/100/150/200 mVpp 步进 50 mV，之后 300…1000 mVpp 步进 100 mV，
  共 18 点（80、90 mVpp 因设备掉线缺失）。
- 工作点：默认参数文件 `CAL_B_HZ = 279.7`（标定截距 + 60 Hz，Larmor 比 5 kHz 载波低 60 Hz），
  对应 GS200 0.4257 mA；`Y_BIAS_V = 0`、`X_BIAS_V = 0`。
- 只改 `Y_RF_VPP` 与 `RUN_TAG`；窄带读出 TC 1 ms / 5 kSa/s、宽带档 TC 1 µs / 50 kSa/s 保持默认。
- 驱动 `run_scan.py` 逐点调 `lab_client run`，每点采集后在运行目录里跑离线分析
  （`experiments/MxStandardRfPhaseSensitivity_plot.py`），再刷新 `compare.py` 的对照表与图。

## 结果

![K0 与分频段灵敏度随射频幅度](figures/vpp_scaling.png)

![相位灵敏度谱叠图](figures/vpp_spectra.png)

| Vpp (mV) | K0 (mV/rad) | 3–50 | 10–100 | 3–203 | 100–203 | H0/K0 | fc (Hz) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 10 | 29.43 | 184.6 | 186.4 | 185.6 | 184.6 | 0.973 | — |
| 20 | 56.62 | 96.7 | 93.2 | 93.2 | 92.9 | 0.972 | — |
| 30 | 81.36 | 68.8 | 66.7 | 66.4 | 64.6 | 0.976 | — |
| 40 | 101.98 | 52.6 | 51.6 | 50.2 | 48.5 | 0.974 | — |
| 50 | 118.97 | 44.6 | 43.8 | 45.0 | 45.5 | 0.971 | 92.0 |
| 60 | 132.22 | 43.1 | 40.6 | 40.0 | 39.2 | 0.972 | — |
| 70 | 142.54 | 40.0 | 39.7 | 37.8 | 35.6 | 0.969 | — |
| 100 | 157.17 | 34.7 | 33.2 | 33.4 | 33.0 | 0.964 | 100.6 |
| 150 | **158.73** | **33.4** | **31.7** | **33.0** | **33.1** | 0.965 | 107.5 |
| 200 | 149.81 | 37.2 | 35.5 | 35.3 | 34.4 | 0.957 | 115.0 |
| 300 | 127.71 | 41.3 | 40.7 | 40.7 | 40.1 | 0.960 | 125.6 |
| 400 | 108.58 | 48.7 | 46.9 | 46.8 | 46.3 | 0.957 | 134.0 |
| 500 | 94.17 | 54.8 | 55.5 | 55.8 | 55.7 | 0.957 | 138.0 |
| 600 | 82.22 | 63.9 | 64.6 | 63.7 | 61.8 | 0.956 | 142.7 |
| 700 | 72.87 | 72.4 | 73.9 | 72.7 | 72.0 | 0.950 | 145.0 |
| 800 | 65.32 | 75.2 | 76.2 | 77.0 | 76.7 | 0.949 | 148.1 |
| 900 | 59.18 | 93.1 | 90.5 | 87.0 | 83.6 | 0.955 | 149.6 |
| 1000 | 54.03 | 99.1 | 98.5 | 98.7 | 98.3 | 0.947 | 153.6 |

（灵敏度单位 µrad/√Hz，y 走线分段中位；完整表 `tables/vpp_bands.csv`。）

**ASD × K0（解调噪声底）**：18 点全部落在 5.16–5.70 µV/√Hz，与幅度无关；最小 5.16（500 mVpp）、
最大 5.70（600/700 mVpp）。

## 判读

1. **没有“射频越大越好”**：K0 在 10→150 mVpp 段单调上升（29.4→158.7），100 mVpp 后开始饱和，
   150 mVpp 之后回落，1 Vpp 只剩 54.0（比峰值低 66%）。相位灵敏度随之为 U 形：
   最好 150 mVpp（3–50 Hz 33.4），最差 10 mVpp（184.6，低幅度信号太弱），1 Vpp 99.1。
2. **灵敏度完全由 K0 决定，噪声底不随幅度变**：四段的相位 ASD × K0 都是 5.2–5.7 µV/√Hz，
   即解调噪声幅度与射频驱动无关，所以 ASD = 噪声底 ÷ K0。
3. **低幅度端的限制是信号太小**：10 mVpp 时 K0 只有 29.4 mV/rad、帧体检仍通过、quality 正常，
   但相位 ASD 被 5.4 µV/√Hz 的固定噪声底放大到 185 µrad/√Hz。50 mVpp 以下每降 10 mVpp
   （K0 约 −15 mV/rad）灵敏度抬升约 1.3 倍。
4. **强驱动端是功率展宽**：H0/K0 基本不变（0.947–0.976），但 √Lorentzian 拐点 fc 从 92 Hz
   （50 mVpp）单调升到 153.6 Hz（1 Vpp），K0 的下降来自原子响应展宽，不是读出链问题。
5. **与脉冲构型对照**（见 `scripts/rf_phase_sensitivity/20261202_vpp_scan`）：脉冲构型的 K0
   到 1 Vpp 仍线性增长、不饱和，两条曲线在约 90–100 mVpp 交叉，低幅度选标准、高幅度选脉冲。
6. 待查：80/90 mVpp 两点缺失（设备掉线），补测后曲线在 70→100 之间才完整；
   10 mVpp 附近是否还有比 10 mV 更低的可用点（受帧体检 0.5 mV 直流下限约束）待确认。

## 上机记录

- 19:47–22:18 主扫 12 点（50–1000 mVpp）；01:22–02:34 补测低幅度段，完成 10/20/30/40/60/70 mVpp。
- 补测 80 mVpp 连续两轮在 A03 失败：`DAQ 采集超时 (15s)，进度 0%`，安全收尾 completed；
  随后 90 mVpp 两轮在 A02 失败：`No device visible with id DEV30661`（MFLI 掉线），
  该轮安全收尾 completed = false，唯一失败项是「MFLI 载波关闭并归零」——设备不可达，
  Z/X 归零、温控恢复、GS200 恢复与设备断开都正常完成。
- 02:36 复查设备自检 6/6 通过（MFLI 已恢复可见）。按「连续两次上机失败即停」结束补测，
  未自动重试；80/90 mVpp 与脉冲构型的低幅度段待用户确认后补跑。
- 18/18 已测点 `safety_shutdown.completed = true`、`quality_passed = true`、`referral_quality = ok`。
