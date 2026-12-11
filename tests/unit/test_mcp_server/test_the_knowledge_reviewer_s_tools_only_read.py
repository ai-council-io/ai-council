"""Every MCP tool the knowledge reviewer is given only reads (ADR-195, KC-2.4, R-KR-40).

What holds the reviewer to reading is the gateway: its token is refused every method but GET/HEAD/
OPTIONS outside `READ_ONLY_POST_PATHS` (`api_gateway.middleware.auth`). A tool in the reviewer's list
that reached the gateway any other way would be a tool the reviewer is SHOWN and always refused —
a search that fails every time, filed as a tool defect on every run. So the list is held to two
facts derived from source, not from a list typed here:

- each tool is marked ``ReadOnly`` in ``mcp_tool_profiles.yml``;
- each gateway call it makes — read off the tool function and every helper it calls, transitively,
  inside ``mcp_server`` — is a GET, or a POST to a path the gateway declares as reading.

The positive control is a writing tool: `store_knowledge` must come out writing, or the derivation
is reading nothing and every assertion above it is empty.
"""

from __future__ import annotations

import ast
from functools import cache
from pathlib import Path

import pytest
import yaml
from ai_council_shared.knowledge_review import KNOWLEDGE_REVIEW_MCP_TOOLS
from api_gateway.middleware.auth import READ_ONLY_POST_PATHS

pytestmark = pytest.mark.requirement("R-KR-40")

REPO = Path(__file__).resolve().parents[3]
MCP_SRC = REPO / "services" / "mcp-server" / "src" / "mcp_server"
PROFILES = REPO / "packages" / "shared" / "src" / "ai_council_shared" / "resources" / "mcp_tool_profiles.yml"


@cache
def _gateway_calls() -> dict[str, list[tuple[str, str | None]]]:
    """Each gateway-client method → its ``(verb, constant path or None)`` calls of ``_request``."""
    tree = ast.parse((MCP_SRC / "gateway_client.py").read_text())
    methods: dict[str, list[tuple[str, str | None]]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        for method in node.body:
            if not isinstance(method, ast.AsyncFunctionDef | ast.FunctionDef):
                continue
            calls = []
            for call in ast.walk(method):
                if (
                    isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and call.func.attr == "_request" and len(call.args) >= 2
                    and isinstance(call.args[0], ast.Constant)
                ):
                    path = call.args[1]
                    calls.append((
                        str(call.args[0].value),
                        str(path.value) if isinstance(path, ast.Constant) else None,
                    ))
            if calls:
                methods[method.name] = calls
    return methods


@cache
def _functions() -> dict[str, ast.AST]:
    """Every module-level function of ``mcp_server``, by bare name (a name defined twice keeps
    both bodies' reach — the walk below unions them, which can only over-report)."""
    found: dict[str, list[ast.stmt]] = {}
    for path in MCP_SRC.rglob("*.py"):
        for node in ast.parse(path.read_text()).body:
            if isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef):
                found.setdefault(node.name, []).append(node)
    return {name: ast.Module(body=list(bodies), type_ignores=[]) for name, bodies in found.items()}


def _reached_gateway_methods(tool: str) -> set[str]:
    """The gateway-client methods a tool's function and its helpers call, transitively."""
    gateway = _gateway_calls()
    functions = _functions()
    seen: set[str] = set()
    reached: set[str] = set()
    pending = [tool]
    while pending:
        name = pending.pop()
        if name in seen or name not in functions:
            continue
        seen.add(name)
        for call in ast.walk(functions[name]):
            if not isinstance(call, ast.Call):
                continue
            if isinstance(call.func, ast.Attribute) and call.func.attr in gateway:
                reached.add(call.func.attr)
            elif isinstance(call.func, ast.Name):
                pending.append(call.func.id)
    return reached


def _writes(tool: str) -> list[str]:
    """Every gateway call of the tool a read-only token would be refused."""
    refused = []
    for method in sorted(_reached_gateway_methods(tool)):
        for verb, path in _gateway_calls()[method]:
            if verb in {"GET", "HEAD", "OPTIONS"}:
                continue
            if verb == "POST" and path in READ_ONLY_POST_PATHS:
                continue
            refused.append(f"{method}: {verb} {path or '(computed path)'}")
    return refused


def test_the_derivation_sees_a_writing_tool_write() -> None:
    """The positive control: without it an empty derivation passes every test below."""
    assert _writes("store_knowledge"), "store_knowledge must come out writing"


@pytest.mark.parametrize("tool", KNOWLEDGE_REVIEW_MCP_TOOLS)
def test_the_tool_reaches_the_gateway_only_by_reading(tool: str) -> None:
    assert tool in _functions(), f"{tool} is not a function of mcp_server"
    assert _reached_gateway_methods(tool), f"{tool} reaches no gateway method — the walk read nothing"
    assert _writes(tool) == [], f"{tool} would be refused by the gateway: {_writes(tool)}"


@pytest.mark.parametrize("tool", KNOWLEDGE_REVIEW_MCP_TOOLS)
def test_the_tool_is_marked_read_only(tool: str) -> None:
    markers = (yaml.safe_load(PROFILES.read_text()).get("tools") or {}).get(tool) or []

    assert "ReadOnly" in markers, f"{tool} is not marked ReadOnly: {markers}"
