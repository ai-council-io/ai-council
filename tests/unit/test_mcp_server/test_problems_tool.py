"""Tests for the unified problem MCP tools (phase 5.2, ADR-040)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.mark.asyncio
async def test_list_problem_kinds_presents_sources_in_one_list() -> None:
    from mcp_server.tools.problems import list_problem_kinds

    client = MagicMock()
    client.get_problem_kinds = AsyncMock(return_value={
        "total": 2,
        "by_source": {"sonarqube": 3, "ai-council": 9},
        "kinds": [
            {"kind": "python:S2068", "source": "sonarqube", "category": "vulnerability",
             "total": 3, "by_severity": {"critical": 1, "medium": 2}},
            {"kind": "god_class", "source": "ai-council", "category": "code",
             "total": 9, "by_severity": {"high": 9}},
        ],
    })
    with (
        patch("mcp_server.tools.problems.resolve_project", new=AsyncMock(return_value="pid")),
        patch("mcp_server.tools.problems.get_client", return_value=client),
        # Every feed tool MEASURES the reader's line before asking — it may not
        # accept one (`test_no_registered_tool_accepts_a_branch_argument`). The
        # assertion below pins that the measurement REACHES the client, which is
        # the hop that disappears in silence.
        patch("mcp_server.tools.problems.read_branch",
              new=AsyncMock(return_value="feat/planted-defects")),
    ):
        result = await list_problem_kinds(project="ai-council")

    client.get_problem_kinds.assert_awaited_once_with(
        "pid", branch="feat/planted-defects",
    )
    # Native and external kinds live in ONE list; source is metadata.
    assert "python:S2068" in result
    assert "god_class" in result
    assert 'source="sonarqube"' in result
    assert 'source="ai-council"' in result
    assert "vulnerability" in result


@pytest.mark.asyncio
async def test_get_problems_of_kind_forwards_kind_and_formats_location() -> None:
    from mcp_server.tools.problems import get_problems_of_kind

    client = MagicMock()
    client.get_problems_by_kind = AsyncMock(return_value={
        "kind": "python:S2068", "total": 1,
        "problems": [{"source": "sonarqube", "severity": "critical",
                      "message": "secret here", "file_path": "a.py", "line": 18}],
    })
    with (
        patch("mcp_server.tools.problems.resolve_project", new=AsyncMock(return_value="pid")),
        patch("mcp_server.tools.problems.get_client", return_value=client),
        # Every feed tool MEASURES the reader's line before asking — it may not
        # accept one (`test_no_registered_tool_accepts_a_branch_argument`). The
        # assertion below pins that the measurement REACHES the client, which is
        # the hop that disappears in silence.
        patch("mcp_server.tools.problems.read_branch",
              new=AsyncMock(return_value="feat/planted-defects")),
    ):
        result = await get_problems_of_kind(kind="python:S2068", project="ai-council")

    client.get_problems_by_kind.assert_awaited_once_with(
        "pid", "python:S2068", branch="feat/planted-defects", page=(0, 50),
    )
    assert 'location="a.py:18"' in result
    assert "critical" in result
    assert "secret here" in result


@pytest.mark.asyncio
async def test_get_problems_of_kind_asks_for_the_page_it_was_given() -> None:
    """The page an agent names reaches the gateway: without it a kind of 2 220 could only ever be
    read from the top (defect `knowledge/note/ef2e77f19f394e2590d162fc83a31638`)."""
    from mcp_server.tools.problems import get_problems_of_kind

    client = MagicMock()
    client.get_problems_by_kind = AsyncMock(return_value={
        "kind": "python:S7503", "total": 2220, "offset": 200, "limit": 20, "problems": [],
    })
    with (
        patch("mcp_server.tools.problems.resolve_project", new=AsyncMock(return_value="pid")),
        patch("mcp_server.tools.problems.get_client", return_value=client),
        patch("mcp_server.tools.problems.read_branch", new=AsyncMock(return_value="")),
    ):
        result = await get_problems_of_kind(
            kind="python:S7503", project="ai-council", offset=200, limit=20,
        )

    client.get_problems_by_kind.assert_awaited_once_with(
        "pid", "python:S7503", branch=None, page=(200, 20),
    )
    assert 'total="2220"' in result


@pytest.mark.asyncio
async def test_get_riskiest_problems_ranks_targets_across_sources() -> None:
    from mcp_server.tools.problems import get_riskiest_problems

    client = MagicMock()
    client.get_riskiest_problems = AsyncMock(return_value={
        "total": 1, "limit": 15,
        "hotspots": [
            {"file_path": "core/common.py", "package": "pid::python_package/core",
             "blast_radius": 19, "risk_score": 540, "problem_count": 12,
             "by_severity": {"critical": 0, "high": 1, "medium": 10, "low": 1},
             "problems": [
                 {"kind": "python:S3776", "source": "sonarqube", "severity": "high",
                  "message": "too complex", "line": 162, "rule": "python:S3776"},
                 {"kind": "long_method", "source": "ai-council", "severity": "medium",
                  "message": "long", "line": 98, "rule": "long_method"},
             ]},
        ],
    })
    with (
        patch("mcp_server.tools.problems.resolve_project", new=AsyncMock(return_value="pid")),
        patch("mcp_server.tools.problems.get_client", return_value=client),
        # Every feed tool MEASURES the reader's line before asking — it may not
        # accept one (`test_no_registered_tool_accepts_a_branch_argument`). The
        # assertion below pins that the measurement REACHES the client, which is
        # the hop that disappears in silence.
        patch("mcp_server.tools.problems.read_branch",
              new=AsyncMock(return_value="feat/planted-defects")),
    ):
        result = await get_riskiest_problems(limit=15, project="ai-council")

    client.get_riskiest_problems.assert_awaited_once_with(
        "pid", 15, branch="feat/planted-defects",
    )
    # ranked target with risk/blast/problem-count, problems nested across sources
    assert 'rank="1"' in result
    assert 'risk="540"' in result
    assert 'blast="19"' in result
    assert 'problems="12"' in result
    assert 'file="core/common.py"' in result
    assert 'source="sonarqube"' in result
    assert 'source="ai-council"' in result
    assert 'location=":162"' in result
