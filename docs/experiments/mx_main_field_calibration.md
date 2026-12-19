---
title: Mx 主磁场（GS200）频率标定
type: Mx_Main_Field_Calibration
scan_mode: nested_scan
mapping_keys:
  main_magnetic_field:
    role: scan
  Z_magnetic_field:
    role: fixed_off
  Y_magnetic_field:
    role: rf_drive
  X_magnetic_field:
    role: fixed_off
  Pump_laser_power:
    role: fixed
  Probe_laser_power:
    role: fixed
  Pump_modulation:
    role: fixed
  Time_sequence:
    role: fixed
  Temp_Switch:
    role: point_gate
  lockin_demod0:
    role: detection
  temperature:
    role: fixed
required_devices:
  - GS200
  - DG900
  - DG4000
  - MFLI
  - 锁相放大器
learned_notes:
  - TEC103 为可选控制设备；串口连接失败时告警跳过设温，本实验不执行温度判稳。
  - Y 射频源默认 RF_SOURCE=auto，按 Y_magnetic_field 映射端点选择 MFLI Signal Output 1 普通正弦（Osc 1 经 Demod 2 输出混频）或 DG4000 通道正弦；显式 MFLI/DG4000 与映射不符时预检拒绝。MFLI 模式原子读出用 Demod 1 / Osc 1（基础版，与输出共用 Osc 1）或 Demod 4 / Osc 4（需 MF-MD）。
  - 扫描范围可以只在总场零点一侧，也可以跨零取正负两支；跨零时过零附近的点自动跳过，拟合用带符号的共振中心。
  - 设置主场电流后不单独等待；首个频点的温控关闭统一等待同时覆盖主场稳定。
  - 频率到磁场使用可配置的 GYROMAGNETIC_RATIO_HZ_PER_NT，取值见参数文件。
experiment_id: mx-main-field-calibration
defaults_file: params/experiments/mx-main-field-calibration.yaml
---

# Mx 主磁场（GS200）频率标定

本实验在 Mx 构型下扫描 GS200 主场电流并逐点寻找 Y 向射频共振中心，离线给出 Hz/mA 与 nT/mA。Y 向射频由 `Y_magnetic_field` 映射端点输出普通正弦：`RF_SOURCE=auto`（默认）按映射选择 MFLI Signal Output 1 或 DG4000 通道，显式填写 MFLI/DG4000 时须与映射一致，否则预检拒绝。MFLI 模式下正弦由 Osc 1 经 Demod 2 输出混频产生，原子读出用 Demod 1 / Osc 1（基础版，与输出共用 Osc 1）或 Demod 4 / Osc 4（需 MF-MD）；`rf_source.kind` 记录解析后的实际射频源，`drives` 记录 X/Y/Z 线圈驱动的后端、端点与最终指令。

## 采集时序与系统稳定

实际仪器配置完成后，将 `Temp_Switch` 设为 0 V DC 并保持 Output ON，等待唯一的 `SYSTEM_SETTLE_S`，采集结果先留在内存，恢复温控为 5 V DC、Output ON 后再保存波形、采集元数据和扫描快照。初始化目录及初始配置提前保存。本实验每个 Y RF 频点独立门控，每次重采重新稳定；首频点的稳定等待同时覆盖主场电流变更，不增加校相或噪声测量。

TEC 可连接时只下发界面的目标温度，不启停控制器、不等待达标；连接失败告警并跳过。记录 UI 目标值，未知实测温度为 `null`。GS200 量程、PZT、6221 电流等专用准备等待在温控开启时完成，恢复等待和触发协议等待保留。参数迁移、异常数据保护和适用边界见[统一采集规范](../acquisition_timing.md)。


## 锁相采集方式与实际速率

