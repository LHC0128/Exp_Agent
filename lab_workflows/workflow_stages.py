"""工作流阶段描述与显式结束节点的依赖规则，不连接仪器。"""

from collections.abc import Mapping, MutableMapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class Stage:
    id: str
    title: str
    group: str
    dependencies: tuple[str, ...]
    parameters: tuple[str, ...] = ()
    artifacts: tuple[str, ...] = ()
    # 展示归属独立于失效起点；None 表示沿用 parameters。
    display_parameters: tuple[str, ...] | None = None
    quality_gates: tuple[str, ...] = ()


def initial_states(stages) -> dict[str, dict[str, Any]]:
    return {stage.id: {"status": "pending", "error": ""} for stage in stages}


def stages_definition(acquisition, analysis, *, run_step_id, finish_id, diagram_url):
    """生成 GUI 清单声明；展示参数缺省时沿用参数，失效范围按结束节点规则计算。"""
    def public(stage):
        return asdict(stage) | {"display_parameters": list(
            stage.parameters if stage.display_parameters is None else stage.display_parameters)}
    impacts = DependencyRules(finish_id=finish_id).parameter_impacts
    return dict(run_step_id=run_step_id, finish_step_id=finish_id,
        acquisition=[public(stage) for stage in acquisition], analysis=[public(stage) for stage in analysis],
        parameter_impacts=dict(acquisition=impacts(acquisition), analysis=impacts(analysis)),
        diagram_url=diagram_url)


def finish_last_validator(rules, finish_id, *, finish_error=None):
    """返回先校验结束节点位置、再交给依赖规则的 validate_selection。

    结束节点位置判定必须先于选择有效性，保持各实验清单模块原有报错顺序。
    """
    error = rules.finish_error if finish_error is None else finish_error

    def validate_selection(stages, states, selected):
        if finish_id in selected and selected[-1] != finish_id:
            raise ValueError(error)
        return rules.validate_selection(stages, states, selected)
    return validate_selection


def bind_rules(finish_id, *, finish_error=None, check_finish=True):
    """返回实验清单模块统一导出的失效与校验入口，避免各模块重抄依赖规则。

    返回顺序固定为 (invalidated_stages, invalidate, parameter_impacts, validate_selection)。
    check_finish=True 先判定结束节点位置、再校验选择有效性（已有显式包装的行为）；
    check_finish=False 沿用依赖规则自身顺序，先检查未知或重复编号。
    """
    rules = DependencyRules(finish_id=finish_id, **({} if finish_error is None else {"finish_error": finish_error}))
    validate = (finish_last_validator(rules, finish_id, finish_error=finish_error)
                if check_finish else rules.validate_selection)
    return rules.invalidated_stages, rules.invalidate, rules.parameter_impacts, validate


@dataclass(frozen=True)
class DependencyRules:
    """沿已声明的拓扑顺序计算依赖；结束节点和预检例外属于调用方。"""

    finish_id: str | None
    finish_error: str = "安全结束必须最后执行"
    preflight_id: str = "A01"

    def invalidated_stages(self, stages: Sequence[Stage], stage_id: str) -> tuple[Stage, ...]:
        affected = {stage_id}
        for stage in stages:
            if affected.intersection(stage.dependencies):
                affected.add(stage.id)
        return tuple(stage for stage in stages if stage.id in affected and stage.id != self.finish_id)

    def invalidate(
        self, stages: Sequence[Stage], states: MutableMapping[str, dict[str, Any]], stage_id: str,
    ) -> None:
        for stage in self.invalidated_stages(stages, stage_id):
            states[stage.id] = {
                "status": "pending" if states[stage.id]["status"] == "pending" else "stale", "error": "",
            }

    def parameter_impacts(self, stages: Sequence[Stage]) -> dict[str, list[str]]:
        result: dict[str, list[str]] = {}
        for stage in stages:
            for key in stage.parameters:
                result.setdefault(key, [])
                result[key] = list(dict.fromkeys([
                    *result[key], *(item.id for item in self.invalidated_stages(stages, stage.id)),
                ]))
        return result

    def validate_selection(
        self, stages: Sequence[Stage], states: Mapping[str, Mapping[str, Any]], selected: Sequence[str],
    ) -> list[str]:
        ids = [stage.id for stage in stages]
        if not selected or len(set(selected)) != len(selected) or any(item not in ids for item in selected):
            raise ValueError("请选择有效且不重复的模块")
        if self.finish_id in selected and selected[-1] != self.finish_id:
            raise ValueError(self.finish_error)
        available = {key for key, value in states.items() if value["status"] == "completed"}
        ordered = [item for item in ids if item in selected]
        for item in ordered:
            stage = stages[ids.index(item)]
            missing = set(stage.dependencies) - available
            if missing:
                raise ValueError(f"{item} {stage.title} 缺少前置模块：" + "、".join(
                    f"{key} {stages[ids.index(key)].title}" for key in ids if key in missing))
            if item != self.preflight_id:
                available.difference_update(stage.id for stage in self.invalidated_stages(stages, item))
            available.add(item)
        return ordered
