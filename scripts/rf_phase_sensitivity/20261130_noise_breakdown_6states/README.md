---
title: 新链路六态噪声构成（MFLI Y 射频 + DG 直驱 Z 控制场）
conclusion: 工作点 3–203 Hz 相位噪声中位 40.3 µrad/√Hz；100 Hz 以上由探测器底噪 2.7e-11 V²/Hz（25.7 µrad/√Hz）主导，50 Hz 以下由被驱动原子信号的 1/f 型噪声主导，50 Hz 工频经原子信号放大到 4.9 mrad/√Hz；单独去掉泵浦、射频或 Z 控制场任一驱动，噪声都回到同一个探测器底噪，各项扣除量不可相加。
data:
  - rf_phase_sensitivity/_studies/1130_211420_noise_6states
---

# 新链路六态噪声构成（MFLI Y 射频 + DG 直驱 Z 控制场）

## 回答的问题

新链路（Y 方向 5 kHz 射频由 MFLI Signal Output 1 的 MF-MOD 载波产生，Z 方向控制场由 DG4000 直驱、1200B 已物理旁路）下，
A03/A04 对齐工作点、切到 A05/A06 宽带解调后，解调 Y 的基带噪声由哪些源主导，各源的扣除量有多大。

## 采集条件

- 脚本：`scripts/rf_phase_sensitivity/noise_breakdown_6states.py`（运行提交 `08ac05e`；本轮同时修复了 MF-MOD 上下边带共用 Osc 3 的回读校验）。
- 运行目录：`data/rf_phase_sensitivity/_studies/1130_211420_noise_6states`（2026-11-30 21:14:20–21:25:38，任务 `dbb6087cb50540959146981f18408463`）。
- Y 射频：MFLI Out1 MF-MOD 连续 5 kHz 载波，`Y_RF_VPP = 0.5 Vpp`（`Vpk = 0.25 V`、输出量程 1 V）。
- Z 控制场：DG4000 直驱 Z 线圈，`Z_PULSE_VPP = 20 Vpp`、脉宽 9.0 µs、外触发无限 burst；按回路电阻估算峰值电流 138.9 mA（非直接测量）。
- 主磁场：脉冲态 GS200 `−0.028 mA`，常数 Z 对照态 `0.3893 mA`。
- 读出：MFLI Demod 4 / Osc 4，宽带档 TC = 1 µs、请求 50 kSa/s（实际 53571.43 Sa/s）、4 级滤波；每态 6 段 × 4 s，段间恢复温控并等待 4 s，Welch 4 s 分段后按段数等权平均。
- 工作点与标定：A03 整周 24 点扫描 + A04 局部细扫，`K0 = 0.2022 V/rad`（SE 0.0042），工作点相位角 18.34°，`slope_X = 2.7e-5 V/rad`（正交残留可忽略），标定 `quality_passed = true`、无告警。
- 状态：`all_on`（Pump + Y 射频 + Z 控制）、`rf_only`（关 Z 控制）、`ctrl_only`（关 Y 射频）、`pump_off`、`const_z_rf_on`（GS200 0.3893 mA、Z 脉冲关、射频开）、`const_z_rf_off`（同上、射频关）。

## 结果

![六态 PSD](figures/noise_breakdown_psd.png)

![噪声构成](figures/noise_breakdown_budget.png)

| 状态 | Pump | Y 射频 | Z 控制 | GS200 (mA) | 1–250 Hz 中位 PSD (V²/Hz) | 3–203 Hz 中位 PSD (V²/Hz) | 3–203 Hz 积分 RMS (mV) | vs all_on (3–203 Hz) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `all_on` | ON | ON | ON | −0.028 | 5.33e-11 | 6.63e-11 | 0.661 | 1.000 |
| `rf_only` | ON | ON | OFF | −0.028 | 2.67e-11 | 2.69e-11 | 0.091 | 0.406 |
| `ctrl_only` | ON | OFF | ON | −0.028 | 3.97e-11 | 4.38e-11 | 0.281 | 0.661 |
| `pump_off` | OFF | ON | ON | −0.028 | 2.81e-11 | 2.82e-11 | 0.088 | 0.425 |
| `const_z_rf_on` | ON | ON | OFF | 0.3893 | 2.79e-11 | 2.82e-11 | 0.102 | 0.425 |
| `const_z_rf_off` | ON | OFF | OFF | 0.3893 | 2.80e-11 | 2.83e-11 | 0.087 | 0.427 |

频段结构（中位 PSD，V²/Hz）：

| 状态 | 1–3 Hz | 3–10 Hz | 10–50 Hz | 50–100 Hz | 100–203 Hz | 203–500 Hz |
| --- | --- | --- | --- | --- | --- | --- |
| `all_on` | 7.3e-9 | 2.2e-9 | 4.5e-10 | 1.1e-10 | 4.0e-11 | 2.8e-11 |
| `ctrl_only` | 5.6e-9 | 8.8e-10 | 1.7e-10 | 5.4e-11 | 3.1e-11 | 2.9e-11 |
| `const_z_rf_on` | 1.9e-9 | 2.0e-10 | 3.0e-11 | 2.8e-11 | 2.7e-11 | 2.7e-11 |
| `rf_only` | 9.8e-11 | 3.7e-11 | 2.8e-11 | 2.7e-11 | 2.6e-11 | 2.7e-11 |
| `pump_off` | 4.0e-11 | 3.2e-11 | 2.9e-11 | 2.8e-11 | 2.7e-11 | 2.7e-11 |
| `const_z_rf_off` | 3.1e-11 | 2.4e-11 | 2.9e-11 | 2.9e-11 | 2.8e-11 | 2.7e-11 |

