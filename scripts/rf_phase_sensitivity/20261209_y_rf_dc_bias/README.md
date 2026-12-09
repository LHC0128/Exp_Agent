---
title: DHO900 CH4 测量 Y 射频场直流偏置
conclusion: 2026-12-09 整帧 STOP 复测 CH4 平均直流偏置 +54.385±0.011 mV（20 帧均值±标准误），峰峰值约 112.1 mV；CH3 仅作硬件同步触发，不读取其波形。
data:
  - rf_phase_sensitivity/_studies/20261209_y_rf_dc_bias_scope
---

# Y 射频场直流偏置测量

`measure_scope.py` 通过运行目录 GUI 代跑：DHO900 CH4 设为 DC 耦合、50 mV/div；CH3 仅由示波器硬件作上升沿同步触发，固定 1 V 电平，不读取 CH3 波形。流程为 STOP 确认 → SINGle 布防 → 等 CH3 自然触发 → STOP → 等待 1.5 s → 读 CH4；读取失败时重读同一冻结帧，仍失败则重新捕获。每帧用基波与二、三次谐波加常数项拟合 CH4，常数项作为平均直流偏置，同时记录均值、峰峰值与残差。脚本只改示波器设置，finally 恢复原设置，不改 MFLI、激光、温控或磁场输出。

最新结果：任务 `fa15bdd5283b4d329464bfd951f98d84`，触发后等待整帧 STOP 再读取，20 帧全部完成；DC=+54.385 mV，标准误 0.011 mV，帧间标准差 0.048 mV，平均峰峰值 112.1 mV。前一次提前 STOP 的读法得到 +54.365 mV，两者相差 0.020 mV。数据目录 `rf_phase_sensitivity/_studies/20261209_y_rf_dc_bias_scope/1209_093146/`。

```powershell
agent_exp_env/Scripts/python.exe -m tools.lab_client script-run scripts/rf_phase_sensitivity/20261209_y_rf_dc_bias/measure_scope.py --allow-script scripts/rf_phase_sensitivity/20261209_y_rf_dc_bias/measure_scope.py -- --frames 20
```
