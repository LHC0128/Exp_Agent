# Agent 实验平台工作指南（CLI / HTTP）

先读 [agent_quickstart.md](agent_quickstart.md)：三种接入方式、标准流程、退出码与授权安全速查。本文是 CLI / HTTP 参考手册，只补充命令、HTTP 字段与边界细节。

面向需要以最少上下文查询和驱动实验的外部 AI Agent。CLI 在开发目录通过
`python -m tools.lab_client` 运行（使用仓库解释器 `agent_exp_env`），经运行目录 GUI
（`http://127.0.0.1:8000`）复用硬件队列/锁、安全限值、温控时序、取消检查点与安全收尾；
不直接连接仪器，不提供修改安全配置的能力。

`list`、`job`、`jobs`、`wait`、`results`、`compare`、`compose`、`analysis` 为只读查询入口；`status`、`show`、`run`、
`submit`、`analyze`、`script-run`、`cancel`、`device-read` 为既有命令。本指南只描述已约定接口；未列出的日期/标签筛选、
排序参数或独立离线重算命令当前不提供。

## 1. 命令与 HTTP 对应

| CLI 命令 | 用途 | 对应 HTTP（运行目录 GUI） | 性质 |
| --- | --- | --- | --- |
| `status` | GUI 健康状态与任务列表 | `GET /api/health` + `GET /api/jobs` | 只读 |
| `knowledge [--query TEXT] [--topic ID] [--experiment-id EXP] [--category TYPE] [--detail] [--with-card]` | 当前装置事实卡（研究焦点、带来源参数、标明 `basis` 的量级锚点）、判读方法 `method` 与[研究笔记](../research/README.md)；`--query` 同时收窄事实卡（匹配条目加一跳 id 关联，略去条数见 `current.omitted`），`--topic` 只给笔记，`--with-card` 才附事实卡 | `GET /api/knowledge`（`--with-card` 加 `with_card=true`） | 只读 |
| `capabilities [--category TYPE] [--query TEXT] [--limit N] [--offset N]` | 概览或搜索 experiments、instruments、components、development、scripts | `GET /api/capabilities` | 只读 |
| `list [--all] [--query TEXT]` | 实验目录与筛选 | `GET /api/experiments?view=compact`（可选 `include_archived`/`query`） | 只读 |
| `show EXP [--full]` | 默认旧紧凑字段；`--full` 加约束/枚举/分析步骤（`metrics` 恒为 `[]`，无固定指标表） | `GET /api/experiments/{id}?view=compact`（`--full` 带 `full=true`） | 只读 |
| `doc EXP [--section 标题]...` | 实验说明文档：不带 `--section` 返回章节大纲（`frontmatter`、`开头` 与各二级标题，附字节数），带时只返回标题含该子串的节；未匹配退出码 2 并列出可选标题 | `GET /api/experiments/{id}/doc`（`section` 可重复） | 只读 |
| `job JOB_ID [--compact]` | 单任务摘要（不含 events）；`--compact` 仅摘要投影不含 result | `GET /api/jobs/{job_id}?view=compact`（`--compact` 带 `compact=true`） | 只读 |
| `jobs [--request-id ID] [--experiment-id ID] [--status ...] [--kind ...] [--setup-id ...] [--limit N] [--offset N]` | 按条件查询任务摘要（返回数组，默认 limit=20） | `GET /api/jobs?...`（须 `X-Lab-Job-Query: 1` 响应头） | 只读 |
| `wait JOB_ID [--timeout N] [--compact]` | 只读等待终态并返回摘要（不取消）；`--compact` 同 job | `GET /api/jobs/{job_id}?view=compact`（`--compact` 带 `compact=true`，复用轮询） | 只读 |
| `results EXP [RUN] [--limit N] [--offset N] [--full] [--metric PATH]... [--parameter NAME]... [--text] [--table NAME [--columns a,b]]` | 运行列表或单次结果摘要（含声明的 `readout`）；可附加物理量/历史参数与一张记录表；不带 RUN 时 `--parameter` 给每个运行附取值（`parameters`、`parameters_missing`，读不出时 `parameters_error`），`--metric` 仍须带 RUN | `GET .../runs?view=compact` 或 `.../runs/{run_id}/summary?view=compact`（`--full` 用原始 `/summary`）；指标/参数作为同一请求的查询参数；`--table` 另发 1 次 `.../analysis?view=compact&table=` | 只读 |
| `compare EXP RUN [RUN ...] [--budget N] [--metric PATH]... [--parameter NAME]...` | 比较同一实验多次运行的精简状态；可附加物理量/历史参数 | 每唯一 RUN 1 次 `.../summary?view=compact`（`metrics`/`parameters` 随同一请求）；预算按唯一 RUN 数 | 只读 |
| `compose SRC RUN DST --metric TARGET=PATH ... --parameter TARGET=NAME ...` | 只读聚合跨实验源值与 schema 事实（不判断单位/质量/约束策略；不授权、不预检、不提交） | 源 RUN 1 次 `.../summary?view=compact`（指标/参数随同一请求）；含参数时源 `/schema`；始终目标 `/schema`；不 POST | 只读 |
| `analysis EXP RUN [--full \| --table NAME [--columns a,b] [--limit N] [--offset M]]` | 离线分析状态紧凑视图（summary 概览、readout、可选取表）；`--full` 原始状态 | `GET /api/experiments/{id}/runs/{run_id}/analysis?view=compact`（`--full` 不带 view） | 只读 |
| `analyze EXP RUN --revision N --steps B01,B02 [--param KEY=VALUE] [--request-id ID]` | 提交离线分析任务并立即返回 job_id（写分析产物，不等待） | 单次 `POST /api/experiments/{id}/runs/{run_id}/analysis` | 写操作 |
| `run EXP ...` | 预检并运行实验 | `GET` 定义/schema/workflow、`POST /api/experiments/{id}/preflight`；实际运行 `POST .../runs` 或会话 `/sessions` 等 | 写操作 |
| `submit EXP --allow EXP --steps a,b [--allow-param ...] [--param ...] [--dry-run] [--request-id ID]` | 按 run 同等预检后一次提交后台显式步骤并立即返回 | `GET` 定义/schema/workflow、`GET /api/health`+`/api/jobs`、`POST .../preflight`、单次 `POST .../sessions`（带 `parameters`+`step_ids`，可选 `request_id`） | 写操作 |
| `script-run PATH --allow-script PATH [--dry-run] -- <参数>` | 经 GUI 代跑连仪器脚本 | `POST /api/scripts/preflight`、`POST /api/scripts/runs` | 写操作 |
| `cancel JOB_ID` | 请求取消并等待安全收尾 | `POST /api/jobs/{job_id}/cancel` + `GET /api/jobs/{job_id}` | 写操作 |
| `device-read DEV` | 只读刷新设备状态（短时硬件锁） | `POST /api/devices/{device_id}/refresh` | 只读数据 |

