---
title: Mx 脉冲射频相位灵敏度
type: rf_phase_sensitivity
experiment_id: rf-phase-sensitivity
execution_mode: typed_workflow
scan_mode: point_by_point
defaults_file: params/experiments/rf-phase-sensitivity.yaml
mapping_keys:
  Z_magnetic_field:
    role: fixed_z_double_pulse
  X_magnetic_field:
    role: fixed_x_bias
  Time_sequence_2:
    role: common_trigger_and_reference_clock
  Temp_Switch:
    role: temperature_gate
  lockin_demod0:
    role: mf_mod_y_rf_and_demod4_readout
  main_magnetic_field:
    role: main_field_restored_on_exit
  temperature:
    role: optional_tec_target_only
required_devices:
  - DG4000
  - MFLI
  - GS200
  - TEC103（可选设温）
learned_notes:
  - 11-27 实机：新工作点（Z 9.0 µs、主磁场 −0.028 mA、无放大器/无拖尾）下 0.05/0.15/0.5 Vpp 三档都可测；默认取 0.5 Vpp（强驱动工作点，K₀≈1.39 V/rad、clean SNR 583–667、3–50 Hz 相位噪声中位 78.4 µrad/√Hz；0.15 Vpp 线性参考 219.8、0.05 Vpp 602.4）。0.5 Vpp 下原子响应已饱和，K₀ 为陡边斜率，不当作线性响应。
  - Aigtek 1200B 已永久拆除，DG4000 高阻档直驱 Z：Z_PULSE_VPP 上限 20 Vpp，线圈峰值电流按已知回路电阻估算约 138.9 mA，不是直接测量值。
  - DEMOD0_IDX 选择载波与读出路径：0 为基础正弦与单解调固定带宽，3 为 MF-MOD 与 Demod 4。历史数据按原快照读取。
  - MF-MOD 上下两个边带在真机上共用同一个振荡器（Osc 3，索引 2）：写 (1, 2) 后回读恒为 (2, 2)，A05 调频只改这一路；因此模型常量取 (2, 2)，不再假设两路边带独立。
  - 参数快照 schema_version = 4 起新增 Z_PULSE_VPP 与 Z_DRIVE_SOURCE_IMPEDANCE_OHM；1/2/3 旧快照按默认值补齐后继续可读。
  - 拖尾补偿默认关闭；DG 直驱只发原升余弦 ±π 双脉冲，A03–A06 共用同一轮参数快照。
  - 参数快照 schema_version = 5 起新增 `SKIP_FREQUENCY_RESPONSE` 与 `DEFAULT_RESPONSE_FC_HZ`：跳过 A05 为正常测量路径，不开 PM 边带、不采 PM 帧，B01 用 `fc = 130 Hz`、`H0 = K₀` 的默认 √Lorentzian 全频段回补，summary 标 `transfer_skipped` / `response_fc_hz` / `response_model`，`quality_passed` 不因跳过降级。
  - 历史 MF-MOD 路径 A05/A06 高带宽 Demod 4（TC = 1 µs）输出含约 0.5 V 的 5 kHz 载波泄漏（输入直流偏置经解调混频产生）及 10/15/20 kHz 谐波；B01 把它与 50–250 Hz 工频一并作为已知寄生项在 clean 回归中扣除，原始口径仍不含这些项。
  - 12-02：静态偏置默认改为 X_BIAS_V = 0、Y_BIAS_V = +0.105 V（二维扫描 X=−20…+20 mV、Y=+80…+120 mV 的结果：X=0、Y≈+100…+110 mV 为平坦最优，3–203 Hz 相位灵敏度约 7.1 µrad/√Hz、10–100 Hz 约 6.6；X 偏 ±20 mV 退化 40–100%，Y 方向是缓变的信号幅度效应）。
  - 12-09：1.5/2.0 Vpp 高包络扫描时，MFLI Out1 在总包络峰值 >0.9 V 固定使用 10 V 量程，避免 Y 偏置跨越 1 V/10 V 挡位；10 V 挡位偏置回读容差按 max(0.1 mV, 量程×20 µV/V) 放宽至 0.2 mV，覆盖仪器量化台阶。
  - 11-27 起默认基带频点扩到 `3–1000 Hz`（`3–203 Hz` 21 点 + `250–1000 Hz` 16 点，4 s/点约 2.5 min）；B01 两幅图 `x` 轴统一到 `log 1–1000 Hz`，其中 `phase_transfer.png` 为双纵轴单图、`phase_noise.png` 为相位灵敏度单面板。1127 三组（0.05/0.15/0.5 Vpp）频响只测到 203 Hz，`203–1000 Hz` 为 `√Lorentzian` 外推（虚线标 `model extrapolation`）；相位噪声由 A06 高带宽帧实测覆盖到 1000 Hz。
---

# Mx 脉冲射频相位灵敏度