扫频使用 `RESPONSE_RATE_SA_S` 请求率、`FREQUENCY_DURATION_S` 时长和 `DEMOD_IDX` 解调器。射频源与读出按 Demod n ↔ Osc n 编号：MFLI 射频模式使用 Demod 1 / Osc 1（索引 0/0，基础版 MFLI 唯一可用的读出，与 Y 输出共用 Osc 1，读出与驱动同频）或 Demod 4 / Osc 4（索引 3/3，需 MF-MD），Demod 2 是 Y 的输出混频解调器，不能兼作读出；DG4000 模式默认使用 Demod 4 / Osc 4；`DEMOD_IDX` 与 `DEMOD_OSC_IDX` 必须一致。单次样本读取保持原行为；有可选阶段时，仅预检本轮启用的时序采集。

时序复用设备库全局 `acquisition_mode`：自动时 HF2 用 DAQ，MFLI 请求 ≤70 kSa/s 用 DAQ、>70 kSa/s 用 Scope；显式模式优先。解调 Scope 需要 MF-DIG，限无触发、单解调器、单段及设备内存；不支持的要求在输出启动前拒绝。Scope 档位按最近值选择，分析使用返回的最终实际率和真实时间轴。原文件名、信号键和目录保留，NPZ 新增模块/速率/时长/派生关系快照，`.npy` 配套 `_acquisition.npz` 旁文件；旧数据缺新字段时沿用原运行快照。预检与日志显示模块及速率，停流恢复和量程规则见[公共采集说明](../instruments/lockin_amplifier.md#解调时序的模块选择)。

当前默认参数：[参数文件](../../params/experiments/mx-main-field-calibration.yaml)。GUI「保存为默认」会更新该文件；本文不重复记录可变默认数值。单次运行参数以对应运行目录的 `experiment_config.yaml`（或旧入口实际保存的参数快照）为准。

锁相输入初始化复用 `lab_workflows.steps.initialize_lockin_inputs()`：连接后统一关闭全部主电压输入的 50 Ω 终端和 AC 耦合，使用高阻、DC 耦合；量程与差分设置按实验参数配置。后续校相、回环和采集配置保持这两项关闭。旧耦合/阻抗参数键仍可读取，但统一归一到关闭值，GUI 不再提供开启选项。

## 锁相设备与启动检查

本实验使用设备库中全系统选择的 HF2 或 MFLI；切换入口为「设备配置 → 设备库 → 锁相放大器」。主探测信号接所选设备的主电压输入，原子读出按 `DEMOD_IDX` / `DEMOD_OSC_IDX`。启动前检查频率与通道能力；Y 映射到读出 MFLI 的信号输出且读出选 Demod 4 / Osc 4 时，离线预检要求声明 MF-MD，连接后再按实机核对 MF-MD；读出选 Demod 1 / Osc 1 不需要 MF-MD（普通正弦都不需要 MF-MOD），EXT 时钟须核对 10 MHz 接线和锁定。历史 `HF2_*` 参数与 `hf2_configuration` 键继续兼容，代表本次实际选择的设备。具体差异、数据速率和安全范围见 [锁相接口说明](../instruments/lockin_amplifier.md)。

## 目标和构型

本实验在 Mx 构型下标定 GS200 `main_magnetic_field` 电流与 Y RF 共振中心频率、主磁场大小之间的关系：

\[
f(I)=K_f I+f_0,
\qquad
B(I)=\frac{f(I)}{\gamma}=K_B I+B_0.
\]

主场与 Pump 光沿 Z，Probe 光沿 X，`Y_magnetic_field` 沿 Y。Y 映射到 MFLI 时 Signal Output 1 经串联电阻驱动 Y 线圈，正弦由 Osc 1 经 Demod 2 输出混频产生，读出用 Demod 1 / Osc 1（基础版，与输出共用 Osc 1）或 Demod 4 / Osc 4（需 MF-MD）；Y 映射到 DG4000 时由该通道输出正弦，读出按 DEMOD_IDX/DEMOD_OSC_IDX。两者的物理驱动幅度不同：MFLI 模式按峰值 `Vpk = Y_RF_AMPLITUDE_VPP / 2` 写入输出混频幅度，DG4000 模式直接写 `Y_RF_AMPLITUDE_VPP`；Y 幅度按 `Y_magnetic_field` 与端点限值（MFLI 另查 `{设备库ID}_signal_output_0`）共同校验。`Z_magnetic_field` 在整个实验中固定为 0 V 且 Output OFF，避免辅助 Z 场混入 GS200 标定。

**驱动能力**（`drive_requirements`）：`Y_magnetic_field` 需 {sine}，DG 通道与 MFLI Signal Output 都能提供；`Z_magnetic_field`、`X_magnetic_field` 需 {dc}。另有本实验自身的约束：MFLI 模式读出选 Demod 4 / Osc 4 时需要 `MF-MD` 选件，预检与连接后各核对一次；基础版 MFLI（无 MF-MD）上读出改用 Demod 1 / Osc 1（`DEMOD_IDX=DEMOD_OSC_IDX=0`）。能力不满足时预检以退出码 2 拒绝，提示写明「需要 / 当前 / 改法」；当前接法见 GUI「装置拓扑」页。

## 扫描和采集

GS200 电流轴由 `MAIN_FIELD_START_MA`、`MAIN_FIELD_STOP_MA` 与 `MAIN_FIELD_STEP_MA` 生成，单次递增扫描并包含两端；区间必须包含整数个步进。

每个电流点的局部扫频预测中心为：

\[
f_\mathrm{pred}(I)=f_\mathrm{ref}+K_\mathrm{initial}(I-I_\mathrm{ref}).
\]

`MAIN_FIELD_INITIAL_HZ_PER_MA` 与参考点给出带符号的预测中心，扫频窗口取其绝对值。扫描跨过总场零点时（如 −10 到 10 mA），预测中心绝对值不大于 `FREQUENCY_HALF_WIDTH_HZ` 的电流点不扫，两端的预测中心都必须大于该半宽；只扫一侧时全部电流点的扫频下限必须大于 0 Hz。跨零扫描取参考电流 0 mA、参考频率为已知截距最方便。

局部频率窗口与步进分别读取参数文件的 `FREQUENCY_HALF_WIDTH_HZ` 和 `FREQUENCY_STEP_HZ`。`MAIN_FIELD_INITIAL_HZ_PER_MA` 只用于定位局部扫频窗口，不作为最终标定结果。

每个 Y RF 频点依次执行：

1. 经 Y 线圈驱动设置 Y RF 频率和配置的幅度（DG4000 写映射通道；MFLI 写 Osc 1 与输出混频幅度），并把读出振荡器同步到同一频率。
2. 将温控开关设置为 0 V DC、Output ON。
3. 只等待一次 `SYSTEM_SETTLE_S`，同时覆盖温控关闭、RF 频点稳定以及每个电流点首频点的主场稳定。
4. 按 `FREQUENCY_DURATION_S` 采集 Demod0 R。
5. 在 `finally` 中恢复温控为 5 V DC、Output ON，并按 `TEMP_SWITCH_ON_LAG_S` 等待。
6. 保存本次原始尝试。恢复温控失败时停止后继频点，仍尽力保存已经读入内存的数据；采集错误和收尾错误分别保留。

若单次记录超过配置的标准差门槛，完整保存该尝试并按 `R_POINT_MAX_ATTEMPTS` 重采。采集阶段不执行共振拟合。

## 离线分析

分析器从 `raw/main_field_scan_index.npz` 和各 `raw/current_*/frequency_scan.npz` 重建频率响应。每条曲线拟合带基线平方根洛伦兹幅度模型 `R(f)=C+A·γ/√((f−f0)²+γ²)`，再对有效中心执行标准不确定度加权线性拟合。γ 为扣除基线后幅度 −3 dB 半宽／功率 HWHM，幅度半高半宽为 `√3γ`；保留旧数值键并在新结果中记录模型及宽度定义。单曲线中心需位于扫描窗口内且距边缘不少于一个 γ，最终线性 R² 需满足配置的质量阈值。历史数据及已有结果不自动重算或改写；详见[频率响应拟合清单](../frequency_response_fitting.md)。

共振频率只反映总场大小 `|K_f·I + f_0|`。分析按每个电流点预测中心的符号（`field_sign`）给拟合中心加符号，再做同一个线性拟合，因此负支的中心在标定图中为负。`f_0` 为正表示零电流时的等效 Z 向场与正主场电流的场同向。正负两支都有数据时，斜率误差对截距的影响基本抵消，截距比单侧外推准得多。`field_sign` 写入 `analysis.*` 的 `curves` 和 `calibration_results.npz`；`fitted_center_hz`、`fitted_field_nt` 带符号。旧产物没有 `field_sign`，按正支处理。

频率换算磁场时使用 `GYROMAGNETIC_RATIO_HZ_PER_NT`；其值读取参数配置，并作为配置常数处理，不额外传播其系统不确定度。

离线分析只对 `GYROMAGNETIC_RATIO_HZ_PER_NT` 和 `LINEAR_R_SQUARED_MIN` 执行模型声明的类型、有限值及上下限校验，不用当前仪器配置重新预检历史采集参数；采集启动仍执行原有完整参数和安全校验。模块入口 `python -m lab_workflows.experiment_modules.mx_main_field_calibration.analysis` 可由已安装本项目的解释器在仓库外启动，须通过 `LAB_RUN_DIR` 显式给出运行目录；缺少目录或目录不存在时拒绝执行，不回退最新历史。历史采集参数与原始文件保持不变。

结果目录为：

```text
data/Mx_Main_Field_Calibration/<run>/
  experiment_config.yaml
  raw/
    main_field_scan_index.npz
    current_000/frequency_scan.npz
    ...
  results/
    analysis.yaml
    analysis.json
    calibration_results.npz
    frequency_response_fits.png|.pdf
    main_field_frequency_calibration.png|.pdf
    main_field_frequency_residuals.png|.pdf
    main_field_frequency_calibration.chart.json、main_field_frequency_residuals.chart.json
```

每张结果图成对保存 PNG/PDF；单面板标定图的 `<stem>.chart.json`（`chart_id` 为去掉 `.png` 的文件名）供历史页 ECharts 交互展示。多面板频响网格为每个主场电流点保留一个面板，超出交互模板两个面板上限，只写 PNG/PDF。旧运行没有 `.chart.json` 时历史页继续显示原 PNG，不批量补生成；重新分析后才补齐。

采集与离线分析入口分别为 `experiments/Mx_Main_Field_Calibration.py` 和 `experiments/Mx_Main_Field_Calibration_plot.py`。

## 模块与可执行流程

`lab_workflows/experiment_modules/mx_main_field_calibration/` 中，`preparation.py` 负责预检、连接、时钟、固定条件与恢复，`rf_source.py` 按 `Y_magnetic_field` 映射解析实际射频源并包装线圈驱动（DG 通道或 MFLI 信号输出），逐频点同步读出振荡器，`excitation.py` 负责 Pump 激励和 Y RF/解调准备，`acquisition.py` 负责逐电流、逐频点采集与写盘。`workflow.py` 只编排完整运行及分步会话；两种入口调用同一业务。`analysis_steps.py` 保留原 Lorentzian 与加权线性算法，`analysis_plotting.py` 负责论文图，`analysis.py` 编排独立分析。

| 节点 | 操作与前置 |
| --- | --- |
| A01 | 无硬件启动预检；参数、映射端点及锁相能力不通过时不连接 |
| A02 | A01 后连接设备，回读 GS200 的完整运行前状态，保存本轮参数快照 |
| A03 | A02 后统一写入并严格回读参考时钟 |
| A04 | A03 后辅助场归零、设置 Pump/Probe 光功率与 GS200 限流 |
| A05 | A04 后只下发 TEC UI 目标温度，连接失败告警跳过 |
| A06 | A05 后设置 Pump 连续载波与常开门控 |
| A07 | A06 后经 Y 线圈驱动准备 Y 射频正弦（DG4000 通道或 MFLI Signal Output 1）及读出解调，记录实际采样率 |
| A08 | A07 后执行电流×局部扫频；每次尝试完整保存，标准差门槛用尽则停止后继 |
| A09 | A08 后归零关闭辅助场与 RF，恢复 GS200 初态并封存本轮 |
| A10 | 无前置的安全结束；结束会话并断开 TEC，其他连接按原策略保留 |

A09 恢复 GS200 模式、量程和限流后，A04 及后继标记为需要重新准备。每轮重采创建新目录，保留之前的参数和 `raw/`，不会复用旧目录写入。等待下一步期间仍持有全局硬件锁并保持已写入输出；结束会话、取消、通信 EOF 和后台关闭都会执行安全收尾。恢复错误保存在会话与运行配置，不宣称安全完成。

## GUI 运行与历史

本实验清单显式声明 `run_step_id=A08`、`finish_step_id=A10`，不按编号或位置猜测角色。旧服务缺字段时阻止新分步执行，仍可恢复任务、取消和安全结束；“执行完成”不代表科学质量合格，诊断提示不新增硬件阻断。产物只按执行记录展示，不补造链接或回写历史元数据。共享参数失效、多参数合并及历史草稿隔离规则见 [GUI 分步契约](../../GUI/README.md#分步流程契约与兼容)。

运行页保留「运行 / 历史」两个主 Tab。流程容器顶部提供保存参数与布局、派生预览、预检、完整运行、取消及任务状态；采集与独立分析按两列显示，窄屏自动单列。参数在实际设置或使用它的节点内按基础/高级分类编辑；RF_SOURCE 在 A02/A07 共用，切换射频源会使 A02 及后继失效，且必须在结束当前会话后重新连接；共享的 Y RF 幅度及预测参考频率在 A07/A08 使用同一份值，光功率和 TEC 目标温度只在初始化节点编辑。

空闲会话修改参数后显示未应用草稿及预计失效步骤，应用只更新参数和失效状态，必须显式选择重跑。还原草稿可清除失效预览；保存默认值同时保存统一分类偏好。刷新页面恢复存活会话，后台重启不从磁盘恢复硬件。可从流程容器下载实验包内的可编辑 [Excalidraw 原图](../../lab_workflows/experiment_modules/mx_main_field_calibration/workflow.excalidraw)。

独立分析依次为 B01 配置与原始频扫资格、B02 逐电流 Lorentzian 中心、B03 加权线性标定与磁场换算、B04 报告与结果图。B03 可覆盖 `GYROMAGNETIC_RATIO_HZ_PER_NT` 与 `LINEAR_R_SQUARED_MIN`，不改写采集参数；重算只归档受影响阶段及后继，仍使用的 B02 曲线输入保持原位。标定质量是否通过与分析是否完成分别记录，质量未通过也保存 NaN、排除原因和诊断图。

分析对象默认是下一次实验的自动分析设置，也可选择已结束的具体运行目录。每个目录保存独立分析草稿与阶段状态，切换对象不会覆盖下一次实验参数；编辑历史目录时保存默认值，仍只保存下一次实验参数和分类。历史列表读取本实验目录中的参数快照与实际 `results/` 文件，支持查看、填回和重新分析；填回不会自动保存或启动。正在写入的目录拒绝分析。

新增运行记录 `raw_format_version=1`，参数 `schema_version` 独立管理。原 ID、`data_type`、目录和结果文件名保留；已记录本实验 ID 或 `data_type` 的旧目录支持缺少原始格式标记，以及缺少总索引时从已完成 `current_*/frequency_scan.npz` 重建。未知身份与未知格式明确拒绝，不改写历史原始数据。

## 安全结束状态

运行前记录 GS200 的源模式、电流设定、输出开关、量程和限流。正常、取消或异常结束后均恢复该状态；Z 辅助场、X 场与 Y RF 归零关闭，温控恢复为 5 V DC、Output ON。X/Y/Z 由各自线圈驱动 `safe_off`：MFLI 射频模式先关闭 Signal Output 1 并回读，再把输出混频幅度与偏置归零并逐项回读；DG4000 射频模式按 `Y_magnetic_field` 通道归零关闭。Pump/Probe 光功率、Pump 载波/门控和 锁相放大器 配置按标准策略保留，正常结束只断开 TEC。

Pump 收尾沿用最近成功执行 A06 的载波与门控参数；应用参数但尚未重跑 A06 时，结束会话不会将新值写入仪器。实际重跑 A06 后才更新该保留基线；尚未执行 A06 时沿用会话初始参数的原有收尾策略。
