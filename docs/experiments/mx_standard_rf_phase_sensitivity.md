---
title: Mx 标准射频相位灵敏度测量
type: mx_standard_rf_phase_sensitivity
experiment_id: mx-standard-rf-phase-sensitivity
execution_mode: typed_workflow
scan_mode: point_by_point
defaults_file: params/experiments/mx-standard-rf-phase-sensitivity.yaml
mapping_keys:
  Z_magnetic_field:
    role: fixed_z_carrier_chain_disabled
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
  - 11-27 两轮实测（研究目录 1127_140556_mx_std_full2，24 点相图 + 6 段噪声）：标准 Mx 构型下相图是圆，R = 16.424 mV、残差 rms 0.033 mV；逐段切线斜率中位 16.422 mV/rad，与 R 之比 1.000（散布约 ±0.6%）。
  - 同一轮中（窄带静态档 TC 1 ms）theta = atan2(y-y0, x-x0) 与 y/K 两条路径在 3–50 Hz 的相位噪声中位比为 1.0009，即窄带档下两条路径等价；测量口径固定取 y 路径，因为它只依赖工作点斜率 K = R|cos phi|。
  - "|dY/dphi| = R|cos phi| 只是切线在 Y 上的投影，不是斜率本身：报告斜率只用弦长按 sin(dphi/2) 反解得到的 |dS/dphi|。"
  - 标准 Mx 不打 Z 脉冲，也不写任何 Z 通道时变输出：1200B 功放已从实验系统拆除；A02 保持 Z 信号源 burst、调制、SYNC 与输出全关并逐项回读，Z 通道只按 0 V 做安全校验。A02–A04 用窄带静态解调（DEMOD_TC / DEMOD_RATE），A05 基带频响与 A06 无调制噪声切到宽带档（DEMOD_DYNAMIC_TC / DEMOD_DYNAMIC_RATE）。
  - 宽带档下 5 kHz 载波泄漏（含 10/15/20 kHz 谐波）是读出链已知寄生项：它由输入直流偏置经宽带解调混频落到载波频点，不是原子信号；A05 的正交回归把它与 50–250 Hz 工频一起作为干扰项扣除，A06 帧体检同样跳过这些频点。
  - A05/A06 的频响归一化、√Lorentzian 回补与绘图样式与 Mx 脉冲射频相位灵敏度实验共用 z_chain_common 模块，两个实验的结果可直接对比。
  - 预检公共校验、XY 帧采集与相图/细扫算法与 Mx 正弦控制场最优幅度扫描实验共用 `z_chain_common.mx_prep` / `mx_acquisition` / `mx_phase`；A03–A06 编排与离线分析放在 `z_chain_common.mx_phase_sensitivity_acquisition` / `mx_phase_sensitivity_analysis`，本实验模块保留同名公开函数与产物绑定。
  - 宽带档实测（1127_174802_mx_std_smoke_v2c）：Demod 4 输出里 −5 kHz 镜像幅值 0.68 V，是圆半径 13.9 mV 的 49 倍；不隔离时 θ 帧内散布 1.81 rad（≈ π/√3，整周均匀）、θ/y 比值 0.0022；按保留直流低通（≤1.2 kHz）隔离后散布 0.016 rad、比值 1.0012。
  - 因此测量口径固定取 y 走线（切线投影），θ 只作诊断：只在帧内相角散布 ≤ 0.25 rad 时判为可用，超过即标为缠绕不可用，不参与灵敏度结果。
  - 主磁场电流只由标定式反算，界面不提供手填电流；改 CAL_K_HZ_PER_MA 或 CAL_B_HZ 会改变反算电流，越界值在预检阶段即被拒绝。
---

# Mx 标准射频相位灵敏度测量

## 实验目的

回答三个问题：标准 Mx 构型（不打 Z 脉冲）下射频相位图是否仍为圆、各相位处的切线斜率是否等于半径；
同一工作点用 theta 与用 y 两种算法求相位噪声谱在什么条件下一致（θ 只作诊断）；原子对 MF-MOD 相干边带调相的基带频率响应
|H(f)| 是否如 √Lorentzian 线型滚降，能否据此把宽带噪声折算成 µrad/√Hz 相位灵敏度谱。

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
- **GS200（`main_magnetic_field`，电流模式）供常量主场**；运行前状态快照，结束阶段恢复。
- **Z 通道（`Z_magnetic_field`，DG4000/DG900 直驱、1200B 已拆除）**：本实验不打 Z 脉冲，
  也不写任何 Z 通道时变输出——A02 保持脉冲链关闭，burst、调制、SYNC 与输出全部关闭并逐项回读，
  任一项不符即停止；Z 通道只按 0 V 通过 `Z_magnetic_field` 限值校验。
