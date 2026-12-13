"""Mx 正弦控制场最优幅度扫描的完整运行与分步会话编排。

骨架来自 StagedWorkflow：清单、修订、快照、目录轮换与分析指纹由基类负责，本模块只编排
A02 初始条件、A03 逐频率整周相图、A04 逐频率幅度扫描与安全收尾；workflow 实例自身就是采集 context。
"""
import logging
from pathlib import Path

from lab_workflows.staged_workflow import StagedWorkflow

from ...experiment_runtime import load_runtime_params
from ...steps import DeviceSession, DisconnectTarget, run_safety_shutdown
from . import acquisition, preparation, run_format
from .models import MxSineControlFieldOptimizationParams
from .stages import ACQUISITION, FINISH_ID, RUN_ID


class Workflow(StagedWorkflow):
    stages = ACQUISITION
    finish_id, run_id = FINISH_ID, RUN_ID
    run_format = run_format
    hardware_free = ("A01",)
    inherited_state_keys = ("clock_sources", "optional_connection_errors")
    output_keys = ("主磁场", "Y 射频", "Z 通道", "X 偏置", "温控", "共同触发", "MFLI",
                   "相位扫描", "工作点", "幅度扫描")
    output_source = ("载波与 MF-MOD 节点、Z/X 通道、温控与 GS200 有仪器回读；"
                     "相位角、斜率与最优点由本轮实测原始帧给出")
    finished_message = "本轮已安全封存；正弦控制场与载波关闭、Z/X 关闭，温控与主场已恢复"

    def __init__(self, params, *, project_root=None, session_id=None):
        super().__init__(params, project_root=project_root, session_id=session_id)
        self.device_session = DeviceSession()
        self.active = False
        self.main_field_state = None
        self.carrier = None

    def preflight(self, params):
        return preparation.preflight(params, self.root)

    def extra_snapshot(self):
        frequencies = self.state.get("frequencies") or []
        optima = self.state.get("optimum") or []
        scan = self.state.get("amplitude_scan") or []
        return {"daq_settings": {"frequency_points": len(frequencies),
                                 "frequency_labels": [item.get("labels") for item in frequencies],
                                 "amplitude_rows": len(scan),
                                 "optimum_vpp": [item.get("vpp") for item in optima],
                                 "time_constant_s": (self.state.get("lockin") or {}).get("time_constant_s"),
                                 "sine_vpp": (self.state.get("z_control") or {}).get("vpp")}}

    def run_step(self, item):
        if item == "A02":
            preparation.connect_and_synchronize(self)
            preparation.prepare(self)
        elif item == "A03":
            acquisition.acquire_phase_diagrams(self)
        elif item == RUN_ID:
            acquisition.acquire_amplitude_scan(self)
            self.seal_round(self._shutdown(None))

    def after_step(self, item):
        if item == RUN_ID:
            self.states[item]["artifacts"] = list(self.state.get("data_files") or ())

    def _shutdown(self, failure: BaseException | None) -> list[str]:
        """调用本实验安全收尾并断开；收尾错误记录为列表，不覆盖原始采集错误。

        同一会话只收尾一次：运行节点内已收尾并断开设备后，结束会话会再调用本函数，
        此时设备已断开，重复收尾只会对断开的仪器报“未连接”并把已完成标记覆盖成失败。
        """
        prior = self.state.get("safety_shutdown") or {}
        if prior.get("completed"):
            return list(prior.get("errors") or ())
        errors = []
        if self.devices:
            try:
                errors = preparation.park(self)
            except BaseException as exc:
                logging.getLogger(__name__).exception("安全收尾异常；保留原始采集错误")
                errors = [f"安全收尾异常：{exc}"]
        devices = reversed(self.device_session.unique_devices())
        report = run_safety_shutdown(
            disconnect_targets=(DisconnectTarget(str(index), device) for index, device in enumerate(devices)))
        prior = self.state.get("safety_shutdown") or report.to_dict()
        self.state["safety_shutdown"] = {**prior, "completed": not (errors or report.errors),
                                        "errors": [*errors, *report.errors],
                                        "action_errors": errors,
                                        "disconnect_errors": list(report.disconnect_errors)}
        self.active, self.main_field_state = False, None
        return list(self.state["safety_shutdown"]["errors"])

    def shutdown(self, failure: BaseException | None) -> list[str]:
        return self._shutdown(failure)


def run(params: MxSineControlFieldOptimizationParams, *, project_root=None) -> Path:
    return Workflow.run(params, project_root=project_root)


def main() -> None:
    """读取子进程参数并调用采集编排。"""
    run(load_runtime_params(MxSineControlFieldOptimizationParams))


if __name__ == "__main__":
    main()
