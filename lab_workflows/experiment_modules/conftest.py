"""实验模块测试共用夹具。"""
from __future__ import annotations

import pytest

# TEC103 升级期间真实 params 不登记 TEC（温控为外部）；需要覆盖 TEC 连接、下发与断开路径的用例
# 用这个夹具注入一条与升级前设备库同形的假映射，配合各测试自己的假 TEC 使用，不连接硬件。
FAKE_TEC_MAPPING = {
    "instrument": "tec_controller", "model": "TEC103", "label": "Cell温度", "resource": "COM13",
    "description": "测试注入的 TEC 映射", "device_library_id": "tec103_com3", "mapping_key": "temperature",
    "device_id": "tec103_com3", "reference_clock": None, "capabilities": {"channels": [1]}, "channel": 1,
}


@pytest.fixture
def tec_mapping_present(monkeypatch):
    """让 ``load_mapping`` 解析出 ``temperature`` 映射（模拟新 TEC 已接回）。"""
    from lab_workflows import instrument_config

    original = instrument_config.resolve_mapping

    def resolve_with_tec(root=None):
        return original(root) | {"temperature": dict(FAKE_TEC_MAPPING)}

    monkeypatch.setattr(instrument_config, "resolve_mapping", resolve_with_tec)
    return FAKE_TEC_MAPPING
