"""GUI 分步会话入口。"""
from ...staged_workflow import serve_session
from .models import RfPhaseSensitivityMainFieldScanParams
from .workflow import Workflow


def main() -> int:
    serve_session(Workflow, RfPhaseSensitivityMainFieldScanParams)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
