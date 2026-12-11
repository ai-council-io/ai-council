"""Tests for the classifiers that decide what the live mentor is fed."""
from __future__ import annotations

import pytest
from council_agent.tool_classification import is_file_write_tool, is_subagent_tool


@pytest.mark.parametrize(
    "tool_name", ["Write", "Edit", "MultiEdit", "NotebookEdit"],
)
def test_file_write_tools(tool_name: str) -> None:
    assert is_file_write_tool(tool_name) is True


@pytest.mark.parametrize(
    "tool_name",
    [
        "Bash",                                   # NOT fed (read-only churn)
        "Read", "Grep", "Glob", "LS",             # reads
        "Task", "Agent", "TodoWrite", "AskUserQuestion",  # meta
        "ExitPlanMode",                           # decision (triage handles it)
        "ToolSearch", "WebFetch", "WebSearch",
        "mcp__ai-council__list_knowledge",        # MCP
        "",                                       # empty
    ],
)
def test_non_file_write_tools(tool_name: str) -> None:
    assert is_file_write_tool(tool_name) is False


@pytest.mark.parametrize("tool_name", ["Agent", "Task"])
def test_subagent_tools(tool_name: str) -> None:
    """Delegation is forbidden by the solo-execution MUST, so it must be fed —
    a planning turn spawns agents and writes nothing, and a write-only feed
    would never look (observed live 2026-07-27)."""
    assert is_subagent_tool(tool_name) is True


@pytest.mark.parametrize(
    "tool_name",
    [
        "Write", "Edit",                          # writes, a different predicate
        "Bash", "Read", "Grep",                   # not decisions
        "TaskOutput", "TaskCreate", "TaskUpdate",  # task LIST tools, not spawns
        "agent", "AGENT", "Agentic", "SubAgent",  # exact match only
        "mcp__ai-council__list_knowledge",
        "",
    ],
)
def test_non_subagent_tools(tool_name: str) -> None:
    assert is_subagent_tool(tool_name) is False


def test_the_two_predicates_are_disjoint() -> None:
    """They feed the same evaluator but mean different things in the trajectory
    ([write] vs [subagent]); an overlap would double-record one call."""
    for tool in ("Write", "Edit", "MultiEdit", "NotebookEdit", "Agent", "Task"):
        assert is_file_write_tool(tool) != is_subagent_tool(tool), tool
