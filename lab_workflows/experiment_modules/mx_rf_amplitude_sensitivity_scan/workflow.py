"""射频幅扫完整与分步共用的逐点编排，续测只从已结束扫描复制完整点。"""
from __future__ import annotations

import logging
from pathlib import Path

from ...common import atomic_write, data_root
from ...experiment_runtime import check_cancelled, load_runtime_params
from ...staged_workflow import StagedWorkflow
from ...steps import DeviceSession, DisconnectTarget, run_safety_shutdown
from . import acquisition, analysis_steps, preparation, run_format
from .models import MxRfAmplitudeSensitivityScanParams
from .stages import ACQUISITION, FINISH_ID, RUN_ID


def _identity(point):
    return dict(index=point.index, mode=point.mode, vpp=point.vpp, repeat=point.repeat,
                prefix=point.prefix, current_ma=point.current_ma)


def _validate_identity(point, record):
    if not isinstance(record, dict) or any(record.get(k) != v for k, v in _identity(point).items()):
        raise ValueError(f"工作点与扫描计划不符：{point.prefix}")


def _resume_source(root, params):
    base = (data_root(root) / run_format.DATA_TYPE).resolve()
    source = (base / params.resume_run_dir).resolve()
    if source.parent != base or source.name != params.resume_run_dir:
        raise ValueError("续测目录须是本实验已有运行目录名")
    cfg_path = source / "experiment_config.yaml"
    if cfg_path.resolve().parent != source or (source / "raw").resolve().parent != source:
        raise ValueError("续测数据路径越界")
    cfg = run_format.read_config(cfg_path)
    if reason := run_format.analysis_block_reason(cfg):
        raise ValueError("续测来源无效：" + reason)
    safety = cfg.get("safety_shutdown") or {}
    if (cfg.get("completion_status") not in {"failed", "cancelled"} or safety.get("completed") is not True
            or any(safety.get(k) for k in ("errors", "action_errors", "disconnect_errors"))):
        raise ValueError("只允许从已安全收尾的失败或取消扫描续测")
    before = run_format.recorded_parameters(cfg)
    for key, value in params.to_external().items():
        if key not in {"RESUME_RUN_DIR", "RUN_TAG"} and before.get(key) != value:
            raise ValueError(f"续测参数不一致：{key}")
    records, plan = cfg.get("points"), params.plan()
    if not isinstance(records, list) or not 0 < len(records) < len(plan) or cfg.get("completed_points") != len(records):
        raise ValueError("续测需要连续完整的已测点和未测点")
    for point, record in zip(plan, records):
        _validate_identity(point, record)
        if record.get("status") != "completed" or record.get("metrics", {}).get("quality_passed") is not True:
            raise ValueError("续测来源包含未完成或未通过质量检查的点")
    return source, cfg


