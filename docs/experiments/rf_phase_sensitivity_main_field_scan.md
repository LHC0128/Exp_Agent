---
title: Mx 脉冲射频相位灵敏度：主磁场扫描
type: rf_phase_sensitivity_main_field_scan
experiment_id: rf-phase-sensitivity-main-field-scan
execution_mode: typed_workflow
scan_mode: list_of_points
defaults_file: params/experiments/rf-phase-sensitivity-main-field-scan.yaml
mapping_keys:
  Z_magnetic_field:
    role: fixed_z_double_pulse
  X_magnetic_field:
    role: fixed_x_bias
  Time_sequence_2:
    role: common_trigger_and_reference_clock
  Temp_Switch:
    role: temperature_gate
  lockin_r:
    role: mf_mod_y_rf_and_demod4_readout
  main_magnetic_field:
    role: scanned_main_field_and_held_working_point
  temperature:
    role: optional_tec_target_only
required_devices:
  - DG4000
  - MFLI
  - GS200
  - TEC103（可选设温）
learned_notes:
  - 本实验只增加扫描轴与最优点收尾，单点测量、参数含义与数据格式沿用 `rf-phase-sensitivity`；单点实验的行为不受影响。
  - 每点都在同一硬件会话里重做整周扫描与工作点选择，因此不同电流点的工作点与 K₀ 各自独立，不假设工作点在扫描中不变。
  - 默认轴取工作点附近的一小段、步长约 0.01 mA，用于分辨底噪随主场电流的变化趋势；实际取值以默认参数文件为准。
  - 底噪用全频段 √Lorentzian 回补的相位灵敏度谱统计，因此是含频响模型回补的口径，不是纯实测谱的最低价。
  - 单点实验的模型、分析与原始格式未被修改；只把 `park`/`prepare_measurement` 的主场处理与静态解调配置抽成带默认参数的公开入口，单点实验走原路径。
  - 逐点换电流用 `z_chain_common.prep.write_main_field_current`：只写入与回读、不重新快照，整轮运行前的 GS200 状态始终保留给收尾恢复；`configure_main_field` 内部也改由它写入，行为不变。
  - 前身是探索扫描 `scripts/rf_phase_sensitivity/20261207_z_field_scan/`（每点一次独立运行、点间重连）。该次实测共振很尖：最优 −0.028 mA 两侧各 0.01 mA，K₀ 就掉到约 1/3，定位最优点需要比粗扫更细的步长。
---

# Mx 脉冲射频相位灵敏度：主磁场扫描

在固定射频幅度与 X/Y 偏置下，逐点扫描 GS200 主磁场电流，在每个电流点测一次 Mx 脉冲射频相位灵敏度，找出相位灵敏度底噪最低的主磁场工作点。单点测量就是 [Mx 脉冲射频相位灵敏度](rf_phase_sensitivity.md) 的 A03–A06（整周相位响应扫描与工作点选择、局部 K₀ 标定、基带频率响应、无调制噪声），本实验把它扩展成按主磁场电流逐点重复，并在采集进程内给出每点底噪。结果描述当前装置在主场电流这一自由度上的相位噪声最优点，不声称是器件本征噪声。

接线、映射键与设备型号与单点实验完全相同：`Z_magnetic_field` 走 DG 通道高阻直驱的 Z 双脉冲（需 {arbitrary, infinite_burst}，只有 DG 具备），`X_magnetic_field` 提供 X 静态偏置，`Time_sequence_2` 提供共同触发与 10 MHz 参考，`Temp_Switch` 作温控门控，`lockin_r` 提供 MFLI 的 Demod 4 读出，`Y_magnetic_field` 按映射端口输出载波（MF-MOD 载波需映射到带 `MF-MOD` 的 MFLI Signal Output，基础版载波 DG 通道或 MFLI 均可；驱动能力声明与单点实验相同；当前接法见 GUI「装置拓扑」页），`main_magnetic_field` 由 GS200 电流源输出、是本实验的扫描轴，`temperature` 只写可选 TEC 目标温度。

## 接线与预检

