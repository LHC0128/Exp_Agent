# 代码健康度基线

本文件是工具 `tools/code_health.py` 在 2026-12-10 建立的代码健康度基线，机器可读数据在
`docs/code_health_baseline.json`。基线用于给后续重构排序与验收：每次改造前后跑同一命令，
用 `--check` 防止指标退化；一批改造完成并稳定后重新生成基线，把新水平作为下限。

基线扫描根为仓库根目录（JSON 里记作 `"."`），扫描范围是 1254 个 Python 文件与 184 个前端
文件，其中生产代码 1117 个、测试代码 321 个，合计 246636 行。生成命令：

```powershell
python -m tools.code_health --output docs/code_health_baseline.json
```

## 结论

| 指标 | 基线 | 说明 |
| --- | --- | --- |
| 超长文件（>= 400 行） | 生产 83 个、测试 53 个 | 生产超长文件合计 55603 行，超出 399 行门槛 22486 行 |
| 跨文件重复块（>= 8 行且 >= 3 文件） | 329 处，涉及 3477 行 | 合并重复副本约可减少 11473 行；共 1475 处出现位置 |
| 未使用顶层定义 | 21 个（21 个函数、0 个类），364 行 | 其中确认死代码 16 个 / 247 行，待确认 4 个 / 108 行，兼容保留 1 个 / 9 行 |
| 超大函数（>= 80 行） | 生产 192 个、测试 17 个 | 最大的 10 个函数合计 4120 行，平均 412 行 |

主要问题集中在三处：

1. `lab_workflows/experiment_modules` 的跨实验复制：248 处重复块、可合并 8725 行，占全部可合并
   行数的 76%。多个实验模块的 `analysis.py`、`preparation.py`、`workflow.py`、`run_format.py`
   共用同一段编排/分析样板。
2. `scripts/` 下的研究脚本复制：43 处、可合并 1267 行，主要是 `rf_phase_sensitivity` 的采集脚本
   共用安全限值校验、扫描循环、复位与子进程构造样板。
3. `GUI/backend` 的 12 个实验路由模块复制：10 处、可合并 505 行，重复 workflows 列表、
   `run_directory`、`format_block_reason` 校验和 `create_router` 工厂。

## 度量口径与阈值

| 指标 | 默认阈值 | 统计口径与排除 |
| --- | --- | --- |
| 超长文件 | 400 行 | 文件物理行数。排除生成文件 `GUI/frontend/src/types/openapi.d.ts`；`test_*.py`、`conftest.py`、`*.test.*`、`*.spec.*` 单独计数；排除 `old/`、`data/`、`results/`、`tmp/`、`manuals/`、`node_modules`、`agent_exp_env` 与隐藏目录。覆盖 Python 与前端 `.ts/.tsx/.js/.jsx/.vue`。 |
| 跨文件重复块 | 8 行 / 3 个文件 | 去掉行首尾空白并跳过空行、纯注释行与 import 行后，连续 8 个有效行在至少 3 个生产文件中完全相同。同一文件内的重复只算 1 个文件；已被更大重复块完全覆盖的片段不重复计数；测试文件不参与。JSON 默认保留全部重复块明细（`--max-blocks 500`）。 |
| 未使用顶层定义 | — | 模块级 `def` / `class` 在源码、配置（YAML/TOML/PS1/SH）、`old/` 归档与 `examples/` notebook 中除定义外没有任何名称引用。排除带装饰器的定义（框架注册入口）、`__init__.py`、测试文件与 dunder 名称；`getattr(模块, "前缀" + 变量)` 这类拼接名按目标模块前缀豁免。 |
| 超大函数 | 80 行 | `def` 行到函数最后一行的行数，覆盖函数、方法与嵌套函数；生产与测试分开计数。 |

口径偏保守：「未使用定义」是下限，宁可漏报不误报；删除前仍需按名称在仓库内检索并跑相关测试。
重复块按「出现文件集合」切分：同一段代码被不同文件组合共享时会记为多个块，因此「处数」大于
「不同代码片段数」。

## 基线明细

### 超长文件（生产 83 个）

按区域分布：

