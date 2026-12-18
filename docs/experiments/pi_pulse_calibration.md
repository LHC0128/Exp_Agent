---
title: π 脉冲面积标定
type: Pi_Pulse_Calibration
experiment_id: pi-pulse-calibration
execution_mode: typed_workflow
scan_mode: point_by_point
defaults_file: params/experiments/pi-pulse-calibration.yaml
mapping_keys:
  Z_magnetic_field:
    role: direct_drive_source_and_sync
  coil_current_scope:
    role: sense_resistor_and_sync_trigger
required_devices:
  - DG4000
  - DHO900
learned_notes:
  - 内插只用实测 ∫I dt，不依赖线圈常数；`COIL_CONSTANT_HZ_PER_MA` 只用于预测宽度与事后对照。
  - 等效面积按「宽度 − 沿宽」计，升余弦沿吃掉一半沿面积；6.9 µs 宽度对应 5.9 µs 有效积分长度。
  - 脉冲帧垂直档位由峰值决定（经 1200B 时 190 mA 约 1 V/div、21 nT/码），基线量化已进入单发散布。
  - 2026-12-18 前后 Aigtek 1200B 永久拆除，Z 线圈改由 DG 高阻档直驱：峰值上限由开路电动势 ±10 V 与回路电阻定（72 Ω 回路约 139 mA）。
---

# π 脉冲面积标定（电学域）

固定脉冲峰值、逐个单脉冲宽度打 ±π 双脉冲，用采样电阻原始波形逐发积分出 θ，线性内插出 θ = π 的宽度，并与按线圈常数预测的宽度对比。本实验不连接原子、TEC 或 GS200，只判电学链路的脉冲面积。

## 目的

把「π 脉冲」从「按线圈常数名义算出来的宽度」变成「实测内插出来的宽度」。已有 Z 链路稳定性实验（经 1200B 时）证明：190 mA、5 µs 的脉冲串两小时稳定在 0.970π ± 0.0054π（漂移 0.005π/day），但绝对角度受 `COIL_CONSTANT_HZ_PER_MA` 的 ±5% 与正负支路 5% 差异限制。本实验给出在当前 K 下、与波形无关的宽度内插值，并给出有效平顶电流以便与峰值对照。

## 链路

与 Z 链路实验相同：DG 的 Z 通道（高阻档，无功放）→ 阻尼电阻 → 14 匝线圈 → 10 Ω 采样电阻 → 回信号源地。DHO900 的 `SCOPE_CURRENT_CHANNEL` 接采样电阻、`SCOPE_SYNC_CHANNEL` 接同步输出并作 NORMal 触发。

- 信号源写升余弦双脉冲：正脉冲宽 `W`、间隔半个周期后负脉冲宽 `W`，周期 `PULSE_PERIOD_US`。
- 峰值 `PULSE_PEAK_CURRENT_MA` 由 Vpp 与回路电阻换算：`vpp = 2·I·R_loop`，`R_loop` = 采样 + 阻尼 + 线圈 + `Z_DRIVE_SOURCE_IMPEDANCE_OHM`（DG 固定 50 Ω，默认合计 72 Ω）。高阻档写入幅度即开路电动势，叠加偏置后须在 ±10 V 内。
- 等效面积按 `W − PULSE_EDGE_US` 计（升余弦沿宽吃掉一半沿面积）。

## 阶段