在固定 **Y 向 5 kHz** 连续射频（幅度 `Y_RF_VPP` 可调，默认 `0.5 Vpp`；强驱动工作点，原子响应进入饱和区）和 DG 直驱 Z 双脉冲链条件下，全程仅通过 **MFLI 锁相放大器**测量原子读出对 Y 线圈驱动相位的静态斜率、基带幅频响应（仅实测模式）与输入等效相位灵敏度谱。结果描述当前装置、驱动与读出链的等效输入噪声，不声称是器件本征相位噪声。

Y 向载波、相位调节及 `Y_BIAS_V` 偏置由物理量 `Y_magnetic_field` 当前映射的驱动端口提供（驱动层 `resolve_drive` 解析，实验不直接选仪器）：现场接线为 **MFLI Signal Output 1**；基础版载波（`DEMOD0_IDX=0`）也可由 DG 通道输出，MF-MOD 载波只能由带 `MF-MOD` 的 MFLI 信号输出给出。不使用示波器。本实验的 ID、参数、数据目录和历史与[射频相位响应](rf_phase_response.md)独立。每轮自行找工作点并标定，不从旧实验读入斜率、工作点或幅度扫描线宽。

## 选择 MFLI 载波与读出路径

| `DEMOD0_IDX` | 载波与读出 | `SKIP_FREQUENCY_RESPONSE` |
|---|---|---|
| `0`（基础版） | 普通正弦与 Demod 1 共用 Osc 1（解调器和振荡器索引均为 0），无需额外选件 | 只能为 `true`，固定带宽 |
| `3`（MF-MOD） | MF-MOD 载波，Demod 4 / Osc 4 读出，需要 `MF-MD` 和 `MF-MOD` | `true` 固定带宽，`false` 实测 PM 频响 |

无选件 MFLI 需显式设置 `DEMOD0_IDX=0` 和 `SKIP_FREQUENCY_RESPONSE=true`。模型保留索引 `3` 以兼容原配置；仅跳过扫频不会自动切换载波路径。索引与能力不符时停止，不自动回退。

基础版在 LabOne 的 **Output Amplitudes → Phase** 扫描射频输出相位；**Internal Reference → Phase** 独立控制解调参考，旋转 X/Y 坐标，不能代替输出相位扫描。固定带宽指分析模型的 `DEFAULT_RESPONSE_FC_HZ`，不是锁相低通截止频率。A05 仍切换到 A06 所需的宽带读出。

无 `MF-MD` 的 MFLI 使用输出混频器索引 `1`（`sigouts/0/amplitudes/1`），这不是第二路采集。只从索引 `0` 读出 X/Y，无需 `lockin_demod1` 映射。带 `MF-MD` 的设备不能套用此混频器配置。

Y 接 DG 通道时基础版载波由 DG 写正弦，读出 `Osc 1` 写同一载波频率并回读核对（DG 与 MFLI 共用 10 MHz 参考，固定相位差由每轮相位标定吸收）；相位扫描改写 DG 通道相位，MFLI 不写任何 `sigouts`。

## 接线与预检

- `Time_sequence_2` 主输出接入 `Z_magnetic_field` 外触发端；Z 链为 `Z_magnetic_field` → 阻尼电阻 → Z 线圈 → 采样电阻 → DG 返回端（1200B 已永久拆除），沿用既有外触发正负 π 双脉冲接法。DG4000 用高阻档直驱，写入的 `Z_PULSE_VPP` 是开路电动势，回路电阻计 `Z_DRIVE_SOURCE_IMPEDANCE_OHM`（50 Ω）、阻尼、线圈与采样；线圈峰值电流约 138.9 mA 是按已知回路电阻的估算值，不是直接测量值。拖尾补偿默认关闭。
- `Y_magnetic_field` 映射端口接 Y 方向射频线圈回路（接 MFLI 时为 **Signal Output 1 (`Out 1`)**，经串联大电阻；当前接法见 GUI「装置拓扑」页）；MFLI **Signal Input 1 (`Sig In 1`)** 接探测器，并与 DG 共用 **10 MHz 外部参考时钟**（`extclk = True`）。
- 仅索引 3 启用 `MOD 1`（`mods/0`）后 MFLI 硬件固定占用 `Demod 1–3`（分别对应载波与两个边带）；按 Demod n ↔ Osc n，载波参考 **`Osc 1`（`oscs/0`，5 kHz）**，上下边带共用 **`Osc 3`（`oscs/2`）** 并写入同一基带频率（真机写 `(1, 2)` 后回读恒为 `(2, 2)`），原子信号正交读出固定绑定在 **`Demod 4`（`DEMOD0_IDX = 3`）** 的 **`Osc 4`（`oscs/3`）** 参考上同时采 `sample.x` 和 `sample.y`。
- 驱动能力：`Z_magnetic_field` 需 `arbitrary` + `infinite_burst`，`X_magnetic_field` 需 `dc`，`Y_magnetic_field` 需 `sine`（索引 3 另需 `mfmod`）；Y 接 DG 时选索引 3 在 A01 拒绝并提示改接 MFLI 信号输出。驱动快照写入 `experiment_config.yaml` 的 `drives`。
- `X_magnetic_field` 提供 X 方向静态偏置，Y 方向直流偏置 `Y_BIAS_V` 叠加在 Y 载波的偏置上（MFLI 为 `sigouts/0/offset`）；主磁场由 `main_magnetic_field` 的 GS200 提供，设 0 表示关输出。A01 只解析映射和校验模型、Y 驱动的全部限值键（`Y_magnetic_field`，MFLI 端口另加 `<设备库ID>_signal_output_0`）与总包络（含调相边带与直流偏置）、`Z_PULSE_VPP`、按回路电阻估算的峰值电流、实际脉冲平均功耗、所选 MFLI 路径的能力及 DAQ 采样资格，不连接硬件；A02 连接真机后再严格核对实机能力（仅索引 3 要求 `MF-MD` 与 `MF-MOD`）及公共 10 MHz 外部时钟回读。缺少映射、限值、型号或所需能力时拒绝启动，不自动换通道。

