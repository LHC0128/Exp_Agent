"""经本机运行目录 GUI 的实验 MCP stdio 适配器（官方 mcp SDK v2）。

只把 ``tools.lab_client.LabClient`` 的公开方法包装成 MCP 工具；不直接连接仪器，不提供配置修改
或任意脚本执行工具，安全限值、预检、硬件队列/锁、取消检查点与安全收尾全部沿用现有 GUI 与
LabClient 语义。退出码沿用 CLI：0 成功/预检通过，1 实验失败/取消/中断，2 拒绝/接口错误，
3 安全收尾未确认（必须停止并请用户到 GUI 核查，不要重试）。

运行（推荐独立隔离环境，见 ``docs/agent_mcp.md``）::

    .cache\\mcp-env\\Scripts\\python.exe tools\\lab_mcp_server.py

也可在仓库根目录用 ``python -m tools.lab_mcp_server``；从其他工作目录按绝对路径启动时模块会
自举仓库根。stdout 只输出 MCP 协议，日志经 stderr。

模块顶层不导入 mcp SDK：日常无 SDK 环境可直接导入处理器函数做无硬件测试，SDK 仅在
``create_server()`` 内延迟导入。
"""
import json
import sys
from pathlib import Path
from typing import Any, Callable

if globals().get("__package__") in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx

from tools import lab_metrics
from tools.lab_client import (
    BASE_URL,
    EXIT_CLEANUP_UNCONFIRMED,
    EXIT_OK,
    EXIT_REFUSED,
    run_exit_code,
    CleanupUnconfirmed,
    LabClient,
    LabClientError,
    ParamBound,
    WaitTimeout,
)

_agent_views = lab_metrics._agent_views


def _invoke(action: Callable[[], Any], *, run: bool = False) -> dict[str, Any]:
    try:
        report = action()
    except CleanupUnconfirmed as exc:
        outcome = _agent_views.exception_outcome(exc, base_url=BASE_URL)
        assert outcome is not None
        return {"exit_code": outcome[0], "error": outcome[1]}
    except KeyboardInterrupt:
        outcome = _agent_views.exception_outcome(KeyboardInterrupt(), base_url=BASE_URL)
        assert outcome is not None
        return {"exit_code": outcome[0], "error": outcome[1]}
    except LabClientError as exc:
        outcome = _agent_views.exception_outcome(exc, base_url=BASE_URL)
        assert outcome is not None
        return {"exit_code": outcome[0], "error": outcome[1]}
    except (OSError, httpx.TransportError) as exc:
        outcome = _agent_views.exception_outcome(exc, base_url=BASE_URL, transport=True)
        assert outcome is not None
        return {"exit_code": outcome[0], "error": outcome[1]}
    return {"exit_code": run_exit_code(report) if run else EXIT_OK, "report": report}


# ---------------------------------------------------------------- 工具处理器（不依赖 mcp SDK）


def call_status(client: Any) -> dict[str, Any]:
    return _invoke(client.status)


def call_knowledge(client: Any, **filters: Any) -> dict[str, Any]:
    return _invoke(lambda: client.knowledge(**filters))


def call_capabilities(client: Any, **filters: Any) -> dict[str, Any]:
    return _invoke(lambda: client.capabilities(**filters))


def call_topology(client: Any, experiment_id: str | None = None, full: bool = False) -> dict[str, Any]:
    return _invoke(lambda: client.topology(experiment_id=experiment_id, full=full))


def call_list_experiments(
    client: Any, include_archived: bool = False, query: str | None = None
) -> dict[str, Any]:
    return _invoke(
        lambda: client.list_experiments(include_archived=include_archived, query=query)
    )


def call_show(client: Any, experiment_id: str, full: bool = False) -> dict[str, Any]:
    return _invoke(lambda: client.show(experiment_id, full=full))


def call_doc(client: Any, experiment_id: str, sections: list[str] | None = None) -> dict[str, Any]:
    return _invoke(lambda: client.doc(experiment_id, sections=sections))


def call_job_summary(
    client: Any, job_id: str, compact: bool = False
) -> dict[str, Any]:
    return _invoke(lambda: client.job_summary(job_id, compact=compact))