- **A01** 参数、映射与安全限值预检（不连硬件）：`Z_magnetic_field` 按驱动能力 `dc`、`arbitrary` 核对映射端点（只有 DG 通道具备任意波，映射到锁相输出时拒绝）；`z_pulse_coil_current` 与 `Z_magnetic_field` 必须有有限上下界，峰值/偏置电平、电阻平均功耗全部在限内，DG 高阻档电平不超过 ±10 V。
- **A02** 连接信号源、DHO900，Z 经 `resolve_drive` 按映射解析出设备与通道（快照写 `drives.Z_magnetic_field`），停输出并配成高阻档，参考时钟严格回读。
- **A03** 扫宽度：每个宽度打 ±π 双脉冲，捕获 `SHOTS_PER_WIDTH` 次，每次存 `raw/scan_<width>_<shot>.npz`，逐发写 `raw/scan.csv`。实测电流越限或同步缺失即中止。
- **A04** 安全结束：Z 通道 DC 0 V、关同步与输出（切断线圈电流），再停示波器并断开两台设备。
- **B01** 离线分析：按宽度汇总 θ 的均值与标准误，对正负两支分别做加权线性拟合，求 θ = 目标角 的宽度，并由 ∫I dt 对宽度的斜率给出有效平顶电流；产出 `results/scan_summary.json` 与 `results/scan_fit.png`。

## 参数要点

| 键 | 含义 |
| --- | --- |
| `PULSE_WIDTHS_US` | 扫描宽度列表；至少两个点，围绕面积预测宽度取 ±6% |
| `SHOTS_PER_WIDTH` | 每个宽度的捕获次数（每次捕获 `CAPTURE_PERIODS` 个周期） |
| `PULSE_PEAK_CURRENT_MA` | 固定峰值；DG 直驱 72 Ω 回路开路电动势 ±10 V 对应约 139 mA |
| `Z_DRIVE_SOURCE_IMPEDANCE_OHM` | DG 源阻抗，计入回路电阻与 Vpp 换算 |
| `PULSE_EDGE_US` | 升余弦沿宽，默认 1 µs |
| `TARGET_ANGLE_PI` | 内插目标，默认 1.0（即 π） |
| `COIL_CONSTANT_HZ_PER_MA` | 仅用于预测宽度与结果对照，不参与实测 θ |

## 数据

- `raw/scan.csv`：`width_us, shot, sign, q_a_s, theta_pi, i_base_a, peak_a, elapsed_s`
- `raw/scan_<width>_<shot>.npz`：`time, sense_v, sync_v, meta`
- `results/scan_summary.json`：逐宽度汇总、两支的拟合斜率/截距/残差、`width_pi` 及其标准误、`effective_edge_us`、`flat_current_ma` 与 `flat_over_peak_ratio`
- `results/scan_fit.png`：θ 随宽度的散点与拟合，标出 π 水平线与预测宽度
- `results/scan_fit.chart.json`：有扫描数据时与 `scan_fit.png` 同名的 ECharts Schema v1 交互数据（`chart_id=scan_fit`、`static_name=scan_fit.png`），历史页用它交互查看与 PNG 同源的散点、拟合线、π 水平线与预测宽度；缺数据占位图没有数据轴，只写 PNG/PDF，不产该文件，重新分析会删除同名的过期 chart

## 判据与限制

- 电学判据：两支拟合的 `width_pi` 之差 < 1%（正负对称），残差 < 单发散布。`flat_current_ma` 与 `peak_current_ma` 之比只描述波形过冲，不是线圈常数，不能据此判断 K 的偏差；`width_pi` 本身也依赖 K，K 改变时按 1/K 缩放。
- 内插只覆盖扫描区间；`width_pi` 落在区间外时拟合是外推，须扩大扫描。
- 脉冲帧垂直档位由峰值决定，基线量化已进入单发散布；经 1200B 时 190 mA 取 1 V/div（约 21 nT/码），角度差小于约 0.003π 时无法分辨。
- 1200B 时代的运行仍按记录的参数快照读取；其功放设置只保留在原始 `experiment_config.yaml` 里，运行时 `predicted` 块记录当时的换算。
- 本实验只给电学域的 π 宽度；原子域验证另见 `theory_agent/simulate/pi_pulse_readout`（RF 解调相位读出）与后续实验。

## 待查

- 采样电阻/阻尼电阻的实际温漂对 Vpp→电流换算的影响未实测。
- DG 直驱回路电阻 72 Ω 是按元件标称值与 DG 50 Ω 源阻抗相加；需由线圈驱动链路电学特性实测确认。
- DG 直驱的上升沿与 1200B 不同，等效沿宽 `effective_edge_us` 需重测。
