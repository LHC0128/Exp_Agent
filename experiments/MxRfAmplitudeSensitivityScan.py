"""MxRfAmplitudeSensitivityScan 薄命令行入口。"""

from lab_workflows.experiment_modules.mx_rf_amplitude_sensitivity_scan import ADAPTER


if __name__ == "__main__":
    raise SystemExit(ADAPTER.run_cli())
