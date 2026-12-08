# scripts/_shared：跨实验复用的研究脚本

本目录放不能归到单一 `data_type` 的脚本（约定见 [scripts/README.md](../README.md) 开头）。
索引按单文件条目逐条列出，文件名带同一前缀便于查找。

## rf_amplitude：射频驱动幅度扫描（Mx 标准构型 + Mx 脉冲构型）

把射频驱动幅度 `Y_RF_VPP` 当唯一变量，测相位灵敏度与工作点斜率如何随它变化。
两个构型共用同一套驱动与对照：

| 文件 | 作用 |
| --- | --- |
| `rf_amplitude_scan_common.py` | 统一两构型的产物结构（summary 文件名、K0 位置、谱来源），按强度发现已完成运行 |
| `rf_amplitude_scan.py` | 采集驱动：逐点 `lab_client run` → 运行目录里跑该构型的 `_plot` 离线分析 → 刷新对照 |
| `rf_amplitude_compare.py` | 单构型对照：K0 与四个分频段中位、全部谱叠图、CSV 表 |
| `rf_amplitude_compare_configurations.py` | 两构型并排：左图 1.25–26 Hz 中位数（带标准误）、右图 K0（线性纵轴，带拟合标准误）；另出一张 50–200 Hz 中位数的单幅图。均按强度对齐 |

```powershell
# 采集（开发目录里执行；GUI 在运行目录）
python scripts/_shared/rf_amplitude_scan.py --configuration pulsed --dry-run
python scripts/_shared/rf_amplitude_scan.py --configuration pulsed
python scripts/_shared/rf_amplitude_scan.py --configuration standard --vpp 150,160,170
python scripts/_shared/rf_amplitude_scan.py --configuration pulsed --force --vpp 50

# 离线对照（不连仪器）
python scripts/_shared/rf_amplitude_compare.py --configuration standard --data-root D:/Code/exp_agent_run/data
python scripts/_shared/rf_amplitude_compare.py --configuration pulsed --data-root D:/Code/exp_agent_run/data
python scripts/_shared/rf_amplitude_compare_configurations.py --data-root D:/Code/exp_agent_run/data
```

- `--configuration` 接受简称 `standard`/`pulsed`，也接受实验 ID
  `mx-standard-rf-phase-sensitivity`/`rf-phase-sensitivity`。
- 默认强度序列 20 点：10–100 mVpp 步进 10、150、200、300–1000 mVpp 步进 100；
  `--vpp` 可给任意序列。
- 运行标签固定 `vpp_<mVpp 四位>`（`vpp_0150`），对照默认只收 `vpp_` 前缀，避免混入同目录其他研究。
- `--resume` 是默认行为，判断依据是运行目录本身（已有分析产物 + 同 `CAL_B` + 同标签前缀），
  不依赖 manifest；`--force` 强制重跑。
- 默认输出落在运行目录 `data/<data_type>/_studies/rf_amplitude_scan/<构型>/`（中间产物不进 git）；
  要写进某一轮研究目录用 `--table` / `--figures` 显式指定。
- 口径：每点一轮完整 A01–A06 默认口径，只改 `Y_RF_VPP` 与 `RUN_TAG`；标准构型默认按
  `CAL_B_HZ = 279.7`（−60 Hz 失谐）过滤，脉冲构型不过滤。
- 失败处理：`lab_client` 退出码 2（预检/授权拒绝）或 3（安全收尾异常）立即停止；
  其余失败重试一次，累计连续两点失败停止并保留现场。

### 这一轮的数据与结论

- 标准构型 20 点：[../mx_standard_rf_phase_sensitivity/20261202_rf_vpp_scan/](../mx_standard_rf_phase_sensitivity/20261202_rf_vpp_scan/)
- 脉冲构型 20 点与两构型对照：[../rf_phase_sensitivity/20261202_vpp_scan/](../rf_phase_sensitivity/20261202_vpp_scan/)
- 结论摘要：脉冲构型 K0 随幅度近线性（≈2.4 mV/rad per mVpp），灵敏度单调降到 1 Vpp 的
  4.3 µrad/√Hz；标准构型 K0 在 150 mVpp 见顶后退化，灵敏度 U 形（最好 33.4、1 V 退化到 99.1）；
  两条曲线在约 100 mVpp 交叉。两构型工作点不同（标准 Y 偏置 0、主磁场 +0.426 mA；脉冲默认
  Y 偏置 +105 mV、主磁场 −0.028 mA），对照的是幅度标度行为，不是同工作点绝对值。
- 待查：脉冲构型 40–50 mVpp 附近单轮噪声底散布 17–46%，50 mVpp 的局部高点用单轮数据判不出来。
