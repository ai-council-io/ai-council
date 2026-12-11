"""A project's stale knowledge vectors heal without a person (KC-2.21).

The nightly curator sweep was the only caller of `KnowledgeIndexer.reindex`; it was removed with
the curator (R-KR-43), and an embedding-format change, a vector write that failed or an entry
indexed without its freshness key would then have stayed stale until somebody wrote the entry
again. The hourly vector index reconcile now asks `RefreshKnowledgeVectors` per project
(`test_the_vector_index_is_held_against_the_graph.py` pins the asking). What these tests pin is
the answer:

* the refresh reads the WHOLE project, every branch, in ONE narrow read (`ListKnowledgeTitles`, KR-55) — never
  the listing, which it used to page through at 3 415 394 store accesses a call for ai_council — and past the
  copy the panel holds; each row carries the four fields freshness is keyed on;
* it rebuilds what is stale WITH its body, at most its limit, and says how many it left for the next call;
* "could not check" is never "nothing stale": a read or a hash read that failed comes back as a
  failure with nothing rebuilt, never as zero stale;
* an entry whose body would not load is left stale and counted, never written as its title;
* the RPC carries every count and the failure to the caller;
* every TEXT a reader may be handed is judged by its own point (BR-4.5b-3b): each revision holding a text has one —
  keyed by its address, carrying the entry's fqn and the revision's address — and a missing or stale one is rebuilt
  with the revision's body; a revision read that failed is a failure, like the entries' read;
* the head's point is rebuilt from the head's text: its body is read for every branch, never through the default
  branch's view, which may hand over a revision's words.

The doubles answer as the services do: graph-service answers the narrow read with the payload its own producer
builds (`tests/titles_read_doubles.py`) and serves bodies through `GetKnowledge`; vector-service pages stored hashes.

WHAT TURNS THESE RED: the listing asked again, paged or whole; a read that is not for every branch; a second read of
the entries; a row without its content hash; the rows taken from the panel's held copy; revisions left unread, keyed
by their entry, or rebuilt from the head's body; the head's body read on the default branch.
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.rag.v1 import RefreshKnowledgeVectorsRequest
from ai_council_shared.branch_vocabulary import BRANCH_ALL
from ai_council_shared.knowledge_ids import knowledge_point_id
from ai_council_shared.knowledge_visibility import REVISION_FIELD
from rag_service import knowledge_access
from rag_service.knowledge_index import (
    REFRESH_LIMIT,
    KnowledgeIndexer,
    RefreshOutcome,
    knowledge_source_hash,
)
from rag_service.servicer import RagServiceImpl

from tests.titles_read_doubles import produced_revision_bodies, produced_revision_titles, produced_titles
from tests.vector_hash_doubles import hash_page

PID = "p"


def _row(n: int) -> dict[str, Any]:
    """A row as the narrow read answers it: the four fields freshness is keyed on and NO body."""
    return {
        "fqn": f"{PID}::knowledge/note/n{n:04d}", "title": f"Entry {n}", "type": "note",
        "content_hash": f"{n:064x}",
    }


def _current(row: dict[str, Any]) -> str:
    return knowledge_source_hash(
        title=row["title"], entry_type=row["type"], entry_content_hash=row["content_hash"],
    )


def _revision(n: int, entry: dict[str, Any], rev: int) -> dict[str, Any]:
    """A revision as the narrow revision read answers it: its address, its entry's fqn, title, type and hash."""
    return {
        "revision": f"{entry['fqn']}@{rev}", "fqn": entry["fqn"], "title": f"Revised {n}", "type": entry["type"],
        "content_hash": f"{n + 10_000:064x}",
    }


