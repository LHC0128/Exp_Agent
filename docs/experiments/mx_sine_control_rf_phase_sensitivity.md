---
title: Mx 正弦控制射频相位灵敏度
type: mx_sine_control_rf_phase_sensitivity
experiment_id: mx-sine-control-rf-phase-sensitivity
execution_mode: typed_workflow
scan_mode: point_by_point
defaults_file: params/experiments/mx-sine-control-rf-phase-sensitivity.yaml
mapping_keys:
  Z_magnetic_field:
    role: continuous_sine_control_field
  X_magnetic_field:
    role: fixed_x_bias
  Time_sequence_2:
    role: common_trigger
  Temp_Switch:
    role: temperature_gate
  lockin_demod0:
    role: mf_mod_carrier_and_demod4_readout
  main_magnetic_field:
    role: calibrated_main_field
  temperature:
    role: optional_tec_target_only
required_devices:
  - MFLI
  - GS200
  - DG4000/DG900
  - TEC103（可选设温）
learned_notes:
  - 本实验与标准 Mx、脉冲 Mx 共用 A01–A07 和 B01。对比时请先核对各自的主场电流、载波和控制场参数。
  - Z 通道由 DG4000/DG900 直驱（1200B 已拆除），始终写连续正弦控制场：频率恒等于 Y_RF_FREQ_HZ、偏置 0、相位 0、幅度以 Z_CTRL_SINE_VPP（Vpp）写入，峰值 ±Vpp/2 按 Z_magnetic_field 限值校验；A02 写入后回读波形、频率、幅度、偏置、输出与 Burst/调制状态。
  - 与标准 Mx 一样，Y 载波由 Y_magnetic_field 当前映射的端口输出，MFLI Signal Input 1 接探测器；索引 0 用基础正弦（DG 通道或 MFLI Signal Output 均可），索引 3 用 MF-MOD（只有带 MF-MOD 的 MFLI Signal Output）。
  - 固定带宽时不采 PM 帧，A05 仍为 A06 切换宽带读出；实测 PM 频响仅支持索引 3。
  - 三实验共用 z_chain_common 的载波、Z 链准备、XY 帧采集与相位分析实现；A05/A06 的频响归一化、√Lorentzian 回补与绘图样式一致，频率表相同，结果可直接对比。
  - 宽带解调（微秒级时间常数）会把 5 kHz 载波泄漏（及 10/15/20 kHz 谐波）作为读出链已知寄生项放过；A05 的正交回归与 A06 帧体检按同一规则扣除，不把它当作原子信号。
  - 基本参数默认固定主场 −0.028 mA；选择 calibrated 才按载波频率反算。固定主场与固定带宽是两项独立设置。
  - 正弦分支目前尚无独立实机样本；相图、频响与相位灵敏度的数值结论以标准 Mx、脉冲 Mx 的历史运行和后续正弦分支 A03–A06 实测为准，不把族内其他分支的数值当作本实验结论。
---

# Mx 正弦控制射频相位灵敏度

## 实验目的

回答三个问题：在 GS200 常量主场与 Z 通道连续正弦控制场同时存在的 Mx 构型下，射频相位图是否仍为圆、
各相位处的切线斜率是否等于半径；同一工作点用 theta 与用 y 两种算法求相位噪声谱在什么条件下一致
（θ 只作诊断）；原子对 MF-MOD 相干边带调相的基带频率响应 |H(f)| 是否如 √Lorentzian 线型滚降，
能否据此把宽带噪声折算成 µrad/√Hz 相位灵敏度谱。

本实验是 **Mx 射频相位灵敏度族**的正弦分支。族内三个实验的测量内容、阶段与产物完全一致，
唯一差别是 Z 通道的激励方式：标准 Mx 不写任何 Z 通道时变输出，脉冲 Mx 用 Z 双脉冲，
本实验在 Z 通道始终写连续正弦控制场（频率等于载波）。三者的历史、参数与结果可直接对照。