`all_on` 的相位噪声（仅工作点态按本轮 `K0` 折算）：

- 3–50 Hz：中位 112.4 µrad/√Hz（积分 RMS 2.36 mrad）；3–203 Hz：中位 40.3 µrad/√Hz（RMS 3.27 mrad）；1–250 Hz：中位 36.1 µrad/√Hz（RMS 3.33 mrad）。
- 100–203 Hz 中位约 31 µrad/√Hz，与探测器底噪折算值 25.7 µrad/√Hz 同量级。
- 50 Hz 单点：PSD 9.93e-7 V²/Hz，折算约 4.93 mrad/√Hz；150 Hz 也有 1.87e-8 V²/Hz 的次峰。

构成拆分（`all_on` 减对照态的中位 PSD 差 / `all_on` PSD，3–203 Hz；**不可相加**——去掉任一驱动都会同时消掉同一份被驱动原子信号）：

- 去掉 Z 控制场（`all_on − rf_only`）：0.626，86% 频点为正差。
- 去掉 Y 射频（`all_on − ctrl_only`）：0.437，77% 频点为正差。
- 去掉泵浦光（`all_on − pump_off`）：0.599，87% 频点为正差。
- 常数 Z 下开关 Y 射频（`const_z_rf_on − const_z_rf_off`）：0.027，正差频点 50.7%，即该电流下射频几乎不改变噪声。

## 结论

1. **高频段（约 100 Hz 以上）**：六个态落在同一个探测器和读出电子学底噪上，中位 2.7e-11 V²/Hz（ASD 5.2 µV/√Hz），与是否开泵浦/射频/控制场无关；工作点下折算 25.7 µrad/√Hz，与实测 100–203 Hz 中位 31 µrad/√Hz 一致。
2. **低频段（50 Hz 以下）**：全部额外噪声都来自被驱动的原子信号，呈 1/f 型抬升；`all_on` 1–3 Hz 达 7.3e-9（底噪的 270 倍），只开 Z 脉冲控制的 `ctrl_only` 次之（5.6e-9），只开射频且近零主场的 `rf_only` 与关泵浦/常数 Z 态都回到底噪。也就是说，泵浦、5 kHz 射频、Z 脉冲控制三者缺一，原子响应消失，低频噪声一起消失；单靠驱动源的“电噪声”解释不了这些差异。
3. **50 Hz 工频经原子信号放大**：`all_on` 在 50 Hz 为 9.9e-7 V²/Hz（≈底噪 37 倍、等效 4.9 mrad/√Hz），`ctrl_only` 为 1.4e-7；而 `rf_only`、`pump_off`、两个常数 Z 态只有 3–6e-9。工频不是探测器电子学的共模拾取，而是通过被驱动原子信号（泵浦/探测光强或剩余磁场）耦合进来。150 Hz 有同源的次级峰。
4. **常数 Z 对照**：GS200 0.3893 mA、Z 脉冲关闭时，开关 Y 射频只改变 2.7% 的 3–203 Hz 中位 PSD，说明该电流下 5 kHz 射频对原子响应贡献很小；但 1–3 Hz 仍有 1.9e-9 的抬升（底噪 70 倍），来源待查（可能是失谐 0.4 kHz 附近的微弱响应或切态后的低频漂移）。
5. **对相位灵敏度的含义**：当前工作点 3–203 Hz 的 40.3 µrad/√Hz 中位已接近读出底噪（25.7 µrad/√Hz），继续压低低频 1/f 噪声（泵浦/探测光强与 50 Hz 耦合）才是把灵敏度推向底噪的关键。

## 异常与待查

- 50 Hz 与 150 Hz 的耦合路径未定位：需要在泵浦光强、探测光强与剩余 Z 场上分别加已知调制做传递测量，区分光强噪声与磁场噪声。
- 低频（1–3 Hz）对比受测量顺序与慢漂移影响：`all_on` 最先测、`const_z_rf_off` 最后测；1–3 Hz 只有 1–2 个 bin 量级，`const_z_rf_on` 的 1.9e-9 抬升需换序复测确认。
- 全频段（1 Hz–Nyquist）积分含 5 kHz 载波泄漏及 10/15/20 kHz 谐波（已知寄生项），只用于诊断；相位噪声只在 3–50 / 3–203 / 100–203 Hz 带内折算。
- 只有 `all_on` 态有本轮工作点的原子斜率 `K0`，其余态没有同一工作点的灵敏度假定，因此只做原始 PSD 对照、不折算相位噪声。

## 复现

```powershell
$env:LAB_DATA_ROOT = "D:/Code/exp_agent_run/data"
# 离线重算（不连接硬件）：
agent_exp_env/Scripts/python.exe scripts/rf_phase_sensitivity/noise_breakdown_6states.py --analyze "D:/Code/exp_agent_run/data/rf_phase_sensitivity/_studies/1130_211420_noise_6states"
# 重新上机（运行目录内、经 GUI）：
#   python -m tools.lab_client script-run scripts/rf_phase_sensitivity/noise_breakdown_6states.py \
#     --allow-script scripts/rf_phase_sensitivity/noise_breakdown_6states.py
```
