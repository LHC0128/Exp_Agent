# Agent 实验平台 MCP 接入指南（stdio）

本仓库提供 `tools/lab_mcp_server.py`，用官方 Python MCP SDK（v2）把 `tools/lab_client.py`
的客户端方法与只读迭代建议包装成 18 个 MCP 工具。MCP 服务是独立 stdio 进程，经运行目录 GUI
（`http://127.0.0.1:8000`）复用硬件队列/锁、安全限值、温控时序、取消检查点与安全收尾；
不直接连接仪器，不提供配置修改或任意脚本执行工具，不新增端口、鉴权或安全配置。
CLI/HTTP 的完整工作指南见 [agent_lab.md](agent_lab.md)。

## 1. 安装与启动

MCP 适配使用独立隔离环境，不装入日用 `agent_exp_env` 或运行目录：

```
python -m venv .cache\mcp-env
.cache\mcp-env\Scripts\python.exe -m pip install -r tools\requirements-mcp.txt
.cache\mcp-env\Scripts\python.exe -m pip check
```

- `tools/requirements-mcp.txt` 固定本轮验证通过的 `mcp==2.3.0`、`httpx==0.29.0` 与
  `pytest==9.2.0`；安装或升级依赖仍需按 `AGENTS.md` 获得用户授权。
- 启动入口（任意工作目录均可，服务会自举仓库根）：
  ```
  D:\Code\exp_agent\.cache\mcp-env\Scripts\python.exe D:\Code\exp_agent\tools\lab_mcp_server.py
  ```
  也可在仓库根目录运行 `.cache\mcp-env\Scripts\python.exe -m tools.lab_mcp_server`。
- stdout 只承载 MCP 协议；日志与进度经 stderr，不要在服务中向 stdout 打印。
- 宿主注册写在各自本地配置中，保存在仓库之外，stdio 示例：
  ```json
  {
    "mcpServers": {
      "exp-agent": {
        "command": "D:\\Code\\exp_agent\\.cache\\mcp-env\\Scripts\\python.exe",
        "args": ["D:\\Code\\exp_agent\\tools\\lab_mcp_server.py"]
      }
    }
  }
  ```
  宿主工具超时应大于 `timeout + cleanup_timeout`（默认 3600 + 600 秒）；否则宿主提前返回时任务
  仍在 GUI 运行，可用 `lab_job_summary` 查进度、用 `lab_cancel` 或 GUI 取消。

## 2. 工具

| MCP 工具 | LabClient / CLI 对应 | 性质 | 参数 |
| --- | --- | --- | --- |
| `lab_status` | `status` | 只读 | 无 |
| `lab_knowledge` | `knowledge` | 只读 | `query`、`topic`、`experiment_id`、`category`、`detail=False`、`limit=10`、`offset=0`，[研究笔记](../research/README.md)仅含方法，暂无已核实的实测记录 |
| `lab_capabilities` | `capabilities` | 只读 | `category`、`query`、`limit=10`、`offset=0`，默认返回概览 |
| `lab_list_experiments` | `list_experiments` / `list` | 只读 | `include_archived=False`、`query=None` |
| `lab_show` | `show` / `show EXP [--full]` | 只读 | `experiment_id`、`full=False`（full 含可用指标描述 `metrics`）；服务端单次 `view=compact` 投影 |
| `lab_job_summary` | `job_summary` / `job [--compact]` | 只读 | `job_id`、`compact=False`；走服务端 `view=compact`（可选 `compact=true`） |
| `lab_jobs` | `find_jobs` / `jobs` | 只读 | `request_id=None`、`experiment_id=None`、`status=None`、`kind=None`、`setup_id=None`、`limit=20`、`offset=0` |
| `lab_wait` | `wait_job_summary` / `wait [--compact]` | 只读 | `job_id`、`timeout=3600.0`、`compact=False`；走服务端 `view=compact` |
| `lab_results` | `results` / `results` | 只读 | `experiment_id`、`run_id=None`、`limit=None`、`offset=None`、`full=False`、`metrics=None`、`parameters=None`；默认服务端 `view=compact` |
| `lab_compare` | `compare` / `compare EXP RUN [RUN ...] [--budget N]` | 只读 | `experiment_id`、`run_ids`（必填，显式列表）、`budget=10`、`metrics=None`、`parameters=None`；每唯一 RUN 1 次 `view=compact` |
| `lab_iterate_suggest` | `suggest` | 只读 | experiment_id、parameter、candidates、metric、unit、target_min、target_max、direction、max_rounds、request_id，可选 run_ids |
| `lab_compose` | `compose` / `compose SRC RUN DST --metric TARGET=PATH... --parameter TARGET=NAME...` | 只读 | `source_experiment_id`、`run_id`、`target_experiment_id`（均必填）、`metrics=None`、`parameters=None`（目标字段->源指标路径/源历史参数名） |
| `lab_analysis` | `analysis_state` / `analysis` | 只读 | `experiment_id`、`run_id` |
| `lab_analyze` | `analyze` / `analyze EXP RUN --revision N --steps ... [--request-id ID]` | 写操作 | `experiment_id`、`run_id`、`revision`（必填）、`steps`（必填）、`analysis_parameters=None`、`request_id=None` |
| `lab_run` | `run` / `run EXP` | 写操作 | `experiment_id`、`allow`（必填）、`allow_param=None`、`params=None`、`steps=None`、`timeout=3600.0`、`cleanup_timeout=600.0`、`dry_run=False` |
| `lab_submit` | `submit` / `submit EXP [--request-id ID]` | 写操作 | `experiment_id`、`allow`（必填）、`steps`（必填）、`allow_param=None`、`params=None`、`dry_run=False`、`request_id=None` |
| `lab_cancel` | `cancel_and_wait` / `cancel` | 写操作 | `job_id`、`cleanup_timeout=600.0` |
| `lab_device_read` | `read_device` / `device-read` | 只读数据（短时硬件锁） | `device_id` |