测量量是 **MFLI 同步 X/Y 直流相量**：整周改变射频输出相位得到相图，在 |cos φ| 最大的
工作点采集时间序列得到相位噪声；仅实测频响时，A05 在载波上叠加 2° 峰值相干边带调相、按频率表逐点采 XY 帧得到
|H(f)| = |Y_pk(f)| / phase_pk。A06 采无调制噪声，扣除泄漏后按实测或模型频响折算。
实验不校准器件本征噪声，只给出当前装置与读出链的等效输入相位噪声。

## 选择 MFLI 载波与读出路径

| `DEMOD_IDX` | 载波与读出 | `SKIP_FREQUENCY_RESPONSE` |
|---|---|---|
| `0`（基础版） | 普通正弦与 Demod 1 共用 Osc 1（解调器和振荡器索引均为 0），无需额外选件 | 只能为 `true`，固定带宽 |
| `3`（MF-MOD） | MF-MOD 载波，Demod 4 / Osc 4 读出，需要 `MF-MD` 和 `MF-MOD` | `true` 固定带宽，`false` 实测 PM 频响 |

无选件 MFLI 需显式设置 `DEMOD_IDX=0` 和 `SKIP_FREQUENCY_RESPONSE=true`。模型保留索引 `3` 以兼容原配置；仅跳过扫频不会自动切换载波路径。索引与能力不符时停止，不自动回退。

基础版在 LabOne 的 **Output Amplitudes → Phase** 扫描射频输出相位；**Internal Reference → Phase** 独立控制解调参考，旋转 X/Y 坐标，不能代替输出相位扫描。固定带宽指分析模型的 `DEFAULT_RESPONSE_FC_HZ`，不是锁相低通截止频率。A05 仍切换到 A06 所需的宽带读出。

无 `MF-MD` 的 MFLI 使用输出混频器索引 `1`（`sigouts/0/amplitudes/1`），这不是第二路采集。只从索引 `0` 读出 X/Y，无需 `lockin_demod1` 映射。带 `MF-MD` 的设备不能套用此混频器配置。

Y 接 DG 通道时只能用索引 `0`：载波由该 DG 通道写普通正弦，读出 Osc 1 写成同一频率并回读核对（DG 与 MFLI 共用 10 MHz 参考，固定相位差由每轮校相吸收）；相位扫描改写 DG 通道相位，MFLI 不写 `sigouts`。

## 构型与接线

- **`Y_magnetic_field` → Y 方向射频线圈**（端口按当前映射，由驱动层 `resolve_drive` 解析）：输出所选连续载波（载波幅度按峰值写入）。
  索引 `0` 声明 `sine`，DG 通道与 MFLI Signal Output 都能输出；索引 `3` 声明 `mfmod`，只有带 `MF-MOD` 的 MFLI Signal Output 能提供，
  基础版 MFLI 或 DG 通道上 A01 拒绝。Y 接 MFLI 时经串联大电阻进线圈；当前接法见 GUI「装置拓扑」页。
  **仅 MF-MOD 路径实测 A05 时打开 PM 上下边带**（2° 峰值、按频率表逐点）；
  其余阶段保持无调制，基础版全程不使用调制器。
- **MFLI Signal Input 1 ← 探测器**；按所选路径读出 X/Y。
  A02–A04 用窄带静态解调读出，
  A05/A06 切到微秒级时间常数的宽带解调，两档参数都写后回读。
- **GS200（`main_magnetic_field`，电流模式）供常量主场**；运行前状态快照，结束阶段恢复。主场仍在，
  本实验不是无主场扫描：扫的是 射频载波相位，仅实测频响时再扫基带调相频率。
- **Z 通道（`Z_magnetic_field`，DG4000/DG900 直驱、1200B 已拆除）始终写连续正弦控制场**：
  频率恒等于 `Y_RF_FREQ_HZ`、偏置 0、相位 0，幅度由 `Z_CTRL_SINE_VPP`（Vpp）给出，峰值 ±Vpp/2
  按 `Z_magnetic_field` 限值校验；A02 写入后回读波形、频率、幅度、偏置、输出与 Burst/调制状态，
  任一项不符即停止。A03–A06 期间该正弦控制场保持输出，不随相位扫描或频响扫频改写。
