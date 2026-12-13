---
title: Mx 正弦控制场最优幅度扫描
type: mx_sine_control_field_optimization
experiment_id: mx-sine-control-field-optimization
execution_mode: typed_workflow
scan_mode: nested_scan
defaults_file: params/experiments/mx-sine-control-field-optimization.yaml
mapping_keys:
  Z_magnetic_field:
    role: sine_control_field_amplitude_scan
  X_magnetic_field:
    role: fixed_x_bias
  Time_sequence_2:
    role: common_trigger
  Temp_Switch:
    role: temperature_gate
  lockin_demod0:
    role: mf_mod_carrier_and_demod4_readout
  main_magnetic_field:
    role: calibrated_main_field_per_frequency
  temperature:
    role: optional_tec_target_only
required_devices:
  - MFLI
  - GS200
  - DG4000/DG900
  - TEC103（可选设温）
learned_notes:
  - 正弦控制场走现有 Z 通道 DG4000/DG900 直驱，1200B 功放已从实验系统拆除；幅度以 Vpp 设定，偏置为 0，峰值按 ±Vpp/2 处理。
  - 控制场频率恒等于该频点的载波频率（取自 FREQUENCIES_HZ）；不设相位参数，写 setup_sine(..., phase=0)，相位自由但每次运行固定，不引入无法验证的相位标定。
  - 预检公共校验、XY 帧采集与相图/细扫算法与标准 Mx 射频相位灵敏度实验共用 `z_chain_common.mx_prep` / `mx_acquisition` / `mx_phase`，实验模块只保留参数、编排与产物绑定。
  - 每个射频频率先做一次整周相图定工作点相位，该频率所有幅度点固定用这个相位；每个幅度点仍做 ±5°、步长 1° 的细扫回归。
  - 实验回答的是「最优 Vpp 随射频频率的线性标度」，不是绝对灵敏度；因此每个频点都重建主场与载波，不做跨频点复用。
  - 分析不信任运行时记录的斜率，逐点从细扫帧重算；运行时值只做交叉核对，两者不一致时以重算值为准并在 summary 里记录偏差。
  - 最优点落在幅度网格端点时无法判断真峰是否在网格外，summary 显式标记 at_grid_edge，拟合时保留该点但需在报告里单独说明。
  - 待查：线性标度的物理来源（原子响应与线圈频率响应各自的贡献）未在本实验内分离，需要另一轮把 Z 通道线圈频响单独标定后再对比。
  - 待查：本实验未做灵敏度回补，V_opt 与频率的关系是否在更高频段（>15 kHz）仍保持线性，需扩展频率表后复测。
---

# Mx 正弦控制场最优幅度扫描

## 实验目的

在标准 Mx 构型上叠加以载波频率振动的 Z 向正弦控制场，回答一个问题：
**不同射频频率下的最优正弦控制场幅度是否不同，且是否随频率线性增长**。

做法是对频率表里的每个射频频率 f 各做一次完整测点：先扫整周相位图定该频点的工作点相位，
再在该相位上按 Vpp 网格逐点做 ±5° 细扫、回归得到斜率幅值 |K|（Vpp 换算的相量对相位的灵敏度），
取 |K| 最大的 Vpp 作为该频率的最优控制场幅度 V_opt(f)。最后把全部 (f, V_opt) 拟合成
`V_opt = k·f[kHz] + b`，用斜率、截距、标准误与 R² 回答「是否线性、标度是多少」。

测量量是 **MFLI Demod 4 的同步 X/Y 直流相量**：正弦控制场在每个频点固定一个幅度与相位，
载波相位按细扫网格逐点改写，|K| 由细扫得到的相量轨迹对指令相位差的回归斜率给出。
实验只给控制场幅度的最优值，不做器件本征噪声校准，也不输出 µrad/√Hz 灵敏度谱。

## 构型与接线

- **Z 通道 DG4000/DG900 直驱正弦控制场**：`Z_magnetic_field` 通道输出连续正弦，
  频率恒等于当前频点的载波频率（取自 `FREQUENCIES_HZ`），幅度按 Vpp 写入（偏置 0，峰值 ±Vpp/2），
  写后回读幅度、频率与输出状态，不符即停止。1200B 功放已从实验系统拆除，不建立功放会话。
  共享能力在 `lab_workflows/experiment_modules/z_chain_common/sine_control.py`（配置、只改幅度、回读判据、关闭），
  实验包不复制这套判据。
