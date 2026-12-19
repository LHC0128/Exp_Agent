# AGENTS.md

面向原子磁力仪日用实验系统的仓库约定。对话、注释、docstring、提交信息用简体中文；Python 图中文字用英文。

## 科研理念

本项目以实验物理研究为导向，重视核心物理图像、主要矛盾和实验可验证性。根据当前研究目的选择合适的理论深度，允许合理的近似和简化。理论与实验之间的差异，优先判断其是否影响当前研究结论。鼓励自主思考、提出新颖的物理解释和实验方案，避免因追求理论完备性而偏离研究目标。

历史数据跨多套系统和多次线圈更换：用数据时写明来源运行，关键数值归属不清就重新测。当前研究主线、带来源的参数和量级锚点见 [research/current.yaml](research/current.yaml)；判读物理问题先按 [research/README.md](research/README.md)「先估量级」给出量级，再决定是否展开。

## 工作边界

- 需求有歧义时先提问，不替用户补全实验意图。
- 工作区常有用户或其他代理的未提交改动：区分本轮与已有改动，只动本轮范围。删除或移动前核实绝对路径并备份；正式回归不因清理而删除。
- 需用户逐次授权：激光出光/电流/温度/PZT 与 TEC 目标温度；改真实配置（`params/` 安全限值、接线、映射、设备库、实验默认参数）；直连仪器（调试窗口、绕过 GUI 的运行目录环境脚本）；安装/升级依赖；启停服务（发布脚本自身的停/启除外）；提交到 master、推送、正式发布（`release_to_lab.ps1` 不带 `-Iterate`）；远程发 Issue；启用 Git hook；取消用户自己在 GUI 启动的任务（发现异常立即报告请用户取消）。Skill 不授予这些权限。
- 常设授权，不逐次征得同意：`lab_client status`/`show`/`device-read`、**上机前设备连通性自检 `python tools/check_devices.py`（只连接并在结束时断开，不改任何输出）**、离线分析、假仪器测试、按绝对路径读写运行目录 `data/`（含写回分析产物、整理历史运行目录；删除或移动前按上条核实并备份）、按用户汇报的接线变更同步 `params/wiring.yaml` 的 `current` 与对应映射条目（安全限值仍逐次授权）。`tools/lab_client.py` 只对 `run` 强制 `--allow`/`--allow-param`，只读子命令不被工具拒绝；开始与结束仍告知用户，退出码 2 不绕过、退出码 3 立即请用户核查。细则见[开发定位](.agents/project-guides/development.md)。
- **实验调试默认权限**：用户要求调试或运行实验时，代理不逐次征得同意即可改代码与 `scripts/`、提交到实验分支 `exp/*`、迭代发布（`-Iterate`，含停/启 GUI）、经 GUI 运行实验（`lab_client run`）与代跑连仪器脚本（`lab_client script-run`）、取消自己启动的任务、离线分析。参数与所用仪器由代理按实验目标选择，边界是「硬件安全红线」与上一条清单。每次上机前在对话里写一行跑什么、关键参数、会动哪些输出，不等回复；结束报告任务 ID、实际参数、数据目录。**失败即停**：退出码 3、安全收尾未完成、设备自检失败或连续两次上机失败时，停止后续全部上机，不重试，保留现场并报告用户；退出码 2 报告原因不绕过。迭代、记录与收尾细则见[开发定位](.agents/project-guides/development.md)「实验调试」。
- 日常解释器 `agent_exp_env\Scripts\python.exe`（Python `>=3.10`），直接复用，不升级或覆盖；隔离开发安装与依赖版本见 [README](README.md)。
- 跨模块拆分先说明目标接口、调用方影响、兼容和验证并获确认，再一次迁移一个可验证切片。
- 日常小改免 checkpoint：同时满足「限于单文件或单模块、无跨实验影响、无共享接口变更、可一次验收」四条即不建。命中跨模块、多代理并行写、一轮做不完验收（需多次改动或多次跑测试）、可能中断续接、改共享接口或安全/时序路径任一条，按[协作与检查点](.agents/project-guides/collaboration.md)建 checkpoint。实验调试的多轮迭代以实验记录承担「一轮做不完验收」「可能中断续接」两条，其余判据照旧。
- 本文件随仓库提交；`GUI/AGENTS.md`、`.agents/`、`.codex/`、`.vscode/` 及退役协作资产仅本地维护，不上传 GitHub，也不改忽略规则来提交它们。

