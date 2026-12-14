"""主场扫描沿用四通道配置，测试选件不依赖当前装置。"""

import pytest

from ..rf_phase_sensitivity import preparation


@pytest.fixture
def mod_mapping(monkeypatch):
    load = preparation.load_mapping

    def enhanced_mapping(root):
        mapping = load(root)
        cfg = mapping["lockin_demod0"]
        caps = dict(cfg["capabilities"], channels=list(range(4)), options=["MF-MD", "MF-MOD"])
        return mapping | {"lockin_demod0": cfg | {"capabilities": caps}}

    monkeypatch.setattr(preparation, "load_mapping", enhanced_mapping)
