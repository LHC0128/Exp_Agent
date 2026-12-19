# Agent 实验平台速查（必读）

外部 Agent 的唯一必读入口。运行目录 GUI 的 HTTP API（`http://127.0.0.1:8000`）是核心：统一持有硬件队列/锁、安全限值、温控时序、取消检查点与安全收尾。CLI 给只有 shell 的 agent 用，MCP 给支持工具调用的宿主用；三种方式语义相同，都经运行目录 GUI 执行，不直连仪器、不修改安全配置。

- **HTTP（核心）**：直接调用运行目录 GUI 路由，受 `agent_api_version` 与 `compact_views` 协议约束。
- **CLI（shell agent）**：`agent_exp_env\Scripts\python.exe -m tools.lab_client <命令>`，经 `LabClient` 封装 HTTP，stdout 输出 JSON。
- **MCP（工具调用宿主）**：按 [agent_mcp.md](agent_mcp.md) 安装并注册 stdio 服务，工具名 `lab_*`。

## 标准流程

先查知识层与能力，再发现、预检、运行、读结果；只读查询不需要 `--allow`，不占硬件锁。

| 步骤 | CLI 命令 | HTTP（运行目录 GUI） | MCP 工具 |
| --- | --- | --- | --- |
| 1. 能力发现 | `capabilities [--category TYPE] [--query TEXT]` | `GET /api/capabilities` | `lab_capabilities` |
| 2. 实验目录 | `list [--query TEXT]` | `GET /api/experiments?view=compact` | `lab_list_experiments` |
| 3. 实验详情 | `show EXP [--full]`；文档按节读 `doc EXP [--section 标题]` | `GET /api/experiments/{id}?view=compact`（`--full` 加 `full=true`）；`GET /api/experiments/{id}/doc?section=` | `lab_show`、`lab_doc` |
| 4. 运行或提交 | `run EXP --allow EXP [--allow-param 名=下:上] [--param 名=值] [--dry-run]`；后台显式步骤 `submit EXP --allow EXP --steps a,b ...` | `POST /api/experiments/{id}/preflight` 后 `POST .../runs` 或 `POST .../sessions` | `lab_run`、`lab_submit` |
| 5. 等待终态 | `wait JOB_ID [--timeout N]` | `GET /api/jobs/{job_id}?view=compact` | `lab_wait` |
| 6. 读结果 | `results EXP [RUN] [--metric PATH] [--parameter NAME] [--text] [--table NAME]` | `GET .../runs?view=compact` 或 `.../summary?view=compact` | `lab_results` |
| 7. 分析 | `analysis EXP RUN [--table NAME [--columns a,b] [--limit N] [--offset M] \| --full]`（只读）；`analyze EXP RUN --revision N --steps B01,B02`（写分析产物） | `GET .../analysis?view=compact`（`--full` 不带 view）或 `POST /api/experiments/{id}/runs/{run_id}/analysis` | `lab_analysis`、`lab_analyze` |
| 8. 取消 | `cancel JOB_ID` | `POST /api/jobs/{job_id}/cancel` 后 `GET /api/jobs/{job_id}` | `lab_cancel` |

