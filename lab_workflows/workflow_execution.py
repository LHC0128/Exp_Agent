"""采集会话的显式勾选执行循环：校验顺序、轮换运行目录并逐节点记录状态。

各实验保留自己的预检、节点动作和安全收尾；本模块只统一节点循环、取消检查、
失败状态与状态发布，不连接仪器。取消检查与异常分类由调用方传入，保持模块级
注入点可被测试替换。
"""

from __future__ import annotations


def run_acquisition(workflow_type, params, stages, finish_id, *, project_root=None):
    """完整运行全部采集节点，并在正常结束、异常与取消时都执行安全收尾。"""
    ctx, failure = workflow_type(params, project_root=project_root), None
    try:
        ctx.execute([stage.id for stage in stages if stage.id != finish_id])
        return ctx.directory.root
    except BaseException as exc:
        failure = exc
        raise
    finally:
        ctx.finish(failure)


def execute_selected(ctx, selected, *, validate_selection, invalidate, check_cancelled, cancelled_errors,
                     finish_id, run_step_id, preflight_id="A01"):
    """按依赖顺序执行勾选节点；结束节点调用 ctx.finish() 后停止。"""
    selected = validate_selection(ctx.stages, ctx.states, selected)
    if selected != [finish_id]:
        ctx.recheck()
    if any(item not in (preflight_id, finish_id) for item in selected) and (
            ctx.directory is None or ctx.run_parameters != ctx.params.to_external()
            or run_step_id in selected and ctx.acquired):
        ctx._new_directory()
    ctx.revision += 1
    for item in selected:
        if item == finish_id:
            ctx.finish()
            break
        check_cancelled()
        if item != preflight_id:
            invalidate(ctx.stages, ctx.states, item)
        ctx.current_step = item
        ctx.states[item] = dict(status="running", error="")
        failure = None
        try:
            ctx.publish(next(stage.title for stage in ctx.stages if stage.id == item))
            ctx._execute_step(item)
            ctx.states[item] = dict(status="completed", error="")
        except BaseException as exc:
            failure = exc
            ctx.states[item] = dict(status="cancelled" if isinstance(exc, cancelled_errors) else "failed", error=str(exc))
            raise
        finally:
            ctx.current_step = None
            try:
                ctx.publish()
            except Exception as secondary:
                if failure is None:
                    raise
                getattr(failure, "add_note", print)(f"状态保存失败：{secondary}")
    return ctx.snapshot()