- **`Time_sequence_2` 提供 5 kHz 方波共同触发**（5 Vpp、2.5 V 偏置、50% 占空比，打开 SYNC），
  属于共享输出，安全收尾时保持。
- **`Temp_Switch` 是温控门控**：关 0 V DC + ON、开 5 V DC + ON，写入后回读；
  `SET_TEC_TARGET=false` 时不连接 TEC，`Temp_Switch` 门控仍执行；启用设温时只写一次目标值，不启停、不判稳。
  映射里没有 `temperature`（温控为外部，TEC 升级中）时启用设温在预检拒绝，运行记录温度块为 `mode: external`。
- 全部时钟设备按设备库同步 10 MHz 外部参考并严格回读；任一设备不符即停止，不自动更换时钟源。

## 参数

参数表以模型 schema 与[默认参数文件](../../params/experiments/mx-sine-control-rf-phase-sensitivity.yaml)为准，
此处只说明含义与约束（不复制当前默认值）：

| 键 | 含义 | 单位 | 约束 |
| --- | --- | --- | --- |
| `RUN_TAG` | 运行标签，进入运行目录名 | — | 非空、不含路径分隔符 |
| `Y_RF_FREQ_HZ` | 射频载波与 Z 正弦控制场频率 | Hz | 1–20 kHz，仅标定模式下决定 GS200 电流 |
| `MAIN_FIELD_MODE` | 主场模式 | — | `fixed` 固定电流；`calibrated` 按载波频率反算 |
| `MAIN_FIELD_CURRENT_MA` | 固定模式下的 GS200 目标电流 | mA | 保留符号，固定为 0 mA 时关闭 GS200 输出，受 `main_magnetic_field` 限值约束 |
| `Y_RF_VPP` | 载波幅度（写入峰值为其一半） | Vpp | 与偏置叠加后的包络须落在 Y 驱动全部限值键内（`Y_magnetic_field`；MFLI 另加 `<设备库ID>_signal_output_0`，±10 V） |
| `Y_BIAS_V` | 载波直流偏置（MFLI 为 `sigouts/0/offset`，DG 为通道偏置） | V | 同上 |
| `X_BIAS_V` | X 通道静态偏置 | V | 写后回读，未生效即停止 |
| `Z_CTRL_SINE_VPP` | Z 通道连续正弦控制场幅度（写入峰值为其一半） | Vpp | 0.001–20，峰值按 `Z_magnetic_field` 限值校验；频率固定等于 `Y_RF_FREQ_HZ`，偏置 0、相位 0 |
| `CAL_K_HZ_PER_MA` | 主磁场标定式斜率 K | Hz/mA | 正有限值 |
| `CAL_B_HZ` | 主磁场标定式截距 b | Hz | 与 K、频率一起决定反算电流 |
| `PHASE_GRID_STEP_DEG` | 整周相位网格步长（点数 = 360/步长） | ° | 5–60，且 360/步长取整、至少 6 点 |
| `POINT_DURATION_S` | 单点 / 细扫点 / 稳定等待读数的采集时长 | s | 0.05–1.0，且与 `DEMOD_RATE` 相乘不少于 256 样本 |
| `NOISE_SEGMENTS` | A06 无调制噪声分段数（独立温控窗口） | — | 1–60 |
| `NOISE_DURATION_S` | A06 单段噪声采集时长 | s | 1–60，且不小于 `WELCH_SEGMENT_S` |
| `WELCH_SEGMENT_S` | 离线 Welch 分段时长 | s | 1–10 |
| `DEMOD_IDX` | 选择载波路径及读出解调器 | — | 0：基础版，仅固定带宽；3：MF-MOD |
| `DEMOD_SIGNAL_RANGE` | MFLI 输入量程 | V | 0.001–3 |
| `DEMOD_ORDER` | 解调滤波阶数 | — | 1–8 |
| `DEMOD_TC` | A02–A04 窄带读出时间常数（决定分辨率带宽） | s | 1e-6–0.1 |
| `DEMOD_RATE` | A02–A04 所选解调器的连续流传输率 | Sa/s | 1000–20000 |
| `DEMOD_DYNAMIC_TC` | A05/A06 宽带读出时间常数 | s | 1e-6–0.1 |
| `DEMOD_DYNAMIC_RATE` | A05/A06 宽带连续流传输率 | Sa/s | 1000–60000，未跳过时不低于最高调相频率的 10 倍 |
| `PM_FREQUENCIES_HZ` | A05 调相频率表 | Hz | 2–40 点、严格递增、1–1000 Hz |
| `PM_TONE_DURATION_S` | A05 单频率点的 XY 采集时长 | s | 0.5–12，未跳过时须覆盖最低频点至少 10 个周期 |
| `SKIP_FREQUENCY_RESPONSE` | 是否跳过 A05 基带频响测量 | — | `true`：固定带宽；`false`：仅索引 3 可用 |
| `DEFAULT_RESPONSE_FC_HZ` | 跳过时的 √Lorentzian 拐点 fc | Hz | 1–2000，有限正数；仅在跳过时校验 |
| `DYNAMIC_TEMP_SWITCH_ON_LAG_S` | A05/A06 宽带档每次恢复温控后的等待 | s | 0.1–30 |
| `SYSTEM_SETTLE_S` | 关温控后的系统稳定等待 | s | 0.1–4，且不小于 10 × 阶数 × 两档时间常数的较大值 |
| `TEMP_SWITCH_ON_LAG_S` | 每次恢复温控后的固定等待 | s | 0.1–30 |
| `SET_TEC_TARGET` / `TARGET_TEMPERATURE_C` | 是否下发 TEC 目标温度与目标值 | °C | 20–130，仅在本项启用时校验 |

