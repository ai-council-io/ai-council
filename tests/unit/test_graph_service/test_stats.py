"""Unit tests for graph stats domain (total_loc + major_smells additions)."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from graph_service.domain.stats import MAJOR_SMELLS_CYPHER, get_stats


def test_major_smells_cypher_unifies_sources_and_includes_critical() -> None:
    """Dashboard "issues that matter" span native + external, criticals included
    (source-first, ADR-040). Native L8 never emits critical, so on a native-only
    project this reduces to the old high/medium ArchSmell count (optionality)."""
    cypher = MAJOR_SMELLS_CYPHER
    assert "n:ArchSmell OR n:Finding" in cypher
    assert "'critical'" in cypher and "'high'" in cypher and "'medium'" in cypher
    assert "'low'" not in cypher  # low stays excluded as noise


def _mock_repo(node_rows: list, edge_rows: list, loc_rows: list, smell_rows: list) -> AsyncMock:
    """Build a Neo4jRepository mock that returns rows in call order.

    The implementation calls ``repo.query`` four times: nodes, edges,
    loc, smells — in that order. We feed the matching list per call
    rather than dispatching on cypher text, which would couple the
    test to query phrasing.
    """
    repo = AsyncMock()
    repo.query = AsyncMock(side_effect=[node_rows, edge_rows, loc_rows, smell_rows])
    return repo


@pytest.mark.asyncio
async def test_get_stats_returns_total_loc_field() -> None:
    repo = _mock_repo(
        node_rows=[{"label": "Class", "cnt": 10}],
        edge_rows=[{"edge_type": "DEPENDS_ON", "cnt": 5}],
        loc_rows=[{"total_loc": 12345}],
        smell_rows=[{"major_smells": 0}],
    )
    out = await get_stats(repo, "p1")
    assert out["total_loc"] == 12345


@pytest.mark.asyncio
async def test_get_stats_returns_major_smells_field() -> None:
    repo = _mock_repo(
        node_rows=[],
        edge_rows=[],
        loc_rows=[{"total_loc": 0}],
        smell_rows=[{"major_smells": 7}],
    )
    out = await get_stats(repo, "p1")
    assert out["major_smells"] == 7


@pytest.mark.asyncio
async def test_get_stats_handles_missing_loc_row() -> None:
    """Project with no analysed nodes returns 0 LOC, not KeyError."""
    repo = _mock_repo(
        node_rows=[],
        edge_rows=[],
        loc_rows=[],
        smell_rows=[],
    )
    out = await get_stats(repo, "fresh-project")
    assert out["total_loc"] == 0
    assert out["major_smells"] == 0


@pytest.mark.asyncio
async def test_get_stats_preserves_existing_node_edge_aggregates() -> None:
    """The new fields don't displace the legacy contract used by Code Browser."""
    repo = _mock_repo(
        node_rows=[
            {"label": "Class", "cnt": 12},
            {"label": "Function", "cnt": 30},
        ],
        edge_rows=[{"edge_type": "CALLS", "cnt": 100}],
        loc_rows=[{"total_loc": 5000}],
        smell_rows=[{"major_smells": 2}],
    )
    out = await get_stats(repo, "p1")
    assert out["total_nodes"] == 42
    assert out["total_edges"] == 100
    assert out["nodes_by_type"] == {"Class": 12, "Function": 30}
    assert out["edges_by_type"] == {"CALLS": 100}
    assert out["total_loc"] == 5000
    assert out["major_smells"] == 2


@pytest.mark.asyncio
async def test_get_stats_coerces_neo4j_int_strings() -> None:
    """Neo4j returns Int64; the domain should coerce defensively."""
    repo = _mock_repo(
        node_rows=[],
        edge_rows=[],
        loc_rows=[{"total_loc": "9999"}],   # string from a buggy writer
        smell_rows=[{"major_smells": "3"}],
    )
    out = await get_stats(repo, "p1")
    assert out["total_loc"] == 9999
    assert out["major_smells"] == 3