| 区域 | 数量 | 代表文件 |
| --- | --- | --- |
| `lab_workflows/experiment_modules` | 40 | `mx_keithley_6221_optimal_control_rf_sensitivity/phase.py` 1075、`mx_y_rf_sensitivity/analysis_core.py` 902、`rf_sensitivity_constxy_frequency/analysis_calculation.py` 854 |
| `lab_workflows`（核心） | 11 | `instrument_control.py` 2242、`instrument_config.py` 763、`wiring.py` 695 |
| `scripts/rf_phase_sensitivity` | 7 | `px_bias_map_scope.py` 1395、`noise_breakdown_6states.py` 1357、`20261127_mx_standard_phase_noise/measure.py` 1152 |
| `src`（驱动层） | 7 | `signal_generator/dg4000.py` 1239、`signal_generator/dg900.py` 999、`lockin_amplifier/demod.py` 556 |
| `GUI/backend` | 5 | `main.py` 2399、`schemas.py` 785、`workflow_history.py` 484、`jobs.py` 473、`updates.py` 466 |
| `tools` | 5 | `report_builder/obsidian_md.py` 1322、`lab_client.py` 569、`report_builder/checker.py` 458、`report_builder/builder.py` 408、`report_builder/server.py` 401 |
| `GUI/frontend` | 4 | `types/api.ts` 587、`components/wiring/WiringEditor.tsx` 548、`components/instruments/CurrentSourceEditor.tsx` 515、`components/wiring/wiringLayout.ts` 486 |
| `lab_workflows/steps` | 2 | `scope_waveform.py` 507、`mx_z_optimal_control.py` 447 |
| `experiments` | 2 | `optimize_scan.py` 418、`optimize_scan_round2.py` 400 |

### 跨文件重复块（329 处 / 可合并 11473 行）

按区域分布：

| 区域 | 处数 | 涉及行数 | 可合并行数 | 主要文件组 |
| --- | --- | --- | --- | --- |
| `lab_workflows/experiment_modules` | 248 | 2588 | 8725 | 实验模块的 `analysis.py` / `preparation.py` / `workflow.py` / `run_format.py` |
| `scripts/` | 43 | 524 | 1267 | `rf_phase_sensitivity` 采集脚本、`run_*_scan.py` 子进程样板 |
| `GUI/backend` | 10 | 87 | 505 | 12 个实验路由模块的公共样板 |
| 其余 `lab_workflows` / 跨区域 | 28 | 278 | 976 | 安全收尾、步骤与实验准备混合代码 |

329 处重复块全部来自 Python 源码；前端 184 个文件本次没有出现跨 3 个文件的行级重复块。

重复块行数分布：3 个文件 154 处、4 个 63 处、5 个 35 处、6 个 24 处、7 个 19 处、8 个 13 处、
9 个 14 处、10 个 2 处、11 个 2 处、12 个 2 处、13 个 1 处。Top 10：

| 行数 × 文件数 | 文件组 | 首行 |
| --- | --- | --- |
| 63 × 3 | `rf_sensitivity_direct_aw_frequency/analysis.py`、`t2_calibration/analysis.py`、`xy_direct_aw_dc_calibration/analysis.py` | `def _json_value(value):` |
| 31 × 3 | 同组三个 `run_format.py` | `def format_block_reason(config):` |
| 27 × 4 | `scripts/rf_phase_sensitivity/` 下 `20261127_mx_standard_phase_noise/measure.py`、`noise_breakdown_6states.py`、`px_bias_map_scope.py`、`px_field_states_scope.py` | `limits = load_safety_limits(ctx.root)` |
| 26 × 4 | `mx_main_field_calibration/preparation.py`、`mx_y_rf_sensitivity/preparation.py`、`mx_z_field_calibration/preparation.py`、`steps/mx_continuous_pump.py` | 准备阶段的通道路由与 Pump 配置样板 |
| 24 × 3 | 同组三个 `analysis.py` | `def execute(self, selected, expected_revision=None):` |
| 23 × 3 | 同组三个 `preparation.py` | 输出语义到通道的映射与回读样板 |
| 23 × 3 | `scripts/rf_phase_response/` 下 `run_vpp_sweep.py`、`run_xy_scan.py`、`run_phase_scan.py` | `proc = subprocess.run(command(row), ...)` |
| 22 × 5 | `bb_power_scan_burst`、`photon_shot_noise`、`rf_sensitivity_constxy_frequency`、`t1_calibration`、`z_field_bandwidth` 的 `analysis.py` | `class AnalysisWorkflow:` |
| 21 × 4 | 同前四个 `scripts/rf_phase_sensitivity` 采集脚本 | `def _resolve_pump_config(ctx):` |
| 21 × 3 | `coil_drive_characterization/preparation.py`、`pi_pulse_calibration/preparation.py`、`z_chain_stability/preparation.py` | `return _chain_set_dc(ctx, volts, SOURCE_KEY)`，preflight 与 DC 链设置样板 |