## 流程与收尾

| 节点 | 内容 |
| --- | --- |
| A01 参数与映射预检 | 不连接仪器，核对当前参数、映射、驱动能力、Y 驱动全部限值键（`Y_magnetic_field`，MFLI 另加 `<设备库ID>_signal_output_0`）、`Z_PULSE_VPP` 上限与按回路电阻估算的电流/平均功耗。 |
| A02 连接设备并同步公共参考时钟 | 建立设备会话、核对所选路径的实机能力并写入、严格回读公共 10 MHz 时钟；DG 高阻档直驱 Z（不连接 1200B）。 |
| A03 整周相位响应扫描与工作点选择 | 开启所选 连续无调制载波整周调相，先三分量粗定再经多阶谐波细化工作点与切线角，将该切线转到所选解调器的 `sample.y` 正交分量。 |
| A04 局部 K₀ 标定 | 在工作点两侧以 MFLI 指令角加密细扫，扣除首尾中心线性漂移后按理论式 `(2.2.2)` 拟合所选解调器 Y 色散斜率 `K₀` 与正交残留 `slope_x`（V/rad），并将 A05/A06 载波相移更新到局部拐点中心。 |
| A05 基带频率响应 | 保持对齐相移，按 `DEMOD0_DYNAMIC_TC` / `DEMOD0_DYNAMIC_RATE` 切换宽带读出。固定带宽仅记录 `transfer_skip` / `transfer_lockin`，不采 PM 帧；仅索引 3 可实测 2° 峰值相干边带 PM 频响。 |
| A06 无调制噪声测量 | 保持 A05 的高带宽滤波不变，仅 MF-MOD 路径关闭边带。保留工作点 5 kHz 连续载波，用所选解调器按 `NOISE_N_AVG × NOISE_DURATION_S` 独立温控分段采集无调制 `noise_*_xy` 帧并回读载波状态；A05 已跳过时不再要求频响记录，直接沿用同一宽带档。 |
| A07 安全结束会话 | Y 驱动先关输出，再停用所选载波并归零幅度与偏置，Z/X 关闭归零并回读，停所选解调器传输，恢复温控与 GS200 原状态；无 1200B/示波器动作，共同触发保持运行。 |
| B01 相位频响与输入等效噪声分析 | 独立离线处理同一运行目录：绘制 A03 含 `X` 放大插图相图与式 `(2.2.2)` 波形、A04 左相图右理论色散响应；把 A05 的 `H₀` 归一化 `√Lorentzian` 频响（A05 已跳过时改用 `fc = DEFAULT_RESPONSE_FC_HZ`、`H0 = K₀` 的默认线型）与 A06 的折算相位灵敏度（`µrad/√Hz`，含全频段 `√Lorentzian` 回补）合并成一张双纵轴图（左轴相位灵敏度、右轴 `|H(f)|/H₀`），并另出一张相位灵敏度单面板图；两图 `x` 轴均为 `log 1–1000 Hz`，频响只实测到本轮最高频点，之外用 `√Lorentzian` 外推虚线并标 `model extrapolation`；参考质检仅作告警与 `advisory` 标注，只要存在 ≥2 个相邻硬合格频点就照常折算出图，不扣留。 |

A03–A06 是同一轮的四段原始记录，必须同一次会话、同一运行目录完成，不能只补后段或跨轮拼接；任一段失败、取消或参数变化后，只能整链 A03–A06 重跑并新建运行目录。