- 紧凑查询协议：`GET /api/health` 返回 `agent_api_version`（当前 `1`）与 `agent_capabilities`（当前 `["compact_views"]`）。
  `LabClient` 每个实例首次执行紧凑只读查询或写操作准备（`run`/`submit`/`script-run`）前先请求一次 `/api/health`
  并缓存结果；旧 GUI 缺 `agent_api_version`/`agent_capabilities`、版本低于 1 或不含 `compact_views` 时，明确报
  「运行目录 GUI 版本过旧，需要发布」并以退出码 2 结束，不静默回退到语义不同的原始查询路径。
  `cancel` 属于安全路径：无条件先发 `POST /api/jobs/{job_id}/cancel`，不经过版本协商；随后用旧后端也支持的原始
  `GET /api/jobs/{job_id}` 等待终态，等待超时或等待中遇到版本不符按 `CleanupUnconfirmed` 退出码 3 处理。
  `status`/`run`/`submit` 原有的实时健康与空闲检查语义不变。
- 查询命令（含 `jobs`、`wait`、`compare`、`compose`、`analysis`）只使用 GET；CLI 不调用任何配置写入端点，也没有 PUT/DELETE。
- `analyze` 是写操作：单次 POST 执行离线分析并写/覆盖运行目录分析产物，与只读 `analysis` 查询不同。
- `list`、`job`、`jobs`、`wait`、`results`、`compare`、`compose`、`analysis`、`show`、`status` 不申请硬件锁、不调用空闲检查，硬件忙时仍可查询。
- `run`、`submit`、`script-run`、`device-read` 会先检查运行模式与空闲状态：要求 `runtime_mode=lab`、
  `hardware_busy=false`、无排队硬件任务、无 queued/running 任务；任一不满足即退出码 2，不开始新动作。
- `analyze` 复用既有离线分析 POST：不调用空闲检查、不申请或占用硬件锁、不连接仪器，仅提交分析任务；
  分析会写运行目录分析产物，但不占用采集硬件队列。
- 同一功能也可直接调用 `LabClient` 方法：`list_experiments(include_archived=False, query=None)`、
  `job_summary(job_id, *, compact=False)`、`find_jobs(*, request_id=None, experiment_id=None, status=None, kind=None, setup_id=None, limit=20, offset=0)`、
  `wait_job_summary(job_id, timeout=3600.0, *, compact=False)`、
  `results(experiment_id, run_id=None, *, limit=None, offset=None, full=False, metrics=None, parameters=None, table=None, columns=None)`、
  `compare(experiment_id, run_ids, *, budget=10, metrics=None, parameters=None)`、
  `compose(source_experiment_id, run_id, target_experiment_id, *, metrics=None, parameters=None)`、
  `analysis_state(experiment_id, run_id, *, full=False, table=None, columns=None, limit=None, offset=None)`、
  `analyze(experiment_id, run_id, *, revision, steps, analysis_parameters=None, request_id=None)`、
  `run(...)`、`submit(experiment_id, *, allowed_experiments, bounds, overrides, steps, dry_run=False, request_id=None)`。

## 2. 目录、任务与实验信息（只读）

### `list [--all] [--query TEXT]`

- 默认排除 `archived=true` 的实验；`--all` 才返回归档静态卡片。
- `--query TEXT` 按 `id`、`title`、`description` 做不区分大小写子串筛选（匹配 GUI 生效的标题/描述）。
- 请求 `GET /api/experiments?view=compact`（`--all` 带 `include_archived=true`，`--query` 带 `query`），服务端用共享 `agent_views`
  完成过滤与投影，返回 `{"experiments": [...], "total": 过滤后条数}`；客户端按共享契约校验响应形状与 `total`，不再本地筛选。
- `total` 是筛选后的条数。`experiments` 中每条仅含 `id`、`title`、`category`、`category_label`、`data_type`、`archived`、`can_analyze`。
  `id` 是后续 `show`、`results`、`run` 的稳定实验 ID；`can_analyze` 只表示支持分析，不代表分析已通过。
- 归档项仅用于识别，不能运行；归档实验的 schema、历史与运行接口按 GUI 规则拒绝（404/410 → 退出码 2）。

### `job JOB_ID [--compact]`

- 调用 `job_summary` 读取单任务摘要，省略 `events`；返回 `job_id`、`status`、`error`、`result`、`run_dir`
  等摘要字段（常见还有 `kind`、`setup_id`、`stage`、`percent`、`estimated_remaining_seconds`、`message`
  与创建/开始/结束时间；以实际输出为准）。`run_dir` 在 `result` 含 `run_dir`/`run_directory`/`output_dir` 时提取。
- 单任务摘要固定走一次 `GET /api/jobs/{job_id}?view=compact`：服务端用共享 `agent_views` 投影，默认返回 12 个精简字段
  （`job_id`、`kind`、`setup_id`、`status`、`stage`、`percent`、`estimated_remaining_seconds`、`message`、各时间戳、`error`）
  加 `result`/`run_dir`（不含 `events`），`run_dir` 由服务端从 `result` 的 `run_dir`/`run_directory`/`output_dir` 提取。
  `--compact`（SDK `compact=True`）另带 `compact=true`，只保留上述 12 个字段，不返回 `result`、`run_dir` 与 `events`；
  客户端按共享契约校验投影，缺字段或坏载荷退出码 2，不回退原始路径。默认输出保持不变。
- `status` 为 `queued`/`running` 表示未结束，`completed`/`failed`/`cancelled` 为终态。
  **查询成功即退出码 0，即使任务失败或已取消**；必须读 `status`、`error`，不能只看退出码。
- 未知任务 ID、接口错误或载荷异常 → 退出码 2。

### `jobs [--request-id ID] [--experiment-id ID] [--status ...] [--kind ...] [--setup-id ...] [--limit N] [--offset N]`

- 调用 `find_jobs(...)` 查询 `GET /api/jobs?request_id=...&experiment_id=...&status=...&kind=...&setup_id=...&limit=...&offset=...`，
  只发 1 个 GET，不申请硬件锁、不调用空闲检查、不触发任务；返回服务端摘要数组（不含 `events`/`result`/`error`）。
  CLI/MCP 输出保持数组；`limit` 默认 20（1..500），`offset` 默认 0（非负），非法值/类型在发请求前退出码 2。