## 后台任务与等待

- 长任务（扫描、温控稳定、整套测试、批量分析）默认转后台运行，结束回合、等完成通知再继续；后台任务记录 job ID，有结果通知再取输出。不 busy-poll、不用 sleep 或反复追问当进度、不重复启动已存在的任务。
- 转后台前确认三条：完成或失败必有通知；失败路径已由代码兜底（`try/finally` 与 `safety_shutdown.py`，不依赖代理在场）；产物落盘可核验。任一不满足就不转后台，先补兜底或保持在场。
- 启动时一次说清跑什么、预计多久、怎么取消、失败会怎样；结束回合前写明唤醒后的核验项：退出码、产物、安全状态（输出与温控已恢复）。核验不过按失败处理，不当通过。
- 必须保持在场的例外只有四类：真实仪器异常窗口且无代码兜底、用户明确要求盯着、通知链路不可靠（会话可能被关闭）、需要中途判断的检查点。走例外要在回复里写明理由，不默认陪着聊。
- 被唤醒后先核验再汇报；失败如实报告并请用户决定，不自动重试；不再相关的后台任务主动终止。
- 禁止「陪聊式等待」：用对话代替监控、每隔几秒问一句、把进度播报当工作；也禁止「启动即失联」：没有通知机制的运行不算可以离开。
- 需要周期性进展时用定时任务或低频查询兜底，并预先声明超时后的动作（查状态、请用户或停止）。

## 提交与发布

- 主干一条提交对应一个可验收单元。同一时段内的错别字、文案、颜色、日志措辞、单行修补用 `git commit --fixup=<目标提交>` 记在原提交下，发布前 `git rebase -i --autosquash` 压进去；未推送的连续小改也可 `--amend`。不给一句话改动单开一条主干提交。
- 发布节奏对齐提交：攒到一个可验收的改动批次再跑 `release_to_lab.ps1`，不为一处小改单独发布一次（每次发布都会停/启 GUI、打标签）。
- 主干只留真实改动：`params/` 的界面改动由发布脚本回存成开发目录 master 上的一条提交并丢弃运行目录本地改动，运行目录不提交、不合并，lab 始终是 master 的纯快进。
- 推送与发布分离：正式发布前 master 必须已推送到 GitHub。这条由规则约束：运行目录的 `origin` 是开发目录，脚本只比对开发目录 HEAD 与运行目录刚拉到的 `origin/master`，不检查 GitHub。推送仍按需授权，不在发布脚本里自动执行。
- 实验分支 `exp/<YYYYMMDD>-<主题>` 用于上机调试：分支上提交信息从简、按需迭代发布；已迭代发布的提交只追加不改写（不 amend/rebase），需要 master 新改动时 merge 进来。迭代发布（`release_to_lab.ps1 -Iterate`）把运行目录切到分离 HEAD 并打 `lab-wip-*` 标签，参数回存落到实验分支，`lab` 分支不动、仍是 master 的纯快进。收尾时整理成可验收提交（参数回存单独一条），经用户确认合入 master，再正式发布；以上主干纪律、发布节奏与推送规则针对 master 与正式发布。

## 探索档与正式档