1. **整周相位响应扫描（A03）。** 预先一次选定覆盖直流偏置与调相包络的 MFLI 输出量程并固定 `Y_RF_VPP` 对应的峰值 `Vpk = Vpp / 2`（避免中途切换输出挡位产生静态相移；本实验在总包络峰值超过 0.9 V 时固定使用 10 V 挡，避免高幅度 Y 偏置扫描在 1 V/10 V 挡之间切换；偏置回读容差随量程取 `max(0.1 mV, 量程 × 20 µV/V)`，10 V 挡位为 0.2 mV，以覆盖仪器量化）；开启所选载波和 Y 输出（MFLI 为 `Out 1`；仅索引 3 使用 `MOD 1`，边带关闭），采用 A03/A04 窄带滤波参数（`DEMOD0_TC`、`DEMOD0_RATE`），扫描输出相位（`0–345°`）并用 `Z(φ) = sample.x + i·sample.y` 先以三分量模型寻找初始切线工作点，高次谐波显著且点数充裕时再在初定位 `±35°` 内以多阶傅里叶（最高 7 次谐波）细化工作点与切线方向，转动 **所选解调器** 参考相位使切线沿 `sample.y` 方向并回读确认（偏差不超过 `0.5°`）；离线成图按含微偏置 `v₀` 的理论色散式 `(2.2.2)` 拟合整周波形与相图。
2. **局部 K₀ 标定（A04）。** 保持所选解调器相位与 A03 静态滤波参数不变，仅调 MFLI 输出相位，以 A03 工作点为中心在 `±LOCAL_SPAN_DEG` 内加密细扫（每侧 16 档、含首尾中心点共 35 点，无示波器采集）。用首尾中心点估计线性时间漂移并扣除，对 Y 分量拟合对称理论色散式 `(2.2.2)` 提取零点中心斜率 `K₀`（`V/rad`）与拐点偏移量 `eq222_phi_offset_deg`（`slope_x` 仍线性回归），随即将载波相位更新至 `A03 工作点 + eq222_phi_offset_deg`（限幅在 `±LOCAL_SPAN_DEG` 内）供后续 A05/A06 使用，不再重转所选解调器相位。局部斜率信噪比或正交泄漏超参考线时记为告警但不中断采集。
3. **相干边带 PM 与幅频扫描（A05）。** 确认局部标定后，先将所选解调器切换至 `DEMOD0_DYNAMIC_TC` / `DEMOD0_DYNAMIC_RATE`（仅作用于 A05/A06、不改变对齐的 `phaseshift` 与 A03/A04 参数）并严格回读验证；保持 5 kHz 载波在 A04 更新后的工作点不断输出，仅在索引 3 且 `SKIP_FREQUENCY_RESPONSE=false` 时使能 `mods/0/sidebands/0,1/enable` 施加固定 **`2°` 峰值**（`0.03491 rad`）相干边带调制，直接按 `PM_FREQUENCIES_HZ` 顺序切换共用边带振荡器 `Osc 3`（索引 2）的基带频率，每个频点回读核对 MFLI `mods/0/index` 并经独立温控窗口采集所选解调器 XY 帧（恢复温控后等待 `DYNAMIC_TEMP_SWITCH_ON_LAG_S` 再进下一频点）。离线使用与数字正交解调等价的最小二乘单音投影（基频 sin/cos、常数、线性漂移、允许的二次谐波，以及与目标频点不碰撞的 50–250 Hz 工频基频及谐波）提取 `sample.y` 在调制频率处的峰值与标准误，并同时发布“不含工频、不含载波”的原始口径与联合扣除工频谐波与 5 kHz 载波泄漏后的 clean 口径；与目标音调或二次谐波相距不足容差（2 Hz 与帧长分辨率 2/T 取较大者）的工频谐波跳过并记入 `mains_collision`，不让共线项破坏拟合。宽带解调输出中的 5 kHz 载波泄漏（输入直流偏置经解调混频到载波频率，10/15/20 kHz 为其谐波）是读出链的已知寄生项，同样只作为回归干扰项纳入 clean 口径：仅取与目标音调/二次谐波不碰撞且低于 0.45 × 采样率的谐波，实际纳入项记入 `carrier_terms_hz`、碰撞与超限项记入 `carrier_skipped`。随后对实测 `|H(f)|` 直接拟合以 0 Hz 为中心的 `√Lorentzian` 线型 `H₀ / sqrt(1 + (f/fc)²)`（若非碰撞有效频点不少于 2 个则自动剔除 `50–250 Hz` 工频整倍频碰撞点；高带宽下不做软件滤波器反卷积）。`SKIP_FREQUENCY_RESPONSE` 为真（固定带宽）时不开启边带、不扫频、不出 `pm_*_xy` 帧，但仍把所选解调器切到宽带档供 A06 使用，并在 `experiment_config.yaml` 记录 `transfer_skip`（`requested` / `skipped` / `fc_hz` / `reason`）与 `transfer_lockin`；B01 改用默认线型（见「数据及读图」）。
4. **分段无调制基线（A06）。** 沿用 A05 高带宽解调设置，仅索引 3 关闭 `mods/0/sidebands/0,1`，保留工作点 5 kHz 连续载波，按 `NOISE_N_AVG` 段分别独立进出 `Temp_Switch` 窗口用 MFLI 所选解调器各采集 `NOISE_DURATION_S` 连续 XY 记录；每段恢复温控后写入磁盘（多段存为 `noise_seg_00_xy.npz`…，单段兼容存为 `noise_xy.npz`）并等待 `DYNAMIC_TEMP_SWITCH_ON_LAG_S` 再进下一段，全程前后核对锁相与无调制载波回读，避免单次长时间关闭温控导致显著温漂。