界面按基础/高级分组；参数编辑归属与失效范围由 `stages.py` 的清单声明。改 `Z_CTRL_SINE_VPP`
与改载波、主磁场标定一样会重做整条采集链；改 A05/A06 的宽带与频响参数只影响这两段。

## 选择主磁场电流

在基本参数中用 `MAIN_FIELD_MODE` 选择目标电流的来源。它与 `SKIP_FREQUENCY_RESPONSE`（是否跳过频响测量）互不影响。

- `fixed`（新配置默认）：直接使用 `MAIN_FIELD_CURRENT_MA`，默认 −0.028 mA。调整载波频率不改变电流。
- `calibrated`：用 `(Y_RF_FREQ_HZ - CAL_B_HZ) / CAL_K_HZ_PER_MA` 计算电流，不叠加固定值。按下述标定值，5 kHz 对应约 +0.425674 mA。

新快照记录模式和本轮生效的电流。缺少模式字段的旧配置与历史快照按 `calibrated` 解释，不套用新的固定值。

两种模式都按 `params/safety_limits.yaml` 的 `main_magnetic_field` 校验目标电流（预检一次、写入前再一次），
写入后按 1% 容差回读电流与输出状态；回读不符即停止，不保留半开的主场。

以下标定和失谐结论仅适用于原标定条件，不能据此推断固定主场下的频响。11-27 主磁场线圈标定给出 K_f = 11089.0 ± 9.8 Hz/mA（R² = 0.999996）与 f0 = 219.7 Hz。
默认 b 取 279.7 Hz，即标定截距 + 60 Hz（Larmor 比载波低 60 Hz）：零失谐处 A05 基带频响是双极点形状，
√Lorentzian 拟合 chi²_red ≈ 80；−60 Hz 处才拟合成单极点（chi²_red ≈ 0.58、fc ≈ 55 Hz），
|H| 的 √Lorentzian 归一化与全频段回补才成立。换样品或换映射后如重新标定，改 K、b 两个键即可，无需改代码。

## 近零场切向标定

`TANGENT_MODE=true` 仅用于基础版（`DEMOD_IDX=0`）固定带宽测量。默认关闭，旧记录仍按原算法分析。以下原有圆形选点和半径换算仅用于非切向模式。