- **`Time_sequence_2` 提供 5 kHz 方波共同触发**（5 Vpp、2.5 V 偏置、50% 占空比，打开 SYNC），
  属于共享输出，安全收尾时保持。
- **`Temp_Switch` 是温控门控**：关 0 V DC + ON、开 5 V DC + ON，写入后回读；
  `SET_TEC_TARGET=false` 时不连接 TEC，`Temp_Switch` 门控仍执行；启用设温时只写一次目标值，不启停、不判稳。
  映射里没有 `temperature`（温控为外部，TEC 升级中）时启用设温在预检拒绝，运行记录温度块为 `mode: external`。
- 全部时钟设备按设备库同步 10 MHz 外部参考并严格回读；任一设备不符即停止，不自动更换时钟源。

## 参数

参数表以模型 schema 与[默认参数文件](../../params/experiments/mx-standard-rf-phase-sensitivity.yaml)为准，
此处只说明含义与约束（不复制当前默认值）：

| 键 | 含义 | 单位 | 约束 |
| --- | --- | --- | --- |
| `RUN_TAG` | 运行标签，进入运行目录名 | — | 非空、不含路径分隔符 |
| `Y_RF_FREQ_HZ` | 射频载波频率，同时决定 GS200 电流 | Hz | 1–20 kHz，需能由标定式反算出限内电流 |
| `Y_RF_VPP` | 载波幅度（写入峰值为其一半） | Vpp | 与偏置叠加后的包络须落在 Y 驱动全部限值键内（`Y_magnetic_field`；MFLI 另加 `<设备库ID>_signal_output_0`，±10 V） |
| `Y_BIAS_V` | 载波直流偏置（MFLI 为 `sigouts/0/offset`，DG 为通道偏置） | V | 同上 |
| `X_BIAS_V` | X 通道静态偏置 | V | 写后回读，未生效即停止 |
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

界面按基础/高级分组；参数编辑归属与失效范围由 `stages.py` 的清单声明。

## 主磁场标定反算

GS200 电流**只有一条来路**——主磁场标定式反解，界面不提供手填电流键：

```text
I_mA = (Y_RF_FREQ_HZ - CAL_B_HZ) / CAL_K_HZ_PER_MA
```

反算值先按 `params/safety_limits.yaml` 的 `main_magnetic_field` 校验（预检一次、写入前再一次），
写入后按 1% 容差回读电流与输出状态；回读不符即停止，不保留半开的主场。
11-27 主磁场线圈标定给出 K_f = 11089.0 ± 9.8 Hz/mA（R² = 0.999996）与 f0 = 219.7 Hz。
默认 b 取 279.7 Hz，即标定截距 + 60 Hz（Larmor 比载波低 60 Hz）：零失谐处 A05 基带频响是双极点形状，
√Lorentzian 拟合 chi²_red ≈ 80；−60 Hz 处才拟合成单极点（chi²_red ≈ 0.58、fc ≈ 55 Hz），
|H| 的 √Lorentzian 归一化与全频段回补才成立。换样品或换映射后如重新标定，改 K、b 两个键即可，无需改代码。

## 采集流程（A01–A07）

- **A01 参数、映射与安全预检**：不连接硬件。校验参数字段、映射设备类型、
  载波包络（含偏置）、X 偏置、共同触发电平、温控电平、反算主场电流、Z 通道 0 V 与
  所选解调器与频响模式的兼容性。
  驱动能力：`Z_magnetic_field` {dc}（只保持关断）、`X_magnetic_field` {dc}、`Y_magnetic_field` {sine}（`DEMOD_IDX=3` 另需 `mfmod`，即带 `MF-MOD` 的 MFLI Signal Output），Y 的限值按驱动的全部限值键（映射键，MFLI 另加端口键）校验；基础版载波在 Y 接 DG 通道或 MFLI 信号输出时都可运行。
- **A02 连接设备、时钟、主场与载波准备**：连接信号源、MFLI、GS200、可选 TEC；同步 10 MHz 并回读；
  温控 ON 并回读；写 X 偏置并回读；配置共同触发方波与 SYNC 并回读；Z 通道保持脉冲链关闭
  （burst、调制、SYNC 与输出逐项回读为 OFF）；
  配置所选解调器静态读出（量程、振荡器、时间常数、传输率、相位 0°）；启动所选无调制载波并回读；
  最后按标定式设 GS200 并回读。顺序保证：载波与读出先就绪，主场最后建立。
- **A03 整周相位扫描与圆拟合**：先等原子响应稳定（相邻两次直流相量差不超过 0.1 mV，超时带读数继续并记录），
  在首相位采一段**丢弃做预热**；再按整周网格逐点改写载波相移并采 XY；**末尾回采首点**给出整圈漂移；
  用代数最小二乘圆拟合给出圆心、半径与残差，并算逐段切线斜率 |dS/dphi| 与 |dY/dphi|。
