---
title: Mx 射频幅度与相位灵敏度扫描
type: mx_rf_amplitude_sensitivity_scan
experiment_id: mx-rf-amplitude-sensitivity-scan
execution_mode: typed_workflow
scan_mode: point_by_point
defaults_file: params/experiments/mx-rf-amplitude-sensitivity-scan.yaml
---

# Mx 射频幅度与相位灵敏度扫描

实验标识：`mx-rf-amplitude-sensitivity-scan`。在实验中心选择本实验，先检查幅度清单、主场与测量顺序，再运行。参数来源：[实验参数](../../params/experiments/mx-rf-amplitude-sensitivity-scan.yaml)。

## 逐幅配对

选择 `MODE=paired` 时，同一幅度下依次测完标准 Mx 和正弦控制才进入下一幅度。气室、主场和读出共用，两个构型不是同时输出。`PAIR_ORDER=alternate` 在相邻幅度交换先后次序，亦可固定标准或正弦优先。`standard`、`sine` 单构型模式只采所选构型。

例：自定义 `AMPLITUDES_VPP=[0.1,0.5]`、配对交替、单轮时，顺序为 100 mVpp 标准 → 100 mVpp 正弦 → 500 mVpp 正弦 → 500 mVpp 标准。列表单位为 Vpp，不是 mVpp。`SCAN_TYPE` 也可选择线性、对数或快速扫描；线性和对数使用起止幅度和点数，重复轮数由 `REPEATS` 控制。

## 接线与切换

- 基础版 MFLI Out1 驱动 Y 射频，In1 读探测器。固定解调参考，改变射频指令相位。`Y_RF_FREQ_HZ` 是共同频率，X、Y 直流偏置对两个构型共用。
- 标准 Mx：关闭并核对 Z 时变输出，GS200 按 `(Y_RF_FREQ_HZ − CAL_B_HZ) / CAL_K_HZ_PER_MA` 反算电流（mA）。
- 正弦控制：GS200 使用 `SINE_CURRENT_MA`，Z 由 DG4000/DG900 直驱同频连续正弦，幅度为 `Z_CTRL_SINE_VPP`。不使用 π 脉冲或调相边带。

## 单点采集与分析

整周按 15° 定位，起始细扫 ±15°、步进 0.5°。标准构型固定中心拟合 ±2°，圆拟合半径另列。正弦构型遇边界沿相应方向补 20 点，最多四次。比较同一中心九点与内五点的复斜率，差值相对九点斜率模、拟合残差相对半窗线性响应均须不超过 3%。未通过则围绕峰顶步长减半，重采 25 点，最小步长 0.0625°，最小拟合半窗 0.25°。仍不收敛或无法包围峰值则不采噪声。噪声均值的等效相位偏移不得超出实际半窗。历史固定窗口记录按原方法复算。

噪声在实际工作点分段采集。取 $K=K_x+iK_y$，相位序列按 $\mathrm{Re}[(\delta X+i\delta Y)/K]$ 折算。先平均各段功率谱再开方。静态折算谱与乘以 $\sqrt{1+(f/f_c)^2}$ 的模型回补谱分开，`STANDARD_FC_HZ` 与 `SINE_FC_HZ` 是两种构型各自指定的截止频率，并非本次扫频实测。

底噪取 1–1000 Hz 内最低 100 个 1 Hz 频箱的中位数，不等同于指定频带的中位数。正弦反比参考线固定指数 −1，在 `FIT_MIN_VPP` 至 `FIT_MAX_VPP` 内以对数残差确定截距，区间外仅作外推。配对比较只使用同一幅度、同一轮次下的有效成对结果。

## 安全与记录

预检检查整份计划，切换前核对输出状态。普通气室按帧控制温控开关，恢复温控后写盘。异常或取消时停止后续工作点，关闭射频与控制场、恢复主场及温控并记录收尾结果。检查收尾记录后再安排下一次运行。未完成的细扫不得与另一轮的噪声帧拼接。

## 流程和续测

A01 预检整份计划 → A02 核验续测来源、连接与同步 → A03 按计划逐点采集和校验 → A04 安全结束。B01 离线复核原始帧并汇总成对结果。

标准 Mx 的理想圆在各相位的切向斜率相等，局部拟合取粗扫候选中心，避免在噪声上选最大值；正弦构型在完整窗口内找最大斜率，候选边界峰不用于噪声标定。

仅对已安全收尾的失败或取消记录使用 `RESUME_RUN_DIR`，填写本实验原运行目录名，不填绝对路径。除运行标签及续测目录外保持参数一致。续测复核完整工作点并写入新目录，不修改原记录。

## 结果

`points.csv` 逐点列出切向斜率、标准圆半径、底噪和频段中位数；`gains.csv` 只比较已配对的数据。`comparison.png` 为灵敏度与斜率双图，`voltage.png` 为未回补电压噪声，`spectra.png` 为分构型频谱。`summary.json` 标识已完成点数和是否为部分结果。