- `request_id` 遵循 1-128 个可见 ASCII 且不含空白的校验；`status` 为逗号分隔的
  `queued`/`running`/`completed`/`failed`/`cancelled`（可传列表/重复项等价形式，空值或未知值退出码 2）；
  所有筛选值均做 URL 编码。`request_id` 筛选时最多返回 1 条，超过视为服务违约并退出码 2。
- 响应必须带 `X-Lab-Job-Query: 1` 响应头；缺失（旧服务会忽略筛选并返回不相关全量任务）时客户端拒绝采用并退出码 2，
  不回退旧 `status` 结果、不把列表误认作筛选结果。旧 `status` 命令保持原样。

### `wait JOB_ID [--timeout N] [--compact]`

- 只读轮询 `GET /api/jobs/{job_id}`（每轮调用 `job_summary`，复用既有轮询间隔），直到
  `completed`/`failed`/`cancelled`，返回与 `job` 同形的摘要（不含 `events`）。终态查询成功即退出码 0
  （含 failed/cancelled，必须读 `status`、`error`）。
- 每轮 `GET /api/jobs/{job_id}?view=compact`（`--compact` 时另带 `compact=true`），返回同 `job` 的服务端紧凑摘要
  （默认含 `result`/`run_dir`、不含 `events`；`--compact` 不含 `result`/`events`/`run_dir`）。
- `--timeout` 默认 3600 秒，必须为正的有限数；超时或 Ctrl+C 退出码 2，错误文本明确“未请求取消”，
  不发起 `cancel`、不改变任务状态，可再次 `wait` 或显式 `cancel`。`wait` 从不返回退出码 1/3。
- 未知任务、接口错误、畸形载荷或非法路径段 → 退出码 2；`wait` 不申请硬件锁、不调用空闲检查。

### `show EXP [--full]`、`status`、`device-read DEV`

- `show EXP` 默认（`full=False`）严格保持旧紧凑字段集合：`experiment_id`、`title`、`data_type`、`mode`、
  `fields`，会话实验另含 `steps`（`id`、`title`、`dependencies`）与 `finish_step_id`；不含 `description`、
  `analysis_steps`、`type`、`minimum`/`maximum`、`options`、`read_only`。字段每项只保留原响应存在的
  `name`、`default`、`label`、`unit`、`min`、`max`（原响应无 `min`/`max` 时不会由 `minimum`/`maximum` 生成）。
- `show EXP --full` 才返回增强投影：顶层增加 `description`，字段额外保留原响应存在的 `type`、`read_only`，
  并输出非空 `minimum`/`maximum`（保留 `0`，`null` 省略）、键存在时的 `options`（含 `[]`，与未定义区分）；
  会话实验另返回紧凑 `analysis_steps`（`id`、`title`、`dependencies`，以及非空的 `artifacts`/`quality_gates`；
  按需附加非空 `parameters`、`display_parameters`，空列表/缺失字段省略）。
  同时输出 `metrics` 为空数组：已删除中心指标表、单位映射与 `unit_source`，不再在 show 中提供预置指标目录；
  指标由 `results --metric` 按实际分析 `summary` 的显式点路径提取（`unit` 为 `null`）。`--full` 不增加 GET（仍为 1 个）。
  `description`、`group`、`roles`、`settings` 等不进入 `fields`；完整字段定义仍可由
  `GET /api/experiments/{id}/schema` 获取。
- 两种模式都只发 1 次 `GET /api/experiments/{id}?view=compact`（`--full` 带 `full=true`），由服务端从定义、schema 与
  已注册会话流程生成同一投影；客户端只按共享契约校验紧凑响应。`mode=job`（无 workflow）不输出 `steps`、
  `finish_step_id`、`analysis_steps`；归档实验的 compact 请求由服务端返回 410（退出码 2）。
  旧版 GUI 缺紧凑协议字段时直接报「运行目录 GUI 版本过旧，需要发布」并退出码 2，不再分别请求定义/schema/workflow
  或回退旧路径。`show` 只读，不申请硬件锁、不触发预检或运行。
- 实验声明了结果读回时，两种模式都附 `readout`：`metrics`（每项 `name`、`unit`、`meaning`、`source`）与 `tables`
  （每项 `name`、`path`、`columns`、`units`、`meaning`），声明了当前分析版本时另有 `analysis_version` 与
  `rerun_steps`（旧版本运行要重跑的步骤）；未声明时省略。HTTP 原始目录与详情（不带 `view`）同名键为 `null`。
- `status` 返回 `{"health": ..., "jobs": ...}`；`health` 含 `status`、`instance_id`、
  `hardware_busy`、`queued_hardware_jobs`、`runtime_mode`、`active_data_types` 与紧凑协议字段
  `agent_api_version`、`agent_capabilities`。`jobs` 是新到旧的摘要数组。
- `device-read DEV` 不需要 `--allow`，但会检查空闲并占用 GUI 短时硬件锁；忙时退出码 2。

## 3. 运行、预检与授权

- `run EXP` 必须带 `--allow EXP`（可重复）；`script-run PATH` 必须带与 `PATH` 完全一致的
  `--allow-script PATH`（可重复）。缺失或不匹配 → 退出码 2，不启动任务。
- 参数由 schema 默认值与本次覆盖合并，`report.parameters` 是最终生效的完整参数字典：
  - `--param 名称=值` 覆盖参数，值按 JSON 解析（数字、布尔、列表，失败按字符串）。
  - 每个覆盖参数必须同时由 `--allow-param 名称=下限:上限`（数值区间，可省略一端）或
    `--allow-param 名称=a|b`（候选值）授权；未授权、越界、类型不符、非 schema 字段或重复授权同一参数
    → 退出码 2。未覆盖的参数保持 GUI 当前默认值。
  - `--allow`/`--allow-param` 是本次实际操作参数的记录，不是安全边界；安全限值、预检、队列与收尾仍由 GUI 与
    `lab_workflows` 强制执行。
- `--dry-run` 只做检查：读取实验、解析参数、检查空闲并调用 GUI 预检，返回
  `status="dry_run"` 与 `preflight`，不创建任务、不写运行数据；预检通过退出码 0，预检失败退出码 2。
  仅 dry-run 的格式示例（占位符，不触发仪器）：

  ```
  python -m tools.lab_client run <实验ID> --allow <实验ID> \
      --allow-param <参数名>=<下限>:<上限> --param <参数名>=<值> --dry-run
  ```

  实际运行不使用 `--dry-run`，会经运行目录 GUI 排队启动硬件任务；仅按仓库授权规则与用户实验目标执行，
  本指南不提供真机运行命令示范。
- `--steps` 仅用于 `mode=session` 的分步实验：逗号分隔的采集节点 ID（不含结束节点），缺省执行全部可执行采集节点；
  一次性运行实验传 `--steps`、未知或不可选节点 → 退出码 2。