- **A04 工作点选择与细扫**：按圆模型取 |dY/dphi| = R|cos φ| 最大的相图点作细扫中心，
  在该点 ±5°、步长 1° 细扫；用各点**实测相位角**线性回归 dY/dphi，与 R|cos φ| 互校后把载波停在
  最接近切向的点上，作为最终工作点。
- **A05 基带频率响应（固定带宽或 MF-MOD 实测）**：把载波停在 A04 选出并已对齐相位的工作点，切宽带解调并回读。
  `SKIP_FREQUENCY_RESPONSE=true` 时：**不开边带、不扫频、不出 PM 帧**，但仍把所选解调器 切到宽带档
  （A06 噪声要用），并记录 `transfer_skip`（`requested`、`skipped`、`fc_hz`、`reason`）与 `transfer_lockin`；
  分析改用默认频响模型（见「离线分析」）。取消跳过（`false`）时打开 MF-MOD 上/下边带（2° 峰值调相）后
  按 `PM_FREQUENCIES_HZ` 逐点改调相频率，每点采 `PM_TONE_DURATION_S` 的 XY 帧，记录指令相位、调相深度与调制频率；
  |H(f)| = |Y_pk(f)| / phase_pk，逐点用共享正交回归分离音调、50–250 Hz 工频与 5 kHz 载波泄漏。
- **A06 无调制噪声**：确认载波无调制（仅 MF-MOD 路径操作边带），保持宽带解调，按 `NOISE_SEGMENTS` ×
  `NOISE_DURATION_S` 分段采集；A05 已跳过时不再要求 PM 频响记录，直接沿用同一宽带档采集。每段独立
  进出温控窗口，恢复温控并等待 `DYNAMIC_TEMP_SWITCH_ON_LAG_S` 后才写盘；分析时用 A05 的 |H(f)|
  （或跳过时的默认 √Lorentzian）与 √Lorentzian 回补折算 µrad/√Hz。本轮收尾成功才封存。
- **A07 安全结束会话**：停用所选载波（仅 MF-MOD 路径关闭边带与调制），然后由 Y 驱动 `safe_off()` 关闭输出、归零并回读，Z/X 通道
  归零回读、温控恢复 5 V DC + ON、GS200 恢复运行前状态、停解调传输并断开设备；共同触发保持。
  取消、异常与正常结束走同一套收尾，收尾失败不记为安全完成，也不覆盖原始采集错误。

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
data/mx_standard_rf_phase_sensitivity/<MMDD_HHMMSS_tag>/
  experiment_config.yaml      # 参数、映射与设备库快照、分步状态、相位/工作点/频响/噪声记录
  raw/mx_std_settle_NN.npz    # 稳定等待读数
  raw/mx_std_warmup_00.npz    # 预热帧（保存但丢弃，不进相图点清单）
  raw/mx_std_coarse_NN.npz    # 整周相图点
  raw/mx_std_repeat_00.npz    # 回采首点
  raw/mx_std_fine_NN.npz      # 工作点细扫点
  raw/mx_std_pm_NN_xy.npz     # A05 基带频响点（含 frequency_hz、phase_pk_rad、modulation_hz）
  raw/mx_std_noise_NN_xy.npz  # A06 无调制噪声分段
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
参数升级不改写历史原始文件。当前参数版本为 4（v3 增加 Z 正弦控制场与跳过基带频响，v4 移除 Z 正弦控制场参数），
v1–v3 历史目录仍可分析：`run_format` 显式识别 1/2/3/4 并按版本补默认值，v3 快照里的
`Z_CTRL_SINE_ENABLED` / `Z_CTRL_VPP` 旧键在迁移时丢弃；缺少 A05 频响记录且未勾选跳过的目录
照常出图，只是频响与相位灵敏度折算不可用（`phase_referral.available = false`，summary 里给出原因）。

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
- 默认频响模型（`SKIP_FREQUENCY_RESPONSE` 为真且没有 A05 频响记录时）：不拟合实测 |H(f)|，
  取 **H0 = K0**（工作点实测斜率）、**fc = `DEFAULT_RESPONSE_FC_HZ`**，用同一模型
  H(f) = H0 / sqrt(1 + (f/fc)²) 对全频段回补；**fc 是 √Lorentzian 的拐点（HWHM），不是 FWHM 线宽**。
  此时没有实测频点可插值，`h`/`phase` 为空、`band_ids` 为 0，`phase_referral.bands` 用一条
  `source = default_fc` 的合成记录说明回补覆盖范围；`k0_closure` 只标记“无实测最低频点闭合校验”，
  **跳过本身按正常完成处理**：`quality_passed`/`referral_quality` 不因跳过而降级，
  模型来源由 summary 顶层 `transfer_skipped = true`、`response_fc_hz = <fc>`、
  `response_model = default_fc_lorentzian`（实测拟合时为 `measured_lorentzian`）记录，`analysis_version` 为 v3；