**温控窗口。** 每条 MFLI 原子读数（含 A05 每频点及 A06 每个分段）均按「设置实际仪器条件 → 关闭 `Temp_Switch` → 系统稳定等待 → 连续采集到内存 → 打开 `Temp_Switch` → 恢复等待后保存」执行；关窗期间不写盘。A03/A04 静态点恢复等待由 `TEMP_SWITCH_ON_LAG_S` 控制，A05 频响与 A06 噪声分段的恢复等待由 `DYNAMIC_TEMP_SWITCH_ON_LAG_S` 控制。故障时先尝试恢复温控；仅当恢复失败时允许抢救已读数据并记录失败，不能继续测量。`SET_TEC_TARGET` 只授权实验写 `TARGET_TEMPERATURE_C`，不启停 TEC、不等待温度判稳，不记录未测的实际温度；`SET_TEC_TARGET=false` 时不连接 TEC，仍执行 `Temp_Switch` 门控。映射里没有 `temperature`（温控为外部，TEC 升级中）时启用设温在预检拒绝。

**安全收尾。** Z 和 X（DG4000 通道）各自先确认输出 OFF，再关闭调制和 Burst（Z 还关闭同步）、归零并在 DC 模式下复核（先切正弦写电平、再切回 DC 以规避 DG4162 在 DC 波形下忽略 OFFSET 写入的固件问题）；DG 直驱无 1200B 可关，功率级状态以 DG 输出 OFF 回读为准。Y 由驱动 `safe_off()` 收尾：接 MFLI 时先确认 `sigouts/0/on = 0` 后停用所选载波、清零幅度（仅索引 3 清理 MF-MOD 边带与调制输出），并将 `sigouts/0/offset` 归零，随后逐项回读全部节点记录进 `shutdown_readbacks`；接 DG 通道时关输出、归零并回读，同样记入 `shutdown_readbacks`。输出 OFF、偏置/幅值清零与模式状态是独立检查；只要任一回读不符或不可判定，本轮不能标作安全收尾完成。`Time_sequence_2` 保持运行；恢复 `Temp_Switch` 为 5 V DC、输出 ON，恢复 GS200 原状态并停用本轮所选解调器的数据传输。仪器开关与偏置回读不等价于外部钳位或电流测量；异常、取消或断开会话走同一恢复；收尾未确认须现场核查，不把取消、退出或断开通信当作恢复完成。

## 参数与操作

当前默认值以[独立默认参数文件](../../params/experiments/rf-phase-sensitivity.yaml)为准，运行时以该次的 `experiment_config.yaml` 为准。

参数按采集节点归属并可编辑：A03 本轮共用条件（射频、偏置、A03/A04 锁相、静态点时长与静态点温控等待），A04 局部外档角度，A05 高带宽锁相（`DEMOD0_DYNAMIC_TC`、`DEMOD0_DYNAMIC_RATE`）、`A05/A06` 温控恢复等待（`DYNAMIC_TEMP_SWITCH_ON_LAG_S`）、基带频点与音调时长，A06 单段噪声时长、分段数与 Welch 参数；A01 只有运行标签。修改某节点的参数会使该节点及其后继失效，本轮未安全结束前不允许应用参数。