- `run` 报告含 `experiment_id`、`mode`、`authorized_params`、`overrides`、`parameters`、`steps`、`run_root`、
  `data_type`、`preflight`，开始任务后还有 `job_id`、`status`、`message`、`error`、`result`、`run_dir`；
  分步会话另有 `session_id`、`run_id`、`session_error`、`step_states`、`safety_shutdown`，中断时含 `interrupted`。
- 任务开始后遇到超时、Ctrl+C 或接口异常，CLI 先请求取消并等待安全收尾；未在 `--cleanup-timeout`
  内确认结束 → 退出码 3。`script-run` 的 `PATH` 为相对运行目录根、以 `/` 分隔的运行目录已发布脚本路径，
  `--` 后参数原样传给脚本。

### `submit EXP --allow EXP --steps a,b [--allow-param ...] [--param ...] [--dry-run] [--request-id ID]`

- 与 `run` 共用同一准备阶段：授权（`--allow`、schema 参数检查、`--allow-param` 区间/候选校验）、
  `runtime_mode=lab` 与空闲检查、`POST /api/experiments/{id}/preflight`；`--dry-run` 只做到预检并返回
  `status="dry_run"`，不创建会话或任务。
- 仅支持分步会话实验（`mode=session`）；一次性运行实验、非安全结束节点、未知步骤、重复步骤或缺少
  `--steps` 都直接退出码 2。`--steps` 必须由调用方显式给出非空、唯一、已排除结束节点的步骤列表，
  不会隐式全选；步骤顺序按原样提交，由服务端校验依赖/条件。`--steps` 应避开条件节点（例如仅在某个
  模式才可执行的节点、需额外准备或仅续会话分支的节点）；先看 `show --full` 的流程/分析步骤与当前参数
  模式，只选本次确实要执行且满足前置的节点，无法确认时先用 `--dry-run` 或改用同步 `run`。
- 通过检查后只发一次 `POST /api/experiments/{id}/sessions`，请求体为
  `{"parameters": ..., "step_ids": [...]}`，并校验响应含非空字符串 `session_id` 与 `job_id` 后立即返回
  （报告在 `run` 的公共字段上增加 `session_id`、`job_id`、`status`，通常为 `queued`）。不等待任务、
  不轮询、不自动重试、不发送 `/steps` 或 `/finish`，也不回退到交互式会话。
- 可选 `--request-id ID`：仅在传入时校验为 1-128 个可见 ASCII 字符、不含任何空白（非法退出码 2 且不发请求），
  并作为 JSON 字段 `request_id` 随提交体发送、在报告回显；未传入时不加字段、旧请求体和输出完全兼容。
  服务端把请求绑定到参数/步骤/setup 指纹：同进程同键同请求返回原会话/任务，不同参数或跨 setup/端点同键返回
  409 `idempotency_conflict`，重启/原任务终态后无法重放返回 409 `idempotency_replay_unavailable`（均含原 job_id）。
  客户端不会自动重试/回退；错误保留 `X-Error-Code`、原冲突详情与查回提示（`jobs --request-id ID` 或 GUI）。
  提交仍完整执行授权、参数、空闲与预检：繁忙时先只读 `jobs` 查回，不能绕过空闲/预检；不可仅凭键命中就
  把其他参数/步骤的任务当作本次结果返回。响应丢失/非 JSON/缺 ID 时先查 `jobs --request-id ID` 或 GUI 确认，
  确认前勿直接重跑。
- 旧版 GUI 的 `POST /sessions` 不接受 `step_ids`，会返回 422（或 404/405）；客户端直接拒绝并退出码 2，
  不省略 `step_ids` 重试、不创建手工会话、不降级为交互式流程。见到此类错误应升级/切换支持后台提交的
  GUI，而不是绕过。
- 若连接中断、响应非 JSON 或响应缺少有效 `session_id`/`job_id`，退出码 2 并明确提示：**先查
  `status`/`job` 或 GUI 是否已创建会话/任务，确认前勿直接重跑**，避免重复启动或重复占锁。
- 后台会话只执行所选采集步骤，随后由服务端自动执行一次结束节点；**不自动触发离线分析**。分析结论
  需另行在 GUI/分析流程执行后用 `analysis`/`results` 查询。提交成功仅表示已创建会话/任务（退出码 0），
  **不代表实验成功**；后续用 `wait`/`job` 观察终态，并读取 `status`、`error`、`result` 中的步骤/安全收尾
  状态；`wait` 查询返回成功也不代表实验成功。
- 启用任务台账的 GUI 进程会把自动会话（带 `step_ids`）记录到 `<ROOT>/tmp/gui_jobs/jobs.sqlite3`，可用带筛选/
  limit 的 `jobs` 或 `job JOB_ID` 找回；平台只在同一 GUI 根与保留窗口内可查（台账不自动清理，删除 tmp/换根会
  丢失找回与幂等窗口，dev/lab 各自独立、不跨服务去重）。GUI 重启后非终态记录标记为
  failed/中断待核查，不自动续跑/重跑、不会复活交互会话；同键会话重放返回含原 `job_id` 的 409，已落盘运行数据
  仍可用 `results`/`analysis` 查询。旧版/未启用台账或非自动任务仍可能只在内存、重启后 404。`submit` 本身没有等待超时；
  `wait --timeout` 只限制查询等待，超时/中断不请求取消（退出码 2）；同步 `run` 开始后的 `--timeout`
  仍按原语义取消并等待安全收尾。

### `analyze EXP RUN --revision N --steps B01,B02 [--param KEY=VALUE] [--request-id ID]`

- 复用既有 `POST /api/experiments/{id}/runs/{run_id}/analysis` 执行离线分析；与只读 `analysis`（仅 GET）
  不同，`analyze` 是写操作：分析任务会在运行目录 `data/<data_type>/<run_id>/` 下写/覆盖分析状态、摘要与
  图表等分析产物。不连接仪器、不调用空闲检查、不占硬件锁。
- `--revision N` 必须显式给出非负整数（`0` 合法，布尔/负数/非整数/缺失 → 退出码 2）；`--steps` 必须显式
  给出逗号分隔的非空、唯一分析步骤 ID（如 `B01,B02`，不会隐式全选；空/重复/非字符串 → 退出码 2）。
  步骤与修订可从 `show --full` 的 `analysis_steps` 和只读 `analysis EXP RUN` 获取；服务端仍校验步骤依赖与
  revision 冲突。
- `--param KEY=VALUE` 按现有参数解析（JSON 解析数字/布尔/列表，失败按字符串，可重复；格式错误退出码 2），
  以 `analysis_parameters` 对象随请求提交；未传时为 `{}`。可选参数名/取值/类型以实验分析器为准，非法时
  GUI 返回 422，客户端保留错误信息。