def call_wait(
    client: Any, job_id: str, timeout: float = 3600.0, compact: bool = False
) -> dict[str, Any]:
    def action() -> dict[str, Any]:
        try:
            return client.wait_job_summary(job_id, timeout=timeout, compact=compact)
        except WaitTimeout as exc:
            raise LabClientError(_agent_views.wait_error_message(job_id)) from exc
        except KeyboardInterrupt as exc:
            raise LabClientError(
                _agent_views.wait_error_message(job_id, interrupted=True)
            ) from exc

    return _invoke(action)


def call_jobs(
    client: Any,
    *,
    request_id: str | None = None,
    experiment_id: str | None = None,
    status: str | None = None,
    kind: str | None = None,
    setup_id: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    return _invoke(
        lambda: client.find_jobs(
            request_id=request_id,
            experiment_id=experiment_id,
            status=status,
            kind=kind,
            setup_id=setup_id,
            limit=limit,
            offset=offset,
        )
    )


def call_results(
    client: Any,
    experiment_id: str,
    run_id: str | None = None,
    *,
    limit: int | None = None,
    offset: int | None = None,
    full: bool = False,
    metrics: list[str] | None = None,
    parameters: list[str] | None = None,
    table: str | None = None,
    columns: list[str] | None = None,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"limit": limit, "offset": offset, "full": full}
    for key, value in (("metrics", metrics), ("parameters", parameters),
                       ("table", table), ("columns", columns)):
        if value is not None:
            kwargs[key] = value
    return _invoke(lambda: client.results(experiment_id, run_id, **kwargs))


def call_compose(
    client: Any,
    source_experiment_id: str,
    run_id: str,
    target_experiment_id: str,
    *,
    metrics: dict[str, str] | None = None,
    parameters: dict[str, str] | None = None,
) -> dict[str, Any]:
    return _invoke(
        lambda: client.compose(
            source_experiment_id,
            run_id,
            target_experiment_id,
            metrics=metrics,
            parameters=parameters,
        )
    )


def call_analysis(
    client: Any,
    experiment_id: str,
    run_id: str,
    *,
    full: bool = False,
    table: str | None = None,
    columns: list[str] | None = None,
    limit: int | None = None,
    offset: int | None = None,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"full": True} if full else {}
    for key, value in (("table", table), ("columns", columns), ("limit", limit), ("offset", offset)):
        if value is not None:
            kwargs[key] = value
    return _invoke(lambda: client.analysis_state(experiment_id, run_id, **kwargs))


def call_analyze(
    client: Any,
    experiment_id: str,
    run_id: str,
    *,
    revision: int,
    steps: list[str],
    analysis_parameters: dict[str, Any] | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "revision": revision,
        "steps": steps,
        "analysis_parameters": analysis_parameters,
    }
    if request_id is not None:
        kwargs["request_id"] = request_id
    return _invoke(
        lambda: client.analyze(
            experiment_id,
            run_id,
            **kwargs,
        )
    )


def call_run(
    client: Any,
    experiment_id: str,
    *,
    allow: list[str],
    allow_param: list[str] | None = None,
    params: dict[str, Any] | None = None,
    steps: list[str] | None = None,
    timeout: float = 3600.0,
    cleanup_timeout: float = 600.0,
    dry_run: bool = False,
    full: bool = False,
) -> dict[str, Any]:
    def action() -> Any:
        bounds = [ParamBound.parse(item) for item in (allow_param or [])]
        return client.run(
            experiment_id,
            allowed_experiments=list(allow),
            bounds=bounds,
            overrides=dict(params or {}),
            steps=list(steps) if steps else None,
            timeout=timeout,
            cleanup_timeout=cleanup_timeout,
            dry_run=dry_run,
        )

    outcome = _invoke(action, run=True)
    if not full and "report" in outcome:
        outcome["report"] = _agent_views.project_run_report(outcome["report"])
    return outcome


def call_submit(
    client: Any,
    experiment_id: str,
    *,
    allow: list[str],
    allow_param: list[str] | None = None,
    params: dict[str, Any] | None = None,
    steps: list[str] | None = None,
    dry_run: bool = False,
    request_id: str | None = None,
) -> dict[str, Any]:
    def action() -> Any:
        bounds = [ParamBound.parse(item) for item in (allow_param or [])]
        kwargs: dict[str, Any] = {
            "allowed_experiments": list(allow),
            "bounds": bounds,
            "overrides": dict(params or {}),
            "steps": list(steps) if steps else None,
            "dry_run": dry_run,
        }
        if request_id is not None:
            kwargs["request_id"] = request_id
        return client.submit(
            experiment_id,
            **kwargs,
        )

    return _invoke(action)


def call_compare(
    client: Any,
    experiment_id: str,
    run_ids: list[str],
    budget: int = 10,
    metrics: list[str] | None = None,
    parameters: list[str] | None = None,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"budget": budget}
    if metrics is not None:
        kwargs["metrics"] = metrics
    if parameters is not None:
        kwargs["parameters"] = parameters
    return _invoke(lambda: client.compare(experiment_id, run_ids, **kwargs))


def call_cancel(
    client: Any, job_id: str, cleanup_timeout: float = 600.0
) -> dict[str, Any]:
    def action() -> dict[str, Any]:
        job = client.cancel_and_wait(job_id, cleanup_timeout)
        return _agent_views.project_cancel_result(job_id, job)

    return _invoke(action)


def call_device_read(client: Any, device_id: str) -> dict[str, Any]:
    return _invoke(lambda: client.read_device(device_id))


def default_client() -> Any:
    """按 lab_client.main 相同配置构造本机运行目录 GUI 客户端（不使用系统代理）。"""
    return LabClient(httpx.Client(base_url=BASE_URL, timeout=30.0, trust_env=False))


def create_server(client: Any | None = None) -> Any:
    """构造已注册工具的 MCPServer；client 可注入假客户端用于无硬件测试。"""
    try:
        from mcp.server import MCPServer
        from mcp.types import CallToolResult, TextContent, ToolAnnotations
    except ImportError as exc:
        raise RuntimeError(
            "MCP 适配需要独立环境的官方 mcp SDK；见 docs/agent_mcp.md 与 "
            "tools/requirements-mcp.txt"
        ) from exc

    active = client if client is not None else default_client()

    def result(payload: dict[str, Any]) -> CallToolResult:
        return CallToolResult(
            content=[
                TextContent(
                    type="text",
                    text=json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                )
            ],
            structured_content=payload,
            is_error=payload.get("exit_code")
            in (EXIT_REFUSED, EXIT_CLEANUP_UNCONFIRMED),
        )

    server = MCPServer(
        name="exp-agent",
        instructions=(
            "经运行目录 GUI（127.0.0.1:8000）只读查询或受控运行实验。只提供 LabClient 薄包装："
            "不提供配置修改、任意脚本执行或直接连接仪器；安全限值、预检、空闲门控、硬件队列/锁、"
            "取消检查点与安全收尾仍由 GUI 强制执行。先查询并用 dry_run 预检；实际运行必须显式传 "
            "allow，覆盖参数时传 allow_param。结果 JSON 顶层 exit_code："
            f"{_agent_views.EXIT_CODE_HELP}。{_agent_views.CLEANUP_UNCONFIRMED_HELP}"
            "lab_show 默认旧紧凑字段，查上下限/枚举/分析步骤时传 full=True；"
            "lab_wait 只读等待且不请求取消，超时/中断返回 exit_code=2；"
            f"job/wait 可传 compact：{_agent_views.JOB_COMPACT_HELP}；"
            "只读查询默认走 view=compact（首次请求先核对 /api/health 的 agent_api_version 与能力列表；"
            f"{_agent_views.OLD_GUI_MESSAGE}时返回 exit_code=2，不回退旧路径）；"
            "lab_analysis 只读分析状态（默认紧凑：步骤、紧凑 summary 与 readout；逐点数据用 table 取列）；"
            "lab_analyze 提交离线分析写分析产物且不等待/不重试；"
            "lab_submit 仅后台提交显式步骤且不等待/不重试；lab_compare 只读比较多次运行状态；"
            "submit/analyze 可传 request_id（1-128 可见 ASCII）并用 lab_jobs 查回；"
            "lab_jobs 按条件只读查询任务摘要；"
            "lab_results/lab_compare 可用 metrics/parameters 按需附加物理量与历史参数"
            f"（{_agent_views.METRICS_HELP}；{_agent_views.PARAMETERS_HELP}）；"
            f"结果类工具自动带 readout：{_agent_views.READOUT_HELP}；lab_show 的 readout 列出可读指标与表；"
            "lab_compose 只读聚合源值与 schema 事实（不判断单位/质量/约束策略），"
            "不授权/不预检/不提交。判读物理问题先调 lab_knowledge（不带 topic）读研究主线、量级锚点与 method"
            "（先估量级三步法），按它估量级再决定展开到哪一步；用数据时写明来源运行，关键数值归属不清就重新测。"
        ),
    )
    read_only = ToolAnnotations(read_only_hint=True)

    @server.tool(annotations=read_only)
    def lab_status() -> CallToolResult:
        """查看运行目录 GUI 健康状态与任务摘要列表（只读，不启动任务）。"""
        return result(call_status(active))

    @server.tool(annotations=read_only, description=f"只读：{_agent_views.DOC_HELP}。sections 为章节标题子串列表。")
    def lab_doc(experiment_id: str, sections: list[str] | None = None) -> CallToolResult:
        return result(call_doc(active, experiment_id, sections=sections))

    @server.tool(annotations=read_only)
    def lab_knowledge(
        query: str | None = None, experiment_id: str | None = None, topic: str | None = None,
        category: str | None = None, detail: bool = False, with_card: bool = False,
        limit: int = 10, offset: int = 0,
    ) -> CallToolResult:
        """只读：返回当前装置事实卡 current（研究焦点、带来源与状态的参数、标明依据 basis 的量级锚点）、method（先估量级三步法原文）和研究笔记。判读物理问题按 method 用锚点估量级，能定结论就停。按主题 ID、实验或量名查笔记；detail 展开正文，category 选 theory/evidence/analysis/questions；带 topic 时只给笔记，with_card=True 才另附 current。"""
        return result(call_knowledge(active, query=query, experiment_id=experiment_id, topic=topic,
                                     category=category, detail=detail, with_card=with_card,
                                     limit=limit, offset=offset))

    @server.tool(annotations=read_only)
    def lab_capabilities(
        category: str | None = None, query: str | None = None, limit: int = 10, offset: int = 0,
    ) -> CallToolResult:
        """只读能力概览，按需检索 experiments、instruments、components、development（新建入口）、scripts。"""
        return result(call_capabilities(active, category=category, query=query, limit=limit, offset=offset))

    @server.tool(annotations=read_only)
    def lab_topology(experiment_id: str | None = None, full: bool = False) -> CallToolResult:
        """只读装置拓扑：每个物理量（映射键）由哪台仪器哪个端口驱动、驱动能力 caps、线圈 coils 与回路 loop、接线核对状态 wiring（consistent 接线记录与映射一致 / mismatch 驱动端口没接到映射写的线圈 / unwired 未标线圈且端口没有连线 / unprofiled 端口未建档无法核对，非 consistent 附 reason），以及各实验能否运行（blocked 列出缺什么与改法）。experiment_id 只看该实验用到的物理量并附完整 errors/warnings/drives；full=True 返回接口原样。"""
        return result(call_topology(active, experiment_id=experiment_id, full=full))

    @server.tool(annotations=read_only)
    def lab_list_experiments(
        include_archived: bool = False, query: str | None = None
    ) -> CallToolResult:
        """列出实验目录（只读）。include_archived=True 才包含不可运行的归档静态卡片；query 按 id/title/description 不区分大小写子串筛选；默认只返回在册实验。每条含 hw 短字段：ok 表示按当前设备映射与默认参数离线预检通过，blocked: 原因 表示当前硬件无法运行，unknown: 原因 表示无法判定，n/a 表示归档或 legacy 未评估。"""
        return result(
            call_list_experiments(
                active, include_archived=include_archived, query=query
            )
        )

    @server.tool(
        annotations=read_only,
        description=(
            f"查看单个实验参数与步骤（只读，一次紧凑 GET）。{_agent_views.SHOW_HELP}；"
            f"full=True：{_agent_views.SHOW_FULL_HELP}。"
            "返回含 hardware_availability（available 与 reasons），与列表 hw 字段同源；"
            "analysis_steps 按需包含非空 parameters/display_parameters；"
            "metrics 为空数组：没有固定指标表，按实际 summary 点路径显式请求指标（unit 为 null）。"
            "实验声明了结果读回时另含 readout：metrics（头条物理量 name/unit/meaning/source）与 "
            "tables（可用 lab_analysis table 取回的表、默认列与列单位），无声明时省略。"
        ),
    )
    def lab_show(experiment_id: str, full: bool = False) -> CallToolResult:
        return result(call_show(active, experiment_id, full=full))

    @server.tool(
        annotations=read_only,
        description=(
            "查询单个任务摘要（只读，不含 events）：job_id、status、error、result、run_dir 等。"
            "查询成功 exit_code=0，即使任务 failed/cancelled。"
            f"GET 带 view=compact；compact=True 时另带 compact=true，{_agent_views.JOB_COMPACT_HELP}，"
            "不返回 events/result 及由 result 派生的 run_dir。"
        ),
    )
    def lab_job_summary(job_id: str, compact: bool = False) -> CallToolResult:
        return result(call_job_summary(active, job_id, compact=compact))

    @server.tool(
        annotations=read_only,
        description=(
            f"{_agent_views.WAIT_READ_ONLY_HELP}并返回与 lab_job_summary 同形的摘要"
            "（不含 events，不请求取消）。timeout 必须为正的有限秒数；"
            f"每轮 GET 带 view=compact；compact=True 时另带 compact=true 且{_agent_views.JOB_COMPACT_HELP}。"
            "终态 completed/failed/cancelled 均 exit_code=0，需读 report.status/error；"
            "超时或中断 exit_code=2 且未请求取消，可再次 wait 或 cancel。"
        ),
    )
    def lab_wait(job_id: str, timeout: float = 3600.0, compact: bool = False) -> CallToolResult:
        return result(call_wait(active, job_id, timeout=timeout, compact=compact))

    @server.tool(annotations=read_only)
    def lab_jobs(
        request_id: str | None = None,
        experiment_id: str | None = None,
        status: str | None = None,
        kind: str | None = None,
        setup_id: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> CallToolResult:
        """按条件只读查询任务摘要（GET /api/jobs?...，report 为数组，默认 limit=20、offset=0）。可选 request_id（1-128 可见 ASCII）、experiment_id、status（queued/running/completed/failed/cancelled，逗号分隔）、kind、setup_id、limit(1..500)、offset(>=0)。响应必须带 X-Lab-Job-Query: 1，旧服务缺少该头返回 exit_code=2 且不采用旧结果；request_id 筛选最多返回 1 条。不申请硬件锁、不触发任务。"""
        return result(
            call_jobs(
                active,
                request_id=request_id,
                experiment_id=experiment_id,
                status=status,
                kind=kind,
                setup_id=setup_id,
                limit=limit,
                offset=offset,
            )
        )

    @server.tool(
        annotations=read_only,
        description=(
            "查询实验历史运行（只读）。不传 run_id 返回分页列表（默认 limit=20、offset=0，"
            "limit 1..500）；传 run_id 返回该次运行精简摘要，full=True 返回原始摘要"
            "（可能很大）且不能带 limit/offset。传 run_id 时可用 metrics/parameters："
            f"metrics {_agent_views.METRICS_HELP}；parameters {_agent_views.PARAMETERS_HELP}；"
            "不传 run_id 时 parameters 给列表里每个运行附这些参数的取值（跨运行查某参数用它，不必逐个运行查）；"
            "metrics/parameters 均与 full 互斥；默认带 view=compact 由服务端一次投影，"
            f"仅 full=True 读取原始摘要。{_agent_views.READOUT_HELP}。"
            "传 run_id 与 table 时另取一张记录表放在 report.table（columns 选列，limit/offset 用于表分页）。"
        ),
    )
    def lab_results(
        experiment_id: str,
        run_id: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
        full: bool = False,
        metrics: list[str] | None = None,
        parameters: list[str] | None = None,
        table: str | None = None,
        columns: list[str] | None = None,
    ) -> CallToolResult:
        return result(
            call_results(
                active,
                experiment_id,
                run_id,
                limit=limit,
                offset=offset,
                full=full,
                metrics=metrics,
                parameters=parameters,
                table=table,
                columns=columns,
            )
        )

    @server.tool(
        annotations=read_only,
        description=(
            "只读比较同一实验多次运行的精简状态：显式 run 列表保序去重，"
            f"budget {_agent_views.BUDGET_HELP}（默认 10；每唯一 RUN 1 次 GET，"
            "metrics/parameters 由服务端随该次请求投影，不额外发 GET）。"
            "每项默认仅 run_id/completion_status/analysis_status/criteria_pass/artifact_count，"
            "true/false/null 原样保留，不推断质量；可选 metrics/parameters 复用 LabClient.results "
            f"投影（与 full 互斥；{_agent_views.METRICS_HELP}；{_agent_views.PARAMETERS_HELP}）；"
            "任一查询/校验失败立即停止并返回 exit_code=2。"
        ),
    )
    def lab_compare(
        experiment_id: str,
        run_ids: list[str],
        budget: int = 10,
        metrics: list[str] | None = None,
        parameters: list[str] | None = None,
    ) -> CallToolResult:
        return result(
            call_compare(
                active,
                experiment_id,
                run_ids,
                budget=budget,
                metrics=metrics,
                parameters=parameters,
            )
        )

    @server.tool(annotations=read_only)
    def lab_compose(
        source_experiment_id: str,
        run_id: str,
        target_experiment_id: str,
        metrics: dict[str, str] | None = None,
        parameters: dict[str, str] | None = None,
    ) -> CallToolResult:
        """只读聚合跨实验源值与 schema 事实（不授权、不预检、不提交；不连接仪器、不写盘）：复用 results 一次取源运行所选指标/历史参数并读取源/目标 schema，输出每项映射的值/单位/状态/原因、源与目标字段事实、质量原始事实及 overrides（仅 status=ok 的映射值）。metrics 为目标字段->源指标路径，parameters 为目标字段->源历史参数名；结构须非空且目标唯一。不按单位相等、类型/范围/枚举/只读、质量或缺失做策略拒绝，判断留给调用方；run/submit 仍需显式授权与预检。"""
        return result(
            call_compose(
                active,
                source_experiment_id,
                run_id,
                target_experiment_id,
                metrics=metrics,
                parameters=parameters,
            )
        )

    @server.tool(
        annotations=read_only,
        description=(
            "只读查询运行目录的离线分析状态（仅 1 个 GET，不触发分析、不写盘）。默认紧凑视图：revision、"
            "status、error、options、步骤 id/status/error/artifact_count、紧凑 summary（标量与小对象原样，"
            "记录列表折成 {_table: 行数, columns: [...]}）与 readout（实验声明的头条物理量，"
            "按当前 summary 求值）。需要逐点数值时传 table（summary 中 _table 处的点路径或 lab_show "
            "readout.tables 的表名），可选 columns、limit（默认 50，1–500）、offset；表或列不存在时"
            "错误信息列出可取的表/现有列。full=True 返回原始全量状态（大运行可达数 MB，仅排查时用），"
            "与 table 互斥。载荷非法或接口错误（404/409/422 等）exit_code=2。"
        ),
    )
    def lab_analysis(
        experiment_id: str,
        run_id: str,
        full: bool = False,
        table: str | None = None,
        columns: list[str] | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> CallToolResult:
        return result(
            call_analysis(
                active, experiment_id, run_id, full=full, table=table,
                columns=columns, limit=limit, offset=offset,
            )
        )

    @server.tool()
    def lab_analyze(
        experiment_id: str,
        run_id: str,
        revision: int,
        steps: list[str],
        analysis_parameters: dict[str, Any] | None = None,
        request_id: str | None = None,
    ) -> CallToolResult:
        """提交离线分析任务（写操作，会写/覆盖运行目录分析产物）：仅一次 POST，不检查空闲、不连接仪器、不等待，立即返回 job_id（exit_code=0 仅表示已创建任务，不代表分析成功）。revision 必填非负整数；steps 必填显式非空唯一分析步骤（不会隐式全选）；analysis_parameters 为分析参数对象；可选 request_id（1-128 可见 ASCII 不含空白，仅传入时作为 JSON 字段提交并在 report 回显，旧请求保持兼容）。用 lab_wait/lab_job_summary 跟踪，再以 lab_analysis/lab_results 读状态；409/422 保留冲突详情与 X-Error-Code，旧服务不回退重试；响应丢失先按 request_id 用 lab_jobs 或 GUI 查回，确认前勿直接重跑。"""
        return result(
            call_analyze(
                active,
                experiment_id,
                run_id,
                revision=revision,
                steps=steps,
                analysis_parameters=analysis_parameters,
                request_id=request_id,
            )
        )

    @server.tool()
    def lab_run(
        experiment_id: str,
        allow: list[str],
        allow_param: list[str] | None = None,
        params: dict[str, Any] | None = None,
        steps: list[str] | None = None,
        timeout: float = 3600.0,
        cleanup_timeout: float = 600.0,
        dry_run: bool = False,
        full: bool = False,
    ) -> CallToolResult:
        """按现有授权语义预检并运行实验（写操作）。experiment_id 必须在 allow 列表中；allow_param 为参数授权范围（如 "amp=0:0.5" 或 "mode=a|b"），params 只覆盖已授权且属于 schema 的字段；steps 仅用于分步会话；dry_run=True 只预检不启动。终态默认返回紧凑报告（状态、各步骤状态、安全收尾、run_dir 与下一步读回命令），full=True 返回完整报告。exit_code：0 完成/预检通过，1 失败/取消/中断，2 拒绝/预检失败，3 安全收尾未确认（立即停止并请用户到 GUI 核查，不要重试）。"""
        return result(
            call_run(
                active,
                experiment_id,
                allow=allow,
                allow_param=allow_param,
                params=params,
                steps=steps,
                timeout=timeout,
                cleanup_timeout=cleanup_timeout,
                dry_run=dry_run,
                full=full,
            )
        )

    @server.tool()
    def lab_submit(
        experiment_id: str,
        allow: list[str],
        steps: list[str],
        allow_param: list[str] | None = None,
        params: dict[str, Any] | None = None,
        dry_run: bool = False,
        request_id: str | None = None,
    ) -> CallToolResult:
        """后台提交显式已选步骤的会话（写操作，仅分步会话）：授权/参数/空闲/预检与 lab_run 相同（繁忙先用 lab_jobs 查询，不绕过检查）；steps 必填、非空、唯一、不含结束节点，不会隐式全选；可选 request_id（1-128 可见 ASCII 不含空白，仅传入时作为 JSON 字段提交并在 report 回显，旧请求兼容）。单次 POST /sessions 带 parameters+step_ids，立即返回 session_id/job_id/status，不等待、不自动重试、不回退；旧服务 422/409 保留 X-Error-Code 与查回提示；响应丢失先按 request_id 用 lab_jobs 或 GUI 查回，确认前勿直接重跑。后台不自动分析；仅启用台账的 GUI 进程可找回自动会话和新分析。"""
        return result(
            call_submit(
                active,
                experiment_id,
                allow=allow,
                allow_param=allow_param,
                params=params,
                steps=steps,
                dry_run=dry_run,
                request_id=request_id,
            )
        )

    @server.tool(
        description=(
            f"{_agent_views.CANCEL_HELP}。cleanup_timeout 秒内未确认结束则 exit_code=3"
            f"（{_agent_views.CLEANUP_UNCONFIRMED_HELP}）。"
            "不要取消用户在 GUI 自行启动的任务。"
        )
    )
    def lab_cancel(job_id: str, cleanup_timeout: float = 600.0) -> CallToolResult:
        return result(call_cancel(active, job_id, cleanup_timeout=cleanup_timeout))

    @server.tool()
    def lab_device_read(device_id: str) -> CallToolResult:
        """经 GUI 只读刷新单个设备状态；会检查空闲并申请短时硬件锁，忙时 exit_code=2。不修改配置或输出。"""
        return result(call_device_read(active, device_id))

    return server


def main() -> int:
    create_server().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
