"""`VectorSources`: each FQN a stored vector names is live, retired or absent — asked per FQN (ADR-191).

The vector index reconcile deletes by these verdicts, so the rules they follow are the safety of
the whole mechanism:

* a verdict is given per FQN ASKED, from the rows the query returned for it — an FQN the answer
  does not carry gets no verdict, and the reconcile keeps its point. Nothing is decided by
  difference against a listing (the hazard `knowledge/decision/37779824…` kept the reconcile
  unwritten for: a partial list deletes what nothing restores);
* "retired" is the curator's rule, moved here whole: every node carrying the FQN is a knowledge
  entry the graph soft-deleted. An archived entry is LIVE — archiving is reversible;
* a request over the bound is refused, not cut: a cut answer would read as "absent" for the rest;
* the wire names only what is gone — absent and retired — and everything else asked is live, so a
  verdict lost anywhere on the way keeps a point one more pass and never removes a live one. A map
  of every FQN to its state cost the reader 58.3 ms of parse per 1 000.

The double answers `VECTOR_SOURCES_CYPHER` the way Neo4j does — one row per UNWIND element, the
nodes the OPTIONAL MATCH found collected — from nodes the test places.
"""

from __future__ import annotations

import dataclasses
import typing
from typing import Any

import betterproto
import pytest
from ai_council_proto.ai_council.graph.v1 import VectorSourcesRequest, VectorSourcesResponse
from graph_service.audit import NullAuditEmitter
from graph_service.domain import vector_sources
from graph_service.domain.vector_sources import VECTOR_SOURCES_CYPHER, VECTOR_SOURCES_MAX
from graph_service.servicer import GraphServiceImpl
from grpclib.const import Status
from grpclib.exceptions import GRPCError


class _Graph:
    """Nodes by FQN: ``(labels, properties)``; answers only the sources query, as Neo4j would."""

    def __init__(self, nodes: dict[str, list[tuple[set[str], dict[str, str]]]]) -> None:
        self.nodes = nodes
        self.asked: list[list[str]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        assert cypher == VECTOR_SOURCES_CYPHER, cypher[:80]
        self.asked.append(list(params["fqns"]))
        rows = []
        for fqn in params["fqns"]:
            held = self.nodes.get(fqn, [])
            rows.append({
                "fqn": fqn,
                "held": len(held),
                "retired": sum(
                    1 for labels, props in held
                    if "KnowledgeEntry" in labels and props.get("deleted_at")
                ),
            })
        return rows


LIVE_CLASS = ({"Entity", "Class"}, {})
LIVE_ENTRY = ({"Entity", "KnowledgeEntry"}, {})
DELETED_ENTRY = ({"Entity", "KnowledgeEntry"}, {"deleted_at": "2026-09-01T00:00:00Z"})
ARCHIVED_ENTRY = ({"Entity", "KnowledgeEntry"}, {"archived_at": "2026-09-01T00:00:00Z"})


@pytest.mark.asyncio
async def test_each_fqn_is_live_retired_or_absent() -> None:
    graph = _Graph({
        "p::python_class/a.A": [LIVE_CLASS],
        "p::knowledge/note/live": [LIVE_ENTRY],
        "p::knowledge/note/gone": [DELETED_ENTRY],
        "p::knowledge/note/kept": [ARCHIVED_ENTRY],
        # A node and a retired entry under one FQN: a live source is a live source.
        "p::knowledge/note/both": [DELETED_ENTRY, LIVE_ENTRY],
    })

    answer = await vector_sources.vector_sources(graph, [  # type: ignore[arg-type]
        "p::python_class/a.A", "p::knowledge/note/live", "p::knowledge/note/gone",
        "p::knowledge/note/kept", "p::knowledge/note/both", "p::endpoint/GET /gone",
    ])

    assert answer == {
        "p::python_class/a.A": vector_sources.LIVE,
        "p::knowledge/note/live": vector_sources.LIVE,
        "p::knowledge/note/gone": vector_sources.RETIRED,
        "p::knowledge/note/kept": vector_sources.LIVE,
        "p::knowledge/note/both": vector_sources.LIVE,
        "p::endpoint/GET /gone": vector_sources.ABSENT,
    }


@pytest.mark.asyncio
async def test_an_fqn_the_answer_does_not_carry_gets_no_verdict() -> None:
    """The discriminating input for "absent means answered absent": a query that lost a row."""

    class _LosesARow(_Graph):
        async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
            return (await super().query(cypher, **params))[1:]

    graph = _LosesARow({})
    answer = await vector_sources.vector_sources(graph, ["p::a", "p::b"])  # type: ignore[arg-type]

    assert answer == {"p::b": vector_sources.ABSENT}, (
        "an FQN with no row of its own was judged — it must be left without a verdict"
    )


@pytest.mark.asyncio
async def test_the_servicer_names_only_what_is_gone() -> None:
    graph = _Graph({"p::a": [LIVE_CLASS], "p::k": [DELETED_ENTRY]})
    servicer = GraphServiceImpl(repository=graph, audit=NullAuditEmitter())  # type: ignore[arg-type]

    asked = VectorSourcesRequest().parse(bytes(VectorSourcesRequest(fqns=["p::a", "p::k", "p::x"])))
    response = await servicer.vector_sources(asked)
    over_the_wire = VectorSourcesResponse().parse(bytes(response))

    assert (list(over_the_wire.absent), list(over_the_wire.retired)) == (["p::x"], ["p::k"])


def test_the_response_carries_no_entry_per_fqn() -> None:
    """Read off the generated class: a map or a repeated message is the per-FQN parse back."""
    hints = typing.get_type_hints(VectorSourcesResponse)
    per_entry = [
        f.name for f in dataclasses.fields(VectorSourcesResponse)
        if typing.get_origin(hints[f.name]) is dict
        or any(isinstance(arg, type) and issubclass(arg, betterproto.Message)
               for arg in typing.get_args(hints[f.name]))
    ]
    assert per_entry == [], (
        f"VectorSourcesResponse carries {per_entry} again — betterproto parses each entry in pure "
        "Python, 58.3 ms per 1 000 FQNs of the reader's loop (ADR-191)"
    )


@pytest.mark.asyncio
async def test_a_request_over_the_bound_is_refused_not_cut() -> None:
    graph = _Graph({})
    servicer = GraphServiceImpl(repository=graph, audit=NullAuditEmitter())  # type: ignore[arg-type]
    fqns = [f"p::f{i}" for i in range(VECTOR_SOURCES_MAX + 1)]

    with pytest.raises(GRPCError) as refused:
        await servicer.vector_sources(VectorSourcesRequest(fqns=fqns))

    assert refused.value.status == Status.INVALID_ARGUMENT
    assert graph.asked == [], "nothing is read for a request the answer could not carry whole"

    await servicer.vector_sources(VectorSourcesRequest(fqns=fqns[:VECTOR_SOURCES_MAX]))
    assert len(graph.asked) == 1, "the control: a request at the bound is answered in one read"


@pytest.mark.asyncio
async def test_an_empty_request_reads_nothing() -> None:
    graph = _Graph({})

    assert await vector_sources.vector_sources(graph, ["", ""]) == {}  # type: ignore[arg-type]
    assert graph.asked == []