- 不提供任意脚本执行工具，也不提供修改安全限值、接线、映射、设备库、默认参数或重启服务的工具。
- 紧凑查询协议：`lab_list_experiments`、`lab_show`、`lab_job_summary`、`lab_wait`、`lab_results`、`lab_compare`、
  `lab_compose`、`lab_iterate_suggest` 与对应 CLI 共用服务端 `view=compact` 投影。每个客户端实例首次紧凑请求前
  读取 `/api/health` 校验 `agent_api_version`（当前 `1`）且 `agent_capabilities` 含 `compact_views`；旧 GUI 缺字段
  或能力时返回 `exit_code=2` 并报「运行目录 GUI 版本过旧，需要发布」，不回退原始查询路径。`lab_status` 仍读取实时健康。
- `lab_list_experiments` 默认排除归档；`include_archived=True` 才返回不可运行的归档静态卡片；
  `query` 按 id/title/description 不区分大小写子串筛选。服务端按 `view=compact` 过滤并投影（仅 7 个规范字段，
  `total` 为过滤后条数），客户端按共享契约校验响应。
- `lab_job_summary` 返回任务摘要（不含 events）；查询成功 `exit_code=0`，即使任务 failed/cancelled；
  必须读 `report.status`、`report.error`，不能只看退出码。
- `lab_job_summary`/`lab_wait` 固定请求 `GET /api/jobs/{job_id}?view=compact`：默认由服务端返回 12 个摘要字段
  （`job_id`、`kind`、`setup_id`、`status`、`stage`、`percent`、`estimated_remaining_seconds`、`message`、
  各时间戳、`error`）加 `result`/`run_dir`（不含 `events`）；`compact=True` 另带 `compact=true`，不返回
  `events`、`result` 及由 `result` 派生的 `run_dir`。客户端按共享契约校验投影，缺字段或坏载荷 `exit_code=2`，
  不回退旧路径；默认 `compact=False` 输出保持原样。
- `lab_wait` 与 CLI `wait` 共用 `LabClient.wait_job_summary`：只读轮询 `GET /api/jobs/{job_id}?view=compact`
  （`compact=True` 另带 `compact=true`）直到
  `completed`/`failed`/`cancelled`，返回与 `lab_job_summary` 同形摘要（不含 events，终态均 `exit_code=0`）。
  `timeout` 必须为正的有限秒数（默认 3600）；超时或中断 `exit_code=2`、错误含“未请求取消”，不调用取消、
  不改变任务状态，可再次 `lab_wait` 或显式 `lab_cancel`；`lab_wait` 不返回 `exit_code=1/3`。