- 校验通过后只发一次 `POST`，请求体为
  `{"revision": N, "step_ids": [...], "analysis_parameters": {...}}`；立即返回含 `job_id` 与
  `status`（若有）的报告（报告还回显 `experiment_id`、`run_id`、`revision`、`steps`、
  `analysis_parameters`），不等待完成。用现有 `wait JOB_ID`/`job JOB_ID` 跟踪任务，再用只读
  `analysis EXP RUN`/`results EXP RUN` 查看状态与质量；提交退出码 0 仅表示任务已创建，**不代表分析成功**。
- 可选 `--request-id ID`：同 `submit` 的 1-128 可见 ASCII 无空白校验；仅传入时作为 JSON 字段 `request_id`
  提交并在报告回显，未传时旧请求/输出不变。同键同请求返回原任务当前真实状态（同一 job_id，绝不新建线程/重跑）；
  同键异参数/revision/步骤/run/实验/setup 或跨端点返回 409 `idempotency_conflict`；重启后无存活原任务返回
  409 `idempotency_replay_unavailable`（保留原 job_id）。客户端不自动重试/回退，错误保留 `X-Error-Code` 与
  `jobs --request-id ID` 查回提示；响应丢失/缺 `job_id`/中断时先查 `jobs --request-id ID`、`analysis` 或 GUI，
  确认前勿直接重跑。
- 不自动重试、不自动回退旧分析接口。HTTP 409（如 `revision_conflict`、`analysis_running`、
  `comparison_running`、`no_analyzer`）保留状态码、错误详情与 `X-Error-Code` 冲突代码，退出码 2；
  404/422 等错误同样保留原响应详情，不重试。遇到 409 应先只读刷新修订/状态，确认冲突原因后再决定是否
  手动重提，本命令不会自动重提。
- 连接中断、响应非 JSON、响应缺少有效 `job_id` 或执行被中断时，退出码 2 并明确提示：**先查
  `job`/`analysis` 或 GUI 确认是否已创建分析任务，确认前勿直接重跑**，避免重复写入分析产物或重复占任务。
- 注意：分析会写盘并可能覆盖同一运行目录已有的分析产物；仅在明确需要重算/补算分析时执行，不要用
  `analyze` 代替只读查询。启用台账的 GUI 会把离线分析任务记入 `<ROOT>/tmp/gui_jobs/jobs.sqlite3`（同根保留
  窗口内可用 `jobs --request-id`/带筛选查询找回，不跨根；重启不续跑，重启后同键同请求返回原任务的 failed
  状态，终态/已恢复记录默认列表不混入，可用筛选或 `job JOB_ID` 查询）。旧版/未启用台账时任务仍只在内存，
  重启后旧 `job_id` 会 404；已写入的分析产物仍可通过只读 `analysis`/`results` 查询。

## 4. 输出格式

- 0/1 时 stdout 为单个紧凑 JSON 对象（无缩进），直接读；只要一部分时用命令自带的筛选或 `python -c` 取字段，重新缩进会让输出约翻倍；Windows 管道可用 `-X utf8` 指定编码；MCP 文本结果同样无缩进；2/3 时只在 stderr 输出错误文本，不输出 JSON。
- 参数解析/缺少必填参数由 argparse 以退出码 2 结束。
- 退出码 0/1/2/3 的含义与安全处置统一见 [agent_quickstart.md](agent_quickstart.md)「退出码」，此处不再复述；本手册各命令只补充自身特有的拒绝条件与返回字段。

## 5. 结果解读与历史查询

查询链与三种接入方式对照见 [agent_quickstart.md](agent_quickstart.md)「标准流程」；本节只列各查询命令的字段、成本与边界。

### `results EXP [--limit N] [--offset N]`

- 无 `RUN` 时查询 `GET /api/experiments/{id}/runs?view=compact&limit=&offset=`；默认 `limit=20`、`offset=0`，
  `limit` 允许 1..500，非法值 → 退出码 2。
- 输出：`{"experiment_id": ..., "total": ..., "limit": ..., "offset": ..., "runs": [...]}`。
  服务端按共享投影校验并过滤条目，`runs` 每项只保留存在的规范字段 `run_id`、`timestamp`、`run_tag`、
  `completion_status`、`analysis_status`、`analysis_version`、`artifact_count`（产物数，替代原始列表的 `artifacts` 数组；旧路由族附带的额外字段被丢弃）；客户端按共享契约校验响应形状。
  列表按运行 ID/时间倒序由 GUI 决定，CLI 不重排。
- 分析记录：分步实验的每个运行带 `analysis_status`，取运行目录 `analysis_state.json` 的 `summary.status`，缺失时取配置里的
  `analysis_status`，都没有为 `not_started`（与 `results EXP RUN` 同一口径）；分析记录了版本时另带 `analysis_version`。
  只读已落盘的记录、不核对原始数据指纹，冷读也秒回，因此可能落后于原始数据的改动；以 `results EXP RUN` 的 `readout` 为准。
  分析记录读不出时该运行不带这两个字段。实验声明了当前分析版本时顶层另有 `analysis_version_current`：
  `analysis_version` 与它不同、或 `analysis_status` 不是 `completed` 的运行，就是要按当前版本重跑或补分析的运行。
  旧路由族只给各自已有的 `analysis_status`，不带版本。

### `results EXP RUN [--full] [--metric PATH]... [--parameter NAME]...`

- 指定 `RUN` 时禁用分页，查询 `GET /api/experiments/{id}/runs/{run_id}/summary?view=compact`，由服务端用共享投影输出精简字典：
  `experiment_id`、`run_id`、`completion_status`、`analysis_status`、`criteria_pass`（`true`/`false`/`null`）、
  `artifact_count`。客户端不再先取原始摘要再调用本地精简器，只按共享契约校验紧凑响应（身份不一致或坏载荷 → 退出码 2）。
- `--full` 仅在指定 `RUN` 时生效，走原始 `GET .../summary`（不带 `view=compact`），返回 HTTP 原始摘要；
  原始摘要形状随实验族不同（通用路由与旧路由族字段不同），可能很大，只在精简摘要不足时使用。
  指定 `RUN` 时禁用分页（分页参数不适用）；非法 `limit`/`offset`、非法路径段按错误输入拒绝。
- `--metric PATH` 与 `--parameter NAME` 均可重复（SDK/MCP 对应 `metrics`/`parameters` 字符串列表），只与 `RUN` 一起使用，
  且与 `--full` 互斥；空列表、重复项、非法名字/点路径、列表查询带这些参数均在发任何 HTTP 前以退出码 2 拒绝。
  `--metric`/`--parameter` 作为查询参数附在同一次 `GET .../summary?view=compact` 上，每 RUN 固定 1 次 GET，
  不再额外请求 `/analysis`；默认六字段输出不变。
