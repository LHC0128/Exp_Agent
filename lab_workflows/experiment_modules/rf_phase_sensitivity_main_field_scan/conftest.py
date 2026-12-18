"""主场扫描沿用四通道配置，测试选件不依赖当前装置；Y 按现场接线接读出 MFLI 的 Signal Output 1。"""

from types import SimpleNamespace

import pytest

from ..rf_phase_sensitivity import preparation
from ..z_chain_common.drive_fixtures import y_on_lockin


@pytest.fixture
def mod_mapping(monkeypatch):
    load = preparation.load_mapping

    def enhanced_mapping(root):
        mapping = load(root)
        cfg = mapping["lockin_demod0"]
        caps = dict(cfg["capabilities"], channels=list(range(4)), options=["MF-MD", "MF-MOD"])
        mapping = mapping | {"lockin_demod0": cfg | {"capabilities": caps}}
        y_on_lockin(mapping, SimpleNamespace(model=cfg["model"], device_id=cfg["device_id"], capabilities=caps))
        return mapping

    monkeypatch.setattr(preparation, "load_mapping", enhanced_mapping)