- 代码三档存放：一次性观察放 `.cache/`；新数据来了还会重跑的分析/对比与研究记录放 `scripts/<data_type>/`（进 git，约定与索引见 [scripts/README.md](scripts/README.md)，写新分析前先查索引）；给别人用或进论文升正式档。运行目录 `data/` 下不新增代码，`python -m tools.audit_data_tree` 列出违例。
- 探索档：notebook、`.cache/` 或 `scripts/` 下脚本 + 运行目录数据。不进注册表、不接 GUI、不写 `docs/experiments/`、不跑验证器 `--delivery`、单人探索不建 checkpoint（多代理并行写除外）。
- 正式档：模块化 + `experiments/` 薄入口、注册接线、运行/历史双 Tab GUI 与共享流程图、`docs/experiments/` 正文与简介同步、假仪器与 GUI/API 验收；细则见[实验契约](.agents/project-guides/experiments.md)与 `expcodegen`。
- 转正式档按需：用户要求时转，并补齐正式档产物。脚本要交给其他同学使用、或数据要进论文与正式报告时，提醒用户考虑转正式档。
- 探索档仍守的物理与数据红线：输出量经 `validate_safety_limit()` 按 `params/safety_limits.yaml` 校验；扫描/输出生命周期 `try/finally` 安全收尾并复用 `lab_workflows/steps/safety_shutdown.py`；普通气室六步时序、关温控窗口内不写盘；真实仪器只在带 `.lab_runtime` 的运行目录连接（`hardware_gate`）；数据路径经 `lab_workflows.common.data_root()`。
- 探索档不是降低安全要求，只是把文书义务推迟到需要复现时。「架构与兼容」「代码风格」的模块化与文档要求针对正式档，「硬件安全红线」两档同样适用。

## 架构与兼容

- 模块化单体，依赖方向：GUI/实验入口 → `lab_workflows` → `src`；核心不反向导入 GUI，驱动不依赖具体实验。
- `src/` 管型号驱动/通信；`lab_workflows/steps/` 管通用硬件步骤与安全恢复；`analysis/`、`plotting/` 只做离线计算/绘图，不连接仪器。
- 实验内聚 `lab_workflows/experiment_modules/<模块>/`，`experiments/` 保持薄入口；跨实验复用的能力放 `lab_workflows/steps/` 或 `z_chain_common`；实验间导入由 `test_experiment_architecture.py` 白名单只减不增。
- 新实验的离线分析统一继承 `staged_workflow.StagedAnalysis`；其余 1 套分析骨架只服务白名单内的旧模块，只减不增（同一测试文件）。
- 正式实验清单和执行模式以 `lab_workflows/experiments/registry.py` 为准，新模式从模块 `definition.py` 读起。
- 兼容：保留稳定实验 ID、`data_type`、公开导入、GUI/YAML 键与数据格式，代码继续能读历史运行，必要时留薄兼容入口。
- 重构保持输出限值、温控门控、分组/配对、取消、安全收尾和部分数据抢救的行为不变，相关安全测试随之保留。

## 代码风格

- 校验放在系统边界：GUI/API 输入、YAML 与参数文件、仪器回读、外部数据文件；内部调用按契约直接使用参数，异常原样上抛给调用方处理。
- 只写需求要求的分支；兼容入口按「架构与兼容」保留，其余旧路径直接替换。
- 「硬件安全红线」中的限值校验、`try/finally` 安全收尾与恢复属于必需边界，始终保留。
- 注释、docstring 和报告只写结论与依据，用肯定句直述；不确定项集中列为“待查”。

## 硬件安全红线

- 输出量写入前经 `validate_safety_limit()` 按 `params/safety_limits.yaml` 校验；锁相输出没有明确安全电压上下限时不写入。
- 扫描/输出生命周期用 `try/finally`，安全收尾复用 `lab_workflows/steps/safety_shutdown.py`，保留实验明确要求保持的输出；断开通信不等于关闭危险输出。
- GUI 硬件任务走全局队列/互斥，扫描和等待有协作式取消检查点；取消或退出时等真实安全收尾完成后再释放硬件锁。
- 正式实验用 `create_signal_generator()` / `create_lockin()` 选当前映射型号，保留 HF2 已发布参数、变量和数据键。连接或预检失败时停止并报告，不自动换设备、输入、频率或降低安全要求。
- 锁相型号切换先检查选件、频率、解调器、输入来源；MFLI 双主电压回采在预检拒绝。
- 同机/共享通道组切换保留通道并整批保存；同次实验中独立物理量占同一通道在预检拒绝，跨实验可复用通道。
- 信号源高阻写 `INF`；查询返回的 `9.9E+37` 等标记经 `normalize_output_load()` 归一化，不当普通阻抗写回。
- 新模式连接后调用 `lab_workflows.steps.synchronize_connected_clocks()`：先全部写入再统一回读参考时钟并严格校验；时钟同步不设置输出负载。
- 幅度扫描用 `set_amplitude()`；`setup_sine()` 会重绘波形、退出 Burst 并造成相位跳变。
- 真实仪器只在运行目录连接：打开 VISA/LabOne 通信前调用 `hardware_gate.require_hardware_access()`，放行依据是仓库根 `.lab_runtime` 记录的路径与该目录一致。开发目录保持无标记，门控拒绝即停止并报告。
- 新增通信入口（驱动 `connect`、恢复连接、设备发现）先接门控，再登记到 `src/hardware_gate/test_gate.py` 的清单；AST 测试拦截未登记入口。
- 可选设备连接遇到 `HardwareAccessDenied` 原样上抛，与“缺设备继续运行”分开处理。

