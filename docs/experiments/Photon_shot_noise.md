---
title: 光散粒噪声标定 (ASD 底噪法)
type: experiment_type
description: 关闭 Pump 输出并偏置主场，扫描 Probe 控制电压，采集同一主电压输入的解调 X/Y 时序。运行/历史双 Tab 提供可勾选的采集与独立分析流程图；每条重复恢复温控后保存。离线沿用 Welch PSD、平坦段 ASD 中位数及其重复均值平方的加权线性拟合，导出原四组 PNG/PDF；当前自动化不执行工频陷波积分或热态洛伦兹分离。锁相输入保持高阻与 DC，频谱采用最终实际率。
keywords: [shot noise, calibration, probe power, PSD, welch, notch filter, lock-in, linear fit, bell-bloom, cw-probe, lorentzian fit, S_light decomposition]
version: 4
geometry:
  main_field: Z
  light_propagation: X

scan_mode: point_by_point      # 逐点扫描探测光功率

required_devices:
  - instrument: gs200               # 主磁场（大幅偏置，移开原子共振）
    role: main_field
  - instrument: signal_generator    # Probe 光功率 (DG912 Pro CH2)
    role: laser_probe
    mapping_key: Probe_laser_power
    channels: [2]
  - instrument: signal_generator    # Pump 光功率（关闭，DG912 Pro CH1）
    role: laser_pump
    mapping_key: Pump_laser_power
    channels: [1]
  - instrument: signal_generator    # 温度开关（采集时关闭，消除温控 PWM 磁场干扰）
    role: temp_switch
    mapping_key: Temp_Switch
    channels: [2]
  - instrument: lockin_amplifier    # 锁相放大器（解调时序采集 X/Y 时间序列）
    role: detection
    demod_channels: 1
    signals: [sample.x, sample.y]
    has_daq: true
  - instrument: tec_controller      # 温控器（TEC103）

# ========== mapping.yaml 中的 key ==========
mapping_keys:
  main_magnetic_field:
    role: fixed
    description: "主磁场大幅偏离正常值，使 Ω_L 移出 LIA 探测带宽，隔离原子自旋噪声"
  Probe_laser_power:
    role: scan
    description: "探测光功率，扫描变量。DC 电平控制，范围对应 0~600 μW。Bell-Bloom 模式下为 CW 常开，无频闪调制"
  Pump_laser_power:
    role: fixed
    description: "Pump 光功率，关闭（设为 0 或最小值），确保无极化"
  lockin_demod0:
    role: detection
    description: "同一主电压输入 0 的正交解调 X/Y 时序；Welch PSD→平坦段 ASD 中位数→均值平方拟合，X 为主通道"
  temperature:
    role: fixed
    description: "气室温度（TEC103 控制）"
  Temp_Switch:
    role: temp_gating
    description: "温度开关，采集时关闭以消除温控磁场干扰"

# ========== 固定参数 ==========
fixed_params:
  - main_magnetic_field
  - Pump_laser_power
  - temperature
  - Temp_Switch

# ========== 修复经验 ==========
learned_notes:
  - 扫描前确认 Pump 光完全关闭（隔离度足够），避免残余泵浦引入原子噪声
  - 高功率点若偏离线性，可能是探测器饱和，需降低功率范围或检查 PD 工作点
  - 截距 β 过大说明电子噪声/地回路问题，参考接地排查（3.5 节）
  - 工作光功率应设定在 α·P_probe ≫ β 的范围，散粒噪声高出电子噪声 6~10 dB
  - 温度开关在采集时必须关闭，避免温控 PWM 磁场混入 LIA 信号
  - 采用 Welch PSD + 工频陷波积分法计算噪声功率，可剔除 50 Hz 谐波等窄带技术噪声
  - 通过 PSD 频谱平坦度可验证白噪声假设，若低频翘起则存在 1/f 噪声干扰
  - Bell-Bloom 常开探测：探测光为连续 CW，无频闪调制。热态下 ⟨J⟩=0 无反作用噪声，标定方法与频闪 QND 模式完全一致
  - S_light 的频域确定：取 S_thermal(f) 在 f > 5f_c 的高频平坦段平均值；当散粒噪声高出电噪声 6~10 dB 时，S_light ≈ S_shot，可近似互换
  - 若 DC 附近 (<10 Hz) 存在显著技术 1/f 噪声污染洛伦兹峰，可仅用 f > f_min 数据段拟合（洛伦兹尾部仍能约束 f_c 和 A）
