"""Tests for list_conventions pagination/filters (M12).

Full convention texts are the red line — pagination bounds the RESPONSE,
never truncates a description.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from mcp_server.tools.conventions_tool import list_conventions


def _data(n: int) -> dict:
    return {
        "conventions": [
            {
                "fqn": f"conv::c{i}",
                "name": f"rule-{i}" if i % 2 else f"gateway-rule-{i}",
                "severity": "must" if i < 3 else "should",
                "description": f"full text {i} " + "x" * 200,
                "bound_count": i,
                "enabled": True,
            }
            for i in range(n)
        ],
        "total": n,
        "total_bindings": 10,
    }


def _patched(n: int):  # noqa: ANN202
    client = AsyncMock()
    client.get_conventions = AsyncMock(return_value=_data(n))
    return (
        patch("mcp_server.tools.conventions_tool.resolve_project", new=AsyncMock(return_value="pid")),
        patch("mcp_server.tools.conventions_tool.get_client", return_value=client),
    )


@pytest.mark.asyncio
async def test_default_limit_and_hint() -> None:
    p1, p2 = _patched(30)
    with p1, p2:
        out = await list_conventions(project="p")
    assert 'total="30"' in out
    assert 'shown="20"' in out
    assert "next page: offset=20" in out
    # full texts preserved for shown items
    assert "full text 0" in out


@pytest.mark.asyncio
async def test_offset_pages() -> None:
    p1, p2 = _patched(30)
    with p1, p2:
        out = await list_conventions(project="p", offset=20)
    assert 'shown="10"' in out
    assert "next page" not in out


@pytest.mark.asyncio
async def test_severity_and_name_filters() -> None:
    p1, p2 = _patched(10)
    with p1, p2:
        out = await list_conventions(project="p", severity="must")
    assert 'total="3"' in out
    with p1, p2:
        out = await list_conventions(project="p", name_match="gateway")
    assert 'severity="must"' in out or 'severity="should"' in out
    assert "rule-1</name>" not in out


@pytest.mark.asyncio
async def test_size_budget_ends_the_page_before_the_limit() -> None:
    """A count limit cannot bound full convention texts: measured 2026-07-27 the
    default limit=20 over this project's MUST rules rendered ~71 KB and overflowed
    the tool-result cap. The page now ends on SIZE, and the hint says so plus where
    to resume — using ``limit`` for the next offset would skip what was held back.
    """
    big = {
        "conventions": [
            {
                "fqn": f"conv::c{i}",
                "name": f"rule-{i}",
                "severity": "must",
                "description": "y" * 9_000,
                "bound_count": 0,
                "enabled": True,
            }
            for i in range(20)
        ],
        "total": 20,
        "total_bindings": 0,
    }
    client = AsyncMock()
    client.get_conventions = AsyncMock(return_value=big)
    with (
        patch("mcp_server.tools.conventions_tool.resolve_project", new=AsyncMock(return_value="pid")),
        patch("mcp_server.tools.conventions_tool.get_client", return_value=client),
    ):
        out = await list_conventions(project="p")
    shown = out.count("<description>")
    assert 0 < shown < 20, "the size budget must cut the page short of limit=20"
    assert len(out) < 40_000, "the response must fit a tool result"
    assert "page ended on: response size budget" in out
    assert f"offset={shown}" in out
    # No body was clipped — every emitted description is the full 9k.
    assert out.count("y" * 9_000) == shown


@pytest.mark.asyncio
async def test_one_oversized_convention_is_still_returned_whole() -> None:
    """Truncating it is exactly what the never-truncate MUST forbids, and returning
    an empty page would hide the rule."""
    huge = {
        "conventions": [{
            "fqn": "conv::big",
            "name": "enormous-rule",
            "severity": "must",
            "description": "z" * 60_000,
            "bound_count": 1,
            "enabled": True,
        }],
        "total": 1,
        "total_bindings": 1,
    }
    client = AsyncMock()
    client.get_conventions = AsyncMock(return_value=huge)
    with (
        patch("mcp_server.tools.conventions_tool.resolve_project", new=AsyncMock(return_value="pid")),
        patch("mcp_server.tools.conventions_tool.get_client", return_value=client),
    ):
        out = await list_conventions(project="p")
    assert "z" * 60_000 in out