按实验模块组聚合的可合并行数（前 6）：

| 可合并行数 | 处数 | 模块组 |
| --- | --- | --- |
| 1267 | 43 | `scripts/`（研究脚本共享样板） |
| 505 | 10 | `GUI/backend`（实验路由样板） |
| 434 | 10 | `rf_sensitivity_direct_aw_frequency` / `t2_calibration` / `xy_direct_aw_dc_calibration` |
| 324 | 14 | `mx_main_field_calibration` / `mx_y_rf_sensitivity` / `mx_z_field_calibration` |
| 312 | 7 | `bb_power_scan_burst` / `photon_shot_noise` / `rf_sensitivity_constxy_frequency` / `t1_calibration` / `z_field_bandwidth` |
| 285 / 264 | 8 / 11 | `bell_bloom_z_field_calibration` 参与的两组模块组合（与上表分组互不重复） |

### 未使用顶层定义（21 个 / 364 行）

| 文件:行 | 名称 | 行数 | 判定 |
| --- | --- | --- | --- |
| `lab_workflows/current_feedback.py:244` | `load_current_frequency_response` | 55 | 确认死代码，可删 |
| `lab_workflows/current_feedback.py:566` | `regularized_inverse_update` | 37 | 确认死代码，可删 |
| `coil_constant_calibration/acquisition.py:226` | `_runtime_frequency_limit` | 3 | 确认死代码，可删 |
| `coil_constant_calibration/excitation.py:79` | `set_z_current_drive` | 4 | 确认死代码，可删 |
| `coil_constant_calibration/scan.py:17` | `quick_center_hz` | 32 | 确认死代码，可删 |
| `mx_y_rf_sensitivity/analysis_core.py:119` | `fit_dispersive_response` | 31 | 确认死代码，可删 |
| `mx_y_rf_sensitivity/analysis_core.py:288` | `central_linear_fit` | 19 | 确认死代码，可删 |
| `z_chain_stability/processing.py:37` | `pulse_area_equivalent_us` | 3 | 确认死代码，可删 |
| `lab_workflows/steps/arbitrary.py:51` | `load_control_waveform` | 9 | 确认死代码，可删 |
| `scripts/_shared/rf_amplitude_scan_common.py:285` | `read_table_csv` | 16 | 确认死代码，可删 |
| `scripts/pi_width_scan/.../10_tail_compensation/compmodel.py:125` | `ideal_tail` | 5 | 确认死代码，可删 |
| `scripts/pi_width_scan/.../10_tail_compensation/compmodel.py:132` | `rotation_angle` | 6 | 确认死代码，可删 |
| `scripts/rf_phase_sensitivity/20261201_six_state_scope/capture.py:184` | `_wait_scope_stable` | 11 | 确认死代码，可删 |
| `scripts/rf_phase_sensitivity/20261209_y_rf_dc_bias/measure_scope.py:151` | `validate_trigger` | 5 | 确认死代码，可删 |
| `scripts/rf_phase_sensitivity/20261209_y_rf_dc_bias/measure_scope.py:164` | `choose_scale` | 8 | 确认死代码，可删 |
| `tools/report_builder/obsidian_md.py:1050` | `_split_slide_pages` | 3 | 确认死代码，可删 |
| `lab_workflows/steps/run_finish.py:28` | `finalize_run_safety` | 57 | 待确认：安全收尾 helper，未见调用方；删除前确认无在途改造依赖 |
| `lab_workflows/steps/state.py:43` | `snapshot_generator_output` | 16 | 待确认：安全状态快照 helper，同上 |
| `src/lockin_amplifier/demod.py:60` | `set_input_range` | 18 | 待确认：驱动公开 API，仓库外脚本可能调用 |
| `src/lockin_amplifier/demod.py:490` | `set_output_range` | 17 | 待确认：驱动公开 API，同上 |
| `mx_z_field_calibration/analysis.py:161` | `analyze_calibration` | 9 | 兼容保留：`docs/experiments/mx_z_field_calibration.md` 明确要求旧实验继续可用 |

### 超大函数（生产 192 个）

按区域分布：`experiment_modules` 101 个、`scripts/rf_phase_sensitivity` 26 个、`lab_workflows` 19 个、
`scripts/rf_phase_response` 12 个、`tools` 8 个、`lab_workflows/steps` 8 个、`src` 7 个、
`scripts/mx_standard_rf_phase_sensitivity` 6 个、其余 5 个。最大的 10 个：