- `lab_jobs` 与 CLI `jobs` 共用 `LabClient.find_jobs`：只读 1 个 `GET /api/jobs?request_id=...&experiment_id=...&status=...&kind=...&setup_id=...&limit=...&offset=...`，
  返回 `report` 为摘要数组（默认 `limit=20`、`offset=0`；CLI 输出同数组）；`request_id` 须为 1-128 可见 ASCII
  无空白，`status` 为逗号分隔的 `queued`/`running`/`completed`/`failed`/`cancelled`，非法类型/值发请求前
  `exit_code=2`；所有筛选值 URL 编码；`request_id` 筛选最多返回 1 条，超过拒绝。响应必须含
  `X-Lab-Job-Query: 1`，旧服务缺失该头时 `exit_code=2`，不采用其忽略筛选返回的全量任务。无硬件锁、不触发任务。
- `lab_results` 不传 `run_id` 返回分页列表（默认 limit=20、offset=0，limit 1..500），服务端按
  `view=compact` 过滤分页并投影条目（仅保留存在的 `run_id`、`timestamp`、`run_tag`、`completion_status`、
  `analysis_status`、`artifacts`），客户端按共享契约校验响应。传 `run_id` 返回该次运行的服务端紧凑摘要
  （`GET .../summary?view=compact`，字段见 [agent_lab.md](agent_lab.md)），`full=True` 走原始
  `GET .../summary`（可能很大）且不能同时传分页参数。传 `run_id` 时可同时传 `metrics` 与/或 `parameters`
  字段列表（均为字符串列表，可选；与 `full=True` 互斥，仅在发 HTTP 前校验）：二者作为查询参数附在同一次
  `view=compact` GET 上，每 RUN 固定 1 次 GET，不再额外请求 `/analysis`。`metrics` 每项按原始点路径从
  服务端当前分析 `summary` 提取有限非布尔物理标量，首批仅标准 MX、正弦 MX 与线圈常数有已核实单位，
  其他实验/路径 `unit=null`；`parameters` 只读 `/summary.parameters` 历史快照，缺键 `status="missing"`、
  不回退当前默认值。指标状态不完整、过期或冲突时 `metrics_status="blocked"`、`metrics_reason` 给原因且
  所有 `value=null`，不输出过期数值；`native_quality`（如 `quality_passed`、`success`、`phase_referral.quality`）
  与 `criteria_pass` 分开，不互相折算，也不引入阈值。
- `lab_compare` 与 CLI `compare` 共用 `LabClient.compare`：显式 `run_ids` 保序去重，每个唯一 RUN
  固定 1 次 `GET .../runs/{run_id}/summary?view=compact`；可选 `metrics`/`parameters` 列表复用同一紧凑投影，
  作为同一请求的查询参数，不增加 GET。`budget` 按所需唯一 RUN 查询次数在请求前预拒（正整数，默认 10；
  首次 `/api/health` 版本协商不计入），超出返回 `exit_code=2`。
  每项默认投影 `run_id`、`completion_status`、`analysis_status`、`criteria_pass`（保留 `true`/`false`/`null`）、
  `artifact_count`，可选追加 `metrics`、`metrics_status`、`metrics_reason`、`native_quality`、`parameters`；
  指标阻塞不算查询失败（该项 `metrics_status="blocked"`、`value=null` 并给原因），但任一运行查询/紧凑摘要
  或分析载荷/身份失败立即停止并返回 `exit_code=2`，不返回部分结果。只读、无硬件锁。
- `lab_compose` 与 CLI `compose` 共用 `LabClient.compose`：只读生成跨实验复用计划，
  **不授权、不预检、不提交**，授权与预检仍须由调用方用 `lab_run`/`lab_submit` 显式完成。
  复用 `results` 一次取源运行紧凑摘要（`view=compact`，指标/历史参数随同一请求）并读取真实 schema，
  不调用 `lab_show` 全包、不 POST、不写盘、无硬件锁：仅指标 2 GET（紧凑摘要 + 目标 `/schema`）、
  仅参数 3 GET（紧凑摘要 + 源/目标 `/schema`）、两者 3 GET；源与目标相同时源 schema 复用目标 schema，
  仅参数或两者为 2 GET。`metrics`/`parameters` 映射必须显式非空且目标字段
  跨两者唯一；空映射、空目标、重复目标、非法路径段在发 HTTP 前 `exit_code=2`。计划含
  `source_experiment_id`、`run_id`、`target_experiment_id`、`quality`、`metrics`、`parameters`、
  `overrides`；`overrides` 只含已映射目标值，不含 schema 默认值，可直接传给 `lab_run`/`lab_submit`
  的 `params` 并另传 `allow`/`allow_param`。严格按真实 schema 校验目标字段存在、`read_only=false`、
  类型/`minimum`/`maximum`/枚举 `options`；指标须 `metrics_status=ok`、各项 `status=ok`、有限数值，
  源/目标单位均非空且严格逐字符一致（不猜测、不换算）；历史参数只用 `/summary.parameters` 快照，
  缺失/`unavailable` 拒绝且不回退默认值，按源/目标 schema 校验类型与单位并满足目标约束；拒绝不完整
  采集、指标 blocked/未知/非有限与明确失败质量（`criteria_pass=false`、明确失败分析状态或原生质量
  `false`）；未知质量标为 `quality.status="unknown"` 且 `criteria_pass=null`，不冒充通过。任一映射
  失败整批 `exit_code=2`、不输出部分 `overrides`。示例：
  `coil-constant-calibration` 的 `K_Hz_per_mA` -> `pi-width-scan` 的
  `COIL_CONSTANT_HZ_PER_MA`（均 `Hz/mA`）。