切向模式按整周 XY 周期中心差分的模定位，在同一次连续输出内围绕候选点细扫 ±15°（0.5° 步进）。以完整 ±2° 窗口分别拟合 X、Y 对射频相位（弧度）的斜率，取合成斜率最大的内部点。切回此点后采集 XY 噪声，边界峰不作为有效标定。

令斜率向量为 $K=(K_x,K_y)$，直接测得的等效相位序列按 $\delta\varphi=(K_x\delta X+K_y\delta Y)/(K_x^2+K_y^2)$ 计算。对各段功率谱取平均后开方。固定带宽模型的输入端折算另列，不能将预设截止频率视为实测带宽。

## 采集流程（A01–A07）

- **A01 参数、映射与安全预检**：不连接硬件。校验参数字段、映射设备类型、MFLI 选件、
  载波包络（含偏置与实测 A05 时的 2° 峰值边带）、X 偏置、共同触发电平、温控电平、所选模式的主场电流、
  Z 正弦控制场的 0 V 与 ±Vpp/2 峰值，以及所选解调器与频响模式的兼容性。
  驱动能力：`Z_magnetic_field` {dc, sine}、`X_magnetic_field` {dc}、`Y_magnetic_field` {sine}（`DEMOD_IDX=3` 另需 `mfmod`，即带 `MF-MOD` 的 MFLI Signal Output），Y 的限值按驱动的全部限值键（映射键，MFLI 另加端口键）校验；基础版载波在 Y 接 DG 通道或 MFLI 信号输出时都可运行。
- **A02 连接设备、时钟、主场与载波准备**：连接信号源、MFLI、GS200、可选 TEC；同步 10 MHz 并回读；
  温控 ON 并回读；写 X 偏置并回读；配置共同触发方波与 SYNC 并回读；**在 Z 通道写连续正弦控制场**
  （频率 = 载波、偏置 0、相位 0、幅度 `Z_CTRL_SINE_VPP`）并逐项回读；配置所选解调器静态读出
  （量程、振荡器、时间常数、传输率、相位 0°）；启动所选无调制载波并回读；
  最后按所选主场模式设 GS200 并回读。顺序保证：载波与读出先就绪，主场最后建立。
- **A03 整周相位扫描与圆拟合**：先等原子响应稳定（相邻两次直流相量差不超过 0.1 mV，超时带读数继续并记录），
  在首相位采一段**丢弃做预热**；再按整周网格逐点改写载波相移并采 XY；**末尾回采首点**给出整圈漂移；
  用代数最小二乘圆拟合给出圆心、半径与残差，并算逐段切线斜率 |dS/dphi| 与 |dY/dphi|。
- **A04 工作点选择与细扫**：按圆模型取 |dY/dphi| = R|cos φ| 最大的相图点作细扫中心，
  在该点 ±5°、步长 1° 细扫；用各点**实测相位角**线性回归 dY/dphi，与 R|cos φ| 互校后把载波停在
  最接近切向的点上，作为最终工作点。
- **A05 基带频率响应（固定带宽或 MF-MOD 实测）**：把载波停在 A04 选出并已对齐相位的工作点，切宽带解调并回读。
  `SKIP_FREQUENCY_RESPONSE` 为假时打开 MF-MOD 上/下边带（2° 峰值调相）后按 `PM_FREQUENCIES_HZ`
  逐点改调相频率，每点采 `PM_TONE_DURATION_S` 的 XY 帧，记录指令相位、调相深度与调制频率；
  |H(f)| = |Y_pk(f)| / phase_pk，逐点用共享正交回归分离音调、50–250 Hz 工频与 5 kHz 载波泄漏。
  `SKIP_FREQUENCY_RESPONSE` 为真时**不开边带、不扫频、不出 PM 帧**，但仍把所选解调器 切到宽带档
  （A06 噪声要用），并记录 `transfer_skip`（`requested`、`skipped`、`fc_hz`、`reason`）与 `transfer_lockin`；
  分析改用固定带宽的默认频响模型（见「离线分析」）。
