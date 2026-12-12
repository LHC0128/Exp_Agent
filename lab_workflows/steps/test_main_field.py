"""主磁场运行前快照取用的单元测试。"""

import pytest

from lab_workflows.steps.main_field import MainFieldState, require_main_field_state


def test_require_main_field_state_returns_snapshot():
    state = MainFieldState(source_function="CURR", current_a=0.01, output_on=True,
                           current_range_a=0.1, current_limit_a=0.2)
    assert require_main_field_state(state) is state


def test_require_main_field_state_rejects_missing_snapshot():
    with pytest.raises(RuntimeError, match="尚未快照"):
        require_main_field_state(None)