class Workflow(StagedWorkflow):
    stages = ACQUISITION
    finish_id, run_id = FINISH_ID, RUN_ID
    run_format = run_format
    inherited_state_keys = ()
    output_keys = ("主磁场", "Y 射频", "Z 通道", "X 偏置", "温控", "共同触发", "MFLI", "扫描进度")
    output_source = "各点记录场源、锁相和工作点回读；灵敏度由切向噪声和指定模型带宽计算"
    finished_message = "扫描会话已结束，请核查安全收尾记录"

    def __init__(self, params, *, project_root=None, session_id=None):
        super().__init__(params, project_root=project_root, session_id=session_id)
        self.device_session = DeviceSession()
        self.active = False
        self.main_field_state = self.carrier = None
        self._shutdown_errors = None

    @property
    def run_dir(self):
        return self.directory.root

    def preflight(self, params):
        current, mapping = preparation.preflight(params, self.root)
        if current.resume_run_dir:
            _resume_source(self.root, current)
        return current, mapping

    def extra_snapshot(self):
        points = self.state["points"]
        return dict(daq_settings=dict(current_point=self.state.get("current_point"),
                                      total_points=self.state["total_points"], completed_points=len(points),
                                      latest_metrics=points[-1]["metrics"] if points else None))

    def validate_update(self, params):
        if self.devices and params.to_external() != self.params.to_external():
            raise ValueError("已连接设备，修改扫描参数前请安全结束会话")

    def validate(self, selected):
        selected = super().validate(selected)
        if any(s != FINISH_ID for s in selected):
            if self._shutdown_errors is not None:
                raise ValueError("本轮已收尾，请新建扫描会话")
            if "A02" in selected and self.devices:
                raise ValueError("设备已连接，请先结束会话")
        return selected

    def _commit_point(self, point, record):
        _validate_identity(point, record)
        metrics = analysis_steps.analyze_point(self.run_dir, self.params, record)
        if metrics.get("quality_passed") is not True:
            raise ValueError(f"{point.prefix} 质量检查失败，停止后续采集")
        self.state["points"].append(dict(record, metrics=metrics, status="completed"))
        count = len(self.state["points"])
        self.state.update(completed_points=count, current_point=None)
        self.outputs["扫描进度"] = f"{count}/{self.state['total_points']}"
        self.save()
        self.publish(f"已完成 {self.outputs['扫描进度']}：{point.mode}，{point.vpp:g} Vpp")

    def _copy_completed(self):
        source, cfg = _resume_source(self.root, self.params)
        target = run_format.read_config(self.directory.config_path)
        for key in ("device_library_revision", "physical_mapping_revision", "safety_limits_snapshot"):
            if cfg.get(key) != target[key]:
                raise ValueError(f"续测来源的设备配置或安全限值不同：{key}")
        self.state["resumed_from"] = source.name
        for point, record in zip(self.params.plan(), cfg["points"]):
            for path in sorted((source / "raw").glob(f"{point.prefix}_*.npz")):
                check_cancelled()
                if path.resolve().parent != source / "raw":
                    raise ValueError("续测原始帧路径越界")
                dest = run_format.frame_path(self.run_dir, path.stem)
                atomic_write(dest, path.read_bytes(), overwrite=False)
                self.state["data_files"].append("raw/" + path.name)
                if path.stem in cfg.get("actual_rates", {}):
                    self.state["actual_rates"][path.stem] = cfg["actual_rates"][path.stem]
            record.setdefault("source_run", source.name)
            self._commit_point(point, record)

    def run_step(self, item):
        if item == "A02":
            if self.params.resume_run_dir:
                self._copy_completed()
            check_cancelled()
            preparation.connect_and_synchronize(self)
        elif item == RUN_ID:
            for point in self.params.plan()[len(self.state["points"]):]:
                check_cancelled()
                self.state["current_point"] = _identity(point)
                self.save()
                self.publish(f"工作点 {point.index + 1}/{self.state['total_points']}：{point.mode}，{point.vpp:g} Vpp")
                self._commit_point(point, acquisition.acquire_point(self, point))
            self.seal_round(self.shutdown(None))

    def on_step_failed(self, item, exc, status):
        self.shutdown(exc)

    def shutdown(self, failure):
        """完成、取消和异常共享一次收尾；重复调用保留第一次的失败记录。"""
        if self._shutdown_errors is not None:
            return self._shutdown_errors
        errors = []
        if self.devices:
            try:
                errors = preparation.park(self)
            except BaseException as exc:
                logging.getLogger(__name__).exception("扫描收尾异常，继续尝试断开设备")
                errors = [f"安全收尾异常：{exc}"]
        devices = reversed(self.device_session.unique_devices())
        report = run_safety_shutdown(
            disconnect_targets=(DisconnectTarget(str(i), device) for i, device in enumerate(devices)))
        self._shutdown_errors = [*errors, *report.errors]
        prior = self.state.get("safety_shutdown") or report.to_dict()
        self.state["safety_shutdown"] = dict(prior, completed=not self._shutdown_errors,
                                             errors=self._shutdown_errors, action_errors=errors,
                                             disconnect_errors=list(report.disconnect_errors))
        self.active, self.main_field_state = False, None
        return self._shutdown_errors


def run(params: MxRfAmplitudeSensitivityScanParams, *, project_root=None) -> Path:
    return Workflow.run(params, project_root=project_root)


def main() -> None:
    """读取子进程参数并调用采集编排。"""
    run(load_runtime_params(MxRfAmplitudeSensitivityScanParams))


if __name__ == "__main__":
    main()