- **A06 无调制噪声**：确认载波无调制（仅 MF-MOD 路径操作边带），保持宽带解调，按 `NOISE_SEGMENTS` ×
  `NOISE_DURATION_S` 分段采集；A05 已跳过时不再要求 PM 频响记录，直接沿用同一宽带档采集。每段独立
  进出温控窗口，恢复温控并等待 `DYNAMIC_TEMP_SWITCH_ON_LAG_S` 后才写盘；分析时用 A05 的 |H(f)|
  （或跳过时的默认 √Lorentzian）与 √Lorentzian 回补折算 µrad/√Hz。本轮收尾成功才封存。
- **A07 安全结束会话**：**先停 Z 正弦控制场并回读**，再停用所选载波（仅 MF-MOD 路径关闭边带与调制），然后由 Y 驱动
  `safe_off()` 关闭输出、归零并回读，Z/X 通道归零回读、温控恢复 5 V DC + ON、GS200 恢复运行前状态、停解调传输并断开设备；
  共同触发保持。取消、异常与正常结束走同一套收尾，收尾失败不记为安全完成，也不覆盖原始采集错误。

## 帧体检（硬性）

每帧写盘前计算直流幅度与 100 Hz 以上最强单音（阈值是模块级参数化常量）：

- 单音幅度超过直流的 20% → 该帧不是滤波后的解调直流，抛错且**不写盘**；
- 标准差超过直流的 5 倍 → 该帧被宽带分量主导，抛错且不写盘；
- 直流幅度低于 0.5 mV → 抛错。

只查 100 Hz 以上单音：低频涨落就是待测噪声本身，不能当单音剔除。同一判据在离线分析里对全部帧复检。
A05/A06 的宽带帧额外跳过 5 kHz 载波泄漏的谐波频点（5/10/15/20 kHz）：宽带解调会把输入直流偏置混频到
载波频点，这些单音属于读出链已知寄生项、由分析的正交回归扣除，不作为“帧不是解调直流”的证据。

## 数据与产物

```text
data/mx_sine_control_rf_phase_sensitivity/<MMDD_HHMMSS_tag>/
  experiment_config.yaml      # 参数、映射与设备库快照、分步状态、Z 正弦/相位/工作点/频响/噪声记录
  raw/mx_sine_settle_NN.npz   # 稳定等待读数
  raw/mx_sine_warmup_00.npz   # 预热帧（保存但丢弃，不进相图点清单）
  raw/mx_sine_coarse_NN.npz   # 整周相图点
  raw/mx_sine_repeat_00.npz   # 回采首点
  raw/mx_sine_fine_NN.npz     # 工作点细扫点
  raw/mx_sine_pm_NN_xy.npz    # A05 基带频响点（含 frequency_hz、phase_pk_rad、modulation_hz）
  raw/mx_sine_noise_NN_xy.npz # A06 无调制噪声分段
  results/summary.json        # 圆拟合、逐段斜率、工作点、频响、相位灵敏度与结论句
  results/phase_diagram.png|.pdf
  results/noise_paths.png|.pdf
  results/phase_transfer.png|.pdf  # A05/A06 合并双纵轴图
  results/phase_noise.png|.pdf     # A06 相位灵敏度单面板
  results/*.chart.json       # 与同名静态图同源的 ECharts 历史交互数据
```

原始帧格式为 `raw_format_version = 1`：数组 `time_s`/`x_v`/`y_v`，元数据含 `rate_sa_s`、
`time_source = module_timestamp`、`lockin` 回读、帧标签与采集时的指令相位；A05 帧另带
`frequency_hz`、`phase_pk_rad`、`modulation_hz`。参数版本 `schema_version` 与原始格式版本相互独立；
本实验首个参数版本为 1，记录 `z_control`（mode、frequency_hz、vpp、回读）与 `calibration_formula`，
参数升级不改写历史原始文件。历史入口只接受本实验 ID、`data_type = mx_sine_control_rf_phase_sensitivity`
与受支持的参数版本，其他实验目录不进入本实验历史。

## 离线分析

`python -m` 入口读本轮 `experiment_config.yaml`（拒绝仍在写入的目录）与全部原始帧，逐帧复检后：