- `lab_analysis` 与 CLI `analysis` 共用 `LabClient.analysis_state`：仅 1 个 GET
  `GET /api/experiments/{id}/runs/{run_id}/analysis`，不 POST、不触发分析、不写盘、不占硬件锁。
  返回白名单投影 `experiment_id`、`run_id`、`revision`、`status`、`error`、`options` 与
  `steps`（每项 `id`、`status`、`error`、`artifact_count`），丢弃 fingerprint/files 等大字段；
  `status`/`error` 缺失时为 `null`。非法路径段、坏载荷或接口错误（404/409/422 等）返回 `exit_code=2`。
- `lab_analyze` 与 CLI `analyze` 共用 `LabClient.analyze`，复用既有
  `POST /api/experiments/{id}/runs/{run_id}/analysis` 执行离线分析（写操作，会写/覆盖运行目录分析产物）：
  - `revision` 必填非负整数；`steps` 必填、显式非空且唯一，不会隐式全选；`analysis_parameters` 为分析参数
    对象（未传为 `{}`）。输入非法在发请求前返回 `exit_code=2`；`steps` 可从 `lab_show(full=True)` 的
    `analysis_steps` 与只读 `lab_analysis` 获取。
  - 只发一次 POST，不调用空闲检查、不申请硬件锁、不连接仪器、不等待；校验响应含有效 `job_id` 后立即返回
    `report`（`experiment_id`/`run_id`/`revision`/`steps`/`analysis_parameters`/`job_id` 及可选
    `status`/`message`/`error`）。用 `lab_wait`/`lab_job_summary` 跟踪任务，再用 `lab_analysis`/
    `lab_results` 查看状态；提交返回 `exit_code=0` 仅表示任务已创建，**不代表分析成功**。
  - 可选 `request_id`（1-128 可见 ASCII 不含空白）仅传入时校验、作为 JSON 字段提交并在 `report` 回显，
    未传入时旧请求/输出不变。启用台账的 GUI 将分析任务记入 `<ROOT>/tmp/gui_jobs/jobs.sqlite3`（同根保留窗口，
    不跨根、不续跑；重启恢复后同键同请求返回原任务的 failed 状态，终态记录默认列表不混入，可用筛选或 job 查）。
    同键同请求返回原任务当前真实状态（同一 job_id，不新建线程/重跑）；同键异指纹或跨端点 409
    `idempotency_conflict`，无存活原任务 409 `idempotency_replay_unavailable`；错误保留 `X-Error-Code`、详情与
    `lab_jobs(request_id=...)` 查回提示，不自动重试/回退；响应丢失先查 `lab_jobs`/`lab_analysis` 或 GUI。
  - 不自动重试、不回退旧分析接口。HTTP 409（`revision_conflict`/`analysis_running`/
    `comparison_running`/`no_analyzer` 等）保留状态码、错误详情与 `X-Error-Code` 冲突代码并返回
    `exit_code=2`；404/422 等也保留原响应详情。响应丢失、非 JSON、缺少有效 `job_id` 或中断时返回
    `exit_code=2`，提示先查 `lab_job_summary`/`lab_analysis` 或 GUI 确认是否已创建任务，确认前勿直接重跑。