- `show` 带实验简介 `description`（测什么、各步骤做什么、怎样结束），了解实验先读它。参数含义、主场模式、会动哪些输出与安全收尾等细节在说明文档里：先 `doc EXP` 看章节大纲（标题与字节数），再 `doc EXP --section 参数 --section 安全收尾` 只取要用的节（标题子串匹配，可重复）。
- `run` 终态默认是紧凑报告：`status`、各步骤状态 `steps`、`safety_shutdown`、`run_dir` 与下一步读回命令 `next`；排查时加 `--full`（MCP `full=true`）取完整报告。`run`/`wait` 的进度日志写 stderr，状态或阶段变化记一行，同一阶段内每 10% 记一行。
- 跨运行查参数：`results EXP --parameter FREQUENCIES_HZ --parameter Y_RF_VPP` 给列表里每个运行附这些历史参数的取值（与单运行摘要同源，快照缺的键列在 `parameters_missing`），一次查完，不必逐个运行查询。
- 估运行耗时：`results EXP` 的运行条目带 `duration_s`（运行目录开始时刻到采集结束的秒数），按点数比例外推下一轮；运行中看 `wait`/`job` 的 `estimated_remaining_seconds`。
- `run` 阻塞到终态（默认 `--timeout 3600`、`--cleanup-timeout 600`）；`submit` 与 `analyze` 立即返回 `job_id`，用 `wait` 跟踪，后台提交不自动分析。`--dry-run` 只预检不启动；`script-run PATH --allow-script PATH -- <参数>` 经 GUI 代跑脚本。
- 任务查询成功（退出码 0）不代表实验成功：读 `status`、`error`、`completion_status`、`analysis_status`、`criteria_pass`；`completed` 不代表科学验收通过，`criteria_pass=null` 不等于通过。其他只读命令 `status`、`job`、`jobs`、`compare`、`compose`、`device-read` 及字段细节见 [agent_lab.md](agent_lab.md)。
- 结果读回：实验声明了 `readout` 时，`show` 列出头条量与记录表（`readout.metrics`、`readout.tables`），`results EXP RUN` 附 `readout`（每项 `name`、`value`、`unit`、`status`，按表归约的量另有 `at` 坐标），`--text` 每行一个头条量；带 `--table` 或 `--parameter` 时每项只留 `name`、`value`、`unit`、`at`、`at_edge`、`status`、`reason`，含义与来源看 `show`；分析未完成或过期时各项 `status="blocked"` 并给 `reason`；运行的分析版本旧于当前、取不到的量为 `status="outdated"`，`reason` 给出重跑命令，照它补救；最优点落在扫描网格端点时附 `at_edge`。非 `ok` 项按 `reason` 处理，不用旧数据自行推算。要逐点数据用 `analysis EXP RUN --table 表名`（声明表名或 summary 点路径，默认 50 行、上限 500）；`analysis` 默认紧凑视图只给 summary 结构概览，`--full` 才取原始分析状态（可达 MB 级）。
- 筛要重算的运行：`results EXP` 每个运行带已记录的 `analysis_status` 与 `analysis_version`（不核对原始数据，秒回），顶层 `analysis_version_current` 是当前版本；版本不同或未分析的运行按 `results EXP RUN` 的 `reason` 补救。
- 冷读耗时：GUI 重启后首次读大运行要逐字节核对原始数据，单运行实测 103–230 s，`compare` 两个大运行首调 234 s，之后约 1–10 s。宿主工具超时留 ≥ 300 s；命令被转后台或超时就再调一次，服务端已缓存。
- 实验列表每条的 `hw` 是当前设备映射与已保存默认参数的离线硬件预检短字段：`ok` 可运行，`blocked: 原因` 当前硬件不能运行（如缺锁相选件），`unknown: 原因` 表示预检异常，`n/a` 表示归档/legacy 未评估；完整结果见实验详情的 `hardware_availability`（`available` 与 `reasons`），无需等到 `run` 预检才发现。
- 装置拓扑：`topology [--experiment EXP] [--full]`（HTTP `GET /api/setup-topology`，MCP `lab_topology`）逐个物理量列出驱动仪器与端口、驱动能力 `caps`、线圈与回路、接线核对状态（`consistent` 接线记录与映射一致、`mismatch` 驱动端口没接到映射写的线圈、`unwired` 未标线圈且端口没有连线、`unprofiled` 端口未建档无法核对），并给出装置登记的光路 `beam_geometry` 和不能运行的实验及缺什么、怎么改；只读，不占硬件锁。原始记录在 `params/mapping.yaml`、`params/wiring.yaml`、`params/coils.yaml`，GUI 的装置拓扑页只给人看。接线与光路核对只作提醒，不决定能否运行；实验要的光路（Mx 或 Bell-Bloom）与登记的不同、接线记录与映射对不上时，`run` 报告的 `preflight_warnings`（`--dry-run` 为 `preflight.warnings`）会写明，先向用户核实实际光路和线圈实际接在哪个端口。`run` 预检遇到线圈驱动能力不满足（如需要外触发无限 Burst 的 Y 接在 MFLI Signal Output 上）同样以退出码 2 拒绝，stderr 每项写明「需要 / 当前 / 改法」，按改法改映射或接线，不换实验参数绕过。

## 退出码

| 退出码 | 含义 | 输出 |
| --- | --- | --- |
| 0 | 查询成功；`run` 为 `completed` 或 `dry_run`；`submit`/`analyze` 任务已创建（不代表实验或分析成功） | stdout 报告 JSON |
| 1 | 任务已开始但失败、取消、步骤失败或中断 | stdout 仍有报告 JSON（含 `status`、`error`、`run_dir`、`step_states`、`safety_shutdown`） |
| 2 | 开始前被拒绝或接口错误：参数/授权/预检失败、非运行模式或忙碌、归档实验、旧版 GUI、冲突、`wait` 超时（不取消）等 | stderr 文本，无 JSON；不绕过 |
| 3 | 已请求取消但未在时限内确认安全收尾（含等待中版本不符） | stderr 文本，无 JSON；立即停止后续全部上机并请用户到 GUI 核查，不要重试 |