experiment_id: photon-shot-noise
defaults_file: params/experiments/photon-shot-noise.yaml
---

# 光散粒噪声标定

## 采集时序与系统稳定

实际 Probe、主场和锁相配置完成后，每条重复独立将 `Temp_Switch` 设为 **0 V DC + output ON**，等待唯一的 `SYSTEM_SETTLE_S`，将 X/Y 采集至内存，恢复为 **5 V DC + output ON**，再经过 `TEMP_RECOVERY_TIME_S` 恢复等待并保存。本实验没有注入 OFF/ON 配对，也没有自动校相。保留每点多条重复与原功率轴；组内仅缓存当前 Probe 点，逐条原子更新，后续取消或失败不丢已读重复。初始化目录及初始配置提前保存；关闭温控窗口内不写文件。

TEC 可连接时只下发界面的目标温度，不启停控制器、不等待达标；连接失败告警并跳过。记录 UI 目标值，未知实测温度为 `null`。GS200 量程、PZT、6221 电流等专用准备等待在温控开启时完成，恢复等待和触发协议等待保留。参数迁移、异常数据保护和适用边界见[统一采集规范](../acquisition_timing.md)。


## 锁相采集方式与实际速率

光子噪声使用 `HF2_DEMOD_RATE` 请求率、`ACQ_DURATION` 时长和 `HF2_DEMOD_IDX` 解调器。单次样本读取保持原行为；有可选阶段时，仅预检本轮启用的时序采集。