- 圆拟合：圆心、半径、残差 rms 与最大残差；
- 逐段切线斜率：相邻相量按实测相位角差分，弦长按 `2R sin(dphi/2)` 反解；同时给出段中心角、
  段步长、`accepted` 标记（偏离中位步长超过容差的段被排除）与散布；
- 工作点：细扫回归的局部斜率与圆模型 `R|cos φ|` 并列；噪声帧自身相位角给出噪声工作点；
- 三条相位噪声路径（诊断）：`theta = atan2(y-y0, x-x0)`、`y/K`、沿切向投影；宽带档先把 −5 kHz
  载波镜像按保留直流低通隔离再算 θ；输出 3–50 Hz 中位 ASD、theta/y 比值与工频单列，并给出
  θ 可用性判定（帧内相角散布 ≤ 0.25 rad 才判可用）；
- 上报口径：相位灵敏度固定取 y 走线，summary 写 `measurement_route = y_tangent_projection`，
  θ 只写 `theta_diagnostic`（可用性、散布、比值、隔离低通截止）；
- 基带频响：A05 各点用共享正交回归给出音调峰值 y_pk（clean 口径同时扣除 50–250 Hz 工频与 5 kHz
  载波泄漏谐波）、SNR 与标准差，|H(f)| = |Y_pk| / phase_pk；以零频截距 H0 归一化后拟合
  √Lorentzian H0 / sqrt(1 + (f/fc)²)，并给出 |H| 与圆拟合斜率 K0 的闭合比；
- 相位灵敏度：A06 各段独立 Welch PSD 按段数等权平均，用 A05 的 |H(f)| 在已测频点做对数插值、
  全频段按 √Lorentzian 回补，输出 µrad/√Hz 与 3–50 Hz 中位值；相邻硬合格频点不足时
  `referral_quality = advisory`，不阻止出图；
- 固定带宽口径（`SKIP_FREQUENCY_RESPONSE` 为真且没有 A05 频响记录时）：不拟合实测 |H(f)|，
  取 **H0 = K0**（工作点实测斜率）、**fc = `DEFAULT_RESPONSE_FC_HZ`**，用同一模型
  H(f) = H0 / sqrt(1 + (f/fc)²) 对全频段回补；**fc 是 √Lorentzian 的拐点（HWHM），不是 FWHM 线宽**。
  此时没有实测频点可插值，`h`/`phase` 为空、`band_ids` 为 0，`phase_referral.bands` 用一条
  `source = default_fc` 的合成记录说明回补覆盖范围；`k0_closure` 只标记“无实测最低频点闭合校验”，
  **跳过本身按正常完成处理**：`quality_passed`/`referral_quality` 不因跳过而降级，
  模型来源由 summary 顶层 `transfer_skipped = true`、`response_fc_hz = <fc>`、
  `response_model = default_fc_lorentzian`（实测拟合时为 `measured_lorentzian`）记录；
- 四张图：相图、三条噪声路径（含 θ 诊断）、A05/A06 合并双纵轴图（左相位灵敏度、右 |H|/H0）、
  A06 灵敏度单面板；每张图输出 PNG、PDF 与同名 `.chart.json`。A05 已跳过时 `phase_transfer.png`
  仍出图，但右轴不画 PM 实测点，只画默认 √Lorentzian 归一化响应并标注 `default fc = <fc> Hz`，
  左轴只画 A06 灵敏度；
- 两条结论句：相图是否圆、切线斜率是否等于半径；相位灵敏度口径与 θ 诊断是否可用。

图中文字用英文；频响与灵敏度图由 `z_chain_common.spectrum_plot` 绘制，与标准 Mx、脉冲 Mx
实验同一线型、坐标与图例口径，三个实验的结果可以直接对比；相图与噪声路径图仍复用
`lab_workflows.plotting` 的 paper 配置。

## 族内对比与已知结论