- `lab_show` 与 CLI `show` 共用 `LabClient.show`：固定 1 个 `GET /api/experiments/{id}?view=compact`
  （`full=True` 带 `full=true`），由服务端从定义、schema 与已注册会话流程投影；首次查询前做一次 `/api/health`
  版本协商。默认 `full=False` 严格保持旧紧凑投影
  （`experiment_id`/`title`/`data_type`/`mode`/`fields`，会话含 `steps`/`finish_step_id`；字段只保留原响应
  存在的 `name`/`default`/`label`/`unit`/`min`/`max`，不含 `description`/`analysis_steps`/`type`/
  `minimum`/`maximum`/`options`/`read_only`）。需查看上下限 `minimum`/`maximum`（0 保留、`null` 省略）、
  枚举 `options`（键存在即保留含 `[]`）、`type`/`read_only`、`description` 与紧凑 `analysis_steps`
  （含非空 `artifacts`/`quality_gates`，按需附加非空 `parameters`/`display_parameters`）时传
  `full=True`（CLI `show EXP --full`）；`full=True` 还返回 `metrics` 可用指标描述（`path`/`unit`/`unit_source`，
  首批仅标准 MX、正弦 MX（含 TANGENT_MODE 形状；每项布尔 `tangent_mode`：true 仅 TANGENT_MODE 切向形状，
  false 为共享/非切向形状，请求 metrics 时按当前 TANGENT_MODE 选路径）与线圈常数有映射，其他实验为 `[]`，
  仍可按显式点路径提取且单位 `null`）。
  默认 `full=False` 输出保持不变，`full` 不增加 GET。`mode=job` 不含步骤字段；归档实验的 compact 请求
  返回 410（`exit_code=2`）。旧版 GUI 缺紧凑协议字段时返回「运行目录 GUI 版本过旧，需要发布」，不回退三次原始 GET。
  字段规则见 [agent_lab.md](agent_lab.md)。
- `lab_run`：
  - `allow` 必填且必须包含 `experiment_id`；`allow_param` 格式为 `名称=下限:上限`（可省略一端）
    或 `名称=a|b`；`params` 只允许覆盖已授权且属于 schema 的字段；未传的参数保持 GUI 当前默认值。
  - `allow`/`allow_param` 是本次操作参数记录，不是安全边界；`runtime_mode=lab`、空闲检查、GUI 预检、
    安全限值、硬件队列/锁、取消检查点与安全收尾全部沿用现有实现，不能绕过。
  - 建议先 `lab_show`（查约束时传 `full=True`），再带 `dry_run=True` 预检，通过后才去掉 `dry_run` 实际运行；上机仍按
    `AGENTS.md` 的授权、告知与“失败即停”规则执行。
  - `steps` 仅用于分步会话（不含结束节点，缺省全部可执行节点）；一次性运行传 `steps` 由
    `LabClient` 拒绝（`exit_code=2`）。
  - 任务开始后超时或异常会先取消并等待安全收尾；`cleanup_timeout` 内未确认结束即 `exit_code=3`。
- `lab_submit`：
  - 与 `lab_run` 共用授权、参数解析、空闲检查与预检阶段；`allow`、`steps` 必填，`steps` 必须显式、
    非空、唯一、不含结束节点（不会隐式全选）；仅分步会话实验可用，一次性运行/未知步骤/非法 `steps`
    返回 `exit_code=2`。`steps` 应避开条件节点（仅在特定参数模式或分支可执行的节点）；先用
    `lab_show(full=True)` 查看流程，必要时 `dry_run=True` 预检，确认节点前置满足后再提交。
  - 检查通过后只发一次 `POST /api/experiments/{id}/sessions`，请求体
    `{"parameters": ..., "step_ids": [...]}`，校验响应含非空字符串 `session_id` 与 `job_id` 后立即返回
    `report`（含 `session_id`、`job_id`、`status` 等；`exit_code=0` 仅表示会话/任务已创建）。不等待、
    不轮询、不自动重试、不发送 `/steps` 或 `/finish`，也不回退交互式会话。
  - 可选 `request_id`（1-128 可见 ASCII 不含空白）仅传入时校验，作为 JSON 字段提交并在 `report` 回显；
    未传入时旧请求/输出兼容。仍完整执行授权、参数、空闲与预检（繁忙先用 `lab_jobs` 查询，不能绕过，也不能
    仅凭键命中就把不同参数/步骤的任务当作本次结果返回）。同键同请求服务端返回原任务；同键异指纹/跨 setup
    409 `idempotency_conflict`，重启后无法重放 409 `idempotency_replay_unavailable`，错误保留
    `X-Error-Code`、原详情与 `lab_jobs(request_id=...)` 查回提示；不自动重试/回退。响应丢失先查 `lab_jobs`
    或 GUI，确认前勿直接重跑。
  - 旧版 GUI 不支持 `step_ids` 会返回 422（或 404/405），`lab_submit` 直接返回 `exit_code=2`，不省略
    `step_ids` 重试或降级；需升级/切换 GUI。若响应丢失、非 JSON 或缺少有效 `session_id`/`job_id`，
    返回 `exit_code=2` 并提示先查 `lab_status`/`lab_job_summary` 或 GUI 确认是否已创建，确认前不要重跑。
  - 后台只执行所选采集步骤并自动执行一次结束节点，**不自动分析**；提交后可用 `lab_wait`/
    `lab_job_summary` 查询终态，`lab_wait` 查询成功不代表实验成功。启用台账的 GUI 将自动会话记入
    `<ROOT>/tmp/gui_jobs/jobs.sqlite3`，同根保留窗口内可用 `lab_jobs`/筛选或 job 查询找回（不跨根、不自动清理、
    重启不续跑；重启后未完成任务标记 failed/中断待核查，重放同键会话返回含原 job_id 的 409，不复活会话）；
    旧版/未启用台账任务仍可能只在内存，重启后 404，已落盘运行数据仍可用 `lab_results` 查询。