- 0/1 时 stdout 为单个紧凑 JSON（无缩进），直接读；只要一部分时用命令自带的筛选（`--parameter`、`--metric`、`--table`、`--columns`、`--limit`）或 `python -c` 取字段，重新缩进会让输出约翻倍。Windows 管道可用 `python -X utf8`；2/3 时只在 stderr 输出错误文本；缺少必填参数由 argparse 以退出码 2 结束。
- `wait` 超时或中断返回 2 且明确「未请求取消」，任务仍由 GUI 持有；`job`/`jobs`/`wait` 查询成功即 0，即使任务 `failed`/`cancelled`。

## 授权与安全

- `run`/`submit` 必须带 `--allow EXP`（可重复）；`script-run` 必须带与路径完全一致的 `--allow-script PATH`。
- `--param 名=值` 覆盖参数时，必须用 `--allow-param 名=下限:上限`（可省略一端）或 `--allow-param 名=a|b` 授权；未授权、越界、类型不符或非 schema 字段在启动前以退出码 2 拒绝。值按 JSON 解析；列表参数的区间授权逐元素检查，例如 `--allow-param AMPLITUDES_VPP=0:6 --param "AMPLITUDES_VPP=[2.6,2.8,3.0]"`。
- `--allow`/`--allow-param` 是本次操作记录，不是安全边界；安全限值、预检、队列/锁、取消检查点与安全收尾始终由 GUI 与 `lab_workflows` 强制执行。
- 真机权限、上机前说明、结束报告与「失败即停」按仓库 `AGENTS.md` 执行（外部宿主同样遵守）；不要取消用户在 GUI 自行启动的任务，发现异常立即报告并请用户取消。
- 退出码 3：立即停止后续全部上机，不重试，保留现场并请用户到 GUI 核查。退出码 2：报告原因，不绕过、不换路径重试。
- 旧版 GUI 缺 `agent_api_version`/`compact_views` 时，紧凑查询与写操作直接退出码 2 并报「运行目录 GUI 版本过旧，需要发布」，不回退；`analysis` 紧凑视图与取表另需能力 `readout`；旧版 GUI 只有 `cancel` 可用（安全路径不经过版本协商，无条件发取消后用原始 GET 等待，超时或版本不符按退出码 3）。
- 提交/分析响应丢失或连接中断时，先按 `request_id` 用 `jobs` 或 GUI 查回，确认前不要重复提交；`analyze` 会写/覆盖分析产物，不是只读查询。
- 本速查不提供真机运行命令示范；实际参数与仪器由实验目标决定。

## 知识层

`knowledge`（HTTP `GET /api/knowledge`，MCP `lab_knowledge`）返回当前装置事实卡（研究焦点、带来源参数、量级锚点），并按物理问题、实验或量名检索研究笔记；事实卡是 [research/current.yaml](../research/current.yaml)。锚点的 `basis` 标明依据：`theory` 理论或换算参考，`historical` 历史装置、只当量级，`measured` 本装置实测、来源见 `parameters`。带 `--query` 时事实卡只留匹配条目，外加说明里互相引用 id 的条目，略去的条数在 `current.omitted`；不带 query 返回全卡。`--topic` 只给笔记，加 `--with-card` 才附事实卡。例：`knowledge --query 线圈`、`knowledge --topic pulse-area --category theory --detail`。

判读物理问题先估量级：一行写出主导关系，代入参数、锚点或运行数据得到量级；量级能区分候选解释或决定下一步测什么就停，直接给结论；不能，只展开会改变结论的那一项。原文在不带 `--topic` 的 `knowledge` 输出的 `method`（同 [research/README.md](../research/README.md)「先估量级」）。

## 需要细节时

- CLI 全部命令、参数、HTTP 路由与字段：[agent_lab.md](agent_lab.md)「1. 命令与 HTTP 对应」「2. 目录、任务与实验信息」「3. 运行、预检与授权」「5. 结果解读与历史查询」「6. 边界与安全规则」。
- MCP 安装、宿主配置、17 个工具参数与返回结构：[agent_mcp.md](agent_mcp.md)「安装与启动」「工具」「返回格式」。