| 参数 | 含义和约束 |
| --- | --- |
| `Y_RF_FREQ_HZ`、`DEMOD0_IDX` | 载波固定 5 kHz；索引 0 选择基础版固定带宽，索引 3 选择 MF-MOD。 |
| `Y_RF_VPP` | Y 方向 5 kHz 正弦峰峰值幅度（Vpp，基本参数可编辑），按峰值 `Vpk = Vpp / 2` 下发到所选载波，须满足 Y 驱动全部限值键（`Y_magnetic_field`；MFLI 另加 `<设备库ID>_signal_output_0`，且最大 10 V 量程）。默认取 `0.5 Vpp`（强驱动工作点；0.05/0.15 Vpp 为线性参考）。0.5 Vpp 下原子响应已饱和，K₀ 是陡边斜率，不当作线性响应。 |
| `DEMOD0_DYNAMIC_TC`、`DEMOD0_DYNAMIC_RATE` | 所选解调器在 A05/A06 使用的宽带时间常数（s）与采样传输率（Sa/s，低于 70 kSa/s 维持 DAQ 采集）；A05/A06 共用，实测频响时至少覆盖最高基带频点的 10 倍采样率。 |
| `PM_FREQUENCIES_HZ`、`PM_TONE_DURATION_S` | 仅实测频响时使用。严格递增的基带频点列表（`1–1000 Hz` 内 2–40 个频点）及每档 MFLI 采集时长（s），按列表顺序单次扫描；记录至少覆盖最低频率 10 个周期。默认 `3–1000 Hz` 共 37 点（`3–203 Hz` 每 10 Hz 共 21 点、`250–1000 Hz` 每 50 Hz 共 16 点，错开 50 Hz 工频），4 s/点约 2.5 min。`A05/A06` 采样率须不低于最高频点的 10 倍，1000 Hz 对应 10 kHz，低于 `DEMOD0_DYNAMIC_RATE = 50 kSa/s`。 |
| `SKIP_FREQUENCY_RESPONSE` | `true`：跳过 A05 的 PM 扫频，使用固定带宽模型，仍切换宽带档供 A06 使用；`false`：实测频响，仅索引 3 可用。 |
| `DEFAULT_RESPONSE_FC_HZ` | 跳过 A05 时默认 √Lorentzian 的拐点 `fc`（HWHM，不是 FWHM 线宽，默认 130 Hz）；只在跳过时按有限正数与 1–2000 Hz 校验。 |
| `STATIC_POINT_DURATION_S`、`LOCAL_SPAN_DEG` | 静态点采集时长及局部标定的对称外档指令角跨度（在 MFLI 载波相移上每侧等分 16 档，不含示波器）。 |
| `NOISE_DURATION_S`、`NOISE_N_AVG`、`WELCH_SEGMENT_S` | 单段无调制噪声采集时长（s）、独立温控窗口分段次数与 Welch 分段时长（s）；要求单段采集时长不小于 `WELCH_SEGMENT_S`，且各段合计 Welch 分段数不少于 2 段。 |
| `DEMOD0_SIGNAL_RANGE`、`DEMOD0_ORDER`、`DEMOD0_TC`、`DEMOD0_RATE` | 所选解调器输入量程、共用的滤波阶数，以及 A03/A04 静态相位扫描阶段使用的窄带时间常数与采样率（找工作点后不改对齐相移，仅到 A05 才切换带宽）。 |
| `SYSTEM_SETTLE_S`、`TEMP_SWITCH_ON_LAG_S`、`DYNAMIC_TEMP_SWITCH_ON_LAG_S` | 采集条件变化后的系统稳定等待（至少 10 × 解调滤波阶数 × 最大时间常数）、A03/A04 静态点恢复温控后的等待，以及 A05/A06 长窗口（频响单音与噪声分段）恢复温控后的固定等待。 |
| `Z_PULSE_VPP`、`Z_PULSE_WIDTH_US`、`Z_PULSE_EDGE_US`、`Z_TAIL_*`、`Z_DRIVE_SOURCE_IMPEDANCE_OHM`、`SENSE_RESISTOR_OHM`、`DAMPING_RESISTOR_OHM`、`COIL_RESISTANCE_OHM`、`RESISTOR_RATED_W` | DG 直驱 Z 的高阻档幅度（上限 20 Vpp）、单 π 脉冲宽度与升余弦沿宽、拖尾补偿（默认关闭）、回路源阻抗与电阻；同时按电压、按回路电阻估算的峰值电流与电阻平均功耗检验。 |
| `Z_PEAK_CURRENT_MA`、`AMPLIFIER_GAIN_DB`、`AMPLIFIER_INPUT_IMPEDANCE_OHM`、`AMPLIFIER_OUTPUT_IMPEDANCE_OHM` | 历史键：只在旧配置与历史快照里保留用于读数；DG 直驱时不写功放、不参与校验。 |
| `X_BIAS_V`、`Y_BIAS_V`、`MAIN_FIELD_CURRENT_MA` | 本轮 X 偏置（DG4000 `X_magnetic_field` DC 输出）、Y 偏置（叠加于 Y 载波偏置，MFLI 为 `sigouts/0/offset`）及主磁场设定；在界面按需覆盖并与该轮快照一并保存。 |

在实验中心打开 **Mx 脉冲射频相位灵敏度**（`/experiments/rf-phase-sensitivity`）。「运行」在节点内编辑参数与基础/高级布局；顶部提供保存参数与布局、派生预览、仅预检和预检并运行。分步时按前置逐段选择 A03/A04/A05/A06，不自动补选；同一轮内可逐段向前执行，但不能只补后段。应用参数草稿后需显式重跑受影响节点；本轮未安全结束前不能改参数，空闲时可结束会话，执行中通过任务取消等待安全恢复。分步等待仍占全局硬件锁，状态以当前会话和回读为准。「历史」可查看同实验快照、下载现有产物，或将参数填回运行草稿；填回不保存默认值或启动实验。历史重分析及 B01 均绑定指定目录，不改采集快照和下一次实验参数。

