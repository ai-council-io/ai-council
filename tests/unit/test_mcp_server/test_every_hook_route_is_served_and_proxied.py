"""Every mcp-server route a hook calls is served by mcp-server and reachable through the public nginx.

A hook reaches mcp-server at `<AI_COUNCIL_MCP_URL>/hooks/<name>`: the MCP endpoint the install
registered for the bridge, so `http://localhost:8090/mcp` on the Council host and `<Council>/mcp`
everywhere else. The routes therefore live under the endpoint's path, `/mcp/hooks/<name>`, and the
ui nginx must pass that prefix to mcp-server — it passed only `= /mcp` until 2026-11-12, and the
end-of-turn checklist reached no remote install (`knowledge/note/59d1c962c03045789f2368625df40af3`).

Three populations, each derived from its own source: the routes from mcp-server's decorators, the
calls from the hook program's code, the locations from the nginx config.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SERVER = REPO / "services" / "mcp-server" / "src" / "mcp_server" / "server.py"
NGINX = REPO / "ui" / "nginx-server-common.conf"
HOOK_PREFIX = "/mcp/hooks/"

_LOCATION = re.compile(r"^\s*location\s+(?:\^~\s+|=\s+)?(/[^\s{]*)\s*\{", re.M)


def _served_routes() -> set[str]:
    tree = ast.parse(SERVER.read_text(encoding="utf-8"))
    routes: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for deco in node.decorator_list:
            if (isinstance(deco, ast.Call) and isinstance(deco.func, ast.Attribute)
                    and deco.func.attr == "custom_route" and deco.args
                    and isinstance(deco.args[0], ast.Constant)):
                routes.add(str(deco.args[0].value))
    return routes


def _proxying_locations() -> list[str]:
    """Prefixes of the nginx locations whose block passes the request to mcp-server."""
    text = NGINX.read_text(encoding="utf-8")
    prefixes = []
    for match in _LOCATION.finditer(text):
        depth, i = 0, match.end() - 1
        while i < len(text):
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            if depth == 0:
                break
            i += 1
        if "mcp-server" in text[match.end():i]:
            prefixes.append(match.group(1))
    return prefixes


def _program_calls() -> set[str]:
    """The routes under the MCP endpoint the hook program asks (HK-3): ``{endpoint}/hooks/<name>`` in its
    source, the shape `project::mcp_endpoint` builds them in."""
    return {f"{HOOK_PREFIX}{name}" for path in (REPO / "council-hooks" / "src").rglob("*.rs")
            for name in re.findall(r"\{endpoint\}/hooks/([a-z-]+)", path.read_text(encoding="utf-8"))}


def test_the_hooks_call_at_least_the_checkpoint_and_the_file_context() -> None:
    """The population is not empty by accident: the program asks the checkpoint and the file context
    (the rules route it asks through `rulebook`, with another shape)."""
    program = _program_calls()
    assert f"{HOOK_PREFIX}completion-check" in program, sorted(program)
    assert f"{HOOK_PREFIX}file-context" in program, sorted(program)


def test_every_route_a_hook_calls_is_served() -> None:
    served = _served_routes()
    missing = sorted(route for route in _program_calls() if route not in served)
    assert not missing, f"hooks call routes mcp-server does not serve: {missing}"


def test_every_hook_route_is_passed_to_mcp_server_by_the_public_nginx() -> None:
    prefixes = _proxying_locations()
    assert "/mcp" in prefixes, f"control: the MCP endpoint itself is proxied; found {prefixes}"
    routes = sorted(r for r in _served_routes() if r.startswith(HOOK_PREFIX))
    assert routes, "mcp-server serves no hook route — the gate would hold nothing"
    unreachable = [r for r in routes if not any(p != "/mcp" and r.startswith(p) for p in prefixes)]
    assert not unreachable, (
        f"routes a remote hook cannot reach through nginx: {unreachable}; proxying locations: {prefixes}"
    )


def test_no_hook_route_is_served_outside_the_endpoint_path() -> None:
    """A hook knows the MCP endpoint and nothing else; a route outside its path is unreachable. The
    one exception is an address a released hook still calls, declared as such
    (`server.LEGACY_HOOK_ROUTES`, held by test_a_hook_of_the_previous_release_still_gets_its_checkpoint.py)."""
    from mcp_server.server import LEGACY_HOOK_ROUTES  # noqa: PLC0415

    for route in _served_routes():
        assert not route.startswith("/reflection/") or route in LEGACY_HOOK_ROUTES, (
            f"{route} sits outside {HOOK_PREFIX}, where a remote hook cannot reach it"
        )


def _location_block(prefix: str) -> str:
    text = NGINX.read_text(encoding="utf-8")
    for match in _LOCATION.finditer(text):
        if match.group(1) == prefix:
            return text[match.end():text.index("\n}", match.end())]
    raise AssertionError(f"no nginx location {prefix}")


def test_the_proxy_lets_through_more_than_the_hook_routes_read() -> None:
    """A body the route would refuse with its size must reach the route: nginx's own 413 is a
    bare HTML page a hook cannot tell from an outage."""
    from mcp_server.hook_delivery.route import MAX_BODY_BYTES  # noqa: PLC0415

    found = re.search(r"client_max_body_size\s+(\d+)([km]?)\s*;", _location_block(HOOK_PREFIX))
    assert found, f"the {HOOK_PREFIX} location names no body limit, so nginx's 1 MB default decides"
    proxy = int(found.group(1)) * {"": 1, "k": 1024, "m": 1024 * 1024}[found.group(2)]
    assert proxy > MAX_BODY_BYTES, f"nginx lets {proxy} bytes through, the route reads {MAX_BODY_BYTES}"
