---
title: Y 偏置 K0 优化与 1500/2000/3000 mVpp 高幅度验证
conclusion: 300/600/1000 mVpp 下 K0 均未表现出显著 Y 偏置峰，最低相位底噪分别位于 Y≈140/160/180 mV；1500 mVpp 最优 Y=220 mV，与线性预测 220.8 mV 相差 0.8 mV。2000/3000 mVpp 最优 Y 分别为 290/410 mV，逐步偏离原线性；九点合并拟合为 Yopt=101.7+0.0961 A_RF，R²=0.980。4000 mVpp 实测最优 Y=760 mV，偏离过大，未并入总关系图与线性拟合。X=0 足够。
data:
  - rf_phase_sensitivity/1208_193411–1209_015239（本轮 67 点，逐条见 manifest_*.json）
  - rf_phase_sensitivity/1209_124321–1209_133504（1500 mVpp 九点验证，逐条见 manifest_1500.json）
  - rf_phase_sensitivity/1209_140558–1209_144950（2000 mVpp 九点验证，逐条见 manifest_2000.json）
  - rf_phase_sensitivity/1209_151119–1209_162530（3000 mVpp 十四点验证，逐条见 manifest_3000.json）
  - rf_phase_sensitivity/1209_163152–1209_193254（4000 mVpp 三十二点验证，逐条见 manifest_4000.json）
---

# Y 偏置 K0 优化

## 问题与判据

目标是把 A04 局部标定给出的过零斜率 K0 做大，同时记录相位底噪与解调电压噪声。最低相位底噪不等于最大 K0；1000 mVpp 历史数据中的超低底噪点伴随 K0 低约 13–17%，不直接作为最大斜率点。

- 主指标：K0（mV/rad）最大。
- 辅助指标：1–1000 Hz 最低 100 个 1 Hz 频点的相位底噪中位（µrad/√Hz）。
- 解调电压噪声：底噪 × K0 / 1000（µV/√Hz）。
- 成功判据：每点 `completion_status=completed`、安全收尾完成、离线分析产出 K0；首次失败即停。

## 历史预测

历史数据取每个 Y 行全部 X 点的 K0 均值；600 mVpp 只用 Y=100–125 mV 同轮主网格拟合高斯宽峰，峰心 119.8 mV；1000 mVpp 先按行内中位数排除孤立低 K0 点，再用 115–125 mV 常数平台，工作点取中心 120 mV。拟合结果与排除清单见 `figures/history_fit.json`。

## 采集口径

- 实验：运行目录 GUI 中的 `rf-phase-sensitivity`，每点完整 A01–A07。
- 固定：Y RF 5 kHz；主磁场 −0.028 mA；Z 190 mA / 20 Vpp / 9 µs；X=0；`SET_TEC_TARGET=false`。
- A05：10/103/203 Hz，每点 1.2 s；A06：6 段 × 4 s；动态采样率 20 kSa/s。
- COM13 温控缺失，用户明确允许按开环继续；不下发 TEC 目标温度。
- 300 mVpp：先扫 Y=60–160 mV，再在 95–110 mV 做 1 mV 细扫，并在 Y=105 重复三次。
- 600/1000 mVpp：先验证 Y=115/120/125 mV 与 X=±5 mV，再扩展至 105–220 mV，最后在灵敏度转折区精测。

## 最终结果

| 幅度 | 推荐 Y | 该点 K0 (mV/rad) | 最低相位底噪 (µrad/√Hz) | 判读 |
| --- | ---: | ---: | ---: | --- |
| 300 mVpp | +140 mV | 1275.5 | 9.48 | 灵敏度最佳；K0 与全范围散布无可分辨差异 |
| 600 mVpp | +160 mV | 2620.4 | 4.88 | 灵敏度最佳；Y=165–175 mV 已回升 |
| 1000 mVpp | +180 mV | 4206.9 | 3.04 | 灵敏度最佳；Y=185–195 mV 已回升 |
| 1500 mVpp | +220 mV | 5356.3 | 2.242 | 线性预测 220.8 mV；5% 近最优区 200–230 mV |
| 2000 mVpp | +290 mV | 5393.2 | 1.944 | 原线性预测 257.3 mV；5% 近最优区 270–300 mV |
| 3000 mVpp | +410 mV | 3843.0 | 1.387 | 原线性预测 330.3 mV；Y≥420 mV 底噪回升 |

