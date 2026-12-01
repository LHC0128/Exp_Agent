---
title: 不同 Y 静态偏置下的 Mx 脉冲射频相位灵敏度（rf-phase-sensitivity A01–A06 五轮）
conclusion: 在 Y 静态偏置 −50/−25/0/+25/+50 mV 下各跑一轮完整 A01–A06（同一全开工作点：Pump ON、Y 射频 0.5 Vpp MF-MOD 5 kHz、Z 脉冲 20 Vpp/9 µs/5 kHz）。相位灵敏度随 Y 偏置单调下降：3–203 Hz 中位从 31.9 降到 11.8 µrad/√Hz（2.7 倍），10–100 Hz 从 54.6 降到 18.1（3.0 倍），K0 只从 1.163 变到 1.218 V/rad（5%）。即“Y 偏置越正、灵敏度谱越低”，主要来自解调信号变小（AM 噪声 ∝ 信号），50 Hz 与 100/150 Hz 工频线仍是谱里最强的单频成分。Y 偏置是信号幅度旋钮，不是降低噪声源的手段；若要真正提高场灵敏度，仍需压 Z 脉冲驱动相关噪声。
data:
  - rf_phase_sensitivity/1201_184628_phase_sensitivity
  - rf_phase_sensitivity/1201_185800_phase_sensitivity
  - rf_phase_sensitivity/1201_191001_phase_sensitivity
  - rf_phase_sensitivity/1201_192710_phase_sensitivity
  - rf_phase_sensitivity/1201_193850_phase_sensitivity
---

# 不同 Y 静态偏置下的 Mx 脉冲射频相位灵敏度

## 回答的问题

把 Y 方向静态偏置（MFLI Out1 DC offset）当作变量，保持其余工作点不变，
看 Mx 脉冲射频相位灵敏度谱（rf-phase-sensitivity A01–A06）如何变化。

## 实验与数据

- 实验：`rf-phase-sensitivity`（A01 设备准备、A02 时钟、A03 粗扫、A04 局部标定、A05 频响、A06 噪声），
  每轮完整跑一次，参数只改 `Y_BIAS_V`（GUI 授权范围 −0.05…0.05 V）。
- 偏置点：−50、−25、0、+25、+50 mV；运行目录：
  `data/rf_phase_sensitivity/1201_184628_phase_sensitivity`（−50）、`1201_185800`（−25）、
  `1201_191001`（0）、`1201_192710`（+25）、`1201_193850`（+50）。
- 每轮 `quality_passed = true`、`completion_status = completed`，安全收尾完成。
- 相位灵敏度谱取 `results/phase_noise.csv` 的 `phase_asd_lorentzian_urad_per_sqrt_hz`（√Lorentzian 回补后），
  即“灵敏度谱”。

## 结果

![五轮灵敏度谱叠图](figures/y_bias_sensitivity_compare.png)

| Y 偏置 (mV) | K0 (V/rad) | 3–203 Hz (µrad/√Hz) | 10–100 Hz | 50–100 Hz | 100–203 Hz |
| --- | --- | --- | --- | --- | --- |
| −50 | 1.163 | 31.9 | 54.6 | 42.1 | 21.5 |
| −25 | 1.191 | 25.1 | 43.0 | 33.1 | 18.0 |
| 0 | 1.200 | 20.4 | 34.3 | 25.9 | 15.0 |
| +25 | 1.211 | 16.1 | 24.4 | 19.1 | 11.6 |
| +50 | 1.218 | 11.8 | 18.1 | 14.4 | 9.05 |

（完整分频段数据见 `figures/y_bias_sensitivity_bands.csv`。）

## 判读

1. **单调、平滑、无台阶**：五条谱在 3–203 Hz 整段按 Y 偏置顺序分开，没有交叉；
   +50 mV 相对 −50 mV，3–203 Hz 灵敏度约好 2.7 倍。
2. **K0 基本不变**（1.163→1.218，+5%），说明变化主要来自解调噪声而不是工作点斜率。
   与 XY 偏置扫描里“AM 噪声 ∝ 解调信号”一致：Y 越正，解调信号越小（16.8→6.9 mV），
   AM 噪声也越小，于是折算出的相位灵敏度更低。
3. **工频线仍主导**：所有谱在 50 Hz（约 2e3 µrad/√Hz）和 100/150 Hz 都有强线；
   Y 偏置只把整条谱按比例压低，没有消除这些线。
4. **结论**：Y 静态偏置是“信号幅度旋钮”，能把显示的相位灵敏度调低，但这是靠减小信号实现的，
   不代表噪声源变干净；要提高真实场灵敏度，仍要压 Z 脉冲驱动相关的 10–100 Hz 噪声。

## 复现

```powershell
$env:LAB_DATA_ROOT = "D:/Code/exp_agent_run/data"
# 采集（每轮只改 Y_BIAS_V）
tools/lab_client.py run --allow rf-phase-sensitivity --allow-param "Y_BIAS_V=-0.05:0.05" --param "Y_BIAS_V=0.025" rf-phase-sensitivity
# 离线分析（任一轮）
agent_exp_env/Scripts/python.exe -c "from pathlib import Path; from lab_workflows.experiment_modules.rf_phase_sensitivity.analysis import analyze; analyze(Path(r'data/rf_phase_sensitivity/<run_dir>'))"
# 五轮叠图
agent_exp_env/Scripts/python.exe scripts/rf_phase_sensitivity/20261201_y_bias_phase_sensitivity/compare.py
```

## 上机记录

- 五轮任务：`8fd064f5…`（+25）、`9e9d4634…`（+50）等；均 `completed`、安全收尾完成、Pump 恢复 ON。
- +25 第一次失败（任务 `6520f22f…`）是 MFLI 被别的机器 `192.168.150.245` 占用，非安全/参数问题；
  重跑成功。