- **三实验族**：标准 Mx、脉冲 Mx 与本实验共用 A01–A07、B01、参数表（除 Z 通道激励参数）与数据产物。
  标准 Mx 的 11-27 两轮实测给出圆拟合 R = 16.424 mV、残差 rms 0.033 mV、逐段切线斜率中位
  16.422 mV/rad（与 R 之比 1.000），验证了共用测量链；脉冲 Mx 的强驱动工作点验证了 Z 脉冲链路径。
  这些数值属于对应分支，**正弦分支尚未上机**，本实验的数值结论待 A03–A06 实测后按同一口径生成。
- **Z 通道的角色**：本实验的 Z 连续正弦控制场与载波同频、偏置 0、相位 0，属于受控的同步激励；
  它不是 Z 脉冲链，也不改变载波相位扫描、工作点细扫或读出带宽切换的时序。A02 写入后逐项回读，
  A07 先停该控制场再停载波，避免断开后残留输出。
- **|dY/dphi| 不是斜率**：它等于 R|cos φ|，只在 φ = 0°/180° 处取到 R；报告斜率只用 |dS/dphi|。
- **theta 与 y 等价只在窄带档成立**：窄带静态档（TC 1 ms、5 kSa/s）下两条路径 3–50 Hz 中位比
  1.0009；宽带档（TC 1 µs）下 −5 kHz 载波镜像是半径的 49 倍，atan2 被拖成整周缠绕，比值掉到
  0.0022，按保留直流低通隔离镜像后恢复到 1.0012。因此测量口径固定为 y 走线（只依赖
  K = R|cos φ|，不依赖圆心估计的偏置），θ 只作诊断。
- **待查**：正弦分支的 Z 连续正弦控制场对相图圆度、A05 频响与 A06 噪声谱的影响尚无实测；
  需在首轮 A03–A06 后用 summary 的 clean 与原始两种口径对比，并与标准/脉冲分支同参数运行结果逐项核对。

## 安全收尾与边界

- 输出量写入前按 `params/safety_limits.yaml` 校验（`main_magnetic_field`、Y 驱动的全部限值键（`Y_magnetic_field`，MFLI 另加 `<设备库ID>_signal_output_0`）、
  `X_magnetic_field`、`Z_magnetic_field`（正弦控制场 0 V 与 ±Vpp/2 峰值）、`Temp_Switch`、
  `Time_sequence_2`、可选 `temperature`）。
- 生命周期用 `try/finally`：取消、异常与正常结束都进入同一安全收尾，
  复用 `lab_workflows/steps/safety_shutdown.py` 的 `run_safety_shutdown` 与共享 `set_temperature_switch`；
  温控开关恢复失败不记为安全完成，也不覆盖原始采集错误。
- 收尾顺序固定：先停 Z 正弦控制场，再停用所选载波（仅 MF-MOD 路径关闭边带与调制），确保断开设备后没有残留
  射频或 Z 通道输出；宽带时间常数故意不恢复为窄带值（与标准/脉冲 Mx 一致），下次运行由 A02 重新写入。
- 本轮目录只写一次：重复运行会新建目录，不与旧帧拼接；A03–A06 必须来自同一轮参数快照。

## 运行与历史

运行页提供 `A01–A07` 七个节点与 `B01` 独立分析节点：参数在节点内按基础/高级编辑，顶部提供保存默认值、
预检与完整运行；共享参数同步编辑，改参数会按清单声明失效后继节点，草稿需显式重跑。
历史页只读已结束的运行目录，按 `experiment_config.yaml` 的参数快照与 `raw_format_version` 判定资格；
单次运行的真实参数以该目录的 `experiment_config.yaml` 为准。界面接线由 GUI 侧维护。

新完成的分析在历史页以 ECharts 展示四张交互图，可缩放、切换图例和读取频点；PNG/PDF 通过图表下载接口获取：
`GET /api/experiments/mx-sine-control-rf-phase-sensitivity/runs/{run_id}/charts/{chart_id}/export?format=png|pdf`。
交互配置从同一 Matplotlib Figure 的坐标轴与曲线提取，不重新计算实验量。旧运行没有 `.chart.json` 时继续显示原 PNG，
不批量补生成；用户主动重新分析后才会补齐交互数据与 PDF。
