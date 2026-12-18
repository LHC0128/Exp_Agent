"""前后端接口契约：`frontend/openapi.json` 必须与后端 `app.openapi()` 一致。"""

import json
from pathlib import Path

OPENAPI = Path(__file__).resolve().parents[1] / "frontend" / "openapi.json"
REGENERATE = (
    "在 GUI/ 运行 ..\\agent_exp_env\\Scripts\\python.exe -m backend.openapi_dump frontend\\openapi.json，"
    "再在 GUI/frontend/ 运行 npm run generate:api 并核对 src/types/openapi.d.ts"
)


def _contract(schema: dict) -> dict:
    """只比 /api 接口与组件：SPA 兜底路由只在 frontend/dist 存在时注册，不属于接口契约。"""
    return {
        "paths": {path: item for path, item in schema["paths"].items() if path.startswith("/api")},
        "components": schema.get("components", {}),
    }


def test_contract_ignores_spa_fallback_route():
    schema = {"paths": {"/api/health": {"get": {}}, "/{path}": {"get": {}}}, "components": {}}
    assert _contract(schema) == {"paths": {"/api/health": {"get": {}}}, "components": {}}


def test_openapi_json_matches_backend():
    from . import main

    disk = json.loads(OPENAPI.read_text(encoding="utf-8"))
    live, saved = _contract(main.app.openapi()), _contract(disk)
    added = sorted(set(live["paths"]) - set(saved["paths"]))
    removed = sorted(set(saved["paths"]) - set(live["paths"]))
    assert live == saved, (
        f"frontend/openapi.json 落后于后端（新增 {added}，删除 {removed}，其余为参数或 schema 变化）；{REGENERATE}")