- **MFLI Signal Output 1 → 串联大电阻 → Y 方向射频线圈**：输出 MF-MOD 载波，
  幅度按 `Y_RF_VPP` 的峰值写入、直流偏置按 `Y_BIAS_V`。
  **PM 上下边带全程关闭**：本实验不用边带调相，A02 起逐阶段回读确认。
- **MFLI Signal Input 1 ← 探测器**；读出固定 **Demod 4 / Osc 4**（Demod n ↔ Osc n：
  载波由 Demod 1 / Osc 1 产生），全程使用窄带静态解调（`DEMOD_TC` / `DEMOD_RATE`），
  写后回读量程、时间常数、传输率与相位。
- **GS200（`main_magnetic_field`，电流模式）供常量主场**：每个频点按标定式反算电流后重设，
  运行前状态快照，结束阶段恢复。
- **`Time_sequence_2` 提供与当前频点载波同频的方波共同触发**（5 Vpp、2.5 V 偏置、50% 占空比，打开 SYNC；
  A02 按首频点写入，A03/A04 切换频点时同步改频），属于共享输出，安全收尾时保持。
- **`Temp_Switch` 是温控门控**：关 0 V DC + ON、开 5 V DC + ON，写入后回读；
  TEC 只在勾选 `SET_TEC_TARGET` 时下发一次目标温度，不启停、不判稳。
- 全部时钟设备按设备库同步 10 MHz 外部参考并严格回读；任一设备不符即停止，不自动更换时钟源。

## 参数

参数表按模型 schema 与[默认参数文件](../../params/experiments/mx-sine-control-field-optimization.yaml)对齐，
下表列出契约 §3.1 的全部参数与默认值（22 行）；实际默认值以该 YAML 为准，单次运行以运行目录的
`experiment_config.yaml` 为准：

| 键 | 含义 | 默认 | 单位 / 约束 |
| --- | --- | --- | --- |
| `RUN_TAG` | 运行标签，进入运行目录名 | `mx_sine_ctrl_opt` | 非空、不含路径分隔符（基础组） |
| `FREQUENCIES_HZ` | 射频频率表，每点一次完整相图 + 幅度扫描 | `[3000, 5000, 7000, 9000, 11000, 13000, 15000]` | Hz，1–20 点、严格递增、1000–20000 |
| `EST_SLOPE_VPP_PER_KHZ` | 预估斜率 k，只用于生成每频点幅度网格中心 | `0.03` | Vpp/kHz，0–100 |
| `EST_INTERCEPT_VPP` | 预估截距 b | `0.0` | Vpp，−5–5 |
| `AMP_STEP_VPP` | 幅度网格步长 | `0.01` | Vpp，0.001–1.0 |
| `AMP_STEPS_EACH_SIDE` | 幅度网格单侧步数 N（共 2N+1 点） | `5` | 0–20 |
| `Y_RF_VPP` | MF-MOD 载波幅度（写入峰值为其一半） | `0.5` | Vpp，叠加偏置后须落在 Signal Output 1 ±10 V |
| `X_BIAS_V` | X 通道静态偏置 | `0.0` | V，写后回读 |
| `Y_BIAS_V` | 载波直流偏置 | `0.0` | V，同上 |
| `CAL_K_HZ_PER_MA` | 主磁场标定式斜率 K | `11089.0` | Hz/mA，正有限值 |
| `CAL_B_HZ` | 主磁场标定式截距 b | `279.7` | Hz，与 K、频率一起决定反算电流 |
| `PHASE_GRID_STEP_DEG` | 整周相位网格步长（点数 = 360/步长） | `15.0` | °，5–60，且 360/步长取整、至少 6 点 |
| `POINT_DURATION_S` | 单点 / 细扫点 / 稳定等待读数的采集时长 | `0.5` | s，0.05–1.0，且与 `DEMOD_RATE` 相乘不少于 256 样本 |
| `DEMOD_IDX` | 读出解调器索引（固定 Demod 4） | `3` | 只读，本实验只接受 3 |
| `DEMOD_SIGNAL_RANGE` | MFLI 输入量程 | `3.0` | V，0.001–3 |
| `DEMOD_ORDER` | 解调滤波阶数 | `4` | 1–8 |
| `DEMOD_TC` | 窄带读出时间常数 | `0.001` | s，1e-6–0.1 |
| `DEMOD_RATE` | Demod 4 连续流传输率 | `5000.0` | Sa/s，1000–20000 |
| `SYSTEM_SETTLE_S` | 关温控后的系统稳定等待 | `0.5` | s，0.1–4，且不小于 10 × `DEMOD_ORDER` × `DEMOD_TC` |
| `TEMP_SWITCH_ON_LAG_S` | 每次恢复温控后的固定等待 | `2.0` | s，0.1–30 |
| `SET_TEC_TARGET` | 是否下发 TEC 目标温度 | `False` | — |
| `TARGET_TEMPERATURE_C` | TEC 目标温度 | `90.0` | °C，20–130，仅 `SET_TEC_TARGET` 启用时校验 |