class _Graph:
    """graph-service as the reconcile meets it: the narrow reads answer with their producer's payloads, `GetKnowledge`
    serves bodies by FQN, `GetKnowledgeRevisionBodies` by address, and the listing — paged or whole — is a defect."""

    def __init__(self, rows: list[dict[str, Any]], *, bodies: dict[str, str] | None = None,
                 listing_fails: bool = False, revisions: list[dict[str, Any]] | None = None,
                 revision_bodies: dict[str, str] | None = None, revisions_fail: bool = False) -> None:
        self.rows = rows
        self.bodies = {r["fqn"]: f"The body of {r['title']}." for r in rows} if bodies is None else bodies
        self.listing_fails = listing_fails
        self.revisions = revisions or []
        self.revision_bodies = (
            {r["revision"]: f"The text of {r['title']}." for r in self.revisions}
            if revision_bodies is None else revision_bodies
        )
        self.revisions_fail = revisions_fail
        self.asked: list[tuple[str, str, int, int]] = []
        self.asked_revisions: list[tuple[str, str]] = []
        self.body_branches: list[str] = []
        self.pulled_the_listing = False

    async def list_knowledge_titles(self, request: Any, **_kw: Any) -> Any:  # noqa: ANN401
        if self.listing_fails:
            raise ConnectionError("graph-service refused")
        self.asked.append((request.project_id, request.branch, request.limit, request.offset))
        return SimpleNamespace(json_payload=await produced_titles(
            PID, [(r["fqn"], r["title"], r["type"], r["content_hash"]) for r in self.rows],
        ))

    async def list_knowledge(self, request: Any, **_kw: Any) -> Any:  # noqa: ANN401
        self.pulled_the_listing = True
        raise AssertionError(f"the reconcile pulled the listing: {request}")

    async def list_knowledge_revision_titles(self, request: Any, **_kw: Any) -> Any:  # noqa: ANN401
        if self.revisions_fail:
            raise ConnectionError("graph-service refused the revisions")
        self.asked_revisions.append((request.project_id, request.branch))
        return SimpleNamespace(json_payload=await produced_revision_titles(
            PID, [(r["revision"], r["fqn"], r["title"], r["type"], r["content_hash"]) for r in self.revisions],
        ))

    async def get_knowledge_revision_bodies(self, request: Any, **_kw: Any) -> Any:  # noqa: ANN401
        assert request.project_id == PID
        return SimpleNamespace(json_payload=await produced_revision_bodies(
            PID, self.revision_bodies, list(request.revisions),
        ))

    async def get_knowledge(self, request: Any, **_kw: Any) -> Any:  # noqa: ANN401
        self.body_branches.append(request.branch)
        if request.fqn not in self.bodies:
            raise ConnectionError("graph-service refused")
        return SimpleNamespace(json_payload=json.dumps({"content": self.bodies[request.fqn]}))


def _vector(stored: dict[str, str], *, hashes_fail: bool = False) -> AsyncMock:
    stub = AsyncMock()
    if hashes_fail:
        stub.list_point_hashes = AsyncMock(side_effect=ConnectionError("vector-service refused"))
    else:
        stub.list_point_hashes = AsyncMock(return_value=hash_page(stored))
    stub.upsert = AsyncMock(return_value=object())
    return stub


def _indexer() -> KnowledgeIndexer:
    return KnowledgeIndexer(channel_factory=lambda _host: AsyncMock(close=lambda: None))


def _graph_stub(graph: _Graph) -> Any:  # noqa: ANN401
    return patch("rag_service.knowledge_index.create_stub", return_value=(graph, AsyncMock(close=lambda: None)))


async def _refresh(graph: _Graph, vector: AsyncMock, **kw: Any) -> RefreshOutcome:  # noqa: ANN401
    with patch("rag_service.knowledge_index.VectorServiceStub", return_value=vector), _graph_stub(graph):
        return await _indexer().refresh(project_id=PID, **kw)


def _written(vector: AsyncMock) -> dict[str, str]:
    return {
        c.args[0].points[0].fqn.value: c.args[0].points[0].text
        for c in vector.upsert.await_args_list
    }


def _points(vector: AsyncMock) -> dict[str, tuple[str, str, str]]:
    """Each written point by its id: the fqn it names, the revision address it carries and its text."""
    return {
        c.args[0].points[0].id: (
            c.args[0].points[0].fqn.value, c.args[0].points[0].metadata.get(REVISION_FIELD, ""),
            c.args[0].points[0].text,
        )
        for c in vector.upsert.await_args_list
    }


@pytest.mark.asyncio
async def test_the_whole_project_is_read_once_and_every_stale_entry_rebuilt_with_its_body() -> None:
    """One read of every branch, whatever the size — no page, no offset; fresh entries are left alone."""
    rows = [_row(n) for n in range(1_007)]
    fresh = rows[::2]
    graph = _Graph(rows)
    vector = _vector({knowledge_point_id(r["fqn"]): _current(r) for r in fresh})

    outcome = await _refresh(graph, vector, limit=len(rows))

    assert graph.asked == [(PID, BRANCH_ALL, 0, 0)], f"the reconcile read the project as {graph.asked}"
    assert graph.asked_revisions == [(PID, BRANCH_ALL)], f"the revisions were read as {graph.asked_revisions}"
    assert not graph.pulled_the_listing
    stale = [r for r in rows if r not in fresh]
    assert outcome == RefreshOutcome(
        entries=len(rows), stale=len(stale), rebuilt=len(stale), skipped=0, failed=0, deferred=0,
    )
    written = _written(vector)
    assert set(written) == {r["fqn"] for r in stale}
    assert all(f"The body of {r['title']}." in written[r["fqn"]] for r in stale), (
        "a rebuilt vector must carry its body — a row-built vector is the title alone"
    )


