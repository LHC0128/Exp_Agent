"""验证 GUI 实际调用的会话入口，不连接设备。"""
import runpy

from ... import staged_workflow
from .models import MxRfAmplitudeSensitivityScanParams
from .workflow import Workflow


def test_session_entry(monkeypatch):
    calls = []
    monkeypatch.setattr(staged_workflow, "serve_session", lambda *args: calls.append(args))
    runpy.run_module(f"{__package__}.session", run_name="__main__")
    assert calls == [(Workflow, MxRfAmplitudeSensitivityScanParams)]