| 行数 | 位置 | 函数 |
| --- | --- | --- |
| 651 | `rf_sensitivity_constxy_frequency/analysis_calculation.py:204` | `fit_responses` |
| 597 | `rf_sensitivity_constxy_frequency/analysis_plotting.py:9` | `render` |
| 436 | `z_field_bandwidth/analysis_plotting.py:10` | `render` |
| 409 | `z_field_bandwidth/analysis_calculation.py:150` | `calculate_bandwidth` |
| 392 | `mx_y_rf_sensitivity/analysis_plotting.py:362` | `analyze_core` |
| 368 | `mx_z_optimal_control_rf_sensitivity/acquisition.py:264` | `_acquire_phase_scan` |
| 342 | `mx_y_rf_grid_analysis.py:243` | `analyze_mx_y_rf_grid` |
| 337 | `noise_spectrum_xy/processing.py:141` | `fit_local_spectra` |
| 304 | `mx_main_field_scope_noise_spectrum/analysis_steps.py:313` | `_fit_global` |
| 284 | `scripts/rf_phase_sensitivity/noise_breakdown_6states.py:732` | `analyze_study` |

## 改进建议（按收益排序）

1. 抽取实验模块公共层。优先处理 `rf_sensitivity_direct_aw_frequency` / `t2_calibration` /
   `xy_direct_aw_dc_calibration` 三模块（10 处 / 434 行，`analysis.py`、`workflow.py`、
   `run_format.py` 几乎同源）与 `mx_main_field_calibration` / `mx_y_rf_sensitivity` /
   `mx_z_field_calibration` 三模块（14 处 / 324 行，`preparation.py` 还有 `bell_bloom` 变体
   参与，合计约 900 行）。目标是把 `run_format` / 安全收尾 / 设备快照样板抽到
   `lab_workflows/experiment_modules/<公共模块>`。
2. 抽 `scripts/_shared` 公共 helper。`rf_phase_sensitivity` 的 4 个采集脚本与 3 个
   `run_*_scan.py` 合计 43 处 / 1267 行可合并；优先抽安全限值校验、扫描循环、复位与
   子进程命令构造，抽完后 7 个脚本预计各减 50–150 行。
3. 统一 `GUI/backend` 实验路由工厂。12 个实验路由模块重复 workflows 列表、`run_directory`、
   `format_block_reason` 校验与 `create_router`（10 处 / 505 行），收敛到一个
   `workflow_router` 公共实现后，每个路由模块预计减 30–60 行。
4. 拆分头部超长文件。`GUI/backend/main.py` 2399 行按路由/服务拆；`lab_workflows/instrument_control.py`
   2242 行按设备控制职责拆；`tools/report_builder/obsidian_md.py` 1322 行与
   `src/signal_generator/dg4000.py` 1239、`dg900.py` 999 行按命令族拆。仅拆这 5 个文件即可把
   生产超长文件降到 78 个。
5. 清理死代码。删除已确认的 16 个 / 247 行；4 个待确认项先确认安全收尾与驱动公开 API 的
   外部调用，`analyze_calibration` 按文档要求保留。
6. 拆分超大函数。先处理 10 个 284 行以上的函数（合计 4120 行），尤其 `fit_responses`（651 行）
   与 `render`（597 / 436 行）；按「取数 → 拟合 → 绘图 → 报告」拆分，输出与判据保持不变。

改造纪律：实验行为、输出限值、安全收尾与取消语义保持不变；安全/时序路径的改动附假仪器用例。

## 目标指标（前后对比）

「前」是本次基线；「后」是下一阶段建议目标，可由后续任务按实际拆分批次调整。

| 指标 | 基线（前） | 建议目标（后） | 量化收益 |
| --- | --- | --- | --- |
| 生产超长文件 | 83 个 | <= 60 个 | 至少减少 23 个；对应 22486 行溢出量中的大部分 |
| 跨文件重复块可合并行 | 11473 行 | <= 8000 行 | 至少减少 3473 行（-30%），相当于 `experiment_modules` 可合并行减少 40% |
| 未使用顶层定义 | 21 个 / 364 行 | <= 5 个 / <= 120 行 | 删除 16 个 / 247 行；保留兼容与待确认项 |
| 生产超大函数 | 192 个 | <= 160 个 | 至少减少 32 个；top 10 函数合计 4120 行可先拆到 80 行以下 |
| 超长文件（测试） | 53 个 | 不设目标 | 测试优化另行推进，本基线只做记录 |

