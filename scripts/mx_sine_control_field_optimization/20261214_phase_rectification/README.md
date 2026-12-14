---
title: 正弦控制相位整流的整周相图对照
conclusion: 近零主场下，旧幅扫 1 Vpp 整周相图短长轴比为 0.110；粗网格提示需独立寻找局部工作相位。
data:
  - rf_phase_sensitivity/1214_165709_phase_sensitivity
  - mx_standard_rf_phase_sensitivity/1130_161219_lz_vpp050
  - mx_sine_control_rf_phase_sensitivity/1214_143356_mx_sine_phase_noise
  - mx_sine_control_rf_phase_sensitivity/1214_170208_mx_sine_phase_noise
  - mx_sine_control_rf_phase_sensitivity/1214_170634_mx_sine_phase_noise
  - mx_sine_control_rf_phase_sensitivity/1214_171134_mx_sine_phase_noise
  - mx_sine_control_field_optimization/1214_151228_mx_sine_ctrl_opt
  - mx_sine_control_field_optimization/1214_154634_mx_sine_ctrl_opt
  - mx_sine_control_field_optimization/1214_163523_mx_sine_ctrl_opt
  - mx_standard_rf_phase_sensitivity/1203_220420_vpp_0500
---

# 正弦控制相位整流的整周相图对照

比较标准 Mx、π 脉冲、正弦控制及幅扫在射频相位整周内的响应。只读指定运行的 `experiment_config.yaml` 和 `raw/*.npz`，输出放在各输入运行目录之外；请为每次分析指定独立目录。

## 复算（仓库根目录，PowerShell）

```powershell
$data = 'D:/Code/exp_agent_run/data'
$runs = @(
  "$data/rf_phase_sensitivity/1214_165709_phase_sensitivity"
  "$data/mx_standard_rf_phase_sensitivity/1130_161219_lz_vpp050"
  "$data/mx_sine_control_rf_phase_sensitivity/1214_143356_mx_sine_phase_noise"
  "$data/mx_sine_control_rf_phase_sensitivity/1214_170208_mx_sine_phase_noise"
  "$data/mx_sine_control_rf_phase_sensitivity/1214_170634_mx_sine_phase_noise"
  "$data/mx_sine_control_rf_phase_sensitivity/1214_171134_mx_sine_phase_noise"
  "$data/mx_sine_control_field_optimization/1214_151228_mx_sine_ctrl_opt"
  "$data/mx_sine_control_field_optimization/1214_154634_mx_sine_ctrl_opt"
  "$data/mx_sine_control_field_optimization/1214_163523_mx_sine_ctrl_opt"
  "$data/mx_standard_rf_phase_sensitivity/1203_220420_vpp_0500"
)
.\agent_exp_env\Scripts\python.exe scripts/mx_sine_control_field_optimization/20261214_phase_rectification/analyze.py --out "$data/mx_sine_control_field_optimization/_studies/phase_rectification_1214" @runs
.\agent_exp_env\Scripts\python.exe -m pytest -q scripts/mx_sine_control_field_optimization/20261214_phase_rectification/test_analysis.py --tb=short
```

新的逐幅整周运行可单独传一个路径，也可继续追加多个路径。单运行单频时按 Z 幅度绘图，跨条件时使用运行顺序和组号，不把不同运行连成扫描曲线。

## 输入与算法

- 旧模式仅采用 `coarse` 或 `diagram` 组的完整网格，脉冲读取 `burst_command_deg`，其余读取 `command_deg`。三次旧幅扫幅度取 `frequencies[fi].sine_vpp_target`（0.15、0.06、1 Vpp），不取收尾幅度。
- `FULL_PHASE_SCAN=true` 时逐频逐幅核对 `amplitude_grids_vpp` 和 `mx_sine_full_FF_AA_PP.npz` 的频率、幅度与相位指令。独立 0° 复测帧 `mx_sine_scan_repeat_FF_AA.npz` 只用于另查漂移，不计入傅里叶分解或斜率。每组必须从 0° 起等间隔覆盖一周，不插值补全。
- `analyze.py` 取逐帧 X、Y 全时段均值组成复相量 z，以 `fft(z)/N` 的 0、+1、−1 阶给出三分量；`eta` 是 ±1 阶模较小者与较大者之比，`balanced_v` 为较小者的两倍。`higher_rms_v` 为其余阶次平方和开方。`axis_ratio` 为去中心 XY 矩阵的短长奇异值之比，`signed_area_v2` 为有向多边形面积（回环可相消）。
- `kmax_v_per_rad` 是整周网格的周期中心差分模最大值，`best_deg` 为相应相位指令；不能与精扫值直接等同。圆形或弱信号点的峰位、方向和比值可能受噪声支配。不能仅凭平衡度断定物理机制。
- `metrics.csv`、`points.csv`、`harmonics.csv` 按 id 关联，分别给出各组指标和来源、逐相位 XY 与斜率、复谐波表。`plotting.py` 读取表格生成 `absolute.png`（统一坐标）、`normalized.png`（去中心除以最大模）、`components.png`、`phase_map.png`。

## 结果与限制

5 kHz、0.5 Vpp 射频下，标准 Mx（组 9）短长轴比 0.999，π 脉冲（组 0）0.014。近零主场正弦 0.10 Vpp（组 3）为 0.962，而旧幅扫 1 Vpp（组 8）降至 0.110，平衡度 0.809，平衡分量 183.7 mV。组 8 的 15° 网格 XY 斜率峰值为 0.554 V/rad，位于 195°。这是粗网格候选，不是最终最优点，仍需同轮复测与局部细扫，排查漂移、相对相位和高阶畸变。

## 5×5 主场与幅度局部细扫（不做漂移校正）

`python scripts/mx_sine_control_field_optimization/20261214_phase_rectification/fine_grid.py --out <独立研究目录> <行目录1> [行目录2 ...]`。每次传入所有已完成的行；可仅传部分行，热图空白表示尚无数据。固定 5 kHz、Y 0.5 Vpp、XY 零偏置，主场 −27.2 至 −25.2 µA（0.5 µA 步进），每行 Z 2.7 至 3.1 Vpp（0.1 Vpp 步进）。每格 24 个整周点、一次 0° 复测和 61 个细扫点（±15°，0.5° 步进）。

`fine_grid.csv` 保留来源、峰位、复数拟合斜率及残差（V/rad 和 V）、闭合差占整周直径百分比、粗细中心复测差值（V）、平衡分量（V）。用全部 53 个可取完整 ±2° 窗的相位点选取最大 XY 斜率；同点另算 ±1°、±5°，缺完整窗口时留空，不重选。`fine_grid.png` 按行列展示三项指标，星号标记相位候选边界（±13°）。

`surface.json` 的 `observed` 表示实测网格最大点；`valid` 仅表示网格完整、无相位边界、实测峰和严格凹二次面的驻点均在内部。等权系数顺序为 1、x、y、x²、xy、y²，其中 x=(I/µA+26.2)/0.5、y=(Z/Vpp−2.9)/0.1。结合拟合残差、邻点差异和复测判断是否存在可区分的局部峰；本方案无独立参考，不能排除时间漂移，也不能证明全局最优。
