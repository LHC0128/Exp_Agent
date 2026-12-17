"""用两组临时线圈标定数据实测只读接口的响应大小与请求数。

运行 python -m tools.benchmark_agent。只向进程内 FastAPI TestClient 发 GET，
不计夹具准备成本。紧凑 JSON 字节不等于模型 token 或宿主实际上下文。
"""
from __future__ import annotations

import io
import json
import shutil
import sys
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from GUI.backend.coil_constant_calibration import CoilConstantSessionService, create_router
from GUI.backend.jobs import JobManager
from lab_workflows.experiment_modules.coil_constant_calibration import analysis
from lab_workflows.experiment_modules.coil_constant_calibration.test_analysis import make_run
from lab_workflows.experiments import get_experiment
from tools.lab_client import LabClient

SOURCE = "coil-constant-calibration"
TARGET = "pi-width-scan"
FIELD = "COIL_CONSTANT_HZ_PER_MA"
RUNS = ["0116_0800_synthetic", "0116_0801_synthetic"]


def compact(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


class _ReadOnly:
    """记录客户端实际收到的每份 HTTP 响应，禁止任何写请求。"""

    def __init__(self, http: TestClient):
        self.http = http
        self.payloads: list[dict] = []

    def request(self, method: str, path: str, *, json=None):
        if method != "GET" or json is not None:
            raise ValueError(f"基准只允许无请求体 GET，收到 {method} {path}")
        response = self.http.get(path)
        response.raise_for_status()
        self.payloads.append(response.json())
        return response


def _fixture(root: Path) -> FastAPI:
    app = FastAPI()
    service = CoilConstantSessionService(lambda: root, JobManager())
    app.include_router(create_router(service))

    @app.get(f"/api/experiments/{TARGET}/schema")
    def target_schema():
        return get_experiment(TARGET).schema()

    for run, k in zip(RUNS, (617.25, 649.75), strict=True):
        source = make_run(root / run, k_hz_per_ma=k)
        directory = root / "data" / service.adapter.data_type / run
        shutil.copytree(source, directory)
        with redirect_stdout(io.StringIO()):
            analysis.analyze(directory)
    return app


def benchmark() -> tuple[dict, dict]:
    """原始对照取本次 SDK 调用实际读取的同一批响应，逐项核对数值后计数。"""
    report, samples = {}, {}
    with TemporaryDirectory(prefix="lab-benchmark-") as temp:
        with TestClient(_fixture(Path(temp))) as http:
            recorder = _ReadOnly(http)
            lab = LabClient(recorder)
            for scenario in ("compare", "compose"):
                recorder.payloads.clear()
                if scenario == "compare":
                    output = lab.compare(SOURCE, RUNS, metrics=["K_Hz_per_mA", "I0_ma"],
                                         parameters=["CURRENT_STEP_MA"])
                    for i, row in enumerate(output["runs"]):
                        history, state = recorder.payloads[2 * i:2 * i + 2]
                        summary = state["summary"]
                        slope, crossing = row["metrics"]
                        if not (row["run_id"] == history["run_id"] == state["run_id"] == RUNS[i]
                                and row["metrics_status"] == "ok" and row["criteria_pass"] is None
                                and slope["value"] == summary["K_Hz_per_mA"]
                                and slope["uncertainty"]["value"] == summary["K_uncertainty_Hz_per_mA"]
                                and crossing["value"] == summary["I0_ma"]
                                and crossing["uncertainty"]["value"] == summary["I0_uncertainty_ma"]
                                and row["parameters"][0]["value"] == history["parameters"]["CURRENT_STEP_MA"]):
                            raise ValueError("比较结果与历史数据不一致")
                else:
                    output = lab.compose(SOURCE, RUNS[0], TARGET, metrics={FIELD: "K_Hz_per_mA"})
                    _, state, schema = recorder.payloads
                    field = next(item for item in schema["fields"] if item["name"] == FIELD)
                    if not (output["overrides"] == {FIELD: state["summary"]["K_Hz_per_mA"]}
                            and output["metrics"][0]["unit"] == field["unit"] == "Hz/mA"
                            and output["quality"]["criteria_pass"] is None):
                        raise ValueError("组合计划未保持标定值、单位与判据")
                raw = list(recorder.payloads)
                before = sum(len(compact(item)) for item in raw)
                after = len(compact(output))
                report[scenario] = {
                    "http_gets": len(raw), "http_writes": 0,
                    "raw_response_bytes": before, "sdk_result_bytes": after,
                    "reduction_percent": round(100 * (1 - after / before), 2),
                }
                samples[scenario] = {"raw": raw, "projected": [output]}
    return report, samples


if __name__ == "__main__":
    sys.stdout.buffer.write(compact(benchmark()[0]) + b"\n")