- `lab_device_read` 会检查空闲并申请 GUI 短时硬件锁，忙时拒绝；不修改任何输出或配置。

## 3. 返回格式与退出码

每个工具返回 MCP `CallToolResult`：`content[0].text` 与 `structuredContent` 是同一 JSON 对象。

- 成功或实验已结束（`exit_code` 为 0 或 1）：
  ```json
  {"exit_code": 0, "report": { ... }}
  ```
  `report` 与 CLI `stdout` JSON 同形。`exit_code=0`：查询成功（含 `lab_jobs`/`lab_compose`；后者仅生成计划），`lab_submit` 已创建会话/任务，`lab_analyze` 已创建分析任务（均不代表最终成功），或 `lab_run` 的 `report.status` 为
  `completed`/`dry_run`、无 `interrupted`、无 `session_error` 且无 `failed`/`quality_failed`/`cancelled`
  步骤；`exit_code=1`：实验已启动但失败/取消/步骤失败/中断，仍返回 `report`（含 `status`、`error`、
  `run_dir`、`step_states`、`safety_shutdown` 等）。
- 开始前拒绝或接口错误（`exit_code=2`，`is_error=true`）：
  ```json
  {"exit_code": 2, "error": "拒绝：..."}
  ```
  覆盖参数未授权/越界、预检失败、GUI 非运行模式或忙碌、归档实验、未知实验/任务/运行、非法路径段
  与分页、运行目录 GUI 版本过旧或缺少 `agent_api_version`/`compact_views`、紧凑投影/身份校验失败、
  `lab_submit` 步骤非法/旧服务 422/响应丢失或缺少 `session_id`/`job_id`、
  `lab_analyze` 修订/步骤/参数非法、`request_id` 非法（1-128 可见 ASCII 无空白）、旧服务 422 或
  409 幂等冲突/重放不可用（保留 `X-Error-Code`、详情与查回提示）、`lab_results`/`lab_compare` 的
  `metrics`/`parameters` 列表非法或与 `full=True` 互斥、`lab_jobs` 缺 `X-Lab-Job-Query: 1` 头/坏载荷/
  筛选非法或 `request_id` 命中多条、`lab_compose` 映射为空/目标重复/只读/类型或单位不符/越界/枚举不符/
  指标 blocked 或非有限/历史参数缺失/质量失败/schema 坏、HTTP 409/404/422 冲突或错误、响应丢失或缺少 `job_id`、`lab_compare` 所需每唯一 RUN 一次 GET 超预算
  或任一运行紧凑摘要/分析载荷坏或接口失败、`lab_wait` 超时/中断（未请求取消）、`lab_analysis` 坏载荷、无法连接
  `127.0.0.1:8000` 等。
  若提交后连接中断或响应未知，先用 `lab_status`/`lab_job_summary` 或 GUI 核对是否已创建会话/任务，
  确认前不要重复提交。