300 mVpp 的 K0 在 Y=60–160 mV 为 1259.8–1286.0 mV/rad；95–110 mV 细扫仅约 1.4% 跨度，Y=105 三次重复为 1274.3/1280.6/1273.5。Y=150 的 1301.0 是单次最大值，未超过重复性判据，不作为独立最优点。600/1000 mVpp 在当前轮次分别整体比历史低约 13% 和 16%，115–125 mV 均只给出近似平台。

最低相位底噪的 Y 偏置随射频幅度从 140 移到 160、180 mV，与实验者观察到的上移趋势一致；本轮 K0 本身没有同样的显著移动。X=±5 mV 的检查在各幅度均只改变 K0 不到 0.6%，继续使用 X=0。

### 1500 mVpp 线性关系验证

在 X=0、Y=180–260 mV（步长 10 mV）下完成九点扫描。最低相位底噪出现在 **Y=+220 mV**，对应 K₀=5356.3 mV/rad、底噪=2.242 µrad/√Hz、解调电压噪声=12.010 µV/√Hz；用最低点及左右邻点二次拟合得到谷底 **220.29 mV**。线性拟合预测为 220.8 mV，实测离散最优点残差 **−0.8 mV**。九点合并拟合为 `Yopt = 111.5 + 0.07264 A_RF`，`R²=0.986`。

1500 mVpp 下 K₀ 从 Y=180 mV 的 5514.6 单调降到 260 mV 的 5096.8 mV/rad，而底噪在 220 mV 触底后回升，再次说明灵敏度最优 Y 不是最大 K₀ 点。5% 近最优区为 200–230 mV。

![1500 mVpp 的 K0 与相位底噪验证](<D:/Code/exp_agent/scripts/rf_phase_sensitivity/20261208_y_bias_k0/figures/validation_1500_k0_floor.png>)

图：1500 mVpp 下 K₀ 与相位底噪随 Y 偏置的变化；橙色虚线为原线性预测，灰色点线为实测最低底噪点。

### 2000 mVpp 线性关系验证

在 X=0、Y=220–300 mV（步长 10 mV）下完成九点扫描。最低相位底噪出现在 **Y=+290 mV**，对应 K₀=5393.2 mV/rad、底噪=1.944 µrad/√Hz、解调电压噪声=10.482 µV/√Hz；二次拟合谷底为 **291.78 mV**。原线性预测为 257.3 mV，实测离散最优点残差 **+32.7 mV**，5% 近最优区为 **270–300 mV**。加入 2 V 点后，八点合并拟合变为 `Yopt = 107.7 + 0.0840 A_RF`，`R²=0.978`，说明高幅度端已明显偏离原线性。

2000 mVpp 下 K₀ 从 Y=220 mV 的 5927.6 单调降到 300 mV 的 5292.9 mV/rad，底噪在 290–300 mV 形成平台，灵敏度最优仍由读出噪声谷底决定。

![2000 mVpp 的 K0 与相位底噪验证](<D:/Code/exp_agent/scripts/rf_phase_sensitivity/20261208_y_bias_k0/figures/validation_2000_k0_floor.png>)

图：2000 mVpp 下 K₀ 与相位底噪随 Y 偏置的变化；橙色虚线为原线性预测，灰色点线为实测最低底噪点。

### 3000 mVpp 高幅度验证

在 X=0、Y=320–450 mV（步长 10 mV）下完成十四点扫描。最低相位底噪出现在 **Y=+410 mV**，对应 K₀=3843.0 mV/rad、底噪=1.387 µrad/√Hz、解调电压噪声=5.330 µV/√Hz；原线性预测为 330.3 mV，残差 **+79.7 mV**。Y=420–450 mV 的底噪回升到 4.87–5.09 µrad/√Hz，谷底已被夹住。加入 3 V 点后，九点合并拟合变为 `Yopt = 101.7 + 0.0961 A_RF`，`R²=0.980`。

Y=420–450 mV 的 Lorentzian 频响拟合未收敛，底噪汇总已自动回退到原始相位 ASD；回退后这些测点有效，并显示明显的高偏置退化。

