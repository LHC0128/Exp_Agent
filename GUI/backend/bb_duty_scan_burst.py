"""BB 占空比的薄会话接线；历史读取复用同一格式资格和参数迁移。"""
from functools import partial

from lab_workflows.experiment_modules.bb_duty_scan_burst import run_format

from .session_factory import DeclaredSessionService, IdentityRunFormatGate, history_router
from .workflow_history import read_config

read_bb_config = partial(read_config, loader=run_format.ConfigLoader)


class BBDutySessionService(IdentityRunFormatGate, DeclaredSessionService):
    experiment = "bb_duty_scan_burst"
    run_format = run_format
    history_config_reader = staticmethod(read_bb_config)
    running_states = ("running", "acquired")
    running_message = "本轮采集仍在写入数据"

    def summary_parameters(self, path):
        return run_format.recorded_parameters(read_bb_config(path / "experiment_config.yaml"))

    def finalize_summary(self, value, path):
        if value["analysis_status"] == "not_started" and any(
                name.endswith("analysis_pub.json") for name in value["artifacts"]):
            value["analysis_status"] = "已有历史分析产物（尚无分步记录）"


def create_router(service):
    return history_router(service)
