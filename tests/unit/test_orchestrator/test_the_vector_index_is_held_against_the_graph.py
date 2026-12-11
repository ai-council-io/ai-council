"""The vector index reconcile removes exactly the points whose source is gone, and says what it did.

Measured 2026-09-30 on the stand — a full scroll of the four collections, 383 530 points, each FQN
checked exactly against the graph: 38 points named no node at all, and nothing anywhere would ever
remove them. The analysis' full sync pruned only the labels its run carried; the curator's sweep
asked only about knowledge it could list as soft-deleted; and entries hard-deleted out of the graph
— a discarded task's knowledge, a project deleted before ADR-180 — left their points forever.

The activity (ADR-191) holds every stored point against the node it names. What these tests pin,
each against the part of the safety it belongs to:

* a point goes only when graph-service answers, for its own FQN, "absent" or "retired" — and
  answers so again after the recheck delay. A node recreated in between (a hook's reanalysis
  deletes and rewrites a file's nodes) keeps its point;
* a point of a project being analysed or purged is judged like any other — a project analysed
  without a break was never looked at while it was skipped;
* nothing a page could not be judged by and no point without an FQN is removed — each is counted,
  so the report says what was left and why; a pass that could not reach the store of its report
  removes nothing;
* a pass that removed nothing still records itself: "converged" and "never ran" must not look alike;
* every collection of the registry is reconciled — derived, not listed;
* after the points, every live project's stale knowledge vectors are refreshed (KC-2.21) — inside
  the pass's allowance, one project's failure costing no other, and every project that could not
  be checked named in the record rather than read as clean.

The doubles are the transports; each answers the way its service does (vector-service pages with
a cursor and refuses nothing; graph-service refuses more than `VECTOR_SOURCES_MAX` FQNs;
state-service pages its projects up to `total`; rag-service answers a refresh with its counts, or
with the failure that made it unable to check).
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.common.v1 import PaginatedResponse
from ai_council_proto.ai_council.graph.v1 import VectorSourcesResponse
from ai_council_proto.ai_council.rag.v1 import RefreshKnowledgeVectorsResponse
from ai_council_proto.ai_council.state.v1 import (
    GetVectorReconcileResponse,
    ListProjectsResponse,
    Project,
    VectorReconcilePass,
)
from ai_council_proto.ai_council.vector.v1 import (
    DeletePointsResponse,
    ScrollPointsResponse,
)
from ai_council_shared.vector_collections import (
    ARCHITECTURE_INSIGHTS,
    CODE_ELEMENTS,
    SEARCHABLE_COLLECTIONS,
)
from ai_council_shared.vector_scroll import PointRow, encode_point_rows
from graph_service.domain.vector_sources import ABSENT, LIVE, RETIRED, VECTOR_SOURCES_MAX
from grpclib.const import Status
from grpclib.exceptions import GRPCError
from orchestrator_service.activities import vector_reconcile
from temporalio.testing import ActivityEnvironment

LIVE_PID = "11111111-1111-1111-1111-111111111111"
BUSY_PID = "22222222-2222-2222-2222-222222222222"
PURGING_PID = "33333333-3333-3333-3333-333333333333"


class _Vector:
    """Collections of ``(id, fqn, project_id, label)``, paged by an index cursor like Qdrant's and
    sent the way vector-service sends a page: one document through the shared codec."""

    def __init__(self, collections: dict[str, list[tuple[str, str, str, str]]], *,
                 page_fails_at: dict[str, int] | None = None, delete_fails: bool = False,
                 no_document_at: dict[str, int] | None = None) -> None:
        self.collections = {name: list(points) for name, points in collections.items()}
        self.page_fails_at = page_fails_at or {}
        self.no_document_at = no_document_at or {}
        self.delete_fails = delete_fails
        self.scrolled: list[tuple[str, int]] = []
        self.deleted: dict[str, list[str]] = {}

    async def scroll_points(self, request: Any, **_kw: Any) -> ScrollPointsResponse:  # noqa: ANN401
        name, start = request.collection_name, int(request.page_offset or 0)
        self.scrolled.append((name, request.page_size))
        if self.page_fails_at.get(name) == start:
            raise GRPCError(Status.UNAVAILABLE, "qdrant went away")
        points = self.collections.get(name, [])
        page = points[start:start + request.page_size]
        following = start + request.page_size
        cursor = str(following) if following < len(points) else ""
        if self.no_document_at.get(name) == start:
            return ScrollPointsResponse(next_page_offset=cursor)
        return ScrollPointsResponse(
            rows=encode_point_rows(PointRow(id=i, fqn=f, project_id=p, label=lb) for i, f, p, lb in page),
            next_page_offset=cursor,
        )

    async def delete_points(self, request: Any, **_kw: Any) -> DeletePointsResponse:  # noqa: ANN401
        if self.delete_fails:
            raise GRPCError(Status.UNAVAILABLE, "qdrant went away")
        self.deleted.setdefault(request.collection_name, []).extend(request.point_ids)
        return DeletePointsResponse(deleted_count=len(request.point_ids))


class _Graph:
    """Verdicts by FQN in graph-service's own vocabulary (a missing FQN is absent), answered the
    way the servicer answers — only the gone ones named; ``later`` replaces a verdict from the
    second ask on."""

    def __init__(self, verdicts: dict[str, str], *,
                 later: dict[str, str] | None = None, fails_on: int | None = None) -> None:
        self.verdicts = verdicts
        self.later = later or {}
        self.fails_on = fails_on
        self.asks: list[list[str]] = []

    async def vector_sources(self, request: Any, **_kw: Any) -> VectorSourcesResponse:  # noqa: ANN401
        fqns = list(request.fqns)
        if len(fqns) > VECTOR_SOURCES_MAX:
            raise GRPCError(Status.INVALID_ARGUMENT, "too many FQNs")
        self.asks.append(fqns)
        if self.fails_on is not None and len(self.asks) == self.fails_on:
            raise GRPCError(Status.UNAVAILABLE, "graph-service went away")
        answer = {}
        for fqn in fqns:
            seen_before = sum(fqn in ask for ask in self.asks[:-1])
            verdict = self.later.get(fqn) if seen_before and fqn in self.later else None
            answer[fqn] = verdict or self.verdicts.get(fqn, ABSENT)
        return VectorSourcesResponse(
            absent=sorted(f for f, v in answer.items() if v == ABSENT),
            retired=sorted(f for f, v in answer.items() if v == RETIRED),
        )


class _State:
    """state-service as the pass meets it: the store its report is read back from and written to,
    and the project listing the knowledge refresh walks. It has no answer to "which projects are
    busy" — a pass that asks again fails here by name."""

    def __init__(self, *, fails: bool = False, projects: list[Project] | None = None,
                 listing_fails: bool = False, log: list[str] | None = None) -> None:
        self.fails = fails
        self.projects = projects or []
        self.listing_fails = listing_fails
        self.log = log if log is not None else []
        self.recorded: list[VectorReconcilePass] = []
        self.listed_with_deleting: list[bool] = []

    async def list_projects(self, request: Any, **_kw: Any) -> ListProjectsResponse:  # noqa: ANN401
        if self.listing_fails:
            raise GRPCError(Status.UNAVAILABLE, "state-service went away")
        self.listed_with_deleting.append(request.include_deleting)
        page, size = request.pagination.page, request.pagination.page_size
        return ListProjectsResponse(
            projects=self.projects[(page - 1) * size: page * size],
            pagination=PaginatedResponse(total=len(self.projects), page=page, page_size=size),
        )

    async def get_vector_reconcile(self, _request: Any, **_kw: Any) -> GetVectorReconcileResponse:  # noqa: ANN401
        if self.fails:
            raise GRPCError(Status.UNAVAILABLE, "state-service went away")
        return GetVectorReconcileResponse(reconciled=bool(self.recorded))

    async def record_vector_reconcile(self, request: VectorReconcilePass, **_kw: Any) -> None:  # noqa: ANN401
        self.log.append("recorded")
        self.recorded.append(request)


