---
title: Y=+100 mV 下不同 X 静态偏置的 Mx 脉冲射频相位灵敏度（±50 mV 五点）
conclusion: 在 Y=+100 mV 最优工作点上扫 X 静态偏置 ±50 mV：X=0 最好，3–203 Hz 中位 7.1 µrad/√Hz（10–100 Hz 6.8）；X 偏离 0 到 ±25/±50 mV 后整谱抬到 8.5–8.8（10–100 Hz 9.5–10.1），3–50 Hz 段抬得更多（8.3→26–28），K0 同时从 1.191 掉到 1.11–1.12。升高近似对称、无方向偏好，X=0 附近 ±25 mV 内变化已经明显，因此当前最优工作点应取 X=0（不再叠加 X 静态偏置）。
data:
  - rf_phase_sensitivity/1201_224237_phase_sensitivity
  - rf_phase_sensitivity/1201_225409_phase_sensitivity
  - rf_phase_sensitivity/1201_230541_phase_sensitivity
  - rf_phase_sensitivity/1201_231748_phase_sensitivity
  - rf_phase_sensitivity/1201_233002_phase_sensitivity
---

# Y=+100 mV 下不同 X 静态偏置的 Mx 脉冲射频相位灵敏度

## 回答的问题

在上一轮找到的 Y 偏置最优工作点（+100 mV）上，X 静态偏置是否还能进一步压低相位灵敏度？

## 实验与数据

- 实验：`rf-phase-sensitivity`（A01–A06 全套，每轮独立做 A03/A04 工作点对齐）。
- 固定 `Y_BIAS_V = 0.1`（+100 mV），只改 `X_BIAS_V`：−50/−25/0/+25/+50 mV。
- 运行目录（`data/rf_phase_sensitivity/`）：
  −50→`1201_224237`、−25→`1201_225409`、0→`1201_230541`、+25→`1201_231748`、+50→`1201_233002`（均带 `_phase_sensitivity`）。
- 五点 `quality_passed = true`、`safety_shutdown.completed = true`、Pump 恢复 ON。
- 离线分析：`lab_client run` 只跑采集步骤，分析用 `analysis.analyze()` 逐目录补跑（结果写在各自 `results/`）。
- 灵敏度谱取 `results/phase_noise.csv` 的 `phase_asd_lorentzian_urad_per_sqrt_hz`。

## 结果

![X 偏置五点灵敏度谱](figures/x_bias_sensitivity_compare.png)

| X 偏置 (mV) | K0 (V/rad) | 3–203 Hz (µrad/√Hz) | 10–100 Hz | 3–50 Hz | 100–203 Hz |
| --- | --- | --- | --- | --- | --- |
| −50 | 1.1165 | 8.6 | 9.7 | 26.7 | 8.1 |
| −25 | 1.1135 | 8.8 | 10.1 | 27.2 | 8.0 |
| **0** | **1.1913** | **7.1** | **6.8** | **8.3** | **7.2** |
| +25 | 1.1211 | 8.8 | 9.5 | 26.6 | 8.1 |
| +50 | 1.1163 | 8.5 | 9.6 | 26.4 | 8.0 |

## 判读

1. **X=0 最好**：3–203 Hz 7.1、10–100 Hz 6.8；X 偏到 ±25/±50 mV 后整谱抬升约 20–25%，
   3–50 Hz 段更明显（8.3 → 26–28，约 3 倍）。
2. **近似对称**：−50 与 +50 的 3–203 Hz 为 8.6/8.5、10–100 Hz 9.7/9.6，差别在重复性内；
   没有可利用的方向偏好，X 偏置不是新的优化旋钮。
3. **K0 同步下降**：X=0 时 1.191，非零 X 掉到 1.11–1.12（−6%），与相位噪声抬升同时出现，
   说明偏离 X=0 后工作点/斜率退化，而非单纯噪声变大。
4. 与上一轮 Y 偏置扫描的 +100 mV 参考点（1201_212908：3–203 Hz 6.9、10–100 Hz 6.6）一致，
   本轮重复 X=0 点（230541：7.1/6.8）偏差约 3%，在本实验重复性内。

## 产物

- 图：`figures/x_bias_sensitivity_compare.png`（上：五点灵敏度谱；下：3–50/10–100/100–203 Hz 中位）
- 表：`figures/x_bias_sensitivity_bands.csv`、`figures/x_bias_sensitivity_summary.json`
- 每轮完整数据：各自运行目录 `results/` 与 `raw/`

## 复现

```powershell
$env:LAB_DATA_ROOT = "D:/Code/exp_agent_run/data"
# 采集（Y 固定 0.1，X 逐点覆盖）
tools/lab_client.py run --allow rf-phase-sensitivity --allow-param "Y_BIAS_V=0.1" --allow-param "X_BIAS_V=-0.05:0.05" --param "Y_BIAS_V=0.1" --param "X_BIAS_V=-0.05" rf-phase-sensitivity
# 离线分析（每轮）
agent_exp_env/Scripts/python.exe -c "from pathlib import Path; from lab_workflows.experiment_modules.rf_phase_sensitivity.analysis import analyze; analyze(Path(r'data/rf_phase_sensitivity/<run_dir>'))"
# 五点叠图
agent_exp_env/Scripts/python.exe scripts/rf_phase_sensitivity/20261201_y100_x_bias_phase_sensitivity/compare.py
```

## 上机记录

- 五点任务：`af6da376…`（X−50）、`b6437a0c…`（X−25）、`989eefb2…`（X0）、`782949c7…`（X+25）、`465fa2b2…`（X+50），
  全部 `completed`、安全收尾完成、Pump 恢复 ON。
- +100 mV（1201_230541）的 `analysis_state.json` 由离线补跑写入，`quality_passed = true`。
