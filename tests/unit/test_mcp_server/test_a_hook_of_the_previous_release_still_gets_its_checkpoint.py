"""A hook of the previous release still gets its end-of-turn checklist from a new server.

HK-1.2 (step 1) moved the checklist route under the MCP endpoint, `/mcp/hooks/completion-check`.
The hooks of release-2026-10-31 ask `<mcp_url>/reflection/completion-check` with the packaged
`mcp_url` of `http://localhost:8090`, and an install updates its hooks only at its next session start
(`council-hooks self-update`). Without the old address, every Stop between the server's rollout and that start
answers 404, and the old hook tells the person "completion checkpoint not delivered" each turn.

So the server keeps the old address for one release, on the SAME handler (`server.LEGACY_HOOK_ROUTES`).
What this cannot see: an install that never starts a new session keeps the old hooks, and the alias
must not be removed while one might — that is the removal condition written at the constant.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import mcp_server.client as client_module
import mcp_server.reflection_core as reflection_core
import pytest
from starlette.testclient import TestClient

REPO = Path(__file__).resolve().parents[3]
SERVER = REPO / "services" / "mcp-server" / "src" / "mcp_server" / "server.py"
HOOKS = REPO / "scripts" / "hooks"
PID = "0b9d6c1e-3a5f-4c2e-9d7a-1f2e3d4c5b6a"


@pytest.fixture
def http(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    async def resolve(project: str | None) -> str:
        return PID

    async def render(
        project_id: str, edited: list[str] | None, *, rules_already_delivered: bool, budget_chars: int | None,
    ) -> str:
        return f"checklist for {project_id}: {edited} rules={rules_already_delivered}"

    monkeypatch.setattr(client_module, "resolve_project", resolve)
    monkeypatch.setattr(reflection_core, "render_completion_check", render)
    from mcp_server.server import mcp  # noqa: PLC0415 — the real registration

    yield TestClient(mcp.streamable_http_app())


def _ask(http: TestClient, path: str, *, auth: str | None = "Bearer hook-token") -> tuple[int, str]:
    headers = {"Authorization": auth} if auth else {}
    got = http.get(path, params={"project": "ai_council", "edited_files": "a.py,b.py",
                                 "rules_delivered": "1"}, headers=headers)
    return got.status_code, got.text


def test_the_old_address_answers_what_the_new_one_answers(http: TestClient) -> None:
    new = _ask(http, "/mcp/hooks/completion-check")
    old = _ask(http, "/reflection/completion-check")

    assert new == (200, f"checklist for {PID}: ['a.py', 'b.py'] rules=True"), "control: the route renders"
    assert old == new


def test_the_old_address_refuses_as_the_new_one_does(http: TestClient) -> None:
    assert _ask(http, "/reflection/completion-check", auth=None)[0] == 401


def _methods(deco: ast.Call) -> list[str]:
    for keyword in deco.keywords:
        if keyword.arg == "methods" and isinstance(keyword.value, ast.List):
            return [str(m.value) for m in keyword.value.elts if isinstance(m, ast.Constant)]
    return ["GET"]


def _decorated_routes() -> dict[tuple[str, str], str]:
    """(path, method) → the handler: one path may have a handler per method (the checklist's GET is
    the previous release's hook, its POST the current one)."""
    tree = ast.parse(SERVER.read_text(encoding="utf-8"))
    routes: dict[tuple[str, str], str] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for deco in node.decorator_list:
                if (isinstance(deco, ast.Call) and isinstance(deco.func, ast.Attribute)
                        and deco.func.attr == "custom_route" and deco.args
                        and isinstance(deco.args[0], ast.Constant)):
                    for method in _methods(deco):
                        routes[(str(deco.args[0].value), method)] = node.name
    return routes


def test_every_legacy_route_is_an_alias_of_a_current_hook_route() -> None:
    from mcp_server.server import LEGACY_HOOK_ROUTES  # noqa: PLC0415

    routes = _decorated_routes()
    assert LEGACY_HOOK_ROUTES, "nothing declared: this file then holds nothing and should go with it"
    for legacy, current in LEGACY_HOOK_ROUTES.items():
        served = {method: handler for (path, method), handler in routes.items() if path == legacy}
        assert served, f"{legacy} is declared but not served"
        for method, handler in served.items():
            assert handler == routes.get((current, method)), (
                f"{method} {legacy} must be served by the handler of {method} {current}, not by a copy that drifts")


def test_no_hook_of_this_tree_calls_a_legacy_route() -> None:
    """The alias exists for hooks already on machines; a hook of this tree calling it would make the
    alias permanent without anyone deciding so."""
    from mcp_server.server import LEGACY_HOOK_ROUTES  # noqa: PLC0415

    callers = {
        legacy: sorted(p.name for p in HOOKS.rglob("*.sh")
                       if re.search(re.escape(legacy) + r"\b", p.read_text(encoding="utf-8")))
        for legacy in LEGACY_HOOK_ROUTES
    }
    assert not any(callers.values()), callers
