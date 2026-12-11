"""Tests for find_path domain logic (shortest path between two entities)."""

from __future__ import annotations

from typing import Any

from graph_service.domain.paths import find_path

_PID = "proj-1"


class _FakeRepo:
    """Resolves FQNs by exact match; returns a canned shortestPath row."""

    def __init__(self, path_row: dict[str, Any] | None, known: set[str] | None = None) -> None:
        self._path_row = path_row
        self._known = known
        self.cyphers: list[str] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.cyphers.append(cypher)
        if "RETURN n.fqn AS fqn LIMIT 1" in cypher:  # resolve_fqn exact match
            fqn = params.get("fqn", "")
            if self._known is not None and fqn not in self._known:
                return []
            return [{"fqn": fqn}]
        if "shortestPath" in cypher:
            return [self._path_row] if self._path_row else []
        return []


_PATH_ROW = {
    "nodes": [
        {"fqn": f"{_PID}::a", "name": "A", "labels": ["Class", "Entity"]},
        {"fqn": f"{_PID}::mid", "name": "Mid", "labels": ["Function", "Entity"]},
        {"fqn": f"{_PID}::b", "name": "B", "labels": ["Class", "Entity"]},
    ],
    "edges": [
        {"type": "CALLS", "source": f"{_PID}::a", "target": f"{_PID}::mid",
         "provenance": "INFERRED", "confidence": 0.6},
        {"type": "DEPENDS_ON", "source": f"{_PID}::mid", "target": f"{_PID}::b",
         "provenance": "EXTRACTED", "confidence": None},
    ],
    "length": 2,
}


async def test_found_path_returns_ordered_chain() -> None:
    repo = _FakeRepo(_PATH_ROW)
    result = await find_path(repo, _PID, "a", "b")
    assert result["found"] is True
    assert result["length"] == 2
    assert [n["name"] for n in result["nodes"]] == ["A", "Mid", "B"]
    # marker labels stripped → meaningful node type surfaces
    assert result["nodes"][0]["type"] == "Class"
    assert [e["type"] for e in result["edges"]] == ["CALLS", "DEPENDS_ON"]
    assert result["edges"][1]["provenance"] == "EXTRACTED"


async def test_no_path_found() -> None:
    repo = _FakeRepo(None)
    result = await find_path(repo, _PID, "a", "zzz")
    assert result["found"] is False
    assert "reason" in result


async def test_unstamped_edge_defaults_to_inferred() -> None:
    row = {
        "nodes": [
            {"fqn": f"{_PID}::a", "name": "A", "labels": ["Class"]},
            {"fqn": f"{_PID}::b", "name": "B", "labels": ["Class"]},
        ],
        "edges": [{"type": "IMPORTS", "source": f"{_PID}::a", "target": f"{_PID}::b",
                   "provenance": None, "confidence": None}],
        "length": 1,
    }
    result = await find_path(_FakeRepo(row), _PID, "a", "b")
    assert result["edges"][0]["provenance"] == "INFERRED"


async def test_depth_clamped_and_rels_whitelisted() -> None:
    repo = _FakeRepo(_PATH_ROW)
    await find_path(repo, _PID, "a", "b", rels=["CALLS", "DROP_TABLE"], max_depth=999)
    path_cypher = next(c for c in repo.cyphers if "shortestPath" in c)
    assert "*..15" in path_cypher          # depth clamped to ceiling
    assert "DROP_TABLE" not in path_cypher  # non-whitelisted rel dropped
    assert "CALLS" in path_cypher


async def test_all_rels_dropped_falls_back_to_defaults() -> None:
    repo = _FakeRepo(_PATH_ROW)
    await find_path(repo, _PID, "a", "b", rels=["BOGUS"])
    path_cypher = next(c for c in repo.cyphers if "shortestPath" in c)
    assert "DEPENDS_ON" in path_cypher  # default set used when all rels invalid