- `lab_analyze` 会写/覆盖运行目录分析产物，仅在明确需要重算/补算分析时执行；确认前不要重跑，冲突时先只读
  刷新 `lab_analysis` 的修订与状态。启用台账的 GUI 将任务记入 `<ROOT>/tmp/gui_jobs/jobs.sqlite3`（同根保留窗口，
  不跨根、不自动清理；重启不续跑，恢复后同键重放返回原任务 failed 状态）；旧版/未启用台账任务可能只在内存，
  重启后 404，已写入的分析产物仍可用 `lab_analysis`/`lab_results` 查询。
- 安全收尾未确认（`exit_code=3`，`is_error=true`）：
  ```json
  {"exit_code": 3, "error": "安全收尾未确认：...。立即停止后续上机，请用户到 GUI 核查，不要重试。"}
  ```
  必须立即停止后续全部上机并请用户到 GUI 核查，不得重试或绕过。
- MCP 入参不满足 schema（例如缺少 `allow`）由 SDK 在调用工具前拒绝（`is_error=true`），同样不会
  启动任务。

## 4. 只读查询与结果解读

推荐流程：`lab_list_experiments(query=...)` 找实验 ID → `lab_show(full=True)` 查参数约束与采集/分析步骤（默认紧凑）→ `lab_results`
看历史 → `lab_compare` 比较同一实验多次运行的状态 → `lab_analysis` 查分析状态与步骤 → `lab_results(run_id=...)`
读精简结果 → 需要跨实验复用已核验指标/历史参数时用 `lab_compose` 生成计划，再显式授权交给 `lab_run`/`lab_submit` →
需要细节再 `full=True` 或读对应 HTTP 产物接口；长时间任务可用 `lab_wait` 只读等待终态。

- `completion_status` 描述采集/运行是否完成；`analysis_status` 描述离线分析结论；`criteria_pass`
  只在摘要含明确验收判据且可判读时为 `true`/`false`，否则为 `null`。
- `lab_results`/`lab_compare` 请求 `metrics` 时，只有状态一致且完成才在 `metrics` 中输出数值；
  `metrics_status="blocked"` 时 `metrics_reason` 说明原因、各项 `value=null`，仍为 `exit_code=0`
  （不代表实验成功或指标有效）；`native_quality` 来自分析 `summary` 的原生字段，与 `criteria_pass`
  分开、不互相推断、不引入阈值。`parameters` 中 `status="missing"` 与存在但值为 `null`（`status="ok"`）不同，
  不回退当前默认值。真实覆盖（仅标准 MX、正弦 MX、线圈常数有首批单位映射）与缺值规则见
  [agent_lab.md](agent_lab.md)。
- `completed` 不代表科学验收通过，`criteria_pass=null` 不等于通过；`quality_failed`/`failed`/
  `cancelled` 按失败或未完成报告，`stale`/`partial` 需要按实验流程重算或补步骤。
- `lab_wait`/`lab_job_summary` 返回 `exit_code=0` 只说明查询成功，不代表实验成功；仍需读取
  `report.status`、`error`、`result`/步骤状态并结合 `lab_results` 的质量字段判断。
- `lab_compose` 返回 `exit_code=0` 只表示只读计划已生成，不代表授权、预检或提交通过；未知质量标记
  `quality.status="unknown"`/`criteria_pass=null` 不得当作通过；`overrides` 仍须显式授权（`allow`/
  `allow_param`）并经 `lab_run`/`lab_submit` 预检，本工具不启动任务、不写盘、不占硬件锁。
- `lab_jobs`/`jobs` 只返回摘要数组，查询成功及命中 `request_id` 不代表实验、分析或安全收尾成功；
  恢复的中断记录表现为 failed/中断说明，不能当成功或自动重跑。台账不跨根共享，删除 `tmp/` 或换根即失去
  找回与幂等窗口。
- `lab_run` 返回 `exit_code=1` 时仍从 `report` 读取失败阶段证据；数据目录在运行目录
  `data/<data_type>/<run_id>/`，`report.run_dir` 为绝对路径。
- 查询工具（`lab_status`、`lab_list_experiments`、`lab_show`、`lab_job_summary`、`lab_jobs`、`lab_wait`、`lab_results`、`lab_compare`、`lab_compose`、`lab_iterate_suggest`、`lab_analysis`）
  只使用既有 HTTP GET，不申请硬件锁，硬件忙时仍可查询。

## 5. 边界、并发与限制

