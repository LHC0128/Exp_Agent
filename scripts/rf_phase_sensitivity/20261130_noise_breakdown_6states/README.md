---
title: 新链路六态噪声构成（MFLI Y 射频 + DG 直驱 Z 控制场；2026-12-01 光功率正常后重测）
conclusion: 光功率正常后重测：K0=1.208 V/rad、全开信号 11.6 mV，全开 3–203 Hz 中位 PSD 3.39e-10 V²/Hz（相位噪声 15.2 µrad/√Hz），探测器底噪 2.1e-11 V²/Hz（3.8 µrad/√Hz），全开超出底噪约 16 倍。关键新结论：这个超额噪声要求“Z 脉冲控制场 + 原子同时存在”——只开射频（rf_only）、常数 Z+射频（const_z_rf_on，信号 163 mV）、关泵浦都回到同一底噪；只开 Z 脉冲（ctrl_only）保留 41% 超额，全开再加射频升到 100%。因此 10–203 Hz 噪声不是泵浦 RIN、也不是信号幅度本身，而是与 5 kHz Z 脉冲串（及其时序/幅度抖动）经原子响应耦合有关。旧 1130_211420 数据（K0=0.202）光功率偏低，作废。新默认偏置 (X=0, Y=+105 mV) 下复测：全开 3–203 Hz 降到 3.05e-11 V²/Hz（4.56 µrad/√Hz），但全开信号同时从 11.6 mV 掉到 2.26 mV，超额只是随 AM ∝ 信号回落；“仅 Z 控制”仍保留 1.25e-10 超额，Z 脉冲驱动噪声未消失。
data:
  - rf_phase_sensitivity/_studies/1201_175833_noise_6states
---

# 新链路六态噪声构成（2026-12-01 重测）

## 回答的问题

新链路（Y 方向 5 kHz 射频由 MFLI Signal Output 1 的 MF-MOD 载波产生，Z 方向控制场由 DG4000 直驱、
1200B 已物理旁路）下，A03/A04 对齐工作点、切到 A05/A06 宽带解调后，解调 Y 的基带噪声由哪些源主导。
上一轮（11-30）光功率异常，K0 只有 0.20 V/rad、信号 3.5 mV；本轮光功率修复后 K0=1.21 V/rad、信号 11.6 mV，
数据以本轮为准。

## 采集条件

- 脚本：`scripts/rf_phase_sensitivity/noise_breakdown_6states.py`（运行目录提交 `ba75ce6`）。
- 运行目录：`data/rf_phase_sensitivity/_studies/1201_175833_noise_6states`（17:58:33 起，任务 `7e0124862f754fc4b793da1454a365ab`）。
- Y 射频：MFLI Out1 MF-MOD 连续 5 kHz 载波，`Y_RF_VPP = 0.5 Vpp`；Z 控制：DG 直驱 20 Vpp、9 µs、5 kHz 外触发。
- 主磁场：脉冲态 GS200 −0.028 mA；常数 Z 对照态 0.3893 mA。
- 读出：Demod 4 宽带档 TC=1 µs、53571.43 Sa/s；每态 4 段 × 2 s（关温控期间采集，恢复温控后等 2 s 再写盘），
  PSD 逐帧计算后按频率点取中位。
- 校准：A03 整周 + A04 局部，`K0 = 1.2079 V/rad`，解调相位 116.90°；`quality_passed = true`。
- 六态：`all_on`、`rf_only`、`ctrl_only`、`pump_off`、`const_z_rf_on`、`const_z_rf_off`。

## 结果

![六态 PSD](figures/noise_breakdown_psd.png)

![噪声构成](figures/noise_breakdown_budget.png)

| 状态 | Pump | RF | Z 脉冲 | GS200 (mA) | 中位信号 (mV) | 1–250 Hz 中位 PSD | 3–203 Hz 中位 PSD | 3–203 RMS (mV) | 250 Hz–5 kHz 中位 PSD | vs all_on (3–203) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `all_on` | ON | ON | ON | −0.028 | 11.6 | 2.08e-10 | 3.39e-10 | 2.06 | 2.40e-11 | 1.000 |
| `rf_only` | ON | ON | OFF | −0.028 | 35.3 | 2.14e-11 | 2.14e-11 | 0.14 | 2.33e-11 | 0.063 |
| `ctrl_only` | ON | OFF | ON | −0.028 | 85.7 | 9.74e-11 | 1.39e-10 | 0.85 | 2.47e-11 | 0.411 |
| `pump_off` | OFF | ON | ON | −0.028 | 0.7 | 2.47e-11 | 2.68e-11 | 0.17 | 2.37e-11 | 0.079 |
| `const_z_rf_on` | ON | ON | OFF | 0.3893 | 162.6 | 2.29e-11 | 2.38e-11 | 0.17 | 2.38e-11 | 0.070 |
| `const_z_rf_off` | ON | OFF | OFF | 0.3893 | 0.0 | 2.22e-11 | 2.25e-11 | 0.09 | 2.37e-11 | 0.066 |

- 全开相位噪声（仅 all_on 用本轮 K0 折算）：3–203 Hz **15.2 µrad/√Hz**、3–50 Hz 51.4 µrad/√Hz、1–250 Hz 11.9 µrad/√Hz；
  探测器底噪折算约 3.8 µrad/√Hz。