- 接线、时钟与 MFLI 通道分配与单点实验一致：载波 Demod 1 / Osc 1、上下边带共用 Osc 3、原子读出固定 Demod 4 / Osc 4，共用 10 MHz 外部参考。
- A01 只解析映射与限值：逐条校验 `MAIN_FIELD_CURRENTS_MA` 的每条电流在 `main_magnetic_field` 安全限值内，并用列表首点做一次单点实验的全量预检（载波包络、Z 脉冲上限、估算峰值电流、电阻平均功耗、MFLI 通道与 DAQ 资格）。
- A02 连接全部设备并严格回读公共参考时钟；整轮只连一次，点与点之间不断开、不重连。

## 流程与收尾

| 节点 | 内容 |
| --- | --- |
| A01 参数、限值与映射预检 | 不连接仪器，逐条校验主场电流限值并做单点实验的全量预检。 |
| A02 连接设备并同步公共参考时钟 | 建立设备会话、核对真机 `MF-MD`/`MF-MOD` 选件并严格回读 10 MHz 时钟。 |
| A03 整轮硬件会话准备（主场首点） | 开温控、配置 Z 双脉冲/X 偏置/共同触发/Y 载波，并把 GS200 写到电流列表首点后回读；此后整轮不再重配激励。 |
| A04 主磁场逐点相位灵敏度测量 | 按 `MAIN_FIELD_CURRENTS_MA` 顺序逐点写电流 → 等待 → 单点实验 A03–A06 → 点内底噪；任一点失败即停止整轮。 |
| A05 底噪最优点选择 | 在分析完整、折算可用、底噪有限的点里取底噪最低的电流。 |
| A06 安全结束会话 | 无前置；Z/X/Y 驱动归零回读、温控恢复 5 V ON，有最优点时主场停在该电流，否则恢复运行前状态。 |
| B01 逐点重算相位灵敏度、底噪与最优点 | 离线读整轮目录，逐点重跑单点实验分析并汇总。 |

## 每点测量

每个电流点是一个独立的单点测量，顺序与单点实验完全相同：

1. 按 `main_magnetic_field` 限值把 GS200 写到该点电流并回读电流与输出状态（0 mA 也是扫描点：写 0 A 并保持输出 ON，不按单点实验的「0 表示关闭主场」处理）；按 `MAIN_FIELD_SETTLE_S` 固定等待。
2. 复位 MFLI Demod 4 的静态滤波与解调相位（上一点结束时停在 A05/A06 的高带宽设置）。
3. 整周相位响应扫描并选择工作点，把解调相位转到切线方向。
4. 在局部跨度内加密细扫，`(2.2.2)` 理论式拟合本点 K₀ 与 X 正交残留。
5. 默认固定带宽：该点跳过 A05 的 PM 扫频，按 `DEFAULT_RESPONSE_FC_HZ`（默认 130 Hz，fc/HWHM）的 √Lorentzian 回补；取消勾选 `SKIP_FREQUENCY_RESPONSE` 时才打开相干边带 PM，按 `PM_FREQUENCIES_HZ` 顺序实测基带频率响应。
6. 关闭边带保留连续载波，按 `NOISE_N_AVG × NOISE_DURATION_S` 分段独立进出温控窗口采集无调制噪声。
7. 该点的 `raw/` 已落盘后，在采集进程内重跑单点实验的离线分析，得到该点相位灵敏度谱（µrad/√Hz）与 K₀，并算底噪。

温控时序、取消检查点与故障时的数据抢救都由单点实验的共享步骤承担：每帧在关闭温控窗口内采集、恢复温控与等待之后才写盘，取消或异常时先恢复温控再抢救已读数据。某个电流点测量失败时，把失败原因写进整轮状态并停止扫描，已完成的点保留。

## 每点底噪与最优点

- 相位灵敏度谱取该点离线分析的**全频段 √Lorentzian 回补列** `phase_asd_lorentzian_urad_per_sqrt_hz`：基带频响只在 `PM_FREQUENCIES_HZ` 覆盖的频段内插值，1–1000 Hz 全段靠零频 √Lorentzian 模型回补，因此底噪是含模型回补的口径，不是纯实测谱。
- 底噪口径：把该谱在 1–1000 Hz 内按 1 Hz 一格合并（格内先对 ASD 平方取平均再开方），取数值最低的 100 个有限格（不足 100 格时取全部有限格），报它们的中位数与中位数标准误。标准误按 1.2533 × 1.4826 × MAD / √n 估计：谱本身随频率变化，用 MAD 只反映中位数附近的散布。口径与探索脚本 `scripts/_shared/rf_amplitude_scan_common.py` 的 `floor_median` 相同，正式实验与 12-07 探索扫描的底噪可以直接比较。
- 远离共振的失谐点 |H|≈0，√Lorentzian 回补列整列为 NaN，这类点不报底噪，只看 K₀。折算不可用或点级分析不完整时同样不报底噪，并在原因里写明。
- 最优点：`result_status == complete`、相位灵敏度折算可用且底噪为有限值的点里，底噪最低的那个电流。单点实验的 advisory 告警（音调信噪比、低频闭合等）照原样记录，不单独否决最优点。

