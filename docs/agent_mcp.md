# Agent 实验平台 MCP 接入指南（stdio）

本仓库 `tools/lab_mcp_server.py` 用官方 Python MCP SDK（v2）把 `LabClient` 包装成 17 个 MCP 工具，作为独立 stdio 进程经运行目录 GUI（`http://127.0.0.1:8000`）工作。工具语义、标准流程、退出码与授权安全同 CLI/HTTP，先读 [agent_quickstart.md](agent_quickstart.md)；完整命令与字段见 [agent_lab.md](agent_lab.md)。本文只写 MCP 专属内容。

## 安装与启动

MCP 适配使用独立隔离环境，不装入日用 `agent_exp_env` 或运行目录：

```powershell
python -m venv .cache\mcp-env
.cache\mcp-env\Scripts\python.exe -m pip install -r tools\requirements-mcp.txt
.cache\mcp-env\Scripts\python.exe -m pip check
```

- `tools/requirements-mcp.txt` 固定 `mcp==2.3.0`、`httpx==0.29.0`、`pytest==9.2.0`；安装或升级依赖需按 `AGENTS.md` 获用户授权。
- 启动入口（任意工作目录均可，服务自举仓库根）：`D:\Code\exp_agent\.cache\mcp-env\Scripts\python.exe D:\Code\exp_agent\tools\lab_mcp_server.py`；也可在仓库根运行 `.cache\mcp-env\Scripts\python.exe -m tools.lab_mcp_server`。
- stdout 只承载 MCP 协议，日志与进度经 stderr。
- 宿主本地配置示例（保存在仓库之外）：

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

宿主工具超时应大于 `timeout + cleanup_timeout`（默认 3600 + 600 秒）；宿主提前返回时任务仍在 GUI 运行，可用 `lab_job_summary` 查进度、用 `lab_cancel` 或 GUI 取消。

## 工具与 CLI 对照

| MCP 工具 | CLI 对应 | 关键参数（默认值） |
| --- | --- | --- |
| `lab_status` | `status` | 无 |
| `lab_knowledge` | `knowledge` | `query`、`experiment_id`、`topic`、`category`、`detail=False`、`with_card=False`（带 `topic` 时才起作用：附事实卡 `current`）、`limit=10`、`offset=0` |
| `lab_capabilities` | `capabilities` | `category`、`query`、`limit=10`、`offset=0` |
| `lab_list_experiments` | `list` | `include_archived=False`、`query=None` |
| `lab_show` | `show EXP [--full]` | `experiment_id`、`full=False` |
| `lab_doc` | `doc EXP [--section 标题]...` | `experiment_id`、`sections=None`（不传返回章节大纲） |
| `lab_job_summary` | `job [--compact]` | `job_id`、`compact=False` |
| `lab_jobs` | `jobs` | `request_id`、`experiment_id`、`status`、`kind`、`setup_id`、`limit=20`、`offset=0` |
| `lab_wait` | `wait [--compact]` | `job_id`、`timeout=3600.0`、`compact=False` |
| `lab_results` | `results` | `experiment_id`、`run_id=None`、`limit=None`、`offset=None`、`full=False`、`metrics=None`、`parameters=None`（不传 `run_id` 时给列表里每个运行附取值）、`table=None`、`columns=None` |
| `lab_compare` | `compare` | `experiment_id`、`run_ids`（必填列表）、`budget=10`、`metrics=None`、`parameters=None` |
| `lab_compose` | `compose` | `source_experiment_id`、`run_id`、`target_experiment_id`、`metrics=None`、`parameters=None`（目标字段→源指标路径/历史参数名） |
| `lab_analysis` | `analysis` | `experiment_id`、`run_id`、`full=False`、`table=None`、`columns=None`、`limit=None`（服务端默认 50，上限 500）、`offset=None` |
| `lab_analyze` | `analyze` | `experiment_id`、`run_id`、`revision`（必填）、`steps`（必填列表）、`analysis_parameters=None`、`request_id=None` |
| `lab_run` | `run` | `experiment_id`、`allow`（必填列表）、`allow_param=None`、`params=None`、`steps=None`、`timeout=3600.0`、`cleanup_timeout=600.0`、`dry_run=False` |
| `lab_submit` | `submit` | `experiment_id`、`allow`（必填列表）、`steps`（必填列表）、`allow_param=None`、`params=None`、`dry_run=False`、`request_id=None` |
| `lab_cancel` | `cancel` | `job_id`、`cleanup_timeout=600.0` |
| `lab_device_read` | `device-read` | `device_id` |

