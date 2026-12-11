""""Most-read knowledge" and the MCP Live feed take their titles from the narrow read, never from the listing (KR-54).

Both resolve hashed addresses to titles and need three properties of each entry. The listing they used
(`ListKnowledge(project_id, limit=0)`) carried 9 775 667 characters and cost 14 statements for ai_council on
2026-11-17 — the panel waited 6–7 s for eight rows. `ListKnowledgeTitles` answers with the same selection and four
properties, of which these roads take three; this file holds that both roads ask for it, through one function, and
that the double they are given answers what the producer answers: its payload is built by graph-service's own
`knowledge.list_knowledge_titles` over a store that answers the producer's statement
(`tests/titles_read_doubles.py`), so a key the producer stopped projecting goes missing here too.

WHAT TURNS THESE RED: either road asking for the full listing again; a second copy of the narrow read's call; the
producer dropping one of the properties; the RPC missing from the stub, the base or the servicer.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
from contextlib import contextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.graph.v1 import GraphServiceBase, GraphServiceStub, ListKnowledgeRequest
from ai_council_proto.ai_council.telemetry.v1 import KnowledgeAccessEntry
from ai_council_shared.telemetry.identifiers import safe_identifier
from ai_council_shared.tenant_scope import scope_every_company
from rag_service import knowledge_access
from rag_service.knowledge_access import build_access_report, resolve_feed_addresses

from tests.titles_read_doubles import produced_titles

if TYPE_CHECKING:
    from collections.abc import Iterator

PROJECT = "a1000000-0000-4000-8000-000000000001"
ENTRY = (f"{PROJECT}::knowledge/decision/3f64a2fe00ba4e8ea0f74fad2754b398", "ADR-048: default conventions", "decision")
RULE = (f"{PROJECT}::convention/knowledge-base-first", "Knowledge base first")


async def _produced(entries: list[tuple[str, str, str]]) -> str:
    """The payload graph-service's own narrow read answers for these entries, each with a hash of its own — these
    roads do not read it."""
    return await produced_titles(PROJECT, [(*entry, f"hash-{n}") for n, entry in enumerate(entries)])


class _Graph:
    """graph-service as the two roads meet it: the narrow read answers, the full listing is a defect."""

    def __init__(self, payload: str) -> None:
        self._payload = payload
        self.asked: list[ListKnowledgeRequest] = []

    async def list_knowledge_titles(self, request: ListKnowledgeRequest) -> object:
        await asyncio.sleep(0)
        self.asked.append(request)
        return SimpleNamespace(json_payload=self._payload)

    async def list_knowledge(self, request: object) -> object:
        raise AssertionError(f"the whole listing was pulled for titles: {request}")

    async def get_conventions(self, _request: object) -> object:
        return SimpleNamespace(json_payload=json.dumps({"conventions": [{"fqn": RULE[0], "name": RULE[1]}]}))


class _Telemetry:
    async def list_knowledge_access(self, _request: object) -> object:
        return SimpleNamespace(
            entries=[KnowledgeAccessEntry(
                fqn=safe_identifier(ENTRY[0]), access_count=7, last_at=Timestamp(seconds=1_787_000_000, nanos=0),
            )],
            frozen_days=0, days_with_lost_events=0, reports_since=Timestamp(seconds=0, nanos=0),
            not_knowledge_count=0, not_knowledge_access_count=0,
        )


@contextmanager
def _stubs(graph: _Graph) -> Iterator[None]:
    def _create_stub(cls: Any, _host: str, **_kw: Any) -> tuple[object, object]:  # noqa: ANN401
        return (_Telemetry() if "Telemetry" in cls.__name__ else graph), MagicMock()

    knowledge_access.forget_project_candidates()
    with patch("ai_council_shared.grpc_client.create_stub", new=_create_stub), patch(
        "ai_council_shared.grpc_client.close_channel_safely", new=AsyncMock(),
    ):
        yield
    knowledge_access.forget_project_candidates()


@pytest.mark.asyncio
async def test_the_panel_reads_the_titles_of_the_project_and_never_the_listing() -> None:
    graph = _Graph(await _produced([ENTRY]))
    with _stubs(graph):
        report = await build_access_report(
            telemetry_host="t:1", graph_host="g:1", project_id=PROJECT, scope=scope_every_company(), limit=8,
        )
    assert [(m.fqn, m.title, m.type, m.access_count) for m in report.matched] == [(*ENTRY, 7)]
    assert not report.vanished
    assert [(r.project_id, r.limit) for r in graph.asked] == [(PROJECT, 0)], "the panel asks once, for every entry"


@pytest.mark.asyncio
async def test_the_feed_reads_the_titles_of_the_project_and_never_the_listing() -> None:
    graph = _Graph(await _produced([ENTRY]))
    with _stubs(graph):
        resolved, vanished, unresolvable = await resolve_feed_addresses(
            graph_host="g:1", project_id=PROJECT, addresses=[safe_identifier(ENTRY[0]), safe_identifier(RULE[0])],
        )
    assert {(r.fqn, r.title, r.type) for r in resolved} == {ENTRY, (RULE[0], RULE[1], "")}
    assert (vanished, unresolvable) == ([], [])
    assert [r.project_id for r in graph.asked] == [PROJECT]


def test_both_roads_read_the_titles_through_one_function() -> None:
    """One call of the narrow read in the module, inside one function that both roads call."""
    tree = ast.parse(inspect.getsource(knowledge_access))
    callers = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        for call in ast.walk(node)
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
        and call.func.attr == "list_knowledge_titles"
    }
    assert len(callers) == 1, f"the narrow read is called from {sorted(callers)} — one function, not copies"
    (reader,) = callers
    for road in (knowledge_access.build_access_report, knowledge_access._pull_candidates):  # noqa: SLF001
        assert reader in inspect.getsource(road), f"{road.__name__} does not read titles through {reader}"
    assert ".list_knowledge(" not in inspect.getsource(knowledge_access), "the full listing is still called here"


def test_the_narrow_read_is_declared_at_every_hop() -> None:
    """The stub rag-service calls, the base graph-service serves and the servicer that answers it."""
    from graph_service.servicer import GraphServiceImpl  # noqa: PLC0415

    assert hasattr(GraphServiceStub, "list_knowledge_titles")
    assert hasattr(GraphServiceBase, "list_knowledge_titles")
    assert GraphServiceImpl.list_knowledge_titles is not GraphServiceBase.list_knowledge_titles, (
        "graph-service leaves ListKnowledgeTitles to the generated base, which answers UNIMPLEMENTED"
    )