## 数据及读图

参考质检口径（仅作为告警与图例标记提示，不再阻止采数或扣留出图）：B01 对每个 A05 频点同时给出原始（不含工频、不含载波）的 `Y` 音调信噪比与联合扣除 `50–250 Hz` 工频谐波和 5 kHz 载波泄漏（含 10/15/20 kHz 谐波）后的 clean 信噪比，质检与告警按 clean 口径判定（参考门槛 5）；同时计算最低配置频点 `|H|/|K₀|`（参考范围 0.8–1.2）。结果在 `phase_transfer.csv`（`y_pk_se_v`/`y_snr` 为原始、`y_pk_se_clean_v`/`y_snr_clean` 为扣除后、`mains_collision`、`carrier_terms_hz`/`carrier_skipped`、`quality_passed`/`warnings`）、`phase_sensitivity_summary.json`（`quality_passed` 表示全部质检通过、`advisory_warnings`、`referral_available`/`referral_warnings`/`referral_quality`、`transfer_skipped`/`response_fc_hz`/`response_model`）与图例中如实区分，由实验者自行判读。**只要存在 ≥2 个相邻硬合格频点（与 `quality_passed` 无关），B01 就照常做对数插值并输出 `phase_asd_*` 列，`phase_noise.png` 与 `phase_transfer.png` 左轴都照常画出折算相位灵敏度**；质量不足时折算曲线改为灰色虚线并在图例/摘要标 `advisory`，不再出现整段扣留。旧版含示波器监视帧与首末锚点复测的历史归档目录继续兼容读图。真正阻止计算与插值的仅限于缺失 `XY` 帧、时间轴不均匀、锁相配置前后不匹配或换算增益非正/非有限等硬条件。

- 数据位于 `data/rf_phase_sensitivity/<运行目录>/`。`experiment_config.yaml` 记参数快照、设备与时钟回读、采集与告警记录；`raw/*.npz` 保存 `coarse_*.npz`、`local_*_xy.npz`、`pm_*_xy.npz`（仅 A05 未跳过时）与 `noise_seg_*_xy.npz`（或单段兼容 `noise_xy.npz`）锁相帧（`time_s/x_v/y_v`）。历史入口核对实验 ID、数据类型、参数与原始格式版本（`RAW_FORMAT_VERSION = 1`），兼容 `schema_version = 1`、`2`、`3`、`4` 与 `5` 的参数快照（4 起新增 `Z_PULSE_VPP` 与 `Z_DRIVE_SOURCE_IMPEDANCE_OHM`；5 起新增 `SKIP_FREQUENCY_RESPONSE` 与 `DEFAULT_RESPONSE_FC_HZ`，旧快照按默认值补齐），并继续兼容早期含 `scope` 帧、`DEMOD0_IDX = 0` 或单帧 `noise_xy` 的归档目录。
- 分析产物位于 `results/`，包含四幅结果图（均成对写 PNG/PDF）、其中 `phase_transfer` 与 `phase_noise` 另写 `<stem>.chart.json` 交互数据，以及三份数据表：
  - `phase_response.png`：**A03 整周相图**，按所选解调器对齐坐标系画出 `1:1` `(X, Y)` 相图（含 `X` 放大插图以展开平台堆叠点）、工作点与切线矢量，以及整周 `X(φ)` / 理论式 `(2.2.2) + v₀` 拟合 `Y(φ)` 波形；
  - `local_calibration.png`：**A04 局部相位响应图**，采用与 A03 一致的左相图右响应布局：左侧画 `1:1` 局部 `(X, Y)` 轨迹（及 `X` 放大插图），右侧同比例画工作点附近 `X`/`Y` 随 `Δφ` 的变化与理论式 `(2.2.2)` 色散拟合 `K₀`；
  - `phase_transfer.png` 与 `phase_transfer.csv`：**A05/A06 合并双纵轴图与频响表**。左轴为 A06 折算相位灵敏度 `ASD_φ(f)`（`µrad/√Hz`，实测相邻频点插值带与全频段 `√Lorentzian` 回补用不同线型），右轴为按零频截距 `H₀` 归一化的 A05 频响 `|H(f)| / H₀`；`x` 轴 `log 1–1000 Hz`，频响在实测最高频点以内画点与实线、之外用拟合的 `√Lorentzian` 模型画虚线并标 `model extrapolation`。表格同步保留 `normalized_gain = |H|/|K₀|` 与 `normalized_h0_gain = |H|/H₀`，并列出原始音调标准误/信噪比 `y_pk_se_v`/`y_snr`、联合扣除工频与 5 kHz 载波泄漏后的 `y_pk_se_clean_v`/`y_snr_clean`、记录共线跳过项的 `mains_collision` 与记录载波项纳入/跳过情况的 `carrier_terms_hz`/`carrier_skipped`；
  - `phase_noise.png`、`phase_noise.csv` 与 `phase_sensitivity_summary.json`：**A06 灵敏度谱、表格与摘要**，对 `sample.y` 各温控分段分别计算 Welch PSD 并按段数等权平均（不跨恢复温控间隔拼接波形），**`phase_noise.png` 只画折算相位噪声 ASD 单面板（`µrad/√Hz`，`x` 轴 `log 1–1000 Hz`）**，同时给出实测相邻频点插值带与按拟合 `√Lorentzian` 传递函数回补的全频段灵敏度谱；`phase_noise.csv` 仍保留探测器电压噪声 `detector_y_*` 列、`rad/√Hz`、`°/√Hz`、`µrad/√Hz` 折算列以及全频段回补列。折算可用但质检不足时单面板照常绘制，折算曲线用灰色虚线并在图例/注释标 `advisory: tone SNR below threshold`，摘要 `referral_available=True`、`referral_quality=advisory` 并列出 `referral_warnings`。