- 四张图：相图、三条噪声路径（含 θ 诊断）、A05/A06 合并双纵轴图（左相位灵敏度、右 |H|/H0）、
  A06 灵敏度单面板；每张图输出 PNG、PDF 与同名 `.chart.json`。A05 已跳过时 `phase_transfer.png`
  仍出图，但右轴不画 PM 实测点，只画默认 √Lorentzian 归一化响应并标注 `default fc = <fc> Hz`，
  左轴只画 A06 灵敏度；
- 两条结论句：相图是否圆、切线斜率是否等于半径；相位灵敏度口径与 θ 诊断是否可用。

图中文字用英文；频响与灵敏度图由 `z_chain_common.spectrum_plot` 绘制，与 Mx 脉冲射频相位灵敏度
实验同一线型、坐标与图例口径，两个实验的结果可以直接对比；相图与噪声路径图仍复用
`lab_workflows.plotting` 的 paper 配置。

## 已知结论（11-27 两轮实测）

- **相图是圆**：R = 16.424 mV，残差 rms 0.033 mV；逐段切线斜率中位 16.422 mV/rad，
  与 R 之比 1.000、散布约 ±0.6%，即圆上切线斜率等于半径。
- **|dY/dphi| 不是斜率**：它等于 R|cos φ|，只在 φ = 0°/180° 处取到 R；报告斜率只用 |dS/dphi|。
- **theta 与 y 等价只在窄带档成立**：窄带静态档（TC 1 ms、5 kSa/s）下两条路径 3–50 Hz 中位比 1.0009；
  宽带档（TC 1 µs）下 −5 kHz 载波镜像是半径的 49 倍，atan2 被拖成整周缠绕，比值掉到 0.0022，
  按保留直流低通隔离镜像后恢复到 1.0012。因此测量口径固定为 y 走线（只依赖 K = R|cos φ|，
  不依赖圆心估计的偏置），θ 只作诊断。
- 宽带解调（微秒级时间常数）会把 5 kHz 载波泄漏连同 10/15/20 kHz 谐波一起放过，噪声谱在宽带档被这些
  单音主导；A05/A06 用共享正交回归把这些频点作为已知干扰项扣除，而不是退回窄带静态配置，否则无法测到
  1 kHz 以内的基带频响。
- 待查：标准 Mx 构型下 5 kHz 泄漏的绝对幅值及其随调相频率的变化是否与脉冲实验同构，需在上机运行
  A05/A06 后用 summary 里 clean 与原始两种口径对比确认。

## 安全收尾与边界

- 输出量写入前按 `params/safety_limits.yaml` 校验（`main_magnetic_field`、Y 驱动的全部限值键（`Y_magnetic_field`，MFLI 另加 `<设备库ID>_signal_output_0`）、
  `X_magnetic_field`、`Z_magnetic_field`（脉冲链 OFF 回读的 0 V）、`Temp_Switch`、`Time_sequence_2`、
  可选 `temperature`）。
- 生命周期用 `try/finally`：取消、异常与正常结束都进入同一安全收尾，
  复用 `lab_workflows/steps/safety_shutdown.py` 的 `run_safety_shutdown` 与共享 `set_temperature_switch`；
  温控开关恢复失败不记为安全完成，也不覆盖原始采集错误。
- 收尾停用所选载波（仅 MF-MOD 路径关闭边带与调制），确保调相不会在设备断开后继续；宽带时间常数故意不恢复为
  窄带值（与 Mx 脉冲射频相位灵敏度实验一致），下次运行由 A02 重新写入窄带配置。
- 本轮目录只写一次：重复运行会新建目录，不与旧帧拼接；A03–A06 必须来自同一轮参数快照。

## 运行与历史

运行页提供 `A01–A07` 七个节点与 `B01` 独立分析节点：参数在节点内按基础/高级编辑，顶部提供保存默认值、
预检与完整运行；共享参数同步编辑，改参数会按清单声明失效后继节点，草稿需显式重跑。
历史页只读已结束的运行目录，按 `experiment_config.yaml` 的参数快照与 `raw_format_version` 判定资格；
单次运行的真实参数以该目录的 `experiment_config.yaml` 为准。界面接线由 GUI 侧维护。

新完成的分析在历史页以 ECharts 展示四张交互图，可缩放、切换图例和读取频点；PNG/PDF 通过图表下载接口获取：
`GET /api/experiments/mx-standard-rf-phase-sensitivity/runs/{run_id}/charts/{chart_id}/export?format=png|pdf`。
交互配置从同一 Matplotlib Figure 的坐标轴与曲线提取，不重新计算实验量。旧运行没有 `.chart.json` 时继续显示原 PNG，
不批量补生成；用户主动重新分析后才会补齐交互数据与 PDF。