@pytest.mark.asyncio
async def test_each_row_carries_the_four_fields_freshness_is_keyed_on() -> None:
    """fqn, title, type and the entry's content hash, as the producer answers them — the hash is what tells an
    edited body from an unchanged one (`knowledge_source_hash`)."""
    rows = [_row(n) for n in range(3)]
    with _graph_stub(graph := _Graph(rows)):
        fetched = await _indexer()._list_entries(PID)  # noqa: SLF001

    assert fetched.degraded is None
    assert fetched.entries == rows
    assert graph.asked == [(PID, BRANCH_ALL, 0, 0)]


@pytest.mark.asyncio
async def test_the_reconcile_reads_past_the_copy_the_panel_holds() -> None:
    """The panel and the feed hold a project's titles for two minutes (`CANDIDATES_HELD_FOR_S`); the reconcile asks
    the graph itself — it needs today's content hash, and the held copy carries none."""
    held = knowledge_access.AddressSubject(fqn=f"{PID}::knowledge/note/held", title="Held two minutes ago", type="note")
    knowledge_access._held_candidates[PID] = knowledge_access._HeldCandidates(  # noqa: SLF001
        subjects=[held], pulled_at=time.monotonic(),
    )
    rows = [_row(n) for n in range(2)]
    try:
        with _graph_stub(graph := _Graph(rows)):
            fetched = await _indexer()._list_entries(PID)  # noqa: SLF001
    finally:
        knowledge_access.forget_project_candidates(PID)

    assert fetched.entries == rows, "the reconcile answered from the panel's held copy, not from the graph"
    assert len(graph.asked) == 1


@pytest.mark.asyncio
async def test_a_refresh_rebuilds_at_most_its_limit_and_says_what_it_left() -> None:
    rows = [_row(n) for n in range(12)]
    vector = _vector({})

    outcome = await _refresh(_Graph(rows), vector, limit=5)

    assert (outcome.stale, outcome.rebuilt, outcome.deferred) == (12, 5, 7)
    assert set(_written(vector)) == {r["fqn"] for r in rows[:5]}


@pytest.mark.asyncio
async def test_the_default_limit_is_the_module_s() -> None:
    rows = [_row(n) for n in range(REFRESH_LIMIT + 3)]

    outcome = await _refresh(_Graph(rows), _vector({}))

    assert (outcome.rebuilt, outcome.deferred) == (REFRESH_LIMIT, 3)


@pytest.mark.asyncio
async def test_a_hash_read_that_failed_is_a_failure_and_nothing_is_rebuilt() -> None:
    """Re-embedding a whole base because a peer blinked is worse than a late refresh — and zero
    stale said about a check that never ran is the swallow this base keeps finding."""
    rows = [_row(n) for n in range(3)]
    vector = _vector({}, hashes_fail=True)

    outcome = await _refresh(_Graph(rows), vector)

    assert outcome.failure.startswith("the stored vectors' hashes could not be read")
    assert (outcome.stale, outcome.rebuilt) == (0, 0)
    vector.upsert.assert_not_called()


@pytest.mark.asyncio
async def test_a_listing_that_failed_is_a_failure_and_nothing_is_rebuilt() -> None:
    vector = _vector({})

    outcome = await _refresh(_Graph([_row(1)], listing_fails=True), vector)

    assert outcome.failure.startswith("the project's knowledge could not be listed")
    assert (outcome.entries, outcome.rebuilt) == (0, 0)
    vector.upsert.assert_not_called()


@pytest.mark.asyncio
async def test_an_entry_whose_body_would_not_load_is_left_stale_and_counted() -> None:
    rows = [_row(1), _row(2)]
    graph = _Graph(rows, bodies={rows[1]["fqn"]: "Only the second body loads."})
    vector = _vector({})

    outcome = await _refresh(graph, vector)

    assert (outcome.stale, outcome.rebuilt, outcome.skipped) == (2, 1, 1)
    assert set(_written(vector)) == {rows[1]["fqn"]}


@pytest.mark.asyncio
async def test_a_write_that_failed_is_counted_and_the_rest_are_written() -> None:
    rows = [_row(1), _row(2)]
    vector = _vector({})
    vector.upsert = AsyncMock(side_effect=[ConnectionError("qdrant went away"), object()])

    outcome = await _refresh(_Graph(rows), vector)

    assert (outcome.rebuilt, outcome.failed) == (1, 1)