## 数据目录

```text
data/rf_phase_sensitivity_main_field_scan/<MMDD_HHMMSS>_<RUN_TAG>/
  experiment_config.yaml          # 整轮参数快照、扫描轴、逐点汇总、最优点与主场结束状态
  raw/p00/                        # 一个电流点 = 一份单点实验形状的运行目录
    experiment_config.yaml
    raw/*.npz
    results/                      # 该点复用单点实验分析得到的图与表
  raw/p01/ …
  results/                        # 整轮汇总
```

`raw/pNN/` 与 `rf-phase-sensitivity` 的运行目录同形，因此点级原始帧、点级分析与历史读取都直接复用该实验的实现。整轮 `results/` 只放汇总产物，原始数据都在 `raw/` 下。

## 离线分析

`experiments/RfPhaseSensitivityMainFieldScan_plot.py`（B01）对整轮运行目录重算：逐点重跑单点实验分析、重算底噪与 K₀，选出最优点，并写出

- `results/phase_sensitivity_main_field_scan_summary.json`：扫描轴、逐点结果、最优点、底噪口径与告警；
- `results/point_noise_floor.csv`：逐点电流、底噪、标准误、K₀ 与原因；
- `results/main_field_noise_floor.png`：底噪（含标准误）与 K₀ 随主磁场电流的变化，图中文字用英文；同图成对写 `.pdf` 并写 `main_field_noise_floor.chart.json`（单面板双纵轴交互数据，`chart_id` 为去掉 `.png` 的文件名）供历史页交互查看。

整轮 `results/` 只有上述三个汇总产物及其成对 `.pdf` 与交互数据。旧运行没有交互数据时历史页继续显示原 PNG，不批量补生成；重新分析后才补齐。

分析只读已结束（completed/failed/cancelled）的目录；正在写入的目录拒绝读取。采集进程内与离线分析调用同一套点级分析与底噪函数，因此同目录两次计算给出一致结果。

## 参数与 GUI

参数键、单位与约束见参数模型和默认参数文件；单点实验的全部参数在本实验里含义不变，新增三个键：

| 键 | 含义 | 单位 | 约束 |
| --- | --- | --- | --- |
| `MAIN_FIELD_CURRENTS_MA` | 主磁场电流扫描轴 | mA | 1–64 个互不相同的有限值，逐条经 `main_magnetic_field` 限值校验 |
| `MAIN_FIELD_SETTLE_S` | 换点后的固定稳定等待 | s | 0–60 |
| `MAIN_FIELD_CURRENT_MA` | 兼容键，不参与扫描 | mA | 只读隐藏；点级参数快照里才等于该点电流 |

> 当前取值以 [默认参数文件](../../params/experiments/rf-phase-sensitivity-main-field-scan.yaml) 为准；单次运行的真实参数见它自己的 `experiment_config.yaml`。

单点实验的 `SKIP_FREQUENCY_RESPONSE` / `DEFAULT_RESPONSE_FC_HZ` 在本实验里按点生效，默认 `SKIP_FREQUENCY_RESPONSE=true`（固定带宽）：每个电流点仍照常做 A03/A04 与 A06，只跳过该点 A05 的 PM 扫频；跳过不降级该点质量结论，取消勾选才逐点实测频响。

运行页是交互流程图：扫描轴与 Y 射频/X/Y 偏置、TEC 目标在 A03 节点编辑，基带频率、噪声分段、局部跨度、Z 脉冲与解调滤波在 A04 节点编辑；改任一测量参数都会使 A03 之后的节点失效。分步会话结束时按最优点决定主场结束状态；「运行所选」只执行勾选节点，缺前置会列出并拒绝。历史 Tab 的填回只把参数快照填成草稿，不改变下一次实验参数。
