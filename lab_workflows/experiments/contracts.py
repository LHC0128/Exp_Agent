"""GUI 与命令行共享的实验契约。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Literal, Mapping

from ..common import CancellationToken, ProgressCallback
from ..hardware_availability import hardware_availability
from .requirements import (
    ARCHIVED_MAPPING_REQUIREMENTS,
    ARBITRARY_MAPPING_KEYS,
    INFINITE_BURST_MAPPING_KEYS,
    MAPPING_ENDPOINT_FIELDS,
    MAPPING_INSTRUMENTS,
)


# Z 控制与触发必须同机且固定为 DG4000 的实验；生产预检与测试共同引用。
DG4000_ONLY_EXPERIMENT_IDS = frozenset({
    "z-aw-waveform-scope-check",
    "z-coil-inductance-frequency-response",
    "z-aw-current-waveform-scope-check",
    "z-aw-closed-loop-waveform-correction",
    "z-coil-current-frequency-response",
    "mx-z-optimal-control-dg4000-bias-xyz-balance",
    "mx-z-optimal-control-xy-rf-phase-response",
    "mx-z-optimal-control-xy-rf-sensitivity",
    "mx-z-optimal-control-xy-noise-spectrum",
})

SchemaProvider = Callable[[], dict[str, Any]]
DefaultsSaver = Callable[[dict[str, Any]], None]
PreflightRunner = Callable[[dict[str, Any]], list[str]]
DeriveRunner = Callable[[dict[str, Any]], dict[str, Any]]
ExperimentRunner = Callable[
    [dict[str, Any], ProgressCallback | None, CancellationToken | None],
    dict[str, Any],
]
AnalysisRunner = Callable[[Path, ProgressCallback | None], dict[str, Any]]
ExecutionMode = Literal["typed_workflow", "legacy_script"]


@dataclass(slots=True)
class RunHistory:
    """历史读取契约：run_format 判定原始资格，参数快照入口各实验命名不同故显式声明。"""

    run_format: ModuleType
    historical_parameters: Callable[[dict[str, Any]], dict[str, Any]] | None = None


# 历史摘要参数钩子返回该标记表示沿用 run_summary 的原始参数快照。
KEEP_HISTORY_PARAMETERS = object()


@dataclass(frozen=True, slots=True)
class WorkflowApi:
    """分步实验 GUI 会话与路由的声明式接线；钩子均为实验包内不依赖 GUI 的函数引用。

    - summary_parameters(config, path)：config 由会话服务的 history_config_reader 读取。
    - finalize_summary(value, path)：原地补充已装配的历史摘要。
    - run_directory(service, run_id, allow_running=...)：可调用 service.base_run_directory
      与 service.http_error / history_config_reader 复现实验目录资格。
    - analysis_state(service, run_id)：可调用 service.base_analysis_state。
    - preflight(values, root)：与 DeclaredSessionService.preflight 同契约。
    - extra_router(service, router)：在已带实验前缀的会话路由上追加实验特有路由。
    """

    diagram: str = "workflow.excalidraw"
    history: Literal["none", "include_history", "history_router", "add_history_routes"] = "none"
    gate: Literal["none", "run_history", "run_format", "identity"] = "none"
    format_always: bool = False
    analysis_when_readonly: bool = False
    analysis_error_code: str | None = None
    parent_allow_running: bool = False
    running_states: tuple[str, ...] | None = None
    running_message: str | None = None
    config_loader: type | None = None
    summary_parameters: Callable[[dict[str, Any], Path], Any] | None = None
    finalize_summary: Callable[[dict[str, Any], Path], None] | None = None
    run_directory: Callable[..., Path] | None = None
    analysis_state: Callable[..., dict[str, Any]] | None = None
    preflight: Callable[..., Any] | None = None
    extra_router: Callable[..., Any] | None = None


ReadoutReduce = Literal["min", "max", "first", "last"]
ReadoutScalar = str | int | float | bool


@dataclass(frozen=True, slots=True)
class ReadoutMetric:
    """agent 读一次运行时默认拿到的物理量，取自离线分析 summary。

    三种来源选一：``path`` 是 summary 中的点路径标量；或 ``table`` + ``column`` + ``reduce``
    在 summary 的记录列表上按 ``where``（列等值，全部满足）筛行后归约，``at`` 列出归约所选行上
    一并返回的列（如该点的幅度）；或 ``ratio=(分子, 分母)`` 取此前声明的两个指标之比（如两构型
    各取最佳的增益）。``scale`` 把 summary 原值换到 ``unit``（如 rad→µrad 写 1e6），让不同实验的
    同类量同单位可比。``edge`` 是 ``at`` 中的扫描轴：min/max 选中的点落在该轴网格（同 ``where``
    的全部行）端点时，结果附 ``at_edge``，提示极值可能在网格外。
    """

    name: str
    unit: str
    meaning: str
    path: str | None = None
    table: str | None = None
    column: str | None = None
    reduce: ReadoutReduce | None = None
    where: tuple[tuple[str, ReadoutScalar], ...] = ()
    at: tuple[str, ...] = ()
    scale: float = 1.0
    ratio: tuple[str, str] | None = None
    edge: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not (self.name and self.unit and self.meaning):
            raise ValueError("读出指标需要 name、unit、meaning")
        scalar = self.path is not None
        reduced = self.table is not None and self.column is not None and self.reduce is not None
        ratio = self.ratio is not None
        table_fields = bool(self.table or self.column or self.reduce or self.where or self.at)
        if scalar + reduced + ratio != 1 or (not reduced and table_fields):
            raise ValueError(f"读出指标 {self.name} 只能声明 path、table+column+reduce 或 ratio 之一")
        if ratio and (len(self.ratio) != 2 or self.scale != 1.0):
            raise ValueError(f"读出指标 {self.name} 的 ratio 需要（分子, 分母）两个指标名，且不换算")
        if self.edge and (self.reduce not in ("min", "max") or not set(self.edge) <= set(self.at)):
            raise ValueError(f"读出指标 {self.name} 的 edge 只用于 min/max 归约，且须是 at 中的列")


@dataclass(frozen=True, slots=True)
class ReadoutTable:
    """summary 中可按列取回的记录列表；``columns`` 是默认返回列，``units`` 给列单位。"""

    name: str
    path: str
    columns: tuple[str, ...]
    meaning: str
    units: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if not (self.name and self.path and self.columns and self.meaning):
            raise ValueError("读出表需要 name、path、columns、meaning")


@dataclass(frozen=True, slots=True)
class AgentReadout:
    """实验声明给 agent 的结果读出：默认物理量与可取回的表。

    ``analysis_version`` 是当前分析版本（与 summary 的 ``analysis_version`` 比对），``rerun_steps``
    是补齐旧版本分析要重跑的步骤；旧版本运行取不到的量标 ``outdated`` 并给出重跑办法。
    """

    metrics: tuple[ReadoutMetric, ...] = ()
    tables: tuple[ReadoutTable, ...] = ()
    analysis_version: str | None = None
    rerun_steps: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        names = [item.name for item in (*self.metrics, *self.tables)]
        if len(names) != len(set(names)):
            raise ValueError("读出指标与表的 name 不能重复")
        tables = {item.name for item in self.tables} | {item.path for item in self.tables}
        earlier: set[str] = set()
        for metric in self.metrics:
            if metric.table is not None and metric.table not in tables:
                raise ValueError(f"读出指标 {metric.name} 引用了未声明的表 {metric.table}")
            if metric.ratio is not None and not set(metric.ratio) <= earlier:
                raise ValueError(f"读出指标 {metric.name} 的 ratio 只能引用此前声明的非比值指标")
            if metric.ratio is None:
                earlier.add(metric.name)
        if self.rerun_steps and not self.analysis_version:
            raise ValueError("声明 rerun_steps 时须同时声明 analysis_version")


@dataclass(slots=True)
class ExperimentDefinition:
    id: str
    title: str
    category: str
    family: str
    variant: str
    description: str
    data_type: str
    required_devices: tuple[str, ...]
    required_mapping_keys: tuple[str, ...] = ()
    execution_mode: ExecutionMode = "typed_workflow"
    acquisition_program: str = ""
    analysis_program: str | None = None
    wiring_notes: tuple[str, ...] = ()
    wiring_target: str | None = None
    safety_notes: tuple[str, ...] = ()
    documentation: str = ""
    schema_version: int = 1
    supports_cancel: bool = True
    auto_analyze: bool = True
    # 采集验收策略：为真表示采集变更时豁免完整采集业务验收；不进入 public() 与 GUI 契约。
    acquisition_exception: bool = False
    # {映射键: 能力}，能力取 steps.field_drive 的 dc/sine/burst/infinite_burst/arbitrary/am/mfmod；
    # 预检按当前映射核对。声明了的键只看能力，不再限定仪器类型（DG 通道或 MFLI 信号输出均可）。
    drive_requirements: Mapping[str, frozenset[str]] = field(default_factory=dict)
    schema_provider: SchemaProvider | None = field(default=None, repr=False)
    defaults_saver: DefaultsSaver | None = field(default=None, repr=False)
    preflight_runner: PreflightRunner | None = field(default=None, repr=False)
    derive_runner: DeriveRunner | None = field(default=None, repr=False)
    experiment_runner: ExperimentRunner | None = field(default=None, repr=False)
    analysis_runner: AnalysisRunner | None = field(default=None, repr=False)
    run_history: RunHistory | None = field(default=None, repr=False)
    workflow_api: WorkflowApi | None = field(default=None, repr=False)
    readout: AgentReadout | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        # 归档卡片不加载实现，映射键只能由归档表兜底；在册实验一律自带声明。
        if self.execution_mode == "typed_workflow" and not self.required_mapping_keys:
            self.required_mapping_keys = ARCHIVED_MAPPING_REQUIREMENTS.get(self.id, ())
        if self.drive_requirements:
            from ..steps.field_drive import normalize_requirements

            self.drive_requirements = normalize_requirements(self.drive_requirements)

    def effective_drive_requirements(self) -> dict[str, frozenset[str]]:
        """模块声明与中央表 ARBITRARY/INFINITE_BURST_MAPPING_KEYS 按映射键取并集。

        模块只声明部分键时，中央表对其余键（及同一键）的能力要求照旧核对，不被整体覆盖。
        """
        from ..steps.field_drive import ARBITRARY, INFINITE_BURST, normalize_requirements

        merged: dict[str, set[str]] = {key: set(needs) for key, needs in self.drive_requirements.items()}
        for table, capability in ((ARBITRARY_MAPPING_KEYS, ARBITRARY),
                                  (INFINITE_BURST_MAPPING_KEYS, INFINITE_BURST)):
            for key in table.get(self.id, ()):
                merged.setdefault(key, set()).add(capability)
        return normalize_requirements(merged)

    def _mapping_errors(self) -> list[str]:
        if self.execution_mode != "typed_workflow":
            return []
        from ..common import load_mapping
        from ..instrument_config import validate_mapping_usage
        from ..steps.field_drive import canonical_key, drive_requirement_errors

        try:
            mapping = load_mapping()
            validate_mapping_usage(self.required_mapping_keys)
        except Exception as exc:
            return [f"设备映射配置无效: {exc}"]
        missing = [key for key in self.required_mapping_keys if key not in mapping]
        errors = [f"实验缺少物理量映射: {key}" for key in missing]
        # 模块声明了驱动能力的键只按能力判定；其余键（含中央表兜底的键）照旧限定仪器类型与端点。
        declared_drives = set(self.drive_requirements)
        for key in self.required_mapping_keys:
            config = mapping.get(key)
            if not config or canonical_key(key) in declared_drives:
                continue
            expected_instrument = MAPPING_INSTRUMENTS.get(
                key, "signal_generator"
            )
            actual_instrument = str(config.get("instrument", ""))
            if actual_instrument != expected_instrument:
                errors.append(
                    f"{key} 需要 {expected_instrument}，当前设备类型为 "
                    f"{actual_instrument or '未知'}"
                )
            endpoint_field = MAPPING_ENDPOINT_FIELDS.get(
                key,
                "channel" if expected_instrument == "signal_generator" else None,
            )
            if endpoint_field and config.get(endpoint_field) is None:
                errors.append(f"{key} 缺少所需端点 {endpoint_field}")
        errors.extend(drive_requirement_errors(self.effective_drive_requirements(), mapping))
        if self.id in DG4000_ONLY_EXPERIMENT_IDS:
            z_config = mapping.get("Z_magnetic_field", {})
            trigger_config = mapping.get("Time_sequence_2", {})
            z_device = str(
                z_config.get("device_id") or z_config.get("resource") or ""
            )
            trigger_device = str(
                trigger_config.get("device_id")
                or trigger_config.get("resource")
                or ""
            )
            z_resource = str(z_config.get("resource") or "")
            trigger_resource = str(trigger_config.get("resource") or "")
            if (
                z_device
                and trigger_device
                and z_device != trigger_device
            ) or (
                z_resource
                and trigger_resource
                and z_resource != trigger_resource
            ):
                errors.append("Z_magnetic_field 与 Time_sequence_2 必须位于同一台 DG4000")
            for key in ("Z_magnetic_field", "Time_sequence_2"):
                model = str(mapping.get(key, {}).get("model") or "")
                if model and model.upper() != "DG4000":
                    errors.append(f"{key} 必须连接 DG4000，当前为 {model}")
            if self.id in {
                "z-aw-waveform-scope-check",
                "z-coil-inductance-frequency-response",
                "z-aw-current-waveform-scope-check",
                "z-aw-closed-loop-waveform-correction",
                "z-coil-current-frequency-response",
            } and not str(mapping.get("scope_waveform", {}).get("resource") or ""):
                errors.append("scope_waveform 缺少示波器 resource")
            z_channel = z_config.get("channel")
            trigger_channel = trigger_config.get("channel")
            if (
                z_channel is not None
                and trigger_channel is not None
                and int(z_channel) == int(trigger_channel)
            ):
                errors.append("Z_magnetic_field 与 Time_sequence_2 必须使用不同 DG 通道")
        return errors

    def _public_required_devices(
        self, mapping: dict[str, dict[str, Any]] | None = None,
    ) -> list[str]:
        if not self.required_mapping_keys:
            return list(self.required_devices)
        if mapping is None:
            from ..common import load_mapping

            try:
                mapping = load_mapping()
            except Exception:
                return list(self.required_devices)
        result: list[str] = []
        seen: set[str] = set()
        for key in self.required_mapping_keys:
            config = mapping.get(key, {})
            marker = str(
                config.get("device_id") or config.get("resource") or key
            )
            if marker in seen:
                continue
            seen.add(marker)
            label = str(config.get("label", key))
            model = str(config.get("model", config.get("instrument", "")))
            result.append(f"{label} ({model})" if model else label)
        return result

    def public(self, *, required_devices: list[str] | None = None) -> dict[str, Any]:
        from ..agent_readout import describe_readout

        return {
            "id": self.id,
            "title": self.title,
            "category": self.category,
            "family": self.family,
            "variant": self.variant,
            "description": self.description,
            "data_type": self.data_type,
            "required_devices": (
                self._public_required_devices()
                if required_devices is None else required_devices
            ),
            "required_mapping_keys": list(self.required_mapping_keys),
            "execution_mode": self.execution_mode,
            "acquisition_program": self.acquisition_program,
            "analysis_program": self.analysis_program,
            "wiring_notes": list(self.wiring_notes),
            "wiring_target": self.wiring_target,
            "safety_notes": list(self.safety_notes),
            "schema_version": self.schema_version,
            "supports_cancel": self.supports_cancel,
            "auto_analyze": self.auto_analyze and self.analysis_runner is not None,
            "can_analyze": self.analysis_runner is not None,
            "hardware_availability": hardware_availability(self.id),
            "readout": describe_readout(self.readout),
        }

    def schema(self) -> dict[str, Any]:
        if not self.schema_provider:
            return {"experiment": self.id, "schema_version": self.schema_version, "fields": []}
        schema = self.schema_provider()
        schema["experiment"] = self.id
        schema["schema_version"] = self.schema_version
        return schema

    def save_defaults(self, values: dict[str, Any]) -> None:
        if not self.defaults_saver:
            raise RuntimeError(f"实验 {self.id} 不支持保存默认参数")
        self.defaults_saver(values)

    def _topology_errors(self, root: Path | None = None) -> list[str]:
        """接线 current 已人工确认时，按装置拓扑核对本实验驱动键的接线；不一致即拒绝。

        current 未确认时不核对（拓扑页与 ``lab_client topology`` 给出提示），预检不读拓扑。
        映射本身无法解析由 ``_mapping_errors`` 报告，这里不重复。
        """
        if self.execution_mode != "typed_workflow":
            return []
        from ..common import find_project_root, load_yaml
        from ..setup_topology import SetupTopologyError, resolve_topology, topology_preflight_errors

        root = root or find_project_root()
        wiring_path = root / "params" / "wiring.yaml"
        if not wiring_path.is_file():
            return []
        current = load_yaml(wiring_path).get("current") or {}
        if not current.get("confirmed_on"):
            return []
        try:
            topology = resolve_topology(root, drive_keys=self.effective_drive_requirements())
        except SetupTopologyError:
            return []
        return topology_preflight_errors(self, topology)[0]

    def preflight(self, values: dict[str, Any]) -> list[str]:
        errors = self._mapping_errors()
        errors.extend(self._topology_errors())
        if self.preflight_runner:
            errors.extend(self.preflight_runner(values))
        return errors

    def derive(self, values: dict[str, Any]) -> dict[str, Any]:
        result = self.derive_runner(values) if self.derive_runner else {}
        from ..lockin_acquisition import experiment_acquisition_requests, acquisition_preflight
        from ..common import load_mapping
        requests = experiment_acquisition_requests(self.id, values)
        if requests:
            try:
                mapping = load_mapping()
                result["lockin_acquisition"] = acquisition_preflight(mapping.get("lockin_demod0") or mapping["lockin_demod1"], requests)
            except (KeyError, ValueError) as exc:
                result["lockin_acquisition_error"] = str(exc)
        return result

    def run(
        self,
        values: dict[str, Any],
        progress: ProgressCallback | None = None,
        cancellation: CancellationToken | None = None,
    ) -> dict[str, Any]:
        if not self.experiment_runner:
            raise RuntimeError(f"实验 {self.id} 尚未接入运行工作流")
        mapping_errors = self.preflight(values)
        if mapping_errors:
            raise ValueError("；".join(mapping_errors))
        return self.experiment_runner(values, progress, cancellation)

    def analyze(
        self,
        run_dir: Path,
        progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        if not self.analysis_runner:
            raise RuntimeError(f"实验 {self.id} 没有离线分析器")
        return self.analysis_runner(run_dir, progress)
