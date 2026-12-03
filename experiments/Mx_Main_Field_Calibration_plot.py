"""Mx 主磁场（GS200）频率标定离线分析薄入口。"""

# %% Cell 1
from lab_workflows.experiment_modules.mx_main_field_calibration import ADAPTER


# %% Cell 2
if __name__ == "__main__":
    raise SystemExit(ADAPTER.analyze_cli())
