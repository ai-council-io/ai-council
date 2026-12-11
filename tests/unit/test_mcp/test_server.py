from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _reset_active_profile():  # noqa: ANN202
    """Re-apply the active profile before each assertion.

    The FastMCP ``mcp`` is a process-wide singleton and tests run in a random
    order (pytest-randomly). Other tests import optional/ops tool modules
    (e.g. ``mcp_server.tools.export``), whose ``@mcp.tool()`` decorators
    register those tools back onto the shared instance after the dev-profile
    filter ran at server-import time — skewing the count seen here. Re-applying
    the profile makes these checks deterministic regardless of order.
    """
    from mcp_server.profile import apply_profile
    from mcp_server.server import ACTIVE_PROFILE, mcp

    apply_profile(mcp, ACTIVE_PROFILE)
    yield


def test_server_registers_tools_per_active_profile() -> None:
    """Verify that the FastMCP server registers tools according to the active profile.

    The default profile is 'dev', which excludes Ops and Beta tools.
    """
    from mcp_server.server import ACTIVE_PROFILE, mcp

    tool_names = {tool.name for tool in mcp._tool_manager._tools.values()}

    # These tools are always present regardless of profile.
    # switch_mode is registered during main() via _init_mode_manager(), so whether it sits in
    # THIS in-process registry depends on what else imported its module; nothing here relies on
    # it either way (the count test above carries the reason).
    always_present = {
        "list_projects",
        "get_project_overview",
        "explore_entity",
        "get_dependency_graph",
        "find_usages",
        "get_quality_dashboard",
        "get_architecture_overview",
        "search_code",
        "grep_code",
        "list_conventions",
        "get_knowledge",
        "list_knowledge",
        "get_technology_stack",
    }
    assert always_present.issubset(tool_names), (
        f"Missing always-present tools: {always_present - tool_names}"
    )

    # Under the 'dev' profile (default), Ops-only tools are excluded
    if ACTIVE_PROFILE == "dev":
        assert "start_analysis" not in tool_names, "Ops tool should be excluded in dev profile"
        # But Write and Reflection should be present
        assert "store_knowledge" in tool_names
        # A3: the HookDelivered completion checkpoint is excluded from dev — the
        # Stop hook guarantees its function.
        assert "think_about_whether_you_are_done" not in tool_names


def test_server_tool_count_matches_profile() -> None:
    """Verify tool count matches the active profile's expected count."""
    from mcp_server.extension import marker_registry
    from mcp_server.server import ACTIVE_PROFILE, mcp

    tool_count = len(mcp._tool_manager._tools)
    # The ceiling is what the active profile admits, read off the build's markers — `mcp_tool_profiles.yml` and
    # the extension's own, as the server reads them — rather than written here: a hand-kept number went red on
    # every new tool a profile had decided on. `switch_mode` (Meta) is in that set and registers only when its
    # module is imported, so the in-process count may be one short of it. What must not happen is a tool
    # arriving that no profile decided.
    admitted = marker_registry().resolve_tools_for_profile(ACTIVE_PROFILE)
    assert tool_count >= 20, f"Too few tools: {tool_count}"
    assert tool_count <= len(admitted), (
        f"Too many tools: {tool_count} registered, the {ACTIVE_PROFILE} profile admits {len(admitted)}: "
        f"{sorted(set(mcp._tool_manager._tools) - admitted)}"
    )