![3000 mVpp 的 K0 与相位底噪验证](<D:/Code/exp_agent/scripts/rf_phase_sensitivity/20261208_y_bias_k0/figures/validation_3000_k0_floor.png>)

图：3000 mVpp 下 K₀ 与相位底噪随 Y 偏置的变化；橙色虚线为原线性预测，灰色点线为实测最低底噪点。

### 4000 mVpp 高幅度验证

为检验 3 V 后最优 Y 的上移是否继续，在 X=0 下先扫描 Y=460–650 mV（步长 10 mV），再以 20 mV 步长扩展到 800 mV，最后在 730–790 mV 精测，共三十二点。最低相位底噪出现在 **Y=+760 mV**，对应 K₀=1960.3 mV/rad、底噪=5.617 µrad/√Hz、解调电压噪声=11.011 µV/√Hz；二次拟合谷底为 **758.90 mV**。原线性预测为 403.3 mV，残差 **+356.7 mV**；5% 近最优区为 **750–800 mV**。该点偏离主线过大，未并入总关系图与线性拟合；主线仍采用截至 3 V 的 `Yopt = 101.7 + 0.0961 A_RF`，`R²=0.980`。

4 V 下 K₀ 从 Y=460 mV 的 3077.8 单调降到 800 mV 的 1850.9 mV/rad，底噪在 760 mV 触底；最低底噪高于 3 V 的 1.387 µrad/√Hz，灵敏度不再随射频幅度单调改善。

![4000 mVpp 的 K0 与相位底噪验证](<D:/Code/exp_agent/scripts/rf_phase_sensitivity/20261208_y_bias_k0/figures/validation_4000_k0_floor.png>)

图：4000 mVpp 下 K₀ 与相位底噪随 Y 偏置的变化；橙色虚线为原线性预测，灰色点线为实测最低底噪点。

![本轮 K0 与相位底噪](<D:/Code/exp_agent/scripts/rf_phase_sensitivity/20261208_y_bias_k0/figures/final_k0_floor_vs_y.png>)

图：上排为本轮 K0，下排为相位底噪；虚线分别标出各幅度的最大 K0 与最低底噪测点。

![合并历史与本轮的最优 Y–幅度关系](<D:/Code/exp_agent/scripts/rf_phase_sensitivity/20261208_y_bias_k0/figures/optimal_y_vs_rf_amplitude.png>)

图：10/50/150 mVpp 沿用历史六幅度扫描，300/600/1000 mVpp 采用本轮同轮结果，1500/2000/3000 mVpp 为高幅度验证点；4 V 异常点未并入。左图横轴为线性刻度，右图横纵轴均为对数刻度，灰色虚线为斜率 −1 参考，误差棒为近最优区域而非置信区间。

### 全幅度统一对照

![10–4000 mVpp 全幅度 K0 与相位底噪](<D:/Code/exp_agent/scripts/rf_phase_sensitivity/20261208_y_bias_k0/figures/all_intensities_k0_floor.png>)

图：每行一个射频幅度，左列为 K0、右列为相位底噪；灰色虚线分别标出该幅度的最大 K0 与最低底噪 Y。10/50/150 mVpp 取历史网格，300/600/1000 mVpp 取本轮 67 点，1500–4000 mVpp 取对应验证汇总。每个 Y 上多个 X 点先聚合为 K0 中位数和底噪最小值，完整范围与运行目录保存在 `figures/all_intensities_summary.csv`，图中不绘制离群误差棒。

## 任务与安全状态