## 验证

- 测试只用假仪器/依赖注入，不连接硬件；采集脚本（如 `quick_test_scan`）不是无硬件测试。
- 默认只跑[验证约定](.agents/project-guides/validation.md)定义的最小测试集，扩大范围先问用户；改动输出、安全、时序或保存时，最小测试集包含覆盖该安全路径的假仪器用例。只报告实际执行的验证，未验证的硬件行为如实列出。公共安全契约已固定在 `python -m tools.check` 的节点里，跑该入口即覆盖，不再逐次挑选或征得同意；具体实验的业务回归仍按影响定向选择。
- agent 迭代期优先用 `python -m tools.agent_check --changed --json` 选择受影响测试；相关改动批量完成后执行，不逐行重跑。收尾或工具判定为安全/共享路径时运行完整 `python -m tools.check`。定向快检不是完整回归，报告中单独列出。
- pytest 默认并行：跑多个测试文件或目录时加 `-n auto`（根 `conftest.py` 限 6 个进程，不用更大的 `-n` 绕过），单个用例直接跑。临时目录保持系统默认，`--basetemp` 也放在系统临时目录下；指到仓库内会让 `tools.check` 里 `test_instrument_config.py` 的原子写随机报「拒绝访问」。

## 按触发条件读取

| 任务 | 先读 |
| --- | --- |
| 定位实现、环境、文档 | [开发定位与环境](.agents/project-guides/development.md) |
| 正式实验；仪器、映射、时钟、锁相；参数/数据格式 | 正式实验加载 `expcodegen`；读[实验契约](.agents/project-guides/experiments.md)、[验证约定](.agents/project-guides/validation.md) |
| 普通气室采集；改采集、温控、分组/配对、保存或数据抢救 | [实验契约](.agents/project-guides/experiments.md)「普通气室采集」、expcodegen [共享步骤](.agents/skills/expcodegen/references/shared-steps.md) |
| 改某个实验的离线分析 | 模块内 `analysis_steps.py`、`stages.py`、`run_format.py`；最小测试集见[验证约定](.agents/project-guides/validation.md) |
| 示波器（DHO900/SDS）采集脚本；采集慢、采样率/深度不匹配、温控窗口过长 | `scope-acquisition` 技能；示例 `scripts/_devices/scope_frozen_capture_example.py` |
| GUI | [GUI/AGENTS.md](GUI/AGENTS.md)、[GUI/README.md](GUI/README.md) |
| Skill 与协作资产 | [.agents/README.md](.agents/README.md) |
| 命中建 checkpoint 判据（跨模块、多代理并行写、一轮做不完验收、中断续接、改共享接口或安全/时序路径）；日常小改不读 | [协作与检查点](.agents/project-guides/collaboration.md) |
| 工作总结/周报 | [工作总结/agents.md](工作总结/agents.md) |

<!-- CODEGRAPH_START -->
## 代码检索

定位实现与枚举调用点用 `rg`：排除 `agent_exp_env/`、`old/`、`data/`、`results/`，行号以检索结果为准。评估跨模块影响面时手工追调用链，先看模块内 `preparation.py` / `workflow.py` 的封装层。
<!-- CODEGRAPH_END -->