界面按基础/高级分组，参数编辑归属与失效范围由 `stages.py` 的清单声明（改 `RUN_TAG`、
`FREQUENCIES_HZ`、`AMP_*`、`EST_*` 会失效整个采集段）。

派生量（只读，不落参数字段）：

- `main_field_current_ma_for(f)`：`(f - CAL_B_HZ) / CAL_K_HZ_PER_MA`；
- `predicted_vpp(f)`：`EST_SLOPE_VPP_PER_KHZ × f/1000 + EST_INTERCEPT_VPP`；
- `amplitude_grid(f)`：`predicted_vpp(f) + k × AMP_STEP_VPP`，`k ∈ [−N, +N]`，按 Vpp 升序；
- `amplitude_point_count`（`2N + 1`）与 `phase_grid_deg`（`360 / PHASE_GRID_STEP_DEG` 点）；
- 细扫点为工作点相位 ±`FINE_SPAN_DEG`、步长 `FINE_STEP_DEG`（模块级常量 5.0° / 1.0°，共 11 点），与标准 Mx 同一算法。

`validate_model` 至少拒绝：`RUN_TAG` 为空；频率表点数、单调性或范围越界；某频点反算的主场电流非有限；
某频点的预测 Vpp 或整条幅度网格越出 0.001–20 Vpp；`Y_RF_VPP` 加偏置后越出 MFLI ±10 V；
`DEMOD_IDX ≠ 3`；单点样本数少于 256；`SYSTEM_SETTLE_S < 10 × DEMOD_ORDER × DEMOD_TC`；
除网格端点外各点步长或点数不一致。

## 主磁场标定反算与幅度网格

GS200 电流只有一条来路——主磁场标定式反解，界面不提供手填电流键：

```text
I_mA(f) = (f - CAL_B_HZ) / CAL_K_HZ_PER_MA
```

每个频点独立反算、独立校验（预检一次、写入前再一次，按 `params/safety_limits.yaml` 的
`main_magnetic_field`），写入后按容差回读电流与输出状态；回读不符即停止，不保留半开的主场。
换样品或换映射后重新标定只需改 K、b 两个键，不改代码。

幅度网格同样以预估线性关系为中心：预估斜率只决定每个频点在哪个幅度附近开始扫，
不参与最终判据；真实最优点由细扫回归的 |K| 峰值给出。预估与实测的对照在 B01 里显式输出
（`est_slope` / `est_intercept` 与拟合值的差值），用来判断预估是否还站得住。

## 采集流程（A01–A05）

- **A01 参数、映射与安全预检**（`hardware_free`，不连硬件）：校验参数字段与映射设备类型；
  逐频点校验反算主场电流、正弦控制场峰值（`Z_magnetic_field` 的 ±20 V 限值，即 ±Vpp/2）、
  载波包络（MFLI ±10 V）、共同触发电平、温控电平与 Demod 4 索引。
- **A02 连接、时钟、温控、X 偏置、共同触发与首频点初始条件**：连接信号源、MFLI、GS200、可选 TEC；
  同步 10 MHz 并回读；温控 ON 并回读；写 X 偏置并回读；配置共同触发方波与 SYNC 并回读；
  按首频点建立主场电流、载波频率（Out1 + Osc 4）、Z 正弦控制场
  （`sine_control.configure(频率 = 首频点, vpp = 首频点预测 Vpp)`）、Demod 4 窄带读出；
  **不开启** PM 边带。
- **A03 逐频率整周相图与工作点**：对 `FREQUENCIES_HZ` 每个频点依次
  ① 切主场电流、载波频率与读出参考；② `sine_control.configure(...)` 写该频点预测 Vpp；
  ③ 等原子响应稳定（与标准 Mx 同一判据：相邻两次直流相量差 ≤ 0.1 mV，超时带读数继续并记录）；
  ④ 按 `PHASE_GRID_STEP_DEG` 整周网格逐点改写载波相移并采 XY，圆拟合后取 |cos φ| 最大的点作该频点工作点相位；
  ⑤ 把该频点记录写入 `ctx.state["frequencies"]`（频率、主场电流、预测 Vpp、工作点相位、圆心半径残差）。