@pytest.mark.asyncio
async def test_the_rpc_carries_every_count_and_the_failure() -> None:
    indexer = MagicMock()
    indexer.refresh = AsyncMock(return_value=RefreshOutcome(
        entries=40, stale=9, rebuilt=5, skipped=1, failed=1, deferred=2, failure="",
    ))
    servicer = RagServiceImpl(inner=MagicMock(), knowledge_indexer=indexer)

    answer = await servicer.refresh_knowledge_vectors(
        RefreshKnowledgeVectorsRequest(project_id=PID, limit=7),
    )

    indexer.refresh.assert_awaited_once_with(project_id=PID, limit=7)
    assert (answer.entries, answer.stale, answer.rebuilt, answer.skipped, answer.failed,
            answer.deferred, answer.failure) == (40, 9, 5, 1, 1, 2, "")


@pytest.mark.asyncio
async def test_an_rpc_without_a_limit_takes_the_module_s_and_a_failure_crosses_whole() -> None:
    indexer = MagicMock()
    indexer.refresh = AsyncMock(return_value=RefreshOutcome(failure="the stored vectors' hashes could not be read: x"))
    servicer = RagServiceImpl(inner=MagicMock(), knowledge_indexer=indexer)

    answer = await servicer.refresh_knowledge_vectors(RefreshKnowledgeVectorsRequest(project_id=PID))

    indexer.refresh.assert_awaited_once_with(project_id=PID, limit=REFRESH_LIMIT)
    assert answer.failure == "the stored vectors' hashes could not be read: x"


@pytest.mark.asyncio
async def test_every_revision_holding_a_text_is_judged_by_its_own_point() -> None:
    """A revision fresh at its own point is left alone; one with no point (the head's text an edit kept, a restore —
    no write road gives them one) and one whose point is stale are rebuilt at their OWN point, with their own body,
    naming the entry and carrying the address — never over the entry's point."""
    head = _row(1)
    fresh, missing, stale = (_revision(n, head, n) for n in (1, 2, 3))
    graph = _Graph([head], revisions=[fresh, missing, stale])
    vector = _vector({
        knowledge_point_id(head["fqn"]): _current(head),
        knowledge_point_id(fresh["revision"]): _current(fresh),
        knowledge_point_id(stale["revision"]): "built from an older text",
    })

    outcome = await _refresh(graph, vector)

    assert outcome == RefreshOutcome(entries=4, stale=2, rebuilt=2, skipped=0, failed=0, deferred=0)
    points = _points(vector)
    assert {pid: (fqn, rev) for pid, (fqn, rev, _text) in points.items()} == {
        knowledge_point_id(r["revision"]): (head["fqn"], r["revision"]) for r in (missing, stale)
    }, f"a revision was rebuilt at its entry's point or without its address: {points}"
    for r in (missing, stale):
        assert f"The text of {r['title']}." in points[knowledge_point_id(r["revision"])][2]
    assert graph.body_branches == [], "a revision was rebuilt from its entry's body"


@pytest.mark.asyncio
async def test_the_head_s_body_is_read_for_every_branch() -> None:
    """The head's point holds the head's text; a body read with no line is the default branch's view, which hands over
    a text the default line wrote over the entry (`test_a_read_by_address_for_every_branch_is_the_head_s_text` shows
    it on a real graph)."""
    rows = [_row(1), _row(2)]
    graph = _Graph(rows)

    await _refresh(graph, _vector({}))

    assert graph.body_branches == [BRANCH_ALL, BRANCH_ALL], f"the head's body was read on {graph.body_branches}"


@pytest.mark.asyncio
async def test_a_revision_read_that_failed_is_a_failure_and_nothing_is_rebuilt() -> None:
    """Half a population judged is not "the rest is fresh": the refresh says it could not list, as for the entries."""
    vector = _vector({})

    outcome = await _refresh(_Graph([_row(1)], revisions_fail=True), vector)

    assert outcome.failure.startswith("the project's knowledge could not be listed")
    assert (outcome.entries, outcome.rebuilt) == (0, 0)
    vector.upsert.assert_not_called()


@pytest.mark.asyncio
async def test_a_revision_whose_body_would_not_load_is_left_stale_and_counted() -> None:
    head = _row(1)
    gone, kept = _revision(1, head, 1), _revision(2, head, 2)
    graph = _Graph([head], revisions=[gone, kept], revision_bodies={kept["revision"]: "Only this one loads."})
    vector = _vector({knowledge_point_id(head["fqn"]): _current(head)})

    outcome = await _refresh(graph, vector)

    assert (outcome.stale, outcome.rebuilt, outcome.skipped) == (2, 1, 1)
    assert set(_points(vector)) == {knowledge_point_id(kept["revision"])}
