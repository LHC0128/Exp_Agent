"""支持 `python -m tools.report_builder` 直接执行 CLI。"""

from __future__ import annotations

from tools.report_builder.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