- **A04 逐频率正弦控制场幅度扫描与最优点**：对每个频点依次
  ① 重设主场、载波与正弦控制场，幅度回到该频点网格中心（预测 Vpp），并等原子响应稳定（与 A03 同一判据，
     稳定读数单独登记到 `amplitude_scan_settle`）；
  ② 对该频点的 `amplitude_grid(f)` 每一个 Vpp：`sine_control.adjust_amplitude` 只改幅度并回读 →
  在 A03 定下的工作点相位附近 ±5°、步长 1° 细扫（11 点）→ 按指令相位差回归 |dY/dφ|；
  ③ 逐点写 `ctx.state["amplitude_scan"]`（frequency、vpp、slope、点标签）；
  ④ 该频点扫完写 `ctx.state["optimum"]` 一项（最优点 Vpp、斜率、相对网格位置、
  是否落在网格边界）。频点之间不共用相位与幅度，全部重设。
- **A05 安全结束会话**（`FINISH_ID`）：先 `sine_control.disable` 停正弦控制场（停 burst/mod/sync 并关输出），
  Z/X 通道归零回读、关载波与 PM、温控恢复 5 V DC + ON、GS200 恢复运行前状态、停解调传输并断开；
  共同触发保持。取消、异常与正常结束走同一套收尾，收尾失败不记为安全完成，也不覆盖原始采集错误。

所有帧沿用标准 Mx 的「关温控 → 稳定等待 → 采集 → 恢复温控 5 V DC + ON → 等待 → 写盘」顺序与断言，
写盘前做帧体检。原始帧落在 `raw/`，标签前缀 `mx_sine_`：
`mx_sine_settle_*`（A03 稳定等待）、`mx_sine_scan_settle_*`（A04 重设后稳定等待）、
`mx_sine_diagram_<freqIdx>_<pt>`（整周相图点）、`mx_sine_scan_<freqIdx>_<ampIdx>_<pt>`（幅度点细扫）。

## 判据与拟合口径

单点判据：

1. 每个 (频率, Vpp) 的细扫帧用 **指令相位差**对 Y 相量做线性回归，斜率幅值为 |K|：逐幅度点
   的圆心与实测相位可能随控制场幅度漂移，指令相位差对圆心漂移不敏感，不会把漂移混进斜率；
   实测相位角用于选切向点并给出局部切线幅值 |dS/dφ| 作互校，帧体检不过的点直接拒绝，不进入拟合。
2. 细扫中心固定为 A03 圆模型 |cos φ| 最大的点，该频率所有幅度点共用这一个相位；
   同频各幅度点的工作点实测相位角散布（圆统计）写入 `working_point_angle_spread_deg`，
   超过 2° 给出告警，提示圆心/相位随幅度变化需复核。
3. **每频率最优点 = 该频率幅度网格内 |K| 最大的 Vpp**；同时记录它相对网格中心的偏移位置。
   最优点落在网格首末点时置 `at_grid_edge = True`，表示真峰可能在网格外，
   该点仍参与后续线性拟合，但在结论里必须单列。

全频点口径：

```text
V_opt = k_vpp_per_khz · f[kHz] + b_vpp
```

- 最小二乘拟合，**只使用每个频率的最优点**，一个频率一个数据点（频点数即拟合点数）。
- 输出 `k_vpp_per_khz`、`b_vpp` 与各自的标准误、`r2`、参与拟合的频点数；
  点数少时标准误与 R² 只作参考，summary 同时给出点数以便判断。
- 与预估值的对照：`est_slope` / `est_intercept` 与拟合值的差值一并写入 summary，
  用来判断预估斜率是否该更新为默认值。
- 斜率符号与 R² 直接进结论句：`k` 为负或 R² 明显偏低时写明「未观察到最优幅度随频率增长」，
  不静默当作通过。

## 离线分析（B01）

输入是本轮 `raw/` 帧与 `experiment_config.yaml` 的 `frequencies` / `amplitude_scan` / `optimum` 记录
（拒绝仍在写入的目录）。分析步骤：

- 逐点重算 |K|：按细扫指令相位差重建轨迹并回归斜率（实测相位角只选切向点与做局部切线互校），
  **不直接信任运行时记录的斜率值**，运行时值只做交叉核对，不一致时以重算值为准并把偏差写进 summary；
- 逐频率最优点：重算后取 |K| 最大的 Vpp，边界命中标 `at_grid_edge = True`；
- 全频点线性拟合：按上节口径输出斜率、截距、标准误、R²、点数与预估值对照；
- 两张图，图中文字用英文，各出 PNG、PDF 与同名 `.chart.json`（与标准 Mx 同款，供历史页交互展示）：
  - `slope_curves.png`：每频率一条 |K| vs Vpp 曲线族，最优点逐条标注；
  - `optimum_vs_frequency.png`：V_opt vs f，实测点、拟合线、估计线三者同图，
    边界命中的点用独立标记区分；