class _Rag:
    """rag-service's `RefreshKnowledgeVectors`: per project an answer, or an error raised on the
    call. A project it has no answer for has nothing stale."""

    def __init__(self, answers: dict[str, RefreshKnowledgeVectorsResponse | Exception] | None = None,
                 *, log: list[str] | None = None, clock: _Clock | None = None,
                 takes: float = 0.0) -> None:
        self.answers = answers or {}
        self.log = log if log is not None else []
        self.clock, self.takes = clock, takes
        self.asked: list[tuple[str, float]] = []

    async def refresh_knowledge_vectors(self, request: Any, *, timeout: float, **_kw: Any) -> Any:  # noqa: ANN401
        self.asked.append((request.project_id, timeout))
        self.log.append(f"refresh {request.project_id}")
        if self.clock is not None:
            self.clock.now += self.takes
        answer = self.answers.get(request.project_id, RefreshKnowledgeVectorsResponse())
        if isinstance(answer, Exception):
            raise answer
        return answer


class _Clock:
    """The pass's monotonic clock, moved only by the doubles."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def monotonic(self) -> float:
        return self.now

    @staticmethod
    def time() -> float:
        import time as real_time

        return real_time.time()


@contextmanager
def _peers(monkeypatch: pytest.MonkeyPatch, *, vector: _Vector, graph: _Graph,
           state: _State, rag: _Rag | None = None) -> Iterator[None]:
    by_class = {"VectorServiceStub": vector, "GraphServiceStub": graph, "StateServiceStub": state,
                "RagServiceStub": rag or _Rag()}

    def fake_create_stub(stub_cls: type, _host: str, **_kwargs: Any) -> tuple[Any, MagicMock]:  # noqa: ANN401
        return by_class[stub_cls.__name__], MagicMock()

    monkeypatch.setattr(vector_reconcile, "create_stub", fake_create_stub)
    monkeypatch.setattr(vector_reconcile, "close_channel_safely", AsyncMock())
    monkeypatch.setattr(vector_reconcile, "RECHECK_AFTER_S", 0.0)
    yield


async def _reconcile(monkeypatch: pytest.MonkeyPatch, **peers: Any) -> Any:  # noqa: ANN401
    with _peers(monkeypatch, **peers):
        return await ActivityEnvironment().run(vector_reconcile.reconcile_vector_index)


def _collection(state: _State, name: str) -> Any:  # noqa: ANN401
    [recorded] = state.recorded
    return next(c for c in recorded.collections if c.name == name)


@pytest.mark.asyncio
async def test_a_point_whose_source_is_gone_is_removed_and_every_other_stays(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vector = _Vector({
        CODE_ELEMENTS: [
            ("p-live", f"{LIVE_PID}::python_class/a.A", LIVE_PID, "Class"),
            ("p-absent", f"{LIVE_PID}::endpoint/GET /gone", LIVE_PID, "Endpoint"),
            ("p-nofqn", "", LIVE_PID, "Class"),
        ],
        ARCHITECTURE_INSIGHTS: [
            ("k-retired", f"{LIVE_PID}::knowledge/note/gone", LIVE_PID, "KnowledgeEntry"),
            ("k-live", f"{LIVE_PID}::knowledge/note/kept", LIVE_PID, "KnowledgeEntry"),
        ],
    })
    graph = _Graph({
        f"{LIVE_PID}::python_class/a.A": LIVE,
        f"{LIVE_PID}::knowledge/note/gone": RETIRED,
        f"{LIVE_PID}::knowledge/note/kept": LIVE,
    })
    state = _State()

    await _reconcile(monkeypatch, vector=vector, graph=graph, state=state)

    assert vector.deleted == {CODE_ELEMENTS: ["p-absent"], ARCHITECTURE_INSIGHTS: ["k-retired"]}
    asked = [fqn for ask in graph.asks for fqn in ask]
    assert {fqn for fqn in asked if asked.count(fqn) == 2} == {
        f"{LIVE_PID}::endpoint/GET /gone", f"{LIVE_PID}::knowledge/note/gone",
    }, "only a candidate is asked about again — the recheck is the second safeguard, not the only one"
    code = _collection(state, CODE_ELEMENTS)
    assert (code.scanned, code.removed_absent, code.removed_retired, code.kept,
            code.without_fqn) == (3, 1, 0, 1, 1)
    assert code.removed_examples == [f"{LIVE_PID}::endpoint/GET /gone"]
    knowledge = _collection(state, ARCHITECTURE_INSIGHTS)
    assert (knowledge.removed_retired, knowledge.kept) == (1, 1)
    assert state.recorded[0].failure == ""


@pytest.mark.asyncio
async def test_a_project_being_analysed_or_purged_is_reconciled_like_any_other(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Measured 2026-09-30 on the stand: keycloak/keycloak gets a full analysis for every upstream
    commit — one running and three queued all day — and while such projects were skipped, 96 406
    of the 475 570 points in ``code_elements`` were never looked at on any pass. Nothing needed
    the skip. Every vector writer writes its node first and drops its vector before or with the
    node (the analysis' sync, the hook's reanalysis, the knowledge index, an import), the one
    graph-wide delete is the project purge, whose points go anyway, and overlays carry no vectors.
    The short window that does exist — a hook's reanalysis between deleting a file's nodes and
    writing them back — is what the recheck is for."""
    busy_gone = f"{BUSY_PID}::python_class/b.Gone"
    busy_live = f"{BUSY_PID}::python_class/b.Live"
    purged = f"{PURGING_PID}::python_class/c.C"
    vector = _Vector({CODE_ELEMENTS: [
        ("p-busy-gone", busy_gone, BUSY_PID, "Class"),
        ("p-busy-live", busy_live, BUSY_PID, "Class"),
        ("p-purged", purged, PURGING_PID, "Class"),
    ]})
    state = _State()

    await _reconcile(monkeypatch, vector=vector, graph=_Graph({busy_live: LIVE}), state=state)

    assert sorted(vector.deleted.get(CODE_ELEMENTS, [])) == ["p-busy-gone", "p-purged"]
    code = _collection(state, CODE_ELEMENTS)
    assert (code.scanned, code.removed_absent, code.kept) == (3, 2, 1)