- 全开 50 Hz PSD 5.14e-6 V²/Hz，折算 50 Hz 相位 ASD ≈ 1.9 mrad/√Hz；仅脉冲态 0.72 mrad/√Hz。
- 250 Hz–5 kHz 各态中位 PSD 都在 2.3–2.5e-11 V²/Hz，同一探测器底噪；高频段不受这些“源”影响。

## 判读

1. **超额噪声要求 Z 脉冲串与原子同时存在**：只开射频、常数 Z+射频（信号 163 mV）、关泵浦都回到 2.2–2.7e-11 V²/Hz 底噪；
   只开 Z 脉冲（无射频）保留 41% 超额，再加射频升到 100%。说明 10–203 Hz 超额不是泵浦 RIN、也不是解调信号幅度本身，
   而与 5 kHz Z 脉冲串经原子响应耦合的低频涨落有关（脉冲幅度/时序抖动，或脉冲边沿激发的慢响应）。
2. **信号幅度不是判据**：const_z_rf_on 的信号（163 mV）比全开（11.6 mV）大 14 倍，噪声却低 14 倍回到地板；
   因此不能用“信号越大噪声越大”解释。
3. **旧数据作废**：11-30 那轮 K0=0.202 V/rad、信号 3.5 mV、全开 3–203 中位 5.16e-11 V²/Hz、相位 35.5 µrad/√Hz，
   是在光功率偏低时测的；本轮 K0 高 6 倍、底噪相同、超额大 6.6 倍，旧结论（超额仅 2.5 倍底噪）不再适用。
4. 100 Hz 以上由探测器底噪主导的结论不变；50 Hz 仍经原子信号放大（全开 50 Hz PSD 5.1e-6 V²/Hz vs 底噪态 1e-8–1e-9）。

## 新默认偏置（X=0, Y=+105 mV）下复测六态

默认偏置改为 X_BIAS_V=0、Y_BIAS_V=+0.105 V 后重测一轮（`1202_075529_noise_6states`，commit 248e37b；
K0=1.213 V/rad、解调相位 117.76°）。工作点对齐仍在全开态，协议与前轮相同（4 段 × 2 s）。

![新默认偏置下六态 PSD](figures/noise_breakdown_psd_bias105.png)

| 状态 | 中位信号 (mV) | 1–250 Hz 中位 PSD | 3–203 Hz 中位 PSD | 3–50 Hz 中位 PSD | 50 Hz PSD |
| --- | --- | --- | --- | --- | --- |
| 全开 | 2.26 | 2.93e-11 | 3.05e-11 | 4.63e-11 | 1.97e-8 |
| 仅 Y 射频 | 7.86 | 2.10e-11 | 2.13e-11 | 2.09e-11 | 2.98e-9 |
| 仅 Z 控制 | 87.2 | 8.13e-11 | 1.25e-10 | 7.50e-10 | 5.61e-7 |
| 关泵浦 | 0.16 | 2.41e-11 | 2.44e-11 | 3.47e-11 | 9.60e-9 |
| 常数 Z + 射频 | 170.1 | 2.67e-11 | 2.81e-11 | 4.74e-11 | 1.17e-8 |
| 常数 Z，射频关 | 0.00 | 2.31e-11 | 2.24e-11 | 2.51e-11 | 2.36e-9 |

- 全开 3–203 Hz 中位降到 **3.05e-11 V²/Hz**，折算相位噪声 **4.56 µrad/√Hz**（前一轮 Y=0 时是 3.39e-10 / 15.2）。
- 但全开的中位信号同时从 11.6 mV 掉到 **2.26 mV**（5 倍），而“仅 Z 控制”信号 87 mV、3–203 Hz 仍有 1.25e-10 的超额。
- 因此“全开接近底噪”是**信号被压低后的 AM 噪声回落**，Z 脉冲驱动的超额没有消失；新偏置下最差的状态变成“仅 Z 控制”（射频关）。50 Hz 也从 5.14e-6 降到 1.97e-8，同样随信号降低。

## 待查

- Z 脉冲串的哪一维在贡献：脉冲幅度抖动、时序抖动、边沿（建议 DHO900 测 Z 线圈电流 + 幅度/宽度扫描）。
- 射频为何把超额从 41% 升到 100%：是 RF 幅度噪声经原子放大，还是 RF 与脉冲的相互作用。

## 复现

```powershell
$env:LAB_DATA_ROOT = "D:/Code/exp_agent_run/data"
agent_exp_env/Scripts/python.exe scripts/rf_phase_sensitivity/noise_breakdown_6states.py --dry-run
agent_exp_env/Scripts/python.exe scripts/rf_phase_sensitivity/noise_breakdown_6states.py --analyze data/rf_phase_sensitivity/_studies/1201_175833_noise_6states
```

## 上机记录

- `7e0124862f754fc4b793da1454a365ab`（commit ba75ce6）：完成后 `completion_status: completed`，
  安全收尾完成、无错误；Pump 恢复 ON；GS200/温控恢复；GUI 空闲。
- 采集协议：4 段 × 2 s，关温控期间采集，恢复温控后等 2 s 再写盘（温控开关每段一次）。