- **跳过 A05 时的默认频响模型**（`SKIP_FREQUENCY_RESPONSE` 为真且没有 A05 频响记录）：不拟合实测 `|H(f)|`，取 **`H0 = K0`**（工作点实测斜率）、**`fc = DEFAULT_RESPONSE_FC_HZ`**，用 `H(f) = H0 / sqrt(1 + (f/fc)²)` 对全频段回补；此时没有实测频点可插值，`phase_referral.bands` 用一条 `source = default_fc` 的合成记录说明回补覆盖范围，`k0_closure` 只标记「无实测最低频点闭合校验」。**跳过本身按正常完成处理**：`quality_passed` / `referral_quality` 不因跳过而降级，模型来源由 summary 顶层 `transfer_skipped = true`、`response_fc_hz`、`response_model = default_fc_lorentzian`（实测拟合时为 `measured_lorentzian`）记录。`phase_transfer.png` 仍出图，右轴不画 PM 实测点，只画默认 `√Lorentzian` 归一化响应并标注 `default fc`。

四幅结果图均成对保存 PNG/PDF；`phase_transfer`（单面板双纵轴）与 `phase_noise`（单面板）另写 `phase_transfer.chart.json`、`phase_noise.chart.json`（`chart_id` 为去掉 `.png` 的文件名），供历史页 ECharts 交互查看。`phase_response` 与 `local_calibration` 是含色标和 `X` 放大插图的相图，交互模板不能忠实表达，只保留 PNG/PDF。旧运行没有交互数据时历史页继续显示原 PNG，不批量补生成；重新分析后才补齐。

## 待查

- 历史 MF-MOD 路径 A05 高带宽 `Demod 4`（`DEMOD0_DYNAMIC_TC = 1 µs`）输出除目标基带音调外还含约 `0.5 V` 的 5 kHz 载波泄漏（输入直流偏置经宽带解调混频到载波频率），其 10/15/20 kHz 谐波亦可见。该泄漏已在 clean 回归中作为寄生项扣除（`1127_002350` 的 21 个频点 clean SNR 从原始 `1.26–2.45` 恢复到约 `51–98`，与历史 `1125_074220` 扣除 50 Hz 后的 `50–84` 量级一致）；泄漏幅度对 `Y_RF_VPP` 与静态偏置的依赖关系、以及 A06 噪声谱同源泄漏是否影响折算，仍待查。
- 边带振荡器已按实机修正：MF-MOD 上下两个边带共用 **`Osc 3`（索引 2）**，写 `(1, 2)` 后回读恒为 `(2, 2)`，A05 调频只改这一路；旧版按两路独立振荡器校验会在 A03 误报“载波回读不符”。同链路的调制边带幅度与相位关系已由标准 Mx 实验验证。
- π 脉冲宽度待重新找：`Z_PULSE_WIDTH_US` 默认值已按 1126 的 Z 脉宽 × 主磁场电流二维扫描改到 `9.0 µs`（强响应脊），但 DG 直驱 20 Vpp 下的实际原子域翻转角仍需宽度扫描确认。
- 驱动能力下降：无 1200B 放大时高阻档 20 Vpp 对应按已知回路电阻估算的峰值电流约 138.9 mA（非直接测量），低于原功放链的 190 mA 目标；若 A03/A04 斜率或 A06 噪声谱显示翻转不足，需要评估回路电阻、串联电阻与线圈接法，而不是直接提高 `Z_PULSE_VPP` 突破 20 Vpp 上限。
- 串联电阻未参数化：MFLI Signal Output 1 到 Y 射频线圈的串联大电阻没有进入参数模型，换阻值会同时改变载波电流与相位响应；改接线时需人工记录阻值并在同一轮内保持固定。