| 阶段 | 后台任务 | 结果 |
| --- | --- | --- |
| 300 粗扫 | `pwsh-064554b12308445d` | 10 点，退出码 0 |
| 300 细扫 | `pwsh-ffdd8ed36ffd4e89` | 19 点，退出码 0 |
| 600/1000 首轮验证 | `pwsh-8520aa830ba341bf` | 12 点，退出码 0 |
| 宽范围复核 | `pwsh-328cd6e84d2c4dfe` | 12 点，退出码 0 |
| 高偏置补测 | `pwsh-003364569f704cb9` | 8 点，退出码 0 |
| 转折精测 | `pwsh-bdf201ff54ab4eb4` | 6 点，退出码 0 |
| 1500 mVpp 首轮 | `pwsh-20be81ca22f54826` | Y=180 成功；Y=190 因 10 V 偏置回读量化超原容差停止，安全收尾完成 |
| 1500 mVpp 恢复 | `pwsh-1adecbae9b7b40f5` | 190–260 mV 八点全部成功，退出码 0 |
| 2000 mVpp 验证 | `pwsh-4ec461bfd1784f7d` | 220–300 mV 九点全部成功，退出码 0 |
| 3000 mVpp 验证 | `pwsh-f7b8a53808a1456f`、`pwsh-bdb52150f4f54390` | 320–450 mV 十四点全部成功，退出码 0 |
| 4000 mVpp 验证 | `pwsh-cbfba18dd33e4616`、`pwsh-a1faf83944b647f6`、`pwsh-87da384c67ba4e65`、`pwsh-6ed15e9803774f1e`、`pwsh-e45af757b309415f` | 460–800 mV 三十二点全部成功，退出码 0 |

全部 67 个 GUI 任务的 A01–A07 与安全收尾完成；1500/2000 mVpp 验证的十八个有效测点也全部 `completed`、`quality_passed=true`、`result_status=complete` 且安全收尾完成。最终 GUI 状态 `hardware_busy=false`、无排队任务、无活动数据类型。运行目录 `data/` 中的逐点 `experiment_config.yaml`、原始 NPZ 和分析产物均保留。

## 已知限制

- 气室温度开环，跨轮绝对 K0 不可直接比较；本轮形状判断以同轮连续测点为主。
- 600/1000 mVpp 当前轮次的 K0 平台低于历史值，具体光路或原子工作点变化原因未定。
- 最低底噪采用 1–1000 Hz 内最低 100 个频点的中位数，是宽频带统计指标，不等同于某一固定窄频段灵敏度。

## 脚本

- `driver.py`：按显式 plan 逐点调用 GUI、分析并记录；首次失败停止，不自动重试。
- `analyze.py`：历史行均值拟合、本轮 67 点汇总、四面板历史对照与六面板最终图；默认只读取显式六份本轮 manifest，最终图通过 `ChartSpec` 输出静态 PNG 与同名 Plotly Sidecar。
- `plot_y_optimum.py`：从历史 `runs_index.csv`、`current_runs.csv` 和验证汇总 JSON 读取代表点，通过 `ChartSpec` 生成最优 Y–射频幅度静态图与同名 Plotly Sidecar；4 V 点默认剔除，可用 `--include-4000` 显式并入。
- `analyze_1500.py`：通过 `--vpp 1500|2000|3000|4000` 分析对应验证扫描，输出最低底噪点、5% 近最优区、二次拟合谷底、相对线性预测残差，并通过 `ChartSpec` 生成静态图与 Sidecar。
- `plot_all_intensities.py`：汇总 10–4000 mVpp 全部强度，按 Y 聚合多 X 点，生成 20 面板统一风格 K0/底噪图、Sidecar 与 `all_intensities_summary.csv`。
- `plan_*.json`：显式测点列表；`plan_1500.json`、`plan_2000.json`、`plan_3000.json`、`plan_4000.json` 及扩展/精测计划分别对应各幅度验证。
- `manifest_*.json`：逐点任务、原始目录、K0、底噪与安全收尾记录。
- `figures/current_runs.csv`：本轮 67 个成功测点的精简表；显式 manifest 顺序固定，复跑字节哈希保持稳定。
- `figures/*.plotly.json`：与静态图同源的交互 Sidecar，记录来源脚本、数据文件与 SHA-256。

复现离线汇总：

```powershell
$env:PYTHONIOENCODING="utf-8"
agent_exp_env/Scripts/python.exe scripts/rf_phase_sensitivity/20261208_y_bias_k0/analyze.py
agent_exp_env/Scripts/python.exe scripts/rf_phase_sensitivity/20261208_y_bias_k0/plot_y_optimum.py
agent_exp_env/Scripts/python.exe scripts/rf_phase_sensitivity/20261208_y_bias_k0/plot_all_intensities.py
```

三条命令均只读原始 manifest 和研究索引，离线生成图；不连接仪器。