- 只读/写性质同 CLI：`lab_analyze` 写/覆盖分析产物；`lab_compose` 只读聚合跨实验源值与 schema 事实（不判断单位/质量/约束，不授权/预检/提交）；`lab_device_read` 检查空闲并申请短时硬件锁；`lab_run` 阻塞，`lab_submit`/`lab_analyze` 立即返回 `job_id` 用 `lab_wait`/`lab_job_summary` 跟踪，`lab_wait` 超时或中断返回 `exit_code=2` 且不请求取消。
- 紧凑协议：只读投影与 CLI 共用服务端 `view=compact`，首次请求前核对 `/api/health` 的 `agent_api_version`（当前 1）与 `agent_capabilities` 含 `compact_views`（`lab_analysis` 紧凑视图另需 `readout`）；旧版 GUI 报「运行目录 GUI 版本过旧，需要发布」并返回 `exit_code=2`，不回退。`lab_cancel` 属安全路径：不经过版本协商，无条件 `POST /api/jobs/{job_id}/cancel` 后用原始 GET 等待，超时或版本不符返回 `exit_code=3`。
- `metrics`/`parameters`/`steps` 等字段语义与输出形状同 CLI，见 `agent_lab.md` 对应命令章节。
- 结果读回：先用 `lab_results`（指定 `run_id`）读 `readout` 头条量；要逐点数据再用 `lab_analysis` 的 `table`（取表与 `full` 互斥）。`lab_analysis` 默认紧凑视图，`full=True` 才返回原始分析状态。带 `table` 或 `parameters` 时 `readout` 每项只留 `name`、`value`、`unit`、`at`、`at_edge`、`status`、`reason`，含义与来源看 `lab_show`。`lab_results` 不带 `run_id` 时每个运行带已记录的 `analysis_status`、`analysis_version`，顶层 `analysis_version_current` 是当前版本，据此一次筛出要重算的运行。`readout` 非 `ok` 项按 `reason` 处理：`outdated` 表示分析版本旧于当前，`reason` 给出重跑命令；`at_edge` 表示最优点落在扫描网格端点。GUI 重启后首次读大运行要逐字节核对原始数据，单运行实测 103–230 s（客户端读超时 600 s），之后约 1–10 s；宿主工具超时留 ≥ 300 s，超时后再调一次即可，服务端已缓存。

## 返回格式

每个工具返回 MCP `CallToolResult`：`content[0].text` 与 `structuredContent` 是同一 JSON 对象。

- 成功或任务已结束（`exit_code` 为 0 或 1）：`{"exit_code": 0, "report": {...}}`；`report` 与 CLI stdout JSON 同形（`lab_jobs` 的 `report` 是摘要数组）。各退出码含义与处置见 [agent_quickstart.md](agent_quickstart.md)「退出码」。
- 开始前拒绝或接口错误（`exit_code=2`，`is_error=true`）：`{"exit_code": 2, "error": "拒绝：..."}`。
- 安全收尾未确认（`exit_code=3`，`is_error=true`）：`{"exit_code": 3, "error": "安全收尾未确认：...。立即停止后续上机，请用户到 GUI 核查，不要重试。"}`。
- MCP 入参不满足工具 schema（如缺 `allow`/`steps`）由 SDK 在调用前拒绝（`is_error=true`），不会启动任务。
- 状态判断同 CLI：`lab_wait`/`lab_job_summary` 返回 `exit_code=0` 只说明查询成功；`lab_results`/`lab_compare` 传 `metrics` 被阻塞时返回 `metrics_status="blocked"`、`metrics_reason` 与 `value=null`，仍为 `exit_code=0`；`lab_compose` 只返回事实与 `overrides`，不判断能否采用。

## 边界与并发

- MCP 只经 `LabClient` 访问本机运行目录 GUI，不导入驱动或实验流程、不直连仪器：不提供任意脚本执行、配置写入、重启服务或修改安全限值的工具；不新增端口、鉴权或安全配置。
- 工具内部是同步 `LabClient` 调用，SDK 在工作线程执行，`lab_run` 等待期间仍可响应 `lab_cancel`/`lab_status`。任务由 GUI 持有：MCP 进程或宿主退出不会取消已启动实验，需用 `lab_cancel` 或 GUI 取消。
- 台账仅跟踪启用台账 GUI 的后台选步会话与离线分析（`<ROOT>/tmp/gui_jobs/jobs.sqlite3`）；`lab_submit`/`lab_analyze` 传 `request_id` 后响应丢失时先按 `request_id` 用 `lab_jobs` 查回，确认前不要重复提交。旧版 GUI 不支持 `step_ids`/`request_id` 时直接拒绝，不降级、不回退。

## 测试

```powershell
agent_exp_env\Scripts\python.exe -m pytest -n auto tools\test_lab_composition.py tools\test_lab_mcp.py -q
```

测试只用假客户端与预设载荷，不连硬件、不启动真实服务。日用环境缺 MCP SDK 时，协议、并发与 stdio 用例通过 subprocess 委托给 `.cache\mcp-env`，缺少该环境时失败而非静默跳过；也可用 `.cache\mcp-env` 解释器运行并加 `--noconftest`。
