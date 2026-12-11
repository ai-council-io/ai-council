"""A tool module imported after the profile was applied cannot slip past it.

`apply_profile` is a one-shot sweep over whatever happened to be registered at the moment
`server.py` reached that line. But registration IS an import side effect — every tool module
decorates with `@mcp.tool()` at module scope — so a module imported later re-registers its whole
file with nobody left to filter it. Silently: the tool simply exists, and the profile that
excluded it reports the count it had at startup.

Measured 2026-08-25 in `tests/unit/test_mcp_server/test_reflection_tools.py`: one
`from mcp_server.tools.reflection import think_about_collected_context` put both HookDelivered
checkpoints back into a `dev` server that had just removed them. The file failed when run whole
and passed when the single test ran alone — which reads as a flaky test and was a real hole in
the profile.

The excluded name is derived from the profile registry, never typed in. A test that names its
subject cannot see the subject nobody added to it, and the profiles are exactly the kind of list
this project refuses to keep by hand in two places.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from ai_council_shared.tools.profiles import load_profiles
from mcp_server.profile import apply_profile


class _FakeToolManager:
    """Only what `apply_profile` and FastMCP's decorator path actually touch."""

    def __init__(self, names: list[str]) -> None:
        self._tools: dict[str, Any] = {n: SimpleNamespace(name=n) for n in names}

    def add_tool(self, tool: Any) -> Any:  # noqa: ANN401
        self._tools[tool.name] = tool
        return tool

    def remove_tool(self, name: str) -> None:
        self._tools.pop(name, None)


def _excluded_and_allowed(profile: str) -> tuple[str, str]:
    registry = load_profiles()
    allowed = registry.resolve_tools_for_profile(profile)
    known = set(registry.tool_markers)
    excluded = sorted(known - allowed)
    kept = sorted(known & allowed)
    if not excluded or not kept:
        pytest.skip(f"profile {profile!r} does not both keep and exclude tools")
    return excluded[0], kept[0]


def test_a_tool_registered_after_the_sweep_is_removed_again() -> None:
    """The defect: an import that lands one line too late owns the registry."""
    excluded, _ = _excluded_and_allowed("minimal")
    manager = _FakeToolManager([excluded])
    # `apply_profile` touches exactly one attribute of what it is given, and a real
    # FastMCP instance would drag in the whole tool registry these checks exist to
    # control. The cast says the narrowing is deliberate rather than an oversight.
    mcp = cast("Any", SimpleNamespace(_tool_manager=manager))

    apply_profile(mcp, "minimal")
    assert excluded not in manager._tools, "the one-shot sweep itself is broken"

    manager.add_tool(SimpleNamespace(name=excluded))

    assert excluded not in manager._tools, (
        f"{excluded} was re-registered after the profile was applied and stayed"
    )


def test_a_tool_the_profile_allows_still_registers_late() -> None:
    """The guardrail. `switch_mode` is imported AFTER the sweep on purpose — it has to be
    wrapped for telemetry on its own — so sealing the registry outright would take out the one
    late registration the startup sequence depends on."""
    _, allowed = _excluded_and_allowed("minimal")
    manager = _FakeToolManager([])
    # `apply_profile` touches exactly one attribute of what it is given, and a real
    # FastMCP instance would drag in the whole tool registry these checks exist to
    # control. The cast says the narrowing is deliberate rather than an oversight.
    mcp = cast("Any", SimpleNamespace(_tool_manager=manager))

    apply_profile(mcp, "minimal")
    manager.add_tool(SimpleNamespace(name=allowed))

    assert allowed in manager._tools, f"{allowed} is in the profile and was dropped anyway"


def test_a_name_the_profiles_do_not_know_is_left_alone() -> None:
    """`apply_profile` keeps unknown tools on purpose — removing what no profile describes
    would make every new tool disappear until someone edited the YAML. The seal inherits that
    rule rather than inventing a stricter one."""
    manager = _FakeToolManager([])
    # `apply_profile` touches exactly one attribute of what it is given, and a real
    # FastMCP instance would drag in the whole tool registry these checks exist to
    # control. The cast says the narrowing is deliberate rather than an oversight.
    mcp = cast("Any", SimpleNamespace(_tool_manager=manager))

    apply_profile(mcp, "minimal")
    manager.add_tool(SimpleNamespace(name="a_tool_no_profile_has_heard_of"))

    assert "a_tool_no_profile_has_heard_of" in manager._tools


def test_sealing_twice_does_not_stack_wrappers() -> None:
    """`apply_profile` runs once per process today, and that is not a property to rely on:
    a wrapper that wraps itself grows a new layer per call and each layer re-does the work."""
    excluded, allowed = _excluded_and_allowed("minimal")
    manager = _FakeToolManager([])
    # `apply_profile` touches exactly one attribute of what it is given, and a real
    # FastMCP instance would drag in the whole tool registry these checks exist to
    # control. The cast says the narrowing is deliberate rather than an oversight.
    mcp = cast("Any", SimpleNamespace(_tool_manager=manager))

    apply_profile(mcp, "minimal")
    first = manager.add_tool
    apply_profile(mcp, "minimal")

    assert manager.add_tool is first, "the seal wrapped an already-sealed add_tool"
    manager.add_tool(SimpleNamespace(name=allowed))
    manager.add_tool(SimpleNamespace(name=excluded))
    assert allowed in manager._tools
    assert excluded not in manager._tools