时序复用设备库全局 `acquisition_mode`：自动时 HF2 用 DAQ，MFLI 请求 ≤70 kSa/s 用 DAQ、>70 kSa/s 用 Scope；显式模式优先。解调 Scope 需要 MF-DIG，限无触发、单解调器、单段及设备内存；不支持的要求在输出启动前拒绝。Scope 档位按最近值选择，分析使用返回的最终实际率和真实时间轴。原文件名、信号键和目录保留，NPZ 新增模块/速率/时长/派生关系快照，`.npy` 配套 `_acquisition.npz` 旁文件；旧数据缺新字段时沿用原运行快照。预检与日志显示模块及速率，停流恢复和量程规则见[公共采集说明](../instruments/lockin_amplifier.md#解调时序的模块选择)。

当前参数由强类型模型显式声明，GUI「保存参数与布局」实际写入[默认参数文件](../../params/experiments/photon-shot-noise.yaml)。保留原 `PROBE_POWER_*`、`HF2_*`、`FIXED_PARAMS.*`、`PSD_NPERSEG`、`RUN_TAG` 等外部键；参数 schema 为 v2，旧 `PROBE_SETTLE_TIME` 迁移到 `SYSTEM_SETTLE_S`，显式新键优先。原脚本内固定恢复等待现为 `TEMP_RECOVERY_TIME_S`；独立分析允许覆盖 `PSD_NPERSEG`、`FLAT_FREQ_FRACTION` 与 `FIT_START_IDX`。单次参数以对应运行目录的 `experiment_config.yaml` 为准，不用当前默认值替代历史快照。

锁相输入初始化复用 `lab_workflows.steps.initialize_lockin_inputs()`：连接后统一关闭全部主电压输入的 50 Ω 终端和 AC 耦合，使用高阻、DC 耦合；量程与差分设置按实验参数配置。后续校相、回环和采集配置保持这两项关闭。旧耦合/阻抗参数键仍可读取，但统一归一到关闭值，GUI 不再提供开启选项。

## 锁相设备与启动检查

本实验使用设备库中全系统选择的 HF2 或 MFLI；切换入口为「仪器控制 → 设备库 → 锁相放大器」。主探测信号接所选设备的主电压输入，保留原解调器索引。启动前检查频率与通道能力；MFLI 连接后回读实际选件，EXT 时钟须核对 10 MHz 接线和锁定。历史 `HF2_*` 参数与 `hf2_configuration` 键继续兼容，代表本次实际选择的设备。具体差异、数据速率和安全范围见 [锁相接口说明](../instruments/lockin_amplifier.md)。

## 原理

改变主磁场大小，将原子自旋的 Larmor 频率移出锁相放大器探测带宽，此时 LIA 输出 X 的 PSD 主要由光散粒噪声与电噪声构成。

**核心公式**：

$$
\mathrm{Var}(X) = \alpha P_{\text{probe}} + \beta \tag{3.1}
$$

- $\alpha$：散粒噪声转换系数
- $\beta$：系统电子噪声底噪截距

```
    方差
     ↑
     |         *  线性区（散粒噪声主导）
     |       *    ← 工作区间
     |     *      
     |   *        
     | *          

     |__________  截距 β = 电噪声底
     +------------→ 探测光功率
```

**验证标准**：工作光功率应设定在 $\alpha P_{probe} \gg \beta$ 的范围，使散粒噪声高出电子噪声 **6~10 dB**。

### S_light 的分解

LIA 输出的总光噪声本底 $S_{\text{light}}$ 由两部分构成：

$$
S_{\text{light}} = S_{\text{shot}} + S_{\text{elec}}
$$

| 分量 | 来源 | 频率特征 | 与光功率关系 |
|------|------|---------|------------|
| $S_{\text{shot}}$ | 光散粒噪声（量子噪声） | 白噪声（平坦） | $\propto P_{\text{probe}}$ |
| $S_{\text{elec}}$ | 电子学噪声（探测器暗电流、放大器噪底等） | 白噪声（平坦） | 与光功率无关 |

> **重要区分**：$\tilde{\kappa}^2$ 是相对于纯散粒噪声 $S_{\text{shot}}$ 定义的（$\tilde{\kappa}^2 = \Delta\mathrm{Var}/\mathrm{Var}(S_y^{\text{light}})$），乘法因子必须用 $S_{\text{shot}}$，因为电噪声不参与光-原子耦合。当散粒噪声高出电噪声 **6~10 dB** 时，$S_{\text{light}} \approx S_{\text{shot}}$，两值可近似互换。若电噪声不可忽略，需从 $S_{\text{light}}$ 中先减掉 $S_{\text{elec}}$ 得到 $S_{\text{shot}}$。

### Bell-Bloom 常开探测下的 PSD 谱形

在原子磁力仪的 Bell-Bloom 工作模式下，探测光**连续 CW 照射**（无频闪调制）。当主磁场恢复正常、原子自旋噪声进入 LIA 带宽后，解调后的自旋噪声 PSD 呈以 DC 为中心的**洛伦兹线形**（非白噪声）：

$$
S_{\text{thermal}}(f) = S_{\text{light}} + \tilde{\kappa}^2 \cdot S_{\text{shot}} \cdot \frac{5}{4} \cdot L(f; T_2) \tag{3.6a}
$$

其中洛伦兹线形函数 $L(f; T_2) = \frac{2T_2 / \pi}{1 + (2\pi f T_2)^2}$，归一化积分为 1，FWHM = $1/(\pi T_2)$。

实测 PSD 谱线的物理解释：

| 分量 | 谱特征 | 物理解释 |
|------|--------|---------|
| $S_{\text{light}}$ | 平坦白噪声底 | 光散粒噪声 + 电噪声本底（与频率无关，常数） |
| 原子噪声洛伦兹 | 中心在 DC，FWHM ~ 1/(πT₂) | 热态投影噪声的频域映射 |
| 离散尖峰 | 窄带线（50 Hz 及谐波等） | 技术噪声，需在积分前剔除 |

光散粒噪声标定在此框架中的作用是**确定 $S_{\text{light}}$ 和 $S_{\text{shot}}$ 的绝对值**（通过功率扫描 + 线性拟合），为后续 PNL 和 $\tilde{\kappa}^2$ 标定提供噪声基准。

## 模块化执行与交互流程图

本实验清单显式声明 `run_step_id=A07`、`finish_step_id=A08`，不按编号或位置猜测角色。旧服务缺字段时阻止新分步执行，仍可恢复任务、取消和安全结束；“执行完成”不代表科学质量合格，诊断提示不新增硬件阻断。产物只按执行记录展示，不补造链接或回写历史元数据。共享参数失效、多参数合并及历史草稿隔离规则见 [GUI 分步契约](../../GUI/README.md#分步流程契约与兼容)。

采集薄入口为 [Photon_shot_noise.py](../../experiments/Photon_shot_noise.py)。实现位于
[`lab_workflows/experiment_modules/photon_shot_noise/`](../../lab_workflows/experiment_modules/photon_shot_noise/)：
`preparation.py` 管预检、连接、时钟及锁相准备，`acquisition.py` 管扫描和故障抢救，
`analysis_steps.py` 管原科学计算，`analysis_plotting.py` 管科研绘图，
`workflow.py` / `analysis.py` 仅编排；完整与分步运行共用同一业务实现。

| 节点 | 输入与前置 | 实际操作、产物与门槛 |
|---|---|---|
| A01 预检 | 无 | 参数、映射冲突、安全限值、锁相频率与 DAQ/Scope 能力检查；不连接仪器 |
| A02 连接与输入初始化 | A01 | 按 resource 复用、按映射路由；主输入 DC/高阻，TEC 失败告警跳过 |
| A03 时钟同步 | A02 | 设备库参考时钟全部覆盖并严格回读，失败停止 |
| A04 固定输出 | A03；主场、Pump、Probe 起点、温控协议 | Pump 输出 OFF，Probe DC + ON，GS200 偏置主场，温控恢复 ON |
| A05 TEC 目标 | A04；UI 目标温度 | 仅设温，不启停或判稳，实际温度未知记 null |
| A06 锁相准备 | A05；HF2 参数、采集时长 | 实际下发输入量程与振荡器频率，配置单解调器 X/Y；保存量程、时间常数的请求值与设备取整实际值，后续回读与本轮实际配置一致才允许扫描 |
| A07 Probe 扫描与本轮收尾 | A06；扫描轴、重复、等待、标签 | 每条重复独立门控，恢复后原子保存；保留坏记录 NaN，取消不吞掉；收尾失败不封存完成 |
| A08 安全结束 | 无前置 | 可随时结束空闲会话；执行中使用取消，结束前完成安全恢复 |
| B01 PSD/ASD | 已结束的明确目录；Welch、平坦段比例 | 先核对身份、raw、索引、实际率与网格，再归档；输出 `noise_statistics.npz` |
| B02 加权拟合 | B01；拟合起始索引 | 对 ASD 重复均值的平方拟合；X/Y 各至少 3 个有效正权重点；保存 `fit_summary.json`，不合格阻断 B03 |
| B03 导出 | B02 | 原四组 PNG/PDF 与 `analysis.yaml`；不改变采集文件 |

GUI 路由为 `/experiments/photon-shot-noise`，主 Tab 只有「运行／历史」。
运行页顶部集中保存参数与布局、派生预览、预检、完整运行及任务状态；采集／分析为桌面两列。
节点参数支持基础／高级分类；采集时长和请求率在准备与扫描节点共享，目标温度仅在设温节点编辑。
修改后显示草稿与预计失效范围，应用参数不会自动写仪器，必须显式勾选并重跑；
缺前置不自动补选。A07 完成本轮收尾后再次扫描须重新执行 A06，并新建运行目录，旧 raw 不覆盖。
等待下一模块时仍保持连接、输出并占用全局硬件锁；刷新恢复存活会话，后台重启不恢复硬件。
可下载[可编辑流程图原图](../../lab_workflows/experiment_modules/photon_shot_noise/workflow.excalidraw)。

分析列默认编辑下一次实验的自动分析设置；选中具体运行目录后，三个分析覆盖值按目录独立保留草稿，
切换对象或 Tab 不混入下一次实验。保存默认值只保存下一次实验参数与统一布局；
历史填回不自动保存或运行。分步分析与「重新分析」共用目录锁；历史浏览和分析均不改原采集配置。
阶段以配置、raw 内容和产物 SHA 指纹判断有效性，重算仅归档本阶段与后继，不移动仍使用的 B01 输入。

### 收尾与故障边界

正常、取消、异常、stdin EOF 和后台关闭均先恢复温控，再释放硬件锁；只断开 TEC，
保持已执行的主场、Probe、Pump OFF 及锁相设置，不把未重跑的参数草稿用于收尾。
时钟回读失败在必要恢复后释放已连接通信资源。温控恢复或断开失败不能报告安全成功。
每条读取成功后即注册延迟保存；恢复失败仍尽力抢救，写盘／替换失败保留旧完整文件并另存
`waveforms_P*_rescue_*.npz`，同时保留原异常，不继续扫描。

### 物理操作背景（不是额外自动执行步骤）

1. 关闭泵浦光和再泵浦光
2. 将主磁场（本仓库的 Z 主场线圈）大幅改变（使 $\Omega_L$ 偏离锁相参考频率几十 kHz 以上），原子自旋噪声移出 LIA 探测带宽
3. 保持探测光正常开启，探测模式（Bell-Bloom CW 常开或频闪 QND 脉冲）、失谐与正式实验一致
4. 设置一系列探测光功率 $P_{probe}$ 梯度（如 0, 50, 100, 200, 400, 600 μW 等）
5. 每个功率点采集 LIA 的 X、Y 双路输出时间序列（1~10 s），计算方差 $\mathrm{Var}(X)$
6. 作 $\mathrm{Var}(X)$ vs $P_{probe}$ 图，线性拟合得到 $\alpha$ 和 $\beta$

### Bell-Bloom 模式下的 Var(X^light) 测量细节

| 步骤 | 操作 |
|------|------|
| 泵浦光 | 关闭 |
| 探测光 | **CW 常开**，保持与正式实验相同的功率和失谐 |
| 主磁场（Z） | **大幅改变**，使 Ω_L 偏离 LIA 参考频率几十 kHz，原子噪声移出带宽 |
| 其他 | 等待热平衡（≥ 5×T₁）后采集 LIA X(t) 和 Y(t) 时间序列 |

> **Bell-Bloom CW 常开 vs 频闪 QND**：散粒噪声标定中，探测模式必须与正式实验一致。Bell-Bloom 模式使用连续 CW 探测（无频闪调制），频闪 QND 使用脉冲探测（D≈0.1）。两种模式在此步骤的操作流程完全一致——唯一区别是探测光的调制方式。热态下（Pump 关闭）⟨J⟩=0，无反作用噪声，因此两种模式的标定结果可直接沿用。详见 `../主要参数实验标定.md` 3.4.1c 节。

### 采集前确认解调相位

X 路应与 $\hat{J}_z'$ 对齐（$\phi_0$ 已调至使自旋进动信号最大化的方向）。采集后可通过**数值正交旋转**——在软件中对 (X,Y) 做线性组合旋转，遍历相位角找到使一方差最大的方向——来验证相位对准是否正确。

## 采集信号链路

```
平衡探测器 → LIA(混频+LPF, BW~2kHz) → X(t) → DAQ → 采集
                                     → Y(t) → DAQ → 采集
```

LIA 解调后信号已在 DC 附近（Larmor 分量被移至零频），频谱范围由 LIA 的 LPF 带宽决定（~2 kHz），采样率只需满足解调后带宽的 Nyquist 准则。

## 数据采集参数建议

| 参数 | 建议值 | 说明 |
|------|--------|------|
| 采集通道 | X 和 Y 双通道 | X 为主通道，Y 用于验证 |
| 采样率 | ≥ 5 × f_LPF（~10 kSa/s） | LIA 输出带宽 ~2 kHz |
| 单次采集时长 | 1~10 s | 兼顾统计精度和低频漂移 |
| 采集重复次数 | ≥ 20 次 | 确保方差的统计稳定性 |
| 探测光功率点数 | 6~8 点 | 覆盖从零到正常工作功率 |
| FFT 频率分辨率 | ≤ 5 Hz（Bell-Bloom 模式） | 需满足 Δf ≪ f_c（T₂=3 ms 时 f_c≈53 Hz），以分辨洛伦兹线形的低频结构 |

## 数据分析

结果图统一通过 `lab_workflows.plotting` 的 `paper` 配置导出同名 PNG（300 dpi）和 PDF；原 PNG 文件名继续用于历史预览。默认固定画布，英文标注，图幅和导出约定见[科研绘图规范](../plotting_style.md)。重新分析生成新图，原始数据和数值结果字段保持原有契约。

四张结果图均为单/双 Y 轴面板，交互模板可忠实表达，另写同源交互数据
`results/<stem>.chart.json`（`chart_id=<stem>`、`static_name=<stem>.png`，如
`shot_noise_x.chart.json`、`asd_vs_rms.chart.json`）。交互数据直接从同一 Matplotlib Figure 的
坐标轴、曲线与误差线提取，不重新计算实验量，供历史页 ECharts 展示。旧运行没有 `.chart.json`
时历史页继续显示原 PNG，不批量补生成；重新分析后才补齐。

当前离线入口为 `experiments/Photon_shot_noise_plot.py`，**必须显式指定运行目录**，不再自动选择 latest：

```powershell
agent_exp_env\Scripts\python.exe experiments\Photon_shot_noise_plot.py data\Photon_shot_noise\<run_id>
```

读取该目录的 `raw/scan_meta.npz` 与 `raw/waveforms_P*.npz`。逐条波形沿用 Welch
`nperseg=min(PSD_NPERSEG, 样本数//2)`、density 和常数去趋势，对
`0 < f <= 实际率 × FLAT_FREQ_FRACTION` 的 ASD 取中位数，再对重复记录求均值；
将该均值的平方对 Probe 控制电压作加权线性拟合，权重为 `2 × ASD均值 × 重复SD`。
原 `shot_noise_x`、`shot_noise_y`、`asd_vs_rms`、`psd_white_noise_check` 图名及
`analysis.yaml` 原科学字段保留。当前**不执行**下文的 PSD 陷波积分或热态洛伦兹分离，
这些章节仅介绍可选物理方法。

新原始格式独立为 raw v1，沿用原文件名与 X/Y 矩阵，保存逐条实际率、时间轴和采集元数据，
摘要增加已保存重复计数。兼容已核实的无 raw 标记 schema v1/v2 GUI 快照及旧手工
`scan_params/acquisition_params/fixed_params/hf2_demod/psd_params` 格式；
旧波形缺逐条速率时回退文件 actual_rate，再回退扫描摘要。未知身份／版本、缺失文件、
索引、时长或网格不一致在归档旧结果前拒绝。非有限记录保留 NaN 和有效掩码，不插值；
零／无效拟合权重剔除并记录，X/Y 任一路不足三个有效点则保存质量诊断并阻断出图。

图中 `Mean ± SD` 对应重复记录的 `np.nanstd(..., ddof=0)`，不是 SEM 或置信区间；拟合权重沿用该 SD 经平方变换的一阶传播。ASD 单位为 V/√Hz，PSD 为 V²/Hz，时域标准差标为 AC RMS。横轴是 Probe control voltage (V)，未经独立标定不能直接视为光功率。图例保留拟合名称，完整拟合参数及误差仍在 `analysis.yaml`。

### 方差 vs PSD

物理上两种方法等价（Parseval 定理：$\mathrm{Var}(X) = \int_{0}^{BW} \mathrm{PSD}(f) \, df$），但频域分析提供额外的诊断能力：

| | 直接用 X(t) 求方差 | 先 FFT 求 PSD 再积分 |
|---|---|---|
| **做法** | 对时间序列直接算 $\langle X^2 \rangle - \langle X \rangle^2$ | X(t) → FFT → S(f) → 选定频段积分 |
| **输出** | 一个数 | 一条频谱曲线 → 一个数 |
| **能否剔除技术噪声** | 不能——50 Hz、谐波、EMI 都统一计入方差 | 能——频谱上技术噪声尖峰一目了然，积分时可剔除 |
| **能否验证白噪声假设** | 不能 | 能——可检查 PSD 是否在带宽内平坦 |
| **计算量** | 极小（$O(N)$） | 需 FFT（$O(N\log N)$） |
| **适用场景** | 已知系统噪声纯净时快速估算 | **标定散粒噪声（推荐）** |

### 方法一：PSD 积分法

标准分析流程：

```
X(t) → Welch PSD → S(f)
                      ↓ 工频陷波（剔除 50 Hz 及谐波）
                   S_clean(f)
                      ↓ 频段积分
                   Var(X) = ∫ S_clean(f) df
```

对每个光功率点重复上述流程，得到 Var(X) vs P_probe 数据，再线性拟合。

### 方法二：PSD 直接拟合法（Bell-Bloom 推荐）

Bell-Bloom 模式下可直接从热态 PSD 出发，用洛伦兹拟合分离光噪声本底和原子噪声：

```
X(t) → FFT → S_thermal(f)
                ↓ 减去 S_light（平坦底，常数）
              ΔS(f) = κ̃² · S_shot · (5/4) · L(f; T₂)
                ↓ 洛伦兹拟合 ΔS(f) = A / [1 + (f/f_c)²] + S_offset
              A, f_c
                ↓
         S_PNL(f) = (4/5) · A / [1 + (f/f_c)²]
```

拟合参数与物理量的映射：

| 拟合量 | 物理含义 | 给出 |
|--------|---------|------|
| $f_c$ | 洛伦兹截止频率 $(2\pi T_2)^{-1}$ | $T_2 = 1/(2\pi f_c)$，与 3.4.4 节独立测量值交叉验证 |
| $A = \Delta S(0)$ | DC 处原子噪声峰值 | $\tilde{\kappa}^2 \cdot S_{\text{shot}} \cdot \frac{5}{4} \cdot \frac{2T_2}{\pi}$，含 κ̃² 信息 |
| $\int \Delta S(f)\,df$ | 热态总原子噪声光功率 | $A \cdot \pi f_c / 2 = \tilde{\kappa}^2 \cdot S_{\text{shot}} \cdot \frac{5}{4}$，与公式 (3.8') 自洽 |
| $S_{\text{offset}}$ | 拟合残差白噪声底 | 应 ≈ 0；若非零则存在未被减掉的额外白噪声源 |

**直接拟合法的优势**：

| | 积分法 | 直接拟合法 |
|---|---|---|
| 输出 | 一个数（Var） | **一整条洛伦兹谱** + 三个物理参数 |
| T₂ 验证 | 需额外独立测量 | **从 FWHM 同时获得**，一步交叉验证 |
| 技术噪声 | 需手动剔除尖峰后积分 | 白噪声底 $S_{\text{offset}}$ 作为拟合参数**自然分离** |
| 1/f 噪声判别 | 混入积分无法甄别 | 若低频段偏离洛伦兹即暴露，可仅用 $f > f_{\text{min}}$ 尾部数据拟合 |

### 线性拟合

1. 对每个功率点，计算 $\mathrm{Var}(X)$ 的均值和标准差（来自重复采集）
2. 作 $\mathrm{Var}(X)$ vs $P_{probe}$ 散点图
3. 线性拟合 $\mathrm{Var}(X) = \alpha P_{probe} + \beta$
4. 确认高功率点在线性区内，低功率点不抬升（无额外噪声源）

从拟合结果可直接得到 $S_{\text{shot}}$ 和 $S_{\text{elec}}$：
- **斜率 $\alpha$**：单位光功率的散粒噪声贡献 → $S_{\text{shot}} = \alpha \cdot P_{\text{probe}}$
- **截距 $\beta$**：零光功率时的电噪声 → $S_{\text{elec}}$

### S_light 的频域确定方法

在 Bell-Bloom 模式下，$S_{\text{light}}$ 可从 PSD 高频段直接读取：

1. 取 $S_{\text{thermal}}(f)$ 在 $f > 5f_c$ 的高频平坦段的平均值作为 $S_{\text{light}}$
2. 该值应与 3.4.1a 节单独测得的散粒噪声 PSD 本底一致——不一致则说明电噪声在两次测量间有漂移

### 操作注意点

1. **频率分辨率**：$\Delta f \ll f_c$。T₂=3 ms 时 $f_c$≈53 Hz，需 FFT 分辨率 ≤5 Hz，单次采集时长 ≥0.2 s
2. **DC 附近 1/f 噪声**：若系统在 <10 Hz 有显著技术 1/f 噪声，洛伦兹 DC 部分被污染。此时可仅用 $f > f_{\text{min}}$ 的数据段拟合（洛伦兹尾部仍能约束 $f_c$ 和 $A$）
3. **工频陷波**：Welch PSD 积分前需对 50 Hz 及谐波（100, 150, 200, 250, 300, 350 Hz）做陷波处理，剔除窄带技术噪声

## 常见问题

| 现象 | 可能原因 | 解决 |
|------|---------|------|
| 高功率时偏离线性 | 探测器饱和 | 降低光功率，检查 PD 工作点 |
| 截距过大 | 电噪声/地回路 | 检查接地（参考 3.5 节） |
| 斜率与理论预期不符 | 光路对准偏差 | 检查偏振纯度、光斑与气室匹配 |
| 低功率方差反而增大 | 锁相放大器噪底 | 确认 锁相放大器 输入量程设置合理 |
| 热态噪声比预期小 | 泵浦光泄漏、原子未被完全去极化 | 检查泵浦 AOM 关断隔离度 |
| 热态噪声比预期大 | 环境磁噪声、地回路噪声混入 | 检查接地、磁屏蔽，查看 PSD 是否有技术噪声尖峰 |
| 热态 X/Y 方差差异大 | 解调相位未对准、或系统存在偏振相关噪声 | 检查解调相位，做数值正交旋转验证 |
| PSD 低频段偏离洛伦兹 | 1/f 技术噪声污染 | 仅用 f > f_min 尾部数据拟合，排查噪声源 |
| S_light 两次测量不一致 | 电噪声在两次测量间有漂移 | 检查电子学温度稳定性，缩短两次测量间隔 |
| 频谱上出现窄带尖峰 | 50 Hz 工频、地回路、EMI 耦合 | 检查接地和磁屏蔽，频域陷波剔除尖峰后积分 |

## Bell-Bloom 常开探测与频闪 QND 的本质差异

| | 频闪 QND（脉冲探测） | Bell-Bloom（连续探测） |
|---|---|---|
| 探测光 | 脉宽 ≪ T_L，D≈0.1 | 连续 CW |
| 反作用噪声 (BAN) | 被**主要**限制在正交分量 J_y'（C(D)≪1），不回流 J_z' | 通过 Larmor 进动**持续回流到被测分量** |
| BAN 尺寸 | ∝ C(D)，D→0 时 C→0（实验取 D≈0.1，C≈0.008） | 最大——连续探测等效于 D=1 |
| 对 PNL 标定的影响 | CSS 态下 BAN 混入 J_z' 测量，增大表现噪声 | 同上，BAN 混入更严重 |
| **热态下标定 PNL 仍然有效？** | **是**——关泵浦后无平均自旋，无 BAN | **是**——关泵浦后 ⟨J⟩=0，同样无 BAN |

> **关键结论**：热态下（泵浦光关断）原子平均自旋为零，不存在条件压缩/反压缩，**反作用噪声在这一状态下不会产生**。因此，热态噪声标定 PNL 的方法在两种探测模式下均可直接使用——这是测量流程完全一致的物理原因。Bell-Bloom 下 $\tilde{\kappa}^2$ 的含义是连续探测的有效耦合强度（等效于 D=1 的频闪探测），其值应显著大于脉冲模式。
