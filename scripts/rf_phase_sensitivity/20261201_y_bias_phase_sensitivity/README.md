---
title: 不同 Y 静态偏置下的 Mx 脉冲射频相位灵敏度（−50…+150 mV 十轮扫描）
conclusion: 在 Y 静态偏置 −50…+150 mV 下各跑一轮完整 A01–A06。相位灵敏度不是“偏置越大越好”：3–203 Hz 中位从 −50 mV 的 31.9 单调降到 +100 mV 的 6.9 µrad/√Hz（4.6 倍），10–100 Hz 从 54.6 降到 6.6（8.3 倍）；+125/+150 mV 回升到 8.7/12.3，同时 K0 从 1.20 掉到 1.17–1.18，工作点开始退化。最优区间约 +75…+100 mV（3–203 Hz 6.9–8.5）。50 Hz 与 100/150 Hz 工频线在每条谱里都还很强，只是被整体压低；Y 偏置是信号幅度旋钮，不是噪声源旋钮。
data:
  - rf_phase_sensitivity/1201_184628_phase_sensitivity
  - rf_phase_sensitivity/1201_185800_phase_sensitivity
  - rf_phase_sensitivity/1201_191001_phase_sensitivity
  - rf_phase_sensitivity/1201_192710_phase_sensitivity
  - rf_phase_sensitivity/1201_193850_phase_sensitivity
  - rf_phase_sensitivity/1201_204040_phase_sensitivity
  - rf_phase_sensitivity/1201_205213_phase_sensitivity
  - rf_phase_sensitivity/1201_212908_phase_sensitivity
  - rf_phase_sensitivity/1201_210352_phase_sensitivity
  - rf_phase_sensitivity/1201_211525_phase_sensitivity
---

# 不同 Y 静态偏置下的 Mx 脉冲射频相位灵敏度

## 回答的问题

把 Y 方向静态偏置（MFLI Out1 DC offset）当变量，从 −50 扫到 +150 mV，
保持其余工作点不变，看 Mx 脉冲射频相位灵敏度谱（rf-phase-sensitivity A01–A06）如何变化。

## 实验与数据

- 实验：`rf-phase-sensitivity`（A01 准备、A02 时钟、A03 粗扫、A04 局部标定、A05 频响、A06 噪声），
  每轮完整跑一次，只改 `Y_BIAS_V`；+50 mV 以上超出 GUI 原有授权范围，按用户明确要求逐轮授权。
- 偏置点与运行目录（`data/rf_phase_sensitivity/`）：
  −50→`1201_184628`、−25→`1201_185800`、0→`1201_191001`、+25→`1201_192710`、+50→`1201_193850`、
  +60→`1201_204040`、+75→`1201_205213`、+100→`1201_212908`、+125→`1201_210352`、+150→`1201_211525`。
- 二元一次失败重跑：+100 mV 第一次被外部机器 `192.168.150.245` 占用 MFLI 打断，重跑成功（任务 `fce73c2a…`）。
- 灵敏度谱取 `results/phase_noise.csv` 的 `phase_asd_lorentzian_urad_per_sqrt_hz`（√Lorentzian 回补后）。

## 结果

![十轮灵敏度谱叠图](figures/y_bias_sensitivity_compare.png)

| Y 偏置 (mV) | K0 (V/rad) | 3–203 Hz (µrad/√Hz) | 10–100 Hz | 50–100 Hz | 100–203 Hz |
| --- | --- | --- | --- | --- | --- |
| −50 | 1.163 | 31.9 | 54.6 | 42.1 | 21.5 |
| −25 | 1.191 | 25.1 | 43.0 | 33.1 | 18.0 |
| 0 | 1.200 | 20.4 | 34.3 | 25.9 | 15.0 |
| +25 | 1.211 | 16.1 | 24.4 | 19.1 | 11.6 |
| +50 | 1.218 | 11.8 | 18.1 | 14.4 | 9.05 |
| +60 | 1.214 | 10.4 | 14.6 | — | — |
| +75 | 1.216 | 8.5 | 10.7 | — | — |
| +100 | 1.201 | **6.9** | **6.6** | — | — |
| +125 | 1.181 | 8.7 | 9.3 | — | — |
| +150 | 1.168 | 12.3 | 15.6 | — | — |

（+60 mV 以上先只跑了 3–203/10–100 两带，完整分频段见 `figures/y_bias_sensitivity_bands.csv`。）

## 判读

1. **不是“越大越好”，最优点在 +75～+100 mV**：3–203 Hz 从 −50 的 31.9 一路降到 +100 的 6.9；
   +125 回升到 8.7，+150 到 12.3。10–100 Hz 同样在 +100 取最小（6.6），+150 回到 15.6。
2. **K0 先升后降**：+50…+75 mV 时 K0 最高（1.214–1.218），+100 起回落到 1.201、+125/+150 到 1.17–1.18，
   说明高偏置下原子工作点/斜率开始退化，极限不是软件限幅而是物理工作点。
3. **变化仍以“信号幅度”为主**：与 XY 偏置扫描一致，AM 噪声 ∝ 解调信号；Y 偏置把信号压低时
   相位灵敏度跟着变好，但 50 Hz、100/150 Hz 工频线仍在，只是整谱被压低。
4. **建议工作点**：若目标是最低相位 ASD，+75…+100 mV 是当前最优区间；+125 以上收益反转。
   下一步可只在 +75/+85/+100/+110 mV 做细扫并重复 2–3 次确认最优值与漂移。

## 复现

```powershell
$env:LAB_DATA_ROOT = "D:/Code/exp_agent_run/data"
# 采集（每轮只改 Y_BIAS_V；参数授权按需放宽）
tools/lab_client.py run --allow rf-phase-sensitivity --allow-param "Y_BIAS_V=-0.05:0.15" --param "Y_BIAS_V=0.1" rf-phase-sensitivity
# 离线分析（任一轮）
agent_exp_env/Scripts/python.exe -c "from pathlib import Path; from lab_workflows.experiment_modules.rf_phase_sensitivity.analysis import analyze; analyze(Path(r'data/rf_phase_sensitivity/<run_dir>'))"
# 十轮叠图
agent_exp_env/Scripts/python.exe scripts/rf_phase_sensitivity/20261201_y_bias_phase_sensitivity/compare.py
```

## 上机记录

- 十轮均 `quality_passed = true`；安全收尾 `safety_shutdown.completed = true`、Pump 恢复 ON。
- +100 mV 重跑目录的 `acquisition_state.json` 停在 `waiting`（A07 未回写），但 A01–A06 全 completed、
  `safety_shutdown.completed = true`、分析 `quality_passed = true`，数据采用并如实记录该状态差异。
