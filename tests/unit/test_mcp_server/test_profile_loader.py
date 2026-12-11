"""Tests for MCP server profile loader.

TDD: Verify that profile application removes/keeps the correct tools
from FastMCP ToolManager.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from mcp_server.profile import apply_profile, get_active_profile

# ---------------------------------------------------------------------------
# Fake ToolManager for testing
# ---------------------------------------------------------------------------


@dataclass
class _FakeTool:
    name: str
    fn: Any = None


class _FakeToolManager:
    def __init__(self, tool_names: list[str]) -> None:
        self._tools: dict[str, _FakeTool] = {n: _FakeTool(name=n) for n in tool_names}

    def remove_tool(self, name: str) -> None:
        self._tools.pop(name, None)

    def list_tools(self) -> list[_FakeTool]:
        return list(self._tools.values())


def _make_mcp(tool_names: list[str]) -> MagicMock:
    """Create a mock FastMCP instance with the given tool names."""
    mcp = MagicMock()
    tm = _FakeToolManager(tool_names)
    mcp._tool_manager = tm
    return mcp


# All 30 real tool names
_ALL_TOOLS = [
    "list_projects", "get_project_overview",
    "explore_entity", "get_dependency_graph", "find_usages",
    "search_code", "grep_code", "ask_question",
    "start_analysis", "get_analysis_progress",
    "create_convention", "list_conventions", "delete_convention",
    "store_knowledge", "batch_store_knowledge", "update_knowledge",
    "delete_knowledge", "get_knowledge", "list_knowledge",
    "merge_knowledge",
    "get_quality_dashboard", "get_architecture_overview",
    "get_technology_stack", "get_stack_guidance",
    "brief_me_on", "check_conventions_before_editing", "find_similar_implementations",
    "think_about_whether_you_are_done",
]


# ---------------------------------------------------------------------------
# get_active_profile
# ---------------------------------------------------------------------------


class TestGetActiveProfile:
    def test_default_is_dev(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            assert get_active_profile() == "dev"

    def test_reads_env_var(self) -> None:
        with patch.dict("os.environ", {"AI_COUNCIL_MCP_TOOL_PROFILE": "minimal"}):
            assert get_active_profile() == "minimal"

    def test_strips_whitespace(self) -> None:
        with patch.dict("os.environ", {"AI_COUNCIL_MCP_TOOL_PROFILE": "  review  "}):
            assert get_active_profile() == "review"


# ---------------------------------------------------------------------------
# apply_profile
# ---------------------------------------------------------------------------


class TestApplyProfile:
    def test_all_profile_keeps_everything(self) -> None:
        mcp = _make_mcp(_ALL_TOOLS)
        kept, removed = apply_profile(mcp, "all")
        assert len(removed) == 0
        assert kept == set(_ALL_TOOLS)

    def test_minimal_removes_write_and_reflection_and_ops(self) -> None:
        mcp = _make_mcp(_ALL_TOOLS)
        kept, removed = apply_profile(mcp, "minimal")
        # Write-only tools should be removed
        assert "store_knowledge" in removed
        assert "create_convention" in removed
        # The HookDelivered checkpoint removed
        assert "think_about_whether_you_are_done" in removed
        # Ops-only removed
        assert "start_analysis" in removed
        # ReadOnly kept
        assert "list_projects" in kept
        assert "explore_entity" in kept
        # Optional excluded
        assert "ask_question" in removed

    def test_dev_removes_ops_only(self) -> None:
        mcp = _make_mcp(_ALL_TOOLS)
        kept, removed = apply_profile(mcp, "dev")
        # Ops-only should be removed
        assert "start_analysis" in removed
        # Write kept
        assert "store_knowledge" in kept
        # The HookDelivered checkpoint removed: the Stop hook does its job
        assert "think_about_whether_you_are_done" in removed
        # ReadOnly kept
        assert "list_projects" in kept

    def test_review_removes_write(self) -> None:
        mcp = _make_mcp(_ALL_TOOLS)
        kept, removed = apply_profile(mcp, "review")
        # Write removed
        assert "store_knowledge" in removed
        assert "create_convention" in removed
        # The HookDelivered checkpoint removed: the Stop hook does its job
        assert "think_about_whether_you_are_done" in removed
        # ReadOnly kept
        assert "list_projects" in kept

    def test_ops_includes_ops_tools(self) -> None:
        mcp = _make_mcp(_ALL_TOOLS)
        kept, removed = apply_profile(mcp, "ops")
        assert "start_analysis" in kept
        assert "get_analysis_progress" in kept

    def test_unknown_profile_raises(self) -> None:
        mcp = _make_mcp(_ALL_TOOLS)
        with pytest.raises(KeyError, match="unknown profile"):
            apply_profile(mcp, "nonexistent")

    def test_tool_manager_remove_called(self) -> None:
        """Verify that remove_tool is actually called on the ToolManager."""
        mcp = _make_mcp(_ALL_TOOLS)
        _, removed = apply_profile(mcp, "minimal")
        # After apply, the remaining tools should match kept
        remaining = set(mcp._tool_manager._tools.keys())
        for name in removed:
            assert name not in remaining

    def test_unregistered_tools_are_kept(self) -> None:
        """Tools in ToolManager but not in YAML should be kept (not removed)."""
        tools = _ALL_TOOLS + ["unknown_custom_tool"]
        mcp = _make_mcp(tools)
        kept, removed = apply_profile(mcp, "minimal")
        # Unknown tools not in YAML are kept (conservative — don't remove what we don't know)
        assert "unknown_custom_tool" in kept

    def test_returns_correct_counts(self) -> None:
        mcp = _make_mcp(_ALL_TOOLS)
        kept, removed = apply_profile(mcp, "all")
        assert len(kept) + len(removed) == len(_ALL_TOOLS)
