"""A tool marked HookDelivered has its template rendered by mcp-server code outside the tool.

WHAT THIS DOES NOT DO, first. It looks, in the source of `mcp_server` outside the
`mcp_server.tools` package, for a `<factory>.render("<tool name>", ...)` call for every tool
that `mcp_tool_profiles.yml` marks `HookDelivered`. It does not follow that call to an HTTP
route, and it does not prove that a hook calls the route: nothing declares which hook delivers
which template, so the gate holds the one link it can derive from the source. A road that
exists and that no hook calls passes.

Why it exists: `HookDelivered` takes a tool out of every working profile on the promise that a
deterministic hook does its job instead. `think_about_collected_context` carried the marker with
no hook and no route behind it, so on the shipped `dev` profile nobody received its template at
all — the tool was hidden and nothing else rendered it
(knowledge/note/53e9deead0f9491692d67d0fdf12149e).
"""
from __future__ import annotations

import ast
from pathlib import Path

import mcp_server
from ai_council_shared._resources import resource_path
from ai_council_shared.tools.profiles import ToolMarker, load_profiles

# The package as IMPORTED, not a path computed from this file: a copy put first on the path is
# then what gets read.
_PACKAGE = Path(mcp_server.__file__).resolve().parent
_TOOLS = _PACKAGE / "tools"

#: The one HookDelivered tool whose road is known before the run: the Stop hook's checklist,
#: rendered by `reflection_core.render_completion_check` for `/mcp/hooks/completion-check`.
_KNOWN_ROAD = "think_about_whether_you_are_done"


def _hook_delivered_tools() -> set[str]:
    registry = load_profiles(resource_path("mcp_tool_profiles.yml"))
    return {
        name
        for name, markers in registry.tool_markers.items()
        if ToolMarker.HookDelivered in markers
    }


def _rendered_outside_the_tools() -> dict[str, list[str]]:
    """Template name → the places outside `mcp_server.tools` that render it by a literal name."""
    rendered: dict[str, list[str]] = {}
    for path in sorted(_PACKAGE.rglob("*.py")):
        if path.parent == _TOOLS or _TOOLS in path.parents:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "render"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                continue
            place = f"{path.relative_to(_PACKAGE)}:{node.lineno}"
            rendered.setdefault(node.args[0].value, []).append(place)
    return rendered


def test_the_known_road_is_seen() -> None:
    """The control: the checklist IS hook-delivered, and the scan finds where it is rendered.

    Without it, an empty marker list or a scan that matches nothing would make the next test
    pass on any code.
    """
    assert _KNOWN_ROAD in _hook_delivered_tools()
    assert _KNOWN_ROAD in _rendered_outside_the_tools(), (
        "the scan no longer finds reflection_core.render_completion_check rendering the "
        "checklist — the instrument is broken, not the product"
    )


def test_every_hook_delivered_tool_is_rendered_outside_the_tool() -> None:
    rendered = _rendered_outside_the_tools()
    orphaned = sorted(name for name in _hook_delivered_tools() if name not in rendered)
    assert not orphaned, (
        f"{orphaned} are marked HookDelivered in mcp_tool_profiles.yml, so every working "
        "profile hides them, yet nothing in mcp_server outside the tools package renders their "
        "template: no hook can be delivering them. Give each a road a hook calls, or drop the "
        "marker (and the tool, if nobody calls it)."
    )