验收方式：每个改造批次结束后跑

```powershell
python -m tools.code_health --check
```

指标不得高于基线；达到目标并稳定后重新生成基线：

```powershell
python -m tools.code_health --output docs/code_health_baseline.json
```

## 用法

```powershell
# 人类可读摘要（默认）
python -m tools.code_health

# 完整 JSON 输出到 stdout
python -m tools.code_health --json

# 生成基线 JSON（摘要仍打印到终端）
python -m tools.code_health --output docs/code_health_baseline.json

# 与基线比较，指标退化时退出码 1
python -m tools.code_health --check
python -m tools.code_health --check --baseline docs/code_health_baseline.json

# 分层度量：看某个子目录或更严阈值
python -m tools.code_health --path GUI/backend
python -m tools.code_health --threshold long_file=300 --threshold function_lines=60
```

| 参数 | 说明 |
| --- | --- |
| `--path DIR` | 扫描根目录，默认仓库根目录；路径可指向任意子目录或外部样例目录 |
| `--threshold 键=值` | 覆盖阈值，可重复；键为 `long_file`、`duplicate_block`、`duplicate_files`、`function_lines` |
| `--json` | 输出完整 JSON 到 stdout |
| `--output FILE` | 把 JSON 写入文件（UTF-8），可与 `--json` 同时使用 |
| `--top N` | 摘要每类最多列出的条目数，默认 10 |
| `--max-blocks N` | JSON 最多保留的重复块数，默认 500；超出时摘要与 `count` 仍报完整数量 |
| `--check` | 与基线比较；任一指标上升或缺失退出码 1，基线阈值不一致退出码 2 |
| `--baseline FILE` | 指定基线 JSON，默认 `<扫描根>/docs/code_health_baseline.json` |

退出码：0 正常；1 `--check` 判定指标退化；2 参数错误、基线缺失/非法或阈值不一致。

本工具**不加入 `python -m tools.check`**：代码健康度是重构目标而不是提交契约，基线需要跟随
改造批次更新；并且当前用户正在并行优化测试，避免改动共享快入口的固定测试集合。工具自测在
`tools/test_code_health.py`（假样例目录 + 真实仓库冒烟），同样不加入 `tools.check` 的固定清单，
需要时单独运行：

```powershell
python -m pytest tools/test_code_health.py -q
```

## 实现与基线结构

为了不让自己成为新增超长文件，工具拆成 4 个模块，全部低于 400 行阈值：

| 文件 | 行数 | 职责 |
| --- | --- | --- |
| `tools/code_health.py` | 340 | 入口、报告组装、CLI 与 `--check` |
| `tools/code_health_scan.py` | 312 | 文件遍历、读取、跨文件重复块检测 |
| `tools/code_health_python.py` | 269 | AST 定义/函数跨度、动态属性名、未使用判定 |
| `tools/code_health_report.py` | 146 | 人类可读摘要与基线比较 |

`docs/code_health_baseline.json`（约 0.54 MB）结构：`schema_version`、`tool`、`root`、
`thresholds`、`summary.scope` / `summary.metrics`、`scope`、`long_files`、`duplicate_blocks`、
`unused_definitions`、`large_functions`、`warnings`。`--check` 比较的是 `summary.metrics` 下的
全部整数叶（`long_files.production`、`duplicate_blocks.removable_lines` 等），详细清单用于
定位热点，不参与 gate。

## 已知限制

- 未使用判定只识别「名称引用」：装饰器注册、`getattr(模块, "前缀" + 变量)` 之外的反射/字符串
  注册（如运行时拼装函数名、外部 YAML 配置调用）可能漏判被使用的函数；删除前仍需检索与回归。
- 动态拼接名只识别 `getattr/setattr/hasattr/delattr` 且目标为模块别名、由字面量前缀/后缀拼接的
  形式；当前命中的模块前缀为 `analysis_steps`、`excitation`、`workflow`。
- 重复块按出现文件集合切分，且按有效行比较（忽略空行、注释与 import），行号为真实文件行号；
  「可合并行数」是按报告块合并副本的估算，未扣除抽取公共层本身的接口成本。
- 前端只统计超长文件与跨文件重复块，不做函数级指标；`scripts/` 属探索档，仍计入主指标。