- 结论句：summary 顶层 `conclusion` 写明线性标度是否成立（斜率符号、R²），以及是否有频点的最优点落在网格边界。

## 数据与产物

```text
data/mx_sine_control_field_optimization/<MMDD_HHMMSS_tag>/
  experiment_config.yaml                        # 参数、映射与设备库快照、分步状态、frequencies/amplitude_scan/optimum 记录
  raw/mx_sine_settle_NN.npz                     # A03 稳定等待读数
  raw/mx_sine_scan_settle_NN.npz                # A04 重设后稳定等待读数
  raw/mx_sine_diagram_<freqIdx>_<pt>.npz        # 每频点整周相图点
  raw/mx_sine_scan_<freqIdx>_<ampIdx>_<pt>.npz  # 每频点每个幅度点的细扫点
  results/summary.json                          # 逐点斜率、每频点最优点、线性拟合、漂移诊断与结论句
  results/slope_curves.png|.pdf
  results/optimum_vs_frequency.png|.pdf
  results/*.chart.json                          # 与同名静态图同源的交互数据
```

`data_type` 为 `mx_sine_control_field_optimization`；`experiment_config.yaml` 的
`calibration_formula`（K、b、频率表与逐频点反算电流）、`carrier`（`pm_sidebands_enabled = false`）、
`predicted`（预估斜率/截距、逐频点预测 Vpp、网格步长与点数）、`z_control`、`frequencies`、
`amplitude_scan_settle`（A04 逐频点稳定等待）、`amplitude_scan`、`optimum` 与 `safety_shutdown` 都是本轮快照，历史页按这些字段判资格；
分析资格还要求 `completion_status` 为 `completed`、`failed` 或 `cancelled`，不读仍在写入的目录。

原始帧沿用标准 Mx 的 `raw_format_version = 1`：数组 `time_s`/`x_v`/`y_v`，
元数据含 `rate_sa_s`、`time_source = module_timestamp`、锁相回读与帧标签。
参数版本（`schema_version`，当前为 1）与原始格式版本相互独立，参数升级不改写历史原始文件。
本轮目录只写一次：重复运行新建目录，不与旧帧拼接；A03–A04 必须来自同一轮参数快照。

## 安全收尾与边界

- 输出量写入前经 `validate_safety_limit()` 按 `params/safety_limits.yaml` 校验：
  Z 正弦控制场按 `Z_magnetic_field`（±20 V）校验 ±Vpp/2，`main_magnetic_field`、
  `lockin_demod0` 的 Signal Output 1、`X_magnetic_field`、`Time_sequence_2`、
  `Temp_Switch` 与可选 `temperature` 同标准 Mx。限值缺失即报错，不写入。
- 正弦控制场只用 `sine_control.adjust_amplitude()` 改幅度；`setup_sine()` 会重绘波形、退出 Burst 并造成相位跳变，
  只在 A02/A03 每频点首次建立时使用，扫幅过程不调用。
- 生命周期用 `try/finally`：取消、异常与正常结束都进入同一安全收尾，
  复用 `lab_workflows/steps/safety_shutdown.py` 的 `run_safety_shutdown` 与共享 `set_temperature_switch`；
  温控开关恢复失败不记为安全完成，也不覆盖原始采集错误。
- 温控窗口：每帧现场关温控、等 `SYSTEM_SETTLE_S`、采集、恢复 5 V DC + ON 并等
  `TEMP_SWITCH_ON_LAG_S` 后才写盘；关温控窗口内不写盘。
- 收尾顺序先停正弦控制场再停载波，确保控制场不会在设备断开后继续输出；
  初始条件失败（时钟、温控、主场、载波、控制场任一项回读不符）直接停止并报告，不自动换设备或降格要求。

## 运行与历史

运行页提供 `A01–A04` 四个采集节点、`A05` 安全结束节点与 `B01` 独立分析节点：
参数在节点内按基础/高级编辑，顶部提供保存默认值、预检与完整运行；共享参数同步编辑，
改参数按 `stages.py` 清单声明失效后继节点，草稿需显式重跑。
历史页只读已结束的运行目录，按 `experiment_config.yaml` 的参数快照与 `raw_format_version` 判定资格；
新完成的分析在历史页以 ECharts 展示两张交互图，PNG/PDF 通过图表下载接口获取，
旧运行没有 `.chart.json` 时继续显示原 PNG，不批量补生成。界面接线由 GUI 侧维护。