- `--metric` 由服务端在同一次请求中读取当前分析状态（复用 `analysis_state` 校验）并从分析 `summary` 提取，不读取
  `results/summary.json`、`analysis.yaml` 等文件；客户端校验服务端投影形状。
  输出 `metrics` 列表按请求顺序给出每项：`path`（显式点路径，保留原键名，含嵌套）、`value`（有限数值标量或 `null`）、
  `unit`（固定为 `null`；已删除中心指标表、单位映射与 `unit_source`）、`status`（`ok`/`unavailable`/`blocked`），
  非 `ok` 时附 `reason`。不再按实验内置指标路径、单位或不确定度映射；显式路径如 `circle_fit.radius_v`、`K_Hz_per_mA`
  也可用，但单位由调用方自行核对，工具不猜测、不输出 `unit_source`。布尔、缺失、非标量、非有限数值不输出数值，
  `value=null`、`status="unavailable"` 并给出原因。
- 指标请求的完整性检查：输出 `metrics_status`（`ok`/`blocked`）与 `metrics_reason`（`ok` 时为 `null`）。只有
  采集 `completion_status="completed"`、`analysis_status="completed"`，服务端当前分析状态接口为 200 且
  `summary.status="completed"`，摘要与当前分析状态一致、分析步骤全部 `completed` 时才输出数值；若采集未完成/失败/取消、
  摘要或当前分析未完成/过期（如 `stale`、`quality_failed`、`not_started`）、摘要 `analysis_error` 非空、状态冲突、
  步骤未全部完成，或分析状态接口返回 HTTP 409/422，则 `metrics_status="blocked"`、`metrics_reason` 说明原因，
  所有指标 `value=null`、`status="blocked"`，
  不输出 `native_quality`；此时只读查询仍退出码 0（报告本身可用，不代表实验成功）。分析状态载荷身份或结构非法、
  分析状态接口 404/5xx/传输错误或紧凑摘要投影失败仍退出码 2。
- 允许输出指标时另附 `native_quality` 对象，只复制分析 `summary` 中实际存在的原生质量字段
  （`quality_passed`、`success`、`phase_referral.quality`，键名为原始路径）；它与 `criteria_pass` 严格分开，
  不把 `quality_passed`/`success` 折算为 `criteria_pass`，也不引入阈值或综合结论。
- `--parameter` 从同一紧凑摘要响应的历史 `parameters` 快照读取（不发 schema/预检/额外 GET，禁用当前默认值填空）。
  输出 `parameters` 列表按请求顺序给出每项：`name`、`value`（原值，存在且为 `null` 时为 `null`）、`status`
  （`ok`/`missing`/`unavailable`）与必要的 `reason`；快照缺该键时 `status="missing"`、`value=null`，绝不回退到 schema
  当前默认值；`parameters` 缺失或不是对象时 `status="unavailable"`。参数列表与指标状态相互独立，指标被阻塞时仍返回参数。
- 实验声明了 `readout` 时，紧凑摘要附 `readout` 列表（与 `metrics` 同一完整性检查，无需 `--metric`）：每项 `name`、`value`、
  `unit`、`meaning`、`source`、`status`（`ok`/`unavailable`/`outdated`/`blocked`），按表归约的量另有 `at`（取值处的坐标列），
  非 `ok` 时附 `reason`。`outdated`：运行的分析版本与 `show` 给出的 `analysis_version` 不同且该量取不到，`reason` 写明版本差与
  重跑命令（`analyze EXP RUN --revision N --steps B01`，或 GUI 历史页重跑）；照 `reason` 补救，不用旧版本数据自行推算。
  最优点落在扫描网格端点时另附 `at_edge`（端点所在的列），提示极值可能在网格外。`best_*_gain` 一类比值量取两构型各自最佳点之比。
  带 `--table` 或 `--parameter` 时 `readout` 用精简形：每项只留 `name`、`value`、`unit`、`at`、`at_edge`、`status`、`reason`，
  去掉 `meaning` 与 `source`（`show` 的 `readout.metrics` 已给出）；`--parameter` 由服务端直接给精简形，`--table` 由客户端裁剪。
  `compare` 带 `--parameter` 时同样是精简形。
  `--text` 改为文本输出：首行身份与状态，其后每行一个量 `名称 = 值 单位 (at 列=值)`（4 位有效数字），再接 `--metric`/`--parameter`/取表各行。
- `--table NAME [--columns a,b] [--limit N] [--offset M]` 在摘要后另发 1 次 `analysis` 取表请求，结果放在 `table`；与 `--full` 互斥，
  `--columns`/`--limit`/`--offset` 必须与 `--table` 同用。
- 归档实验、未知运行、紧凑摘要身份（`experiment_id`/`run_id`）与请求不一致、非对象或字段非法载荷 → 退出码 2；
  不读取 NPZ/YAML 文件，也不写运行目录。

### `compare EXP RUN [RUN ...] [--budget N] [--metric PATH]... [--parameter NAME]...`

- 同一实验的多个运行必须由调用方显式列出（至少一个）；按输入顺序保留并去重（首次出现位置生效），
  不接受自动枚举全历史或跨实验列表。`--budget` 为正整数，默认 10，表示本次最多允许的唯一 RUN 查询次数；
  每个唯一 RUN 固定 1 次 `GET .../runs/{run_id}/summary?view=compact`（`metrics`/`parameters` 作为同一请求的
  查询参数，不额外发 GET）。所需次数（唯一 RUN 数）超过 `budget` 时在发任何 RUN 请求前直接退出码 2
  （错误文本给出所需次数与 `budget`）；首次 `/api/health` 版本协商不计入预算。
- 输出：`{"experiment_id": ..., "budget": N, "total": M, "runs": [...]}`；`runs` 中每条仅保留
  `run_id`、`completion_status`、`analysis_status`、`criteria_pass`、`artifact_count` 五个字段（默认不变）；
  请求 `metrics`/`parameters` 时每条复用 `results(exp, run, ...)` 的同一紧凑投影格式，追加对应的 `metrics`、
  `metrics_status`、`metrics_reason`、`native_quality`、`parameters` 字段（`metrics` 条目同样无固定单位映射，
  `unit` 为 `null`）。
  `criteria_pass` 严格保留 `true`/`false`/`null`，不推断质量、不输出综合结论或排名，不改变摘要。
