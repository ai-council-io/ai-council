"""Who is calling is read from the request, never from telemetry and never from an argument.

Two structural gates beside the behavioural one in
`test_a_resumed_session_still_finds_its_own_branch.py`, each closing a door the defect could
come back through:

* **Telemetry's session id stays inside telemetry.** The boundary detector renames a session
  after a pause (`<id>-resumed-N`) so that `agent_session` rows follow real pauses. That name
  exists nowhere outside the telemetry tables; a tool that reads it and asks the gateway about
  it asks about a session no hook has ever reported. Production 2026-09-17: 18 of 32 calls
  under such names were refused a knowledge write, 0 of 49 under the real id.
* **No tool takes the caller's identity as an argument.** A caller that states its session or
  its tree is the `branch=` argument again, one level up: a recollection presented as a
  measurement, and no edit moves the branch anchor it leads to.

Both populations are derived — the modules by walking the package, the tools from the live
registry in a subprocess — so a module or a tool added later is judged without anyone
remembering this file.
"""

from __future__ import annotations

import ast
import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest

_REPO = Path(__file__).resolve().parents[3]
_PACKAGE = _REPO / "services" / "mcp-server" / "src" / "mcp_server"
_TELEMETRY = _PACKAGE / "telemetry"

#: Every name through which the TELEMETRY view of the session can be reached. The override
#: holds the renamed id; the extractor adds the legacy transport session, which no hook ever
#: reports a branch under either.
_TELEMETRY_SESSION_NAMES = frozenset({
    "_SESSION_OVERRIDE",
    "current_session_id",
    "telemetry_session_id",
    "extract_session_id",
})

#: A parameter through which a caller would STATE who it is.
_IDENTITY_PARAMETER = re.compile(r"(^|_)(session|tree)(_id)?$")


def _telemetry_session_references(source: str) -> list[str]:
    """Where *source* reaches for telemetry's session id: imports, names and attributes."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            found += [
                f"line {node.lineno}: imports {alias.name}"
                for alias in node.names if alias.name in _TELEMETRY_SESSION_NAMES
            ]
        elif isinstance(node, ast.Name) and node.id in _TELEMETRY_SESSION_NAMES:
            found.append(f"line {node.lineno}: reads {node.id}")
        elif isinstance(node, ast.Attribute) and node.attr in _TELEMETRY_SESSION_NAMES:
            found.append(f"line {node.lineno}: reads .{node.attr}")
    return found


def _modules_outside_telemetry() -> list[Path]:
    return sorted(
        path for path in _PACKAGE.rglob("*.py")
        if _TELEMETRY not in path.parents and "__pycache__" not in path.parts
    )


class TestTheScannerCanSeeWhatItLooksFor:
    """A scanner nobody has seen catch anything proves nothing by staying quiet."""

    @pytest.mark.parametrize("decoy", [
        "from mcp_server.telemetry.wrap import current_session_id\n",
        "from mcp_server.telemetry.wrap import _SESSION_OVERRIDE as sid\n",
        "import mcp_server.telemetry.wrap as w\nw._SESSION_OVERRIDE.get()\n",
        "def f(provider, request):\n    return provider.extract_session_id(request)\n",
    ])
    def test_each_route_to_the_telemetry_session_is_caught(self, decoy: str) -> None:
        assert _telemetry_session_references(decoy), decoy

    def test_reading_the_caller_is_not_caught(self) -> None:
        """Control: the sanctioned reader must not trip the gate built to protect it."""
        sanctioned = (
            "from mcp_server.caller import caller_identity\n"
            "def f():\n    return caller_identity().session_id\n"
        )
        assert _telemetry_session_references(sanctioned) == []

    def test_the_population_is_not_empty(self) -> None:
        modules = _modules_outside_telemetry()
        assert len(modules) >= 20, f"the walk found only {len(modules)} modules"
        assert _PACKAGE / "tools" / "knowledge_tool.py" in modules


def test_nothing_outside_telemetry_reads_telemetry_s_session() -> None:
    offenders: dict[str, list[str]] = {}
    for path in _modules_outside_telemetry():
        try:
            refs = _telemetry_session_references(path.read_text(encoding="utf-8"))
        except SyntaxError as exc:
            # Not a skip: a module this gate cannot read is a module it cannot vouch for.
            pytest.fail(f"{path.relative_to(_REPO)} does not parse, so it was not checked: {exc}")
        if refs:
            offenders[str(path.relative_to(_REPO))] = refs
    assert offenders == {}, (
        "these modules read the TELEMETRY session id, which the boundary detector renames to "
        "`<id>-resumed-N` after a pause — a name no hook reports a branch under. Read the "
        f"caller with `mcp_server.caller.caller_identity()` instead: {offenders}"
    )


def _load_generator() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "gen_skill_sections", _REPO / "scripts" / "gen_skill_sections.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve string annotations through it
    spec.loader.exec_module(module)
    return module


def test_no_tool_lets_a_caller_state_its_session_or_tree() -> None:
    registry = _load_generator().load_registry()
    assert len(registry.tools) >= 40, "the registry walk collapsed; its verdict means nothing"
    offenders = {
        tool.name: [p for p in tool.params if _IDENTITY_PARAMETER.search(p)]
        for tool in registry.tools
        if any(_IDENTITY_PARAMETER.search(p) for p in tool.params)
    }
    assert offenders == {}, (
        f"{offenders} accept the caller's session or tree as an argument. Both are read from "
        "the request headers the session bridge sets; a stated one is a recollection, and the "
        "branch anchor it would lead to is not moved by any later edit."
    )


def test_the_parameter_pattern_catches_the_shapes_it_is_for() -> None:
    """Control for the registry gate: the pattern must match what it forbids and nothing else."""
    for forbidden in ("session_id", "session", "tree", "tree_id", "spawner_session_id", "session_tree"):
        assert _IDENTITY_PARAMETER.search(forbidden), forbidden
    for allowed in ("project", "repo_id", "all_branches", "sessions_limit", "subtree_depth"):
        assert not _IDENTITY_PARAMETER.search(allowed), allowed