@pytest.mark.asyncio
async def test_a_source_that_comes_back_before_the_recheck_keeps_its_point(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A hook's reanalysis deletes a file's nodes and writes them again: the first ask can land
    inside that window. The second ask, RECHECK_AFTER_S later, sees the node back."""
    fqn = f"{LIVE_PID}::python_function/a.f"
    vector = _Vector({CODE_ELEMENTS: [("p-f", fqn, LIVE_PID, "Function")]})
    graph = _Graph({}, later={fqn: LIVE})
    state = _State()

    await _reconcile(monkeypatch, vector=vector, graph=graph, state=state)

    assert vector.deleted == {}
    assert len(graph.asks) == 2, "the candidate was asked about twice"
    code = _collection(state, CODE_ELEMENTS)
    assert (code.removed_absent, code.kept) == (0, 1)


@pytest.mark.asyncio
async def test_a_page_that_cannot_be_judged_removes_nothing_and_the_rest_is_judged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    points = [(f"p{i}", f"{LIVE_PID}::endpoint/e{i}", LIVE_PID, "Endpoint") for i in range(3)]
    vector = _Vector({CODE_ELEMENTS: points})
    monkeypatch.setattr(vector_reconcile, "RECONCILE_PAGE_SIZE", 1)
    graph = _Graph({}, fails_on=1)  # the first page's ask fails
    state = _State()

    await _reconcile(monkeypatch, vector=vector, graph=graph, state=state)

    assert sorted(vector.deleted[CODE_ELEMENTS]) == ["p1", "p2"]
    code = _collection(state, CODE_ELEMENTS)
    assert (code.unreadable_pages, code.kept, code.removed_absent) == (1, 1, 2)


@pytest.mark.asyncio
async def test_a_scroll_that_fails_stops_the_collection_and_the_pass_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vector = _Vector(
        {CODE_ELEMENTS: [("p0", f"{LIVE_PID}::endpoint/e0", LIVE_PID, "Endpoint")] * 3},
        page_fails_at={CODE_ELEMENTS: 1},
    )
    monkeypatch.setattr(vector_reconcile, "RECONCILE_PAGE_SIZE", 1)
    state = _State()

    await _reconcile(monkeypatch, vector=vector, graph=_Graph({}), state=state)

    code = _collection(state, CODE_ELEMENTS)
    assert (code.scanned, code.unreadable_pages) == (1, 1)
    assert CODE_ELEMENTS in state.recorded[0].failure, (
        "a collection the pass could not finish must be named where a person reads the report"
    )


class _CursorThatComesBack(_Vector):
    """A server whose cursor, at the end of ``code_elements``, points back at a page it served.

    Qdrant's cursor is the id the next page starts at, so it only moves forward; a cursor that
    comes back is a defect somewhere between the store and this pass. Followed, it pages forever:
    the pass never records itself, and Temporal kills it at its budget every hour. It also yields
    once per page, so a pass that never ends fails this test by timing out instead of hanging it.
    """

    async def scroll_points(self, request: Any, **kw: Any) -> ScrollPointsResponse:  # noqa: ANN401
        await asyncio.sleep(0)
        page = await super().scroll_points(request, **kw)
        if request.collection_name == CODE_ELEMENTS and not page.next_page_offset:
            page.next_page_offset = "1"
        return page


@pytest.mark.asyncio
async def test_a_cursor_that_comes_back_ends_the_collection_and_the_pass_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fqns = [f"{LIVE_PID}::python_class/a.A{i}" for i in range(3)]
    vector = _CursorThatComesBack(
        {CODE_ELEMENTS: [(f"p{i}", fqn, LIVE_PID, "Class") for i, fqn in enumerate(fqns)]},
    )
    monkeypatch.setattr(vector_reconcile, "RECONCILE_PAGE_SIZE", 1)
    graph = _Graph(dict.fromkeys(fqns, LIVE))
    state = _State()

    await asyncio.wait_for(
        _reconcile(monkeypatch, vector=vector, graph=graph, state=state), timeout=10,
    )

    code = _collection(state, CODE_ELEMENTS)
    assert (code.scanned, code.kept, code.unreadable_pages) == (3, 3, 1), (
        "every page up to the repeat is judged once, and the repeat counts as what was not read"
    )
    failure = state.recorded[0].failure
    assert CODE_ELEMENTS in failure and "cursor" in failure, failure
    others = [name for name in SEARCHABLE_COLLECTIONS if name != CODE_ELEMENTS and name in failure]
    assert others == [], f"only the collection whose cursor came back is named: {failure}"


@pytest.mark.asyncio
async def test_a_page_without_its_document_ends_the_collection_and_the_pass_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A server that wrote no document is not an empty page: read as one, the pass would end the
    collection in silence and call it finished."""
    points = [(f"p{i}", f"{LIVE_PID}::endpoint/e{i}", LIVE_PID, "Endpoint") for i in range(3)]
    vector = _Vector({CODE_ELEMENTS: points}, no_document_at={CODE_ELEMENTS: 1})
    monkeypatch.setattr(vector_reconcile, "RECONCILE_PAGE_SIZE", 1)
    state = _State()

    await _reconcile(monkeypatch, vector=vector, graph=_Graph({}), state=state)

    code = _collection(state, CODE_ELEMENTS)
    assert (code.scanned, code.unreadable_pages) == (1, 1)
    assert CODE_ELEMENTS in state.recorded[0].failure and "no document" in state.recorded[0].failure


@pytest.mark.asyncio
async def test_a_pass_that_cannot_reach_the_store_of_its_report_removes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A removal nobody can read about is a silent one: a pass that cannot reach state-service
    before it starts judges nothing."""
    vector = _Vector({CODE_ELEMENTS: [("p", f"{LIVE_PID}::endpoint/e", LIVE_PID, "Endpoint")]})
    graph = _Graph({})
    state = _State(fails=True)

    with pytest.raises(GRPCError):
        await _reconcile(monkeypatch, vector=vector, graph=graph, state=state)

    assert vector.deleted == {}
    assert graph.asks == [], "nothing was judged"
    [recorded] = state.recorded
    assert "state-service" in recorded.failure, recorded.failure


@pytest.mark.asyncio
async def test_a_converged_index_still_records_its_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    fqn = f"{LIVE_PID}::python_class/a.A"
    vector = _Vector({CODE_ELEMENTS: [("p", fqn, LIVE_PID, "Class")]})
    state = _State()

    await _reconcile(monkeypatch, vector=vector, graph=_Graph({fqn: LIVE}),
                     state=state)

    [recorded] = state.recorded
    assert recorded.finished_at >= recorded.started_at > 0
    assert sum(c.removed_absent + c.removed_retired for c in recorded.collections) == 0
    assert recorded.interval_seconds > 0, "a reader tells a stale report from a quiet one by this"


@pytest.mark.asyncio
async def test_every_collection_of_the_registry_is_reconciled(monkeypatch: pytest.MonkeyPatch) -> None:
    vector = _Vector({})
    state = _State()

    await _reconcile(monkeypatch, vector=vector, graph=_Graph({}), state=state)

    assert {name for name, _ in vector.scrolled} == set(SEARCHABLE_COLLECTIONS)
    assert [c.name for c in state.recorded[0].collections] == list(SEARCHABLE_COLLECTIONS)


@pytest.mark.asyncio
async def test_a_delete_that_fails_is_counted_and_nothing_is_claimed_removed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vector = _Vector({CODE_ELEMENTS: [("p", f"{LIVE_PID}::endpoint/e", LIVE_PID, "Endpoint")]},
                     delete_fails=True)
    state = _State()

    await _reconcile(monkeypatch, vector=vector, graph=_Graph({}), state=state)

    code = _collection(state, CODE_ELEMENTS)
    assert (code.removed_absent, code.not_removed) == (0, 1)
    assert code.removed_examples == []


def test_a_page_is_judged_whole_by_one_source_request() -> None:
    """The page size is bounded by BOTH producers it crosses: vector-service's page ceiling and
    graph-service's request bound — a page over either would be cut or refused."""
    from vector_service.servicer import _SCROLL_PAGE_SIZE_MAX

    assert vector_reconcile.RECONCILE_PAGE_SIZE <= _SCROLL_PAGE_SIZE_MAX
    assert vector_reconcile.RECONCILE_PAGE_SIZE <= VECTOR_SOURCES_MAX
    assert vector_reconcile.RECHECK_BATCH <= VECTOR_SOURCES_MAX


def _project(pid: str, name: str) -> Project:
    return Project(id=pid, name=name, provider="local")


@pytest.mark.asyncio
async def test_every_live_project_s_knowledge_vectors_are_refreshed_after_the_points(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every live project — not only those with points: an entry whose vector write failed has no
    point at all. After the points pass, before the record, so the record says how it went."""
    log: list[str] = []
    state = _State(projects=[_project(LIVE_PID, "live"), _project(BUSY_PID, "busy")], log=log)
    rag = _Rag({
        LIVE_PID: RefreshKnowledgeVectorsResponse(entries=40, stale=3, rebuilt=3),
        BUSY_PID: RefreshKnowledgeVectorsResponse(entries=900, stale=700, rebuilt=500, deferred=200),
    }, log=log)
    vector = _Vector({CODE_ELEMENTS: [("p", f"{LIVE_PID}::python_class/a.A", LIVE_PID, "Class")]})

    result = await _reconcile(monkeypatch, vector=vector, graph=_Graph({}), state=state, rag=rag)

    assert [pid for pid, _ in rag.asked] == [LIVE_PID, BUSY_PID]
    assert state.listed_with_deleting == [False], "a project being deleted has its points purged anyway"
    assert log == [f"refresh {LIVE_PID}", f"refresh {BUSY_PID}", "recorded"]
    assert vector.scrolled, "the points were judged first"
    assert (result.knowledge_stale, result.knowledge_rebuilt, result.knowledge_left,
            result.knowledge_unchecked) == (703, 503, 200, 0)
    assert state.recorded[0].failure == "", "work left for the next pass by the limit is not a problem"


@pytest.mark.asyncio
async def test_one_project_s_refresh_failing_is_named_and_the_others_are_refreshed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unreachable and unable-to-check are both "not checked", never "clean" — and neither costs
    the projects after it their refresh."""
    state = _State(projects=[_project("p-down", "down"), _project("p-blind", "blind"),
                             _project(LIVE_PID, "live")])
    rag = _Rag({
        "p-down": GRPCError(Status.UNAVAILABLE, "rag-service went away"),
        "p-blind": RefreshKnowledgeVectorsResponse(
            failure="the stored vectors' hashes could not be read: qdrant went away",
        ),
        LIVE_PID: RefreshKnowledgeVectorsResponse(entries=10, stale=2, rebuilt=2),
    })

    result = await _reconcile(monkeypatch, vector=_Vector({}), graph=_Graph({}), state=state, rag=rag)

    assert [pid for pid, _ in rag.asked] == ["p-down", "p-blind", LIVE_PID]
    assert (result.knowledge_rebuilt, result.knowledge_unchecked) == (2, 2)
    failure = state.recorded[0].failure
    assert "knowledge vectors of down: the refresh failed" in failure, failure
    assert "knowledge vectors of blind: the stored vectors' hashes could not be read" in failure, failure
    assert "live" not in failure


@pytest.mark.asyncio
async def test_entries_left_stale_by_an_unreadable_body_or_a_failed_write_are_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _State(projects=[_project(LIVE_PID, "live")])
    rag = _Rag({LIVE_PID: RefreshKnowledgeVectorsResponse(
        entries=10, stale=5, rebuilt=2, skipped=2, failed=1,
    )})

    result = await _reconcile(monkeypatch, vector=_Vector({}), graph=_Graph({}), state=state, rag=rag)

    assert (result.knowledge_rebuilt, result.knowledge_left) == (2, 3)
    assert "knowledge vectors of live: 3 left stale (2 with a body that would not load, 1 whose write failed)" in (
        state.recorded[0].failure
    )


@pytest.mark.asyncio
async def test_a_listing_that_failed_is_named_and_the_points_pass_is_still_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vector = _Vector({CODE_ELEMENTS: [("p", f"{LIVE_PID}::endpoint/e", LIVE_PID, "Endpoint")]})
    state = _State(listing_fails=True)
    rag = _Rag()

    await _reconcile(monkeypatch, vector=vector, graph=_Graph({}), state=state, rag=rag)

    assert vector.deleted == {CODE_ELEMENTS: ["p"]}, "the points pass does not depend on the listing"
    assert rag.asked == []
    [recorded] = state.recorded
    assert "knowledge vectors: the projects could not be listed" in recorded.failure, recorded.failure


@pytest.mark.asyncio
async def test_the_refresh_stays_inside_the_pass_s_allowance_and_names_what_it_did_not_reach(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each call is bounded by what is left of the allowance after the record's reserve, and a
    project is not started with less than the floor left: an activity cut off by its own clock
    records nothing and says nothing."""
    budget = vector_reconcile.VECTOR_RECONCILE_BUDGET_S
    reserve, floor = vector_reconcile.REFRESH_RECORD_RESERVE_S, vector_reconcile.REFRESH_FLOOR_S
    clock = _Clock()
    monkeypatch.setattr(vector_reconcile, "time", clock)
    state = _State(projects=[_project(f"p-{n}", f"n{n}") for n in range(4)])
    # Each refresh takes what leaves the next one exactly the floor, then less than it.
    takes = budget - reserve - floor
    rag = _Rag(clock=clock, takes=takes)

    result = await _reconcile(monkeypatch, vector=_Vector({}), graph=_Graph({}), state=state, rag=rag)

    assert [pid for pid, _ in rag.asked] == ["p-0", "p-1"]
    assert [timeout for _, timeout in rag.asked] == [budget - reserve, floor], (
        "each call's deadline is what is left of the allowance, never the stub's whole budget"
    )
    assert result.knowledge_unchecked == 2
    assert "knowledge vectors: 2 project(s) not reached within the pass's allowance" in (
        state.recorded[0].failure
    )