- 指标状态被阻塞（采集未完成、摘要/分析过期未完成、冲突、分析状态 409/422 等）不算查询失败：该运行保留
  `metrics_status="blocked"`、`metrics_reason` 与 `value=null` 的指标项，不输出数值，其余运行继续按请求顺序返回。
  任一运行查询失败（404/5xx、紧凑摘要或分析载荷坏/身份不一致、字段列表非法等）立即停止并退出码 2，不返回部分结果；
  非法路径段、空列表、非法 `budget` 在发请求前拒绝。`compare` 只比较状态，不读取 NPZ/YAML/产物内容，
  不做过滤/排序 DSL 或离线重算。

### `compose SRC RUN DST --metric TARGET=PATH... --parameter TARGET=NAME...`

- 调用 `LabClient.compose(source_experiment_id, run_id, target_experiment_id, *, metrics=None, parameters=None)`：
  只读聚合跨实验源值与 schema 事实，**不做单位/类型/范围/只读/枚举/质量策略判断**（判断留给调用方），
  不授权、不预检、不提交；`overrides` 仍需由调用方显式用 `--allow`/`--allow-param` 交给 `run`/`submit`。
  `--metric TARGET=PATH`（可重复）把源运行指标点路径 `PATH` 映射到目标 schema 字段 `TARGET`；
  `--parameter TARGET=NAME`（可重复）把源运行历史参数快照键 `NAME` 映射到目标字段 `TARGET`。
  映射必须显式非空（两个映射至少给一项），目标字段在指标与参数之间也必须唯一；目标或源为空、重复目标、
  非字符串映射或非法路径段在发 HTTP 前退出码 2。
- 固定复用现有只读接口，不调用 `show` 全包、不 POST/不写盘/不申请硬件锁/不做空闲检查：
  调用 `results(SRC, RUN, metrics=..., parameters=...)` 一次：固定 1 次 `GET .../summary?view=compact`
  （指标/历史参数随同一请求传递，不额外请求 `/analysis`）；有历史参数映射时再 `GET /api/experiments/SRC/schema`，
  并始终 `GET /api/experiments/DST/schema`。总计仅指标 2 GET（紧凑摘要 + 目标 schema）、仅参数 3 GET
  （紧凑摘要 + 源/目标 schema）、两者 3 GET；源与目标相同则源 schema 复用目标 schema，仅参数或两者为 2 GET。
  任一 GET 失败、载荷坏或 schema 结构非法均退出码 2，不返回部分结果。
- 输出事实聚合（CLI stdout / SDK / MCP `report` 同形）：
  `source_experiment_id`、`run_id`、`target_experiment_id`、`quality`、`metrics`、`parameters`、`overrides`。
  - `quality` 原样列出源摘要事实：`completion_status`、`analysis_status`、`criteria_pass`，以及存在的
    `native_quality`、`metrics_status`、`metrics_reason`；不计算 `quality.status` 或通过/失败结论。
  - `metrics` 每项含 `target`、`source`（源指标路径）、`value`（源条目值或 `null`）、`unit`（源条目 `unit`，
    当前为 `null`）、`status`（原样复制源条目状态；源数组缺失为 `unavailable`、源条目缺失为 `missing`）、
    必要 `reason`、`target_field`（目标 schema 中实际存在的字段事实：`name`/`type`/`unit`/`read_only`/
    `minimum`/`maximum`/`options`；目标字段不存在时为 `null`）。
  - `parameters` 每项含 `target`、`source`（源历史参数名）、`value`、`unit`（源 schema 字段 unit，缺失时 `null`）、
    `status`（`ok`/`missing`/`unavailable` 原样复制）、必要 `reason`、`source_field` 与 `target_field` 的 schema 事实。
    历史参数只使用同一 `/summary.parameters` 快照；缺键以 `status="missing"` 事实呈现，不回退 schema 默认值。
  - `overrides` 只收集 `status="ok"` 的已映射目标字段值，不含 schema 默认值或未映射字段；仍需显式授权，
    可在核对事实后作为 `run`/`submit` 的 `--param` 来源。
  - 不拒绝单位不一致、类型不符、越界、只读字段、缺失/blocked 指标、缺失参数、质量失败或未知质量：这些均以条目
    `status`/`reason`、`source_field`/`target_field` 事实和 `quality` 原样返回，由调用方判断；整批查询仅在结构
    非法（空映射/重复目标/非字符串）、schema 结构损坏或 HTTP/载荷错误时退出码 2。
- 示例：`compose coil-constant-calibration <RUN> pi-width-scan --metric COIL_CONSTANT_HZ_PER_MA=K_Hz_per_mA`
  返回源指标 `value`、`target_field`（含 `unit="Hz/mA"` 事实）与 `quality` 原始事实；源条目 `status="ok"` 时
  `overrides={"COIL_CONSTANT_HZ_PER_MA": <K_Hz_per_mA>}`。是否采用该值、单位/范围是否匹配以及后续授权由调用方判断；
  该计划不会自动启动任何实验或分析。

### `analysis EXP RUN [--full | --table NAME [--columns a,b] [--limit N] [--offset M]]`

- 调用 `LabClient.analysis_state(...)`，只读查询 `GET /api/experiments/{id}/runs/{run_id}/analysis?view=compact`：
  固定 1 个 GET（读超时 600 s：GUI 进程内首次读取大运行要逐字节核对原始数据指纹，系统文件缓存冷时单运行实测 103–230 s，
  `compare` 两个大运行首调 234 s，之后约 1–10 s），不 POST、不触发分析执行、不写盘、不占硬件锁。宿主把命令转后台或先超时，
  服务端仍会算完并缓存，再调一次即可。
- 默认紧凑视图：`experiment_id`、`run_id`、`revision`（非负整数）、`status`/`error`（取 `summary.status`/`summary.error`，缺失为 `null`）、
  `options`（分析选项对象）、`steps`（每项 `id`、`status`、`error`、`artifact_count`）、`summary`（结构概览：标量原样，
  长文本截到 240 字符，记录列表折成 `{"_table": 行数, "columns": [...]}`，过深或过大的对象折成 `{"_keys": 键数}`，
  其余长列表折成 `{"_list": 长度}`）；实验声明了 readout 时
  附 `readout`（同 `results`，但不做完整性门控）。丢弃 `fingerprint`、`files`、`input_fingerprint`、`source_signature`。
- `--table NAME` 取一张记录表，结果在 `table`：`name`、`path`、`columns`、`units`、`total`（总行数）、`offset`、`rows`（行数组）；
  此时 `readout` 用精简形（同 `results`，去掉 `meaning` 与 `source`）。
  `NAME` 是 `show` 给出的 `readout.tables[].name` 或 summary 中记录列表的点路径（概览里带 `_table` 的键）；
  `--columns` 省略时取声明列，未声明则取全部列；`--limit` 默认 50、允许 1..500，`--offset` 默认 0。
  表或列不存在 → HTTP 404（错误文本列出可取的表或现有列），非法表名/列名/分页 → 422，均为退出码 2。
