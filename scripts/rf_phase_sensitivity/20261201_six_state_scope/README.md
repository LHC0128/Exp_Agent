---
title: 六态示波器波形（已做 A03/A04 工作点校准）：CH1/CH2/CH3 时域与 5 kHz 幅度
conclusion: 六态示波器波形在真正的 A03/A04 校准后重采（carrier 命令相位 20.35°、解调 45.47°、K0=0.277 V/rad；上一轮 0° 是脚本漏执行校准的无效数据）。校准后 CH1 的 5 kHz 幅度：仅 Z 脉冲 30.4 mV、全开 11.1 mV、脉冲场下仅 RF 6.4 mV、常数 Z 场（0.3893 mA）下仅 RF 46.8 mV、常数 Z 关 RF 0.28 mV、关泵浦 0.4 mV。常数 Z+RF 仍大于全开，不是相位没校准造成的：常数 Z 态的静场（GS200 0.3893 mA）与脉冲态（-0.028 mA）不同，RF 响应差 7 倍；且脉冲态 5 kHz 响应被脉冲门控/干涉，幅度不能线性相加。要比较“脉冲 vs 常数控制”的固有幅度，需同静场 + 每态命令相位扫描。
data:
  - rf_phase_sensitivity/_studies/1201_135326_six_state_scope
---

# 六态示波器波形（DHO900，A03/A04 校准后）

## 回答的问题

六态（全开、仅 Y 射频、仅 Z 控制、关泵浦、GS200 常数 Z + 射频开/关）下，
平衡探测器读出（CH1）、控制场（CH2）与控制脉冲触发（CH3）的时域波形与 5 kHz 幅度相量；
尤其是“常数控制 + 射频”与“控制脉冲 + 射频”的幅度排序是否由工作相位未校准造成。

## 校准与采集口径

- 默认先跑 A03 整周相位响应 + A04 局部标定，把载波命令相位与解调相位调到最大切线，
  再切宽带 Demod 并开始六态采集（--no-calibrate 可跳过）。
- 示波器时基按 scope-acquisition skill：只设时基（20 / 200 / 20000 us/div）与深度 10000 点，
  采样率由仪器自动推出；实际时基/窗口/采样率逐帧记录（20 us/div 帧回读 40 us/div、内存窗口 320 us；
  200 us/div 帧 4 ms；20000 us/div 帧 200 ms）。
- 每状态每时基拍温控开、关各一帧；CH3 上升沿触发（5 kHz），关温控只覆盖采集瞬间。
- 本轮 36 个六态帧 × 3 通道；raw/ 里另有 A03/A04 的 59 帧，分析只取 study_config 记录的 36 帧。

## 本轮校准值

- 载波命令相位：20.35°（上一轮未校准时有 0°）
- 解调相位：45.47°
- K0：0.277 V/rad

## 校准后 CH1 的 5 kHz 幅度（200 us/div 帧，温控开）

| 状态 | 5 kHz 幅度 | 5 kHz 相位 | CH1 峰峰值（20 us 帧） |
| --- | --- | --- | --- |
| 全开（脉冲 Z + RF） | 11.1 mV | -19.0° | 63 mV |
| 仅 Z 脉冲（RF 关） | 30.4 mV | -17.6° | 74 mV |
| 脉冲场下仅 RF（Z 脉冲关） | 6.4 mV | 162.4° | 29 mV |
| 常数 Z(0.3893 mA) + RF | 46.8 mV | 170.7° | 111 mV |
| 常数 Z，RF 关 | 0.28 mV | — | 20–25 mV |
| 关泵浦 | 0.4 mV | — | 21 mV |

温控开/关的 5 kHz 幅度差：多数态 <5%，仅控制 +2.7%、关泵浦略小，温控不是主导。

## 判读

1. **排序不是相位未校准造成的**：校准后常数 Z+RF（46.8 mV）仍大于全开（11.1 mV）。
2. **主要混杂是静场**：常数 Z 态用 GS200 0.3893 mA，脉冲态用 -0.028 mA；同为“仅 RF”时
   两者相差 7 倍（6.4 vs 46.8 mV），说明 RF 响应强烈依赖静场（失谐）。
3. **脉冲态不能用线性相加理解**：仅脉冲 30.4 mV、仅 RF 6.4 mV（相位 162°，与脉冲响应近反相），
   但全开只有 11.1 mV，低于脉冲单独；5 kHz 响应被 9 us/200 us 脉冲门控与干涉，不是简单叠加。
4. 要比较“脉冲控制 vs 常数控制”的固有幅度，需要：同一静场 + 每态载波命令相位扫描
   （0–345°）取最大响应，或直接比较同静场下 RF 开/关的差。

## 产物

- 原始波形：`raw/<state>_<heater>_tb<us>us.npz`（另含 A03/A04 帧）
- 六态对照图：`results/scope_waveforms_<heater>_tb<us>us.png`
- 三通道 PSD：`results/scope_psd_<heater>.png`
- 统计：`results/scope_stats.csv`、`results/summary.json`；校准结果在 `study_config.yaml` 的
  `six_state_scope.calibration`。

## 复现

```powershell
$env:LAB_DATA_ROOT = "D:/Code/exp_agent_run/data"
agent_exp_env/Scripts/python.exe scripts/rf_phase_sensitivity/20261201_six_state_scope/capture.py --dry-run
agent_exp_env/Scripts/python.exe scripts/rf_phase_sensitivity/20261201_six_state_scope/capture.py --analyze data/rf_phase_sensitivity/_studies/1201_135326_six_state_scope
```

## 上机记录

- `1201_135326_six_state_scope`（任务 `851fc15588e3405f82ba4a93f0c2fd1f`，commit 3718734）：
  A03/A04 + 36 帧；`completion_status: completed`，安全收尾完成、Pump 恢复 ON、示波器设置恢复。
- 上一轮 `1201_093504_six_state_scope` 的 carrier 命令相位是 0°：当时脚本只有 --no-calibrate 开关、
  没有真正执行 A03/A04（配置里 calibration 为空），该轮“幅度排序”不作为结论。
