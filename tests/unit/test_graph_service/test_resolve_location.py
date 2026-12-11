"""``resolve_location`` — a path and a line to the innermost entity (phase 1.5.c, ADR-040).

The Code screen's road: a search result gives a path and a line, and this says which class or
function stands there. Since 2026-10-16 the path goes through `file_scope` first, like every other
path road (ADR-186), and the range read is made with the spelling the PROJECT stores.

The double is therefore a graph that holds one file under its repository segment, asked without
one, and it answers the resolver's queries and the range query separately. A double that answers
every query the same way — which these tests used to use — cannot tell the two versions apart: it
hands the range rows back whatever was asked, so a version that never resolved the path at all
passes. That is the shape `A check runs on an input where the broken version can answer wrongly`
forbids, and it is why this file was rewritten with the road rather than against it.
"""

from __future__ import annotations

from typing import Any

from graph_service.domain import file_scope
from graph_service.domain.search import RESOLVE_LOCATION_CYPHER, resolve_location

PID = "proj"
REPO = "acme"
ASKED = "pkg/m.py"
STORED = f"{REPO}/{ASKED}"
FILE_FQN = f"{PID}::file/{STORED}"

_IN_THE_FILE = [
    {"fqn": "m.Cls", "name": "Cls", "node_type": "Class", "span": 50},
    {"fqn": "m.Cls.method", "name": "method", "node_type": "Function", "span": 8},
]


class _Graph:
    """One file, stored with its repository segment, and the entities standing in it."""

    def __init__(self, *, rows: list[dict[str, Any]], stored: str = STORED) -> None:
        self.rows = rows
        self.stored = stored
        self.range_reads: list[dict[str, Any]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        if cypher == file_scope.PATH_FILES_CYPHER:
            return [
                {"path": want["path"], "layer": PID, "fqn": FILE_FQN,
                 "stored": self.stored, "modules": []}
                for want in params["wanted"] if self.stored in want["spellings"]
            ]
        if cypher == RESOLVE_LOCATION_CYPHER:
            self.range_reads.append(params)
            return self.rows if params["file_path"] == self.stored else []
        return []


async def test_resolves_to_innermost_containing_entity() -> None:
    """A line inside a method (small span) resolves to the method, not its enclosing class."""
    res = await resolve_location(
        _Graph(rows=_IN_THE_FILE),  # type: ignore[arg-type]
        PID, ASKED, 12, repo_roots=(REPO,),
    )

    assert res["fqn"] == "m.Cls.method"
    assert res["node_type"] == "Function"


async def test_the_range_is_read_by_the_spelling_the_project_stores() -> None:
    """The measured defect, one road over: the caller's spelling names nothing in the graph.

    `n.file_path = $file_path` is an equality, so the Code screen answered "no entity here" for
    every project whose graph holds paths with a repository segment the caller did not send.
    """
    graph = _Graph(rows=_IN_THE_FILE)

    await resolve_location(graph, PID, ASKED, 42, repo_roots=(REPO,))  # type: ignore[arg-type]

    assert len(graph.range_reads) == 1
    read = graph.range_reads[0]
    assert read["file_path"] == STORED, "the range must be read by the stored spelling"
    assert read["line"] == 42
    assert read["pid"] == PID


async def test_a_path_the_graph_does_not_hold_answers_nothing() -> None:
    """And asks no range query at all: there is no file to read lines of."""
    graph = _Graph(rows=_IN_THE_FILE)

    res = await resolve_location(graph, PID, "pkg/not-written-yet.py", 3, repo_roots=(REPO,))  # type: ignore[arg-type]

    assert res == {"fqn": None, "name": None, "node_type": None}
    assert graph.range_reads == []


async def test_module_level_line_returns_null_fqn() -> None:
    """The file is found and no entity contains the line — callers fall back to the file."""
    res = await resolve_location(_Graph(rows=[]), PID, ASKED, 3, repo_roots=(REPO,))  # type: ignore[arg-type]

    assert res == {"fqn": None, "name": None, "node_type": None}


def test_cypher_uses_file_path_property_and_range_containment() -> None:
    c = RESOLVE_LOCATION_CYPHER
    assert "file_path" in c  # resolves by node property, not via File-DEFINES edge
    assert "start_line" in c and "end_line" in c
    assert "$line" in c  # line is a query parameter (range containment)
    assert "DEFINES" not in c  # the old edge-based resolution is gone