- `--full` 返回原始分析状态（含 `fingerprint` 与完整 `summary`，大运行可达 MB 级），与 `--table` 互斥，只在紧凑视图不够时使用。
- 客户端严格校验响应：身份与请求一致；`revision` 为非布尔非负整数；`options` 为标量对象；`steps` 每项字段类型正确；
  请求 `--table` 时必须有 `table` 且行宽与列数一致。非法路径段、坏载荷或接口错误（404/409/422 等）→ 退出码 2，不重试、不 POST。
  紧凑视图与取表需 `/api/health` 声明能力 `readout`，旧版 GUI 报「运行目录 GUI 版本过旧，需要发布」。
- 运行仍在写入或分析资格不满足时 GUI 返回 409/422；`analysis` 只展示当前保存/可计算的阶段状态，不代替分析执行，
  也不代替 `results EXP RUN` 的质量判据。需要写分析产物/提交分析任务时用写操作 `analyze EXP RUN ...`，
  提交后用 `wait`/`job` 跟踪，再回到只读 `analysis`/`results` 查看结果。

### 解读规则

- `completion_status` 描述采集或运行的完成情况，缺失时为 `unknown`。`analysis_status` 描述分析进度或结论，
  可能是 `waiting_calibration`、`quality_failed`、`stale` 等，缺失时为 `null`。
- `criteria_pass` 只在分析完成、状态一致且摘要含明确布尔判据时才有值。任务成功后，按报告的 `run_id` 或
  `run_dir` 末级目录名查询本次运行。并发运行时，历史列表第一项可能属于其他任务。
- `results`/`compare` 请求 `metrics` 时，只有状态检查通过（`metrics_status="ok"`）才输出数值；`blocked` 时
  `metrics_reason` 说明原因、指标 `value=null`，仍为查询成功（退出码 0），不能把 `null` 当测量值。
  `native_quality` 是分析 `summary` 的原生字段，与 `criteria_pass` 分开，不得互相推断；
  `parameters` 中 `status="missing"` 表示历史快照没有该键，`value=null` 不等于存在且为 `null`（后者 `status="ok"`）。
- `completed` 不代表科学验收通过；`criteria_pass=null` 不等于通过；`quality_failed`/`failed`/`cancelled`
  必须按失败或未完成报告，不能静默重试或伪造通过；`stale`/`partial` 表示需要按实验流程重算或补步骤。
- `artifact_count` 是摘要中记录的产物数量，不是完整文件清单；需要产物明细时再取 `--full` 或对应 HTTP 路由。
- `wait`/`job` 查询成功（退出码 0）只表示查询成功，不代表实验成功；必须读取 `status`、`error` 与
  `result`/步骤状态，结合 `results EXP RUN` 的 `completion_status`、`analysis_status`、`criteria_pass`
  判断。后台提交只执行采集步骤并自动收尾，不自动分析；`compare` 只并列展示状态，不替调用方下质量结论。
- `run`/`script-run` 报告退出码 1 时仍可从 stdout JSON 读取 `error`、`result`、`run_dir`、`step_states`、
  `safety_shutdown` 定位失败阶段；数据目录位于运行目录 `data/<data_type>/<run_id>/`，报告中的 `run_dir` 为绝对路径。
- `job` 摘要中 `result` 为任务类型对应的载荷（一次性实验常见 `run_dir`/`artifacts`，会话为会话快照），
  按需读取，不要把整份 `result` 当作精简结果；分析结论以 `results EXP RUN` 为准。

## 6. 边界与安全规则

- 真实上机权限、上机前说明、结束报告与“失败即停”按仓库 `AGENTS.md` 执行；授权与退出码处置速查见 [agent_quickstart.md](agent_quickstart.md)「授权与安全」。CLI 的 `--allow`/`--allow-param` 不扩大权限，也不能绕过预检或退出码 2。
- 不得修改或试图绕过 `params/safety_limits.yaml`、接线、映射、设备库、实验默认参数或运行目录服务状态；
  CLI 不提供这些接口。
- 不要取消用户在 GUI 自行启动的任务；发现异常立即报告并请用户取消。`cancel` 用于自己启动且仍需终止的任务。
- `list`、`job`、`jobs`、`wait`、`results`、`compare`、`compose`、`analysis`、`show`、`status` 只读且无硬件锁；不要在只读查询里传 `--allow`
  或触发 POST 接口。
- 台账仅跟踪启用台账 GUI 的后台选步会话与按实验离线分析（`<ROOT>/tmp/gui_jobs/jobs.sqlite3`，不跨根、不自动
  清理、重启不续跑，非终态任务标记中断待核查；交互会话、旧 `/runs`、脚本、对比等不接台账）；查询成功/找回
  不代表实验或安全收尾成功，必须读状态与错误。旧版 GUI 不支持 `step_ids`/`request_id`（422/409）时直接
  拒绝，不自动降级或回退。`jobs` 必须校验 `X-Lab-Job-Query: 1`，不因键命中就冒充同参数任务。
- `request_id` 只用于新后台选步会话与离线分析，绑定规范请求指纹；撤销/换根/清库会失去找回与幂等窗口。
  `--compact` 仅影响 job/wait 的紧凑投影（请求 `view=compact&compact=true`，省略 result/run_dir），默认输出不变；
  所有紧凑查询都要求运行目录 GUI 提供 `agent_api_version`/`compact_views`，旧 GUI 明确报版本过旧并退出码 2，不回退原始路径。
- `analyze` 会写/覆盖运行目录分析产物，执行前确认 `revision`、步骤与参数来自当前运行；不要自动重试或
  回退旧分析接口，`analysis` 只读查询不能替代分析执行。分析本身不连接仪器、不占用采集硬件队列，但会
  产生磁盘写入，仍不得在未确认目标时触发。
- 本指南描述约定接口；实际字段与本机可用命令以 CLI 帮助及 HTTP 返回为准。不猜测字段，不编造未提供的筛选、
  分页或分析能力。

## 可复现的接口成本基准

在开发环境执行 `python -m tools.benchmark_agent`。它在系统临时目录生成两组合成线圈数据并执行真实离线分析，
通过进程内 TestClient 以 `view=compact` 读取结果和目标参数定义（版本握身在场景计数前完成，不计入 GET 数）。
不会访问运行服务或仪器。输出比较同一次调用所需的原始响应总和
与 SDK 结果，双方均采用无缩进 UTF-8 JSON。每条结果单独列 HTTP GET 次数。该口径不计模型提示词、工具定义、
宿主截断、分析时间或预先编写过滤代码的成本，不能直接换算为 token 或完整任务耗时。