- 不暴露命令执行、配置写入、服务重启或任意脚本工具；MCP 服务只通过 `LabClient` 访问本机运行目录
  GUI，不导入驱动或实验流程，不直连仪器。
- 工具内部是同步 `LabClient` 调用，SDK 在工作线程中执行，因此 `lab_run` 等待期间仍可响应
  `lab_cancel`/`lab_status`。任务由 GUI 持有：MCP 进程或宿主退出不会取消已启动实验，需用
  `lab_cancel` 或 GUI 取消。
- `lab_wait` 只读等待，不持有或改变任务；超时/中断返回 `exit_code=2` 且不请求取消，任务继续由 GUI 持有。
- `lab_run` 是阻塞式调用：默认运行时限 3600 秒、清理时限 600 秒；宿主工具超时应大于两者之和。
  `lab_submit` 是非阻塞后台提交：立即返回 `session_id`/`job_id`，没有等待超时；仍完整授权/空闲/预检，
  繁忙先用 `lab_jobs` 查回、不能绕过或仅凭键命中冒充同参数结果；之后用 `lab_wait`
  只读等待或 `lab_job_summary` 查询（`lab_wait` 的 `timeout` 只限制查询等待，超时不取消）。
  `lab_analyze` 同样立即返回 `job_id`，不等待；不检查空闲、不连接仪器、不占硬件锁，但会写分析产物。
- 后台提交只执行所选采集步骤并自动收尾，不自动触发分析；启用台账的 GUI 仅跟踪自动会话与按实验离线分析，
  写入 `<ROOT>/tmp/gui_jobs/jobs.sqlite3`（同根保留窗口，不跨根，不自动清理，重启不续跑；重启恢复记录默认不
  列入无参列表，可带筛选/limit 或按 ID 查；旧版或未启用台账任务可能仍在内存，重启后 404）。旧版 GUI 不支持
  `step_ids`/`request_id` 或缺少紧凑协议字段时直接拒绝，不降级/回退；已落盘运行数据仍可用 `lab_results`/`lab_analysis` 查询。
- 不新增安全配置：沿用本机回环地址、运行目录 GUI 门控与 `allow`/`allow-param` 语义；能否上机以
  用户授权与运行目录 GUI 状态为准。
- 实验目录、任务和历史结果查询共用 `LabClient`，筛选规则和摘要字段见 [CLI 调用指南](agent_lab.md)。
- `lab_compose` 只读生成计划；授权、预检、提交与安全约束仍由 `lab_run`/`lab_submit` 与 GUI 强制执行，不因计划生成而放宽。
- 本轮测试只用假客户端与预设载荷，不连接硬件、不启动真实服务；真实宿主接入与真机行为未验证。

## 6. 测试

```
agent_exp_env\Scripts\python.exe -m pytest -n auto tools\test_lab_composition.py tools\test_lab_mcp.py -q
```

该命令在无 SDK 的日用环境可收集并执行：依赖 SDK 的协议、并发与 stdio 测试通过 stdlib subprocess
委托给 `.cache\mcp-env`，缺少该环境时测试失败而不是静默跳过。也可直接用 `.cache\mcp-env`
解释器运行同一文件；该隔离环境未安装仓库根 `conftest.py` 所需的 `pytest-xdist`，需加
`--noconftest`（会提示未知 `timeout` 配置项，不影响本文件用例）。测试不访问真实 GUI、不启动
真实服务、不连接仪器。

## 逐轮迭代

`lab_iterate_suggest` 只查询数据和计算下一候选。候选严格升序，方向由调用方明确为
`increasing` 或 `decreasing`。首次省略 `run_ids`，后续按顺序传入本轮搜索已完成的运行编号。
校验和停止条件见 [CLI 指南](agent_lab.md#有界迭代)。每次最多读取一次 schema 和每个运行一次紧凑摘要（含指标与历史参数）。

只有 `status=suggested` 才考虑执行。先用 `lab_jobs` 查两个派生键，已有记录时停止并核查。
再按授权用 `lab_submit` 提交一次，保留任务编号，`lab_wait` 确认任务成功、会话关闭、收尾完成后，
用 `lab_analysis` 获取修订号并通过 `lab_analyze` 提交一次分析，等分析完成再追加运行编号。
宿主取消同步工具调用无法保证中断后台线程，因此 MCP 每轮由宿主主动发起。
如需停止已提交的自有任务，使用 `lab_cancel` 并核对收尾。
