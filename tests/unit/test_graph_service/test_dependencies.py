"""Tests for dependency-analysis domain logic (impact and its row parser) — M3.

Covers the audit defects:
- ``distance_from_main`` was read from a node property that no layer ever
  writes → always 0.0. It must be computed at read time as |A + I - 1|.
- ``get_impact`` for a class/function FQN silently returned zeros because
  those nodes carry no DEPENDS_ON edges; it must resolve to the nearest
  containing entity that participates in the dependency graph and say so —
  silent zeros are forbidden.
"""

from __future__ import annotations

from typing import Any

import pytest
from graph_service.domain.dependencies import _parse_coupling_record, get_impact

_PID = "proj-1"
_CLASS_FQN = f"{_PID}::python_class/services.mcp.src.mcp_server.gateway_client.AsyncHTTPClient"
_MODULE_FQN = f"{_PID}::python_module/services.mcp.src.mcp_server.gateway_client"


class TestDistanceFromMain:
    def test_computed_from_abstractness_and_instability_when_absent(self) -> None:
        rec = _parse_coupling_record({
            "fqn": "p::python_package/core", "name": "core",
            "afferent_coupling": 41, "efferent_coupling": 0,
            "instability": 0.0, "abstractness": 0.0,
            "distance_from_main": None,
        })
        assert rec["distance_from_main"] == 1.0  # |0 + 0 - 1|

    def test_computed_for_abstract_unstable_package(self) -> None:
        rec = _parse_coupling_record({
            "fqn": "p::php_namespace/Port", "name": "Port",
            "afferent_coupling": 2, "efferent_coupling": 1,
            "instability": 0.333, "abstractness": 1.0,
            "distance_from_main": None,
        })
        assert rec["distance_from_main"] == pytest.approx(0.333, abs=1e-3)

    def test_stored_value_passes_through(self) -> None:
        rec = _parse_coupling_record({
            "fqn": "p::python_package/x", "name": "x",
            "afferent_coupling": 1, "efferent_coupling": 1,
            "instability": 0.5, "abstractness": 0.0,
            "distance_from_main": 0.42,
        })
        assert rec["distance_from_main"] == 0.42


class _FakeRepo:
    """Dispatches repo.query by cypher content for the impact flow."""

    def __init__(self, graph: dict[str, Any]) -> None:
        self._graph = graph
        self.queries: list[str] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.queries.append(cypher)
        fqn = params.get("fqn", "")
        g = self._graph
        if "RETURN n.fqn AS fqn LIMIT 1" in cypher:  # resolve_fqn exact match
            return [{"fqn": fqn}] if fqn in g["nodes"] else []
        if "RETURN n.name AS name LIMIT 1" in cypher:
            return [{"name": g["nodes"].get(fqn, {}).get("name", "")}] if fqn in g["nodes"] else []
        rels = _rels_of(cypher)
        if "AS has_edges" in cypher:
            return [{"has_edges": rels in g["participates"].get(fqn, set())}]
        if "*1..3" in cypher:
            return [{"cnt": g["transitive"].get((fqn, rels), 0)}]
        if "})-[:" in cypher and "]->(dep)" in cypher:
            return g["forward"].get((fqn, rels), [])
        if "(dep)-[:" in cypher:
            return g["reverse"].get((fqn, rels), [])
        return []


def _rels_of(cypher: str) -> str:
    import re

    m = re.search(r"\[:([A-Z_|]+)(?:\*1\.\.3)?\]", cypher)
    return m.group(1) if m else ""


def _dep_row(fqn: str) -> dict[str, Any]:
    return {
        "fqn": fqn, "name": fqn.rsplit(".", 1)[-1], "node_type": "PythonModule",
        "afferent_coupling": 1, "efferent_coupling": 1,
        "instability": 0.5, "abstractness": 0.0, "distance_from_main": None,
    }


_FINE = "CALLS|INHERITS|USES_TYPE|IMPLEMENTS"


@pytest.fixture()
def graph() -> dict[str, Any]:
    return {
        "nodes": {
            _CLASS_FQN: {"name": "AsyncHTTPClient"},
            _MODULE_FQN: {"name": "gateway_client"},
        },
        "participates": {
            _CLASS_FQN: {_FINE},
            _MODULE_FQN: {"IMPORTS"},
        },
        "forward": {
            (_CLASS_FQN, _FINE): [_dep_row(f"{_PID}::python_class/x.Base")],
            (_MODULE_FQN, "IMPORTS"): [_dep_row(f"{_PID}::python_module/x.client")],
        },
        "reverse": {
            (_CLASS_FQN, _FINE): [_dep_row(f"{_PID}::python_class/x.Child")],
            (_MODULE_FQN, "IMPORTS"): [_dep_row(f"{_PID}::python_module/x.server")],
        },
        "transitive": {(_CLASS_FQN, _FINE): 3, (_MODULE_FQN, "IMPORTS"): 7},
    }


class TestImpactGranularity:
    @pytest.mark.asyncio
    async def test_class_fqn_uses_fine_grained_edges(
        self, graph: dict[str, Any],
    ) -> None:
        repo = _FakeRepo(graph)
        result = await get_impact(repo, _PID, _CLASS_FQN)  # type: ignore[arg-type]
        assert result["edge_kinds"] == _FINE
        assert result["dependents"], "must not silently return zeros"
        assert result["dependencies"]
        assert result["transitive_dependents_count"] == 3

    @pytest.mark.asyncio
    async def test_module_fqn_uses_imports(self, graph: dict[str, Any]) -> None:
        repo = _FakeRepo(graph)
        result = await get_impact(repo, _PID, _MODULE_FQN)  # type: ignore[arg-type]
        assert result["edge_kinds"] == "IMPORTS"
        assert result["transitive_dependents_count"] == 7

    @pytest.mark.asyncio
    async def test_isolated_node_is_explicit_not_silent(
        self, graph: dict[str, Any],
    ) -> None:
        graph["participates"] = {}
        repo = _FakeRepo(graph)
        result = await get_impact(repo, _PID, _CLASS_FQN)  # type: ignore[arg-type]
        assert result["dependents"] == []
        note = result.get("note", "")
        assert note, "silent zeros are forbidden — must carry an explanatory note"
        assert "empty by construction" in note
