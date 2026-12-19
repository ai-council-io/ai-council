"""Diagnose the review queue from real stored requests and an independent count of open stock."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import (
    GetKnowledgeReviewHealthRequest,
    GetKnowledgeReviewQueueRequest,
    KnowledgeReviewHealthResponse,
    KnowledgeReviewQueue,
)
from ai_council_proto.ai_council.review.v1 import (
    GetKnowledgeReviewSettingsRequest,
    KnowledgeReviewSettingsResponse,
)
from ai_council_proto.ai_council.state.v1 import ListProjectsResponse, Project
from api_gateway.routes import project_data, review
from api_gateway.schemas.project_data import KnowledgeReviewHealthReport
from graph_service import claim_review_rpcs
from graph_service.domain.claim_review_allocation import INITIAL_CREDITS, ProbeQuota
from graph_service.domain.claim_review_diagnostic_queries import FLOW_CYPHER
from graph_service.domain.claim_review_diagnostics import (
    observe_review_queue,
    review_queue_diagnostics,
    review_queue_diagnostics_by_project,
)
from graph_service.domain.claim_review_fair_storage import write_allocation
from graph_service.domain.claim_review_queue import spent_today
from graph_service.domain.claim_reviews import review_state_fqn
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase
from review_service.domain.knowledge_review_settings import Measurements
from review_service.knowledge_measurements import GraphKnowledgeQueues
from review_service.servicer import ReviewServicer
from starlette.requests import Request

from tests.neo4j_work import WorkCountingRepository, statement_name
from tests.scale_profile import (
    HEADROOM,
    REVIEW_QUEUE_HISTORY_PROBES,
    REVIEW_QUEUE_HISTORY_REQUESTS,
    REVIEW_QUEUE_OPEN_REQUESTS,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Mapping

    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
PID = "kq-diagnostics"
T0 = datetime(2026, 12, 15, tzinfo=UTC)


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncIterator[WorkCountingRepository]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = WorkCountingRepository(driver)
    try:
        async with repo.write_transaction(
            "KnowledgeReviewState", "Branch", "KnowledgeEntry", "KnowledgeRevision",
            "ClaimReviewRequest", "ClaimReviewProbe",
        ) as tx:
            await tx.query(
                "CREATE (:Entity:KnowledgeReviewState {fqn: $state, project_id: $pid})",
                state=review_state_fqn(PID), pid=PID,
            )
        yield repo
    finally:
        await repo.query(
            """MATCH (n:Entity) WHERE n.project_id IN [$pid, 'other-kq']
            CALL (n) { DETACH DELETE n } IN TRANSACTIONS OF 10000 ROWS""",
            pid=PID,
        )
        await repo.close()


async def _requests(graph: Neo4jRepository, label: str, *rows: dict[str, Any]) -> None:
    assert label in {"ClaimReviewRequest", "ClaimReviewProbe"}
    default = {
        "project_id": PID, "status": "pending", "task": "pair", "reasons": ["similar_entry"],
        "line_fqn": PID + "/line", "entry_fqn": PID + "/entry", "other_entry_fqn": PID + "/entry",
        "incarnation": "2", "raised_at": (T0 - timedelta(days=4)).isoformat(), "not_before": T0.isoformat(),
    }
    await graph.query(
        f"UNWIND $rows AS row CREATE (r:Entity:{label}) SET r = row",
        rows=[default | row for row in rows],
    )


class _GraphWire:
    def __init__(self, repo: Neo4jRepository) -> None:
        self._server = GraphServiceImpl(repository=repo)

    async def get_knowledge_review_queue(self, request: GetKnowledgeReviewQueueRequest) -> KnowledgeReviewQueue:
        answer = await self._server.get_knowledge_review_queue(request)
        return KnowledgeReviewQueue().parse(bytes(answer))

    async def get_knowledge_review_health(
        self, request: GetKnowledgeReviewHealthRequest,
    ) -> KnowledgeReviewHealthResponse:
        answer = await self._server.get_knowledge_review_health(request)
        return KnowledgeReviewHealthResponse().parse(bytes(answer))


class _StateWire:
    async def list_projects(self, _request: object) -> ListProjectsResponse:
        project = Project(id=PID, settings_json='{"knowledge_review":{"daily_budget":100}}')
        return ListProjectsResponse(projects=[project])


class _ProjectSettings:
    async def read(self, project_id: str) -> Mapping[str, object]:
        assert project_id == PID
        return {"knowledge_review": {"daily_budget": 100}}

    async def write_section(
        self, project_id: str, section: str, value: Mapping[str, object],
    ) -> Mapping[str, object]:
        del project_id, section, value
        raise AssertionError("reading settings must not write them")


class _Measurements:
    async def of(self, project_id: str) -> Measurements:
        assert project_id == PID
        return Measurements()


class _ReviewWire:
    def __init__(self, provider: GraphKnowledgeQueues) -> None:
        self._server = ReviewServicer(
            reader=object(),  # type: ignore[arg-type] — code review is outside this settings read
            project_settings=_ProjectSettings(), knowledge_measurements=_Measurements(), knowledge_queues=provider,
        )

    async def get_knowledge_review_settings(
        self, request: GetKnowledgeReviewSettingsRequest,
    ) -> KnowledgeReviewSettingsResponse:
        answer = await self._server.get_knowledge_review_settings(request)
        return KnowledgeReviewSettingsResponse().parse(bytes(answer))


async def _wire_input(graph: Neo4jRepository) -> datetime:
    taken = T0 + timedelta(hours=1)
    await graph.query(
        """CREATE (:Entity:Branch {fqn: $pid + '/line', project_id: $pid, status: 'active', incarnation: '2'}),
                  (:Entity:KnowledgeEntry {fqn: $pid + '/entry', project_id: $pid}),
                  (:Entity:KnowledgeEntry {fqn: $pid + '/second', project_id: $pid})""", pid=PID,
    )
    await _requests(graph, "ClaimReviewRequest", *(
        {"fqn": f"pair-{i}", "other_entry_fqn": PID + "/second", "delivered": 2} for i in range(2863)
    ), *(
        {"fqn": f"code-{i}", "task": "code", "reasons": ["code_changed"],
         "asked_whole": False, "taken_at": taken.isoformat() if i < 57 else None} for i in range(879)
    ))
    await _requests(graph, "ClaimReviewProbe", *(
        {"fqn": f"probe-{i}"} for i in range(43)
    ), {"fqn": "waiting-calibration"})
    await observe_review_queue(graph, project_id=PID, now=T0)
    await graph.query(
        """MATCH (p:ClaimReviewProbe {project_id: $pid})
        WHERE p.fqn <> 'waiting-calibration'
        SET p.status = 'answered', p.taken_at = $taken, p.answered_at = $taken""",
        pid=PID, taken=taken.isoformat(),
    )
    async with graph.write_transaction("KnowledgeReviewState") as tx:
        await write_allocation(tx, review_state_fqn(PID), INITIAL_CREDITS, ProbeQuota(T0.isoformat(), 100, 0))
    await graph.query(
        """MATCH (r:ClaimReviewRequest {fqn: 'pair-1'})
        SET r.waiting_for = 'worker', r.cause_at = $mark""",
        mark=(taken - timedelta(minutes=30)).isoformat(),
    )
    await graph.query("MATCH (r:ClaimReviewRequest {fqn: 'pair-0'}) DELETE r")
    await _requests(graph, "ClaimReviewRequest", {"fqn": "replacement", "other_entry_fqn": PID + "/second",
                     "raised_at": taken.isoformat(), "not_before": (taken + timedelta(hours=3)).isoformat()})
    return taken + timedelta(hours=1)


async def test_settings_rpc_carries_the_real_queue_diagnostics(
    graph: Neo4jRepository, monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = await _wire_input(graph)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return now.astimezone(tz)

    monkeypatch.setattr(claim_review_rpcs, "datetime", _Clock)
    wire = _GraphWire(graph)
    provider = GraphKnowledgeQueues(wire)  # type: ignore[arg-type] — real servicer behind the in-process wire
    result = await provider.of(PID, include_diagnostics=True)
    assert result.waiting == 3742
    request = Request({"type": "http", "state": {"user_role": "admin"}, "app": SimpleNamespace(
        state=SimpleNamespace(grpc_pool=SimpleNamespace(graph=wire, state=_StateWire(), review=_ReviewWire(provider))),
    )})
    settings_view = (await review.get_knowledge_review_settings(PID, request)).queue
    health = KnowledgeReviewHealthReport.model_validate(
        await project_data.knowledge_review_health(request), from_attributes=True,
    )
    project = next(project for project in health.projects if project.project_id == PID)
    assert project.queue_controls is not None and project.queue_controls.daily_budget == 100
    assert settings_view.diagnostics is not None and project.diagnostics == settings_view.diagnostics
    assert result.diagnostics is not None
    report = settings_view.diagnostics.model_dump()
    assert report == asdict(result.diagnostics), "an HTTP schema dropped a field the graph sent"
    _assert_wire_facts(report, now)
    assert settings_view.budget_left == 0
    await _assert_lost_diagnostics_are_visible_to_the_check(monkeypatch, request, report)
    await _assert_new_worker_mark_is_reported(graph, wire, now)


async def _assert_lost_diagnostics_are_visible_to_the_check(
    monkeypatch: pytest.MonkeyPatch, request: Request, report: dict[str, Any],
) -> None:
    map_queue = review._work_queue
    with monkeypatch.context() as broken:
        broken.setattr(review, "_work_queue", lambda queue: map_queue(queue).model_copy(update={"diagnostics": None}))
        response = await review.get_knowledge_review_settings(PID, request)
        with pytest.raises(AssertionError, match="diagnostics missing"):
            _check_settings_diagnostics(response.queue, report)


def _check_settings_diagnostics(queue: review.AgentWorkQueueSchema, expected: dict[str, Any]) -> None:
    assert queue.diagnostics is not None, "diagnostics missing from the settings response"
    assert queue.diagnostics.model_dump() == expected


async def _assert_new_worker_mark_is_reported(graph: Neo4jRepository, wire: _GraphWire, now: datetime) -> None:
    mark = (now - timedelta(minutes=1)).isoformat()
    await graph.query("MATCH (r:ClaimReviewRequest {fqn: 'pair-1'}) SET r.cause_at = $mark", mark=mark)
    current = await wire.get_knowledge_review_queue(GetKnowledgeReviewQueueRequest(
        project_id=PID, include_diagnostics=True,
    ))
    assert current.diagnostics is not None
    assert current.diagnostics.worker_unreached_at == mark


def _assert_wire_facts(report: dict[str, Any], now: datetime) -> None:
    assert report["as_of"] == now.isoformat()
    assert report["unique_entries"] == 2
    assert report["stock"]["pair"]["pending"] == 2863
    assert report["stock"]["pair"]["quiet"] == 1
    assert report["stock"]["pair"]["shown_waiting_over_72_h"] == 2862
    assert report["stock"]["code_change"]["pending"] == 879
    assert report["today_spent"] == 100
    assert report["days"][-1]["by_kind"]["code_change"]["within_budget"] == 57
    assert report["days"][-1]["by_kind"]["probe"]["within_budget"] == 43
    assert report["days"][-1]["by_kind"]["pair"]["answered"] is None
    assert report["days"][-2]["by_kind"]["code_change"]["within_budget"] is None
    assert report["balance"]["residual"] == -1
    assert report["worker_unreached_at"] is None
    assert report["probe_share"] == {"daily_budget": 100, "allowance": 20, "exhausted_while_competing": True}


async def test_reconciles_the_stock_and_keeps_unseen_history_unknown(graph: Neo4jRepository) -> None:
    await graph.query(
        """CREATE (:Entity:Branch {fqn: $pid + '/line', project_id: $pid, status: 'active', incarnation: '2'}),
                  (:Entity:KnowledgeEntry {fqn: $pid + '/entry', project_id: $pid})""",
        pid=PID,
    )
    await _requests(
        graph, "ClaimReviewRequest",
        {"fqn": "spent", "taken_at": (T0 - timedelta(days=1)).isoformat()},
        {"fqn": "old-incarnation", "incarnation": "1"},
        {"fqn": "expired", "status": "leased", "lease_until": (T0 - timedelta(seconds=1)).isoformat()},
        {"fqn": "worker", "waiting_for": "worker", "not_before": (T0 + timedelta(hours=4)).isoformat()},
        {"fqn": "reviewed", "delivered": 2},
        {"fqn": "deleted"},
    )
    now = T0 + timedelta(hours=2)
    before = await review_queue_diagnostics(graph, project_id=PID, now=T0)
    assert before.balance is None
    assert before.stock["pair"].leased == 1
    assert before.stock["pair"].ready == 4
    assert before.stock["pair"].deferred == 1
    assert before.stock["pair"].waiting_for_worker == 1
    assert before.stock["pair"].shown_waiting_over_72_h == 1
    assert before.stock["pair"].oldest_ready_age_s == 4 * 86400
    assert before.days[-1].by_kind["pair"].answered is None

    observations = await asyncio.gather(
        observe_review_queue(graph, project_id=PID, now=T0),
        observe_review_queue(graph, project_id=PID, now=T0),
    )
    assert observations.count(True) == 1
    await graph.query(
        """MATCH (r:ClaimReviewRequest {fqn: 'reviewed'})
        SET r.status = 'answered', r.answered_at = $at
        WITH r MATCH (old:ClaimReviewRequest {fqn: 'old-incarnation'})
        SET old.status = 'obsolete', old.obsoleted_at = $at""",
        at=(T0 + timedelta(minutes=5)).isoformat(),
    )
    assert not await observe_review_queue(graph, project_id=PID, now=now)
    after = await review_queue_diagnostics(graph, project_id=PID, now=now)
    assert after.balance is not None
    assert after.observed_stock_by_day[T0.date()] == (T0, 6)
    assert after.balance.observed_change == -2
    assert after.balance.residual == 0
    assert after.last_answer_in_window["pair"] == T0 + timedelta(minutes=5)
    assert after.last_take_in_window["pair"] == T0 - timedelta(days=1)
    assert after.days[-1].by_kind["pair"].answered == 1
    assert after.days[-1].by_kind["pair"].closed_without_model == 1

    await graph.query("MATCH (r:ClaimReviewRequest {fqn: 'deleted'}) DELETE r")
    incomplete = await review_queue_diagnostics(graph, project_id=PID, now=now)
    assert incomplete.balance is not None
    assert incomplete.balance.observed_change == -3
    assert incomplete.balance.residual == -1


async def test_spend_uses_the_real_budget_rules_including_owner_requests(graph: Neo4jRepository) -> None:
    taken = T0 + timedelta(hours=1)
    probe_requested_after_take = taken + timedelta(minutes=15)
    await _requests(
        graph, "ClaimReviewRequest",
        *({"fqn": f"pair-{i}", "taken_at": taken.isoformat()} for i in range(57)),
        {"fqn": "asked", "taken_at": taken.isoformat(), "requested_at": T0.isoformat()},
        {"fqn": "after-utc", "taken_at": (T0 + timedelta(days=1)).isoformat()},
    )
    await _requests(
        graph, "ClaimReviewProbe",
        *({"fqn": f"probe-{i}", "taken_at": taken.isoformat()} for i in range(42)),
        {
            "fqn": "probe-asked-later", "taken_at": taken.isoformat(),
            "requested_at": probe_requested_after_take.isoformat(),
        },
        {"fqn": "probe-asked-before", "taken_at": taken.isoformat(), "requested_at": T0.isoformat()},
    )
    now = taken + timedelta(hours=1)
    result = await review_queue_diagnostics(graph, project_id=PID, now=now, daily_budget=100)
    today = result.days[-1].by_kind
    assert today["pair"].within_budget == 57
    assert today["probe"].within_budget == 43
    assert today["pair"].owner_takes == today["probe"].owner_takes == 1
    assert result.today_spent == 100
    assert result.today_budget_left == 0
    assert today["pair"].answered is None
    at_end = T0 + timedelta(days=1) - timedelta(microseconds=1)
    assert (await review_queue_diagnostics(graph, project_id=PID, now=at_end)).today_spent == 100
    assert (await spent_today(graph, [PID], day=T0.isoformat()))[PID] == 101

async def test_old_attribution_and_reopened_failures_survive_the_utc_boundary(graph: Neo4jRepository) -> None:
    yesterday = T0 - timedelta(minutes=1)
    now = T0 + timedelta(minutes=2)
    await _requests(
        graph, "ClaimReviewRequest",
        {"fqn": "change", "task": "code", "reasons": ["code_changed"], "raised_at": T0.isoformat()},
        {"fqn": "full", "task": "code", "reasons": ["old_base"], "raised_at": yesterday.isoformat()},
        {"fqn": "conflict", "reasons": ["revision_conflict"], "raised_at": T0.isoformat()},
        {"fqn": "asked-whole", "task": "code", "reasons": ["code_changed"], "asked_whole": "True",
         "taken_at": T0.isoformat()},
        {"fqn": "legacy", "task": None, "raised_at": None, "not_before": None},
        {"fqn": "failed", "status": "failed", "cause_at": yesterday.isoformat()},
        {"fqn": "refused", "status": "refused", "closed_at": yesterday.isoformat()},
        {"fqn": "could-not-review", "status": "could_not_review", "closed_at": T0.isoformat()},
        {"fqn": "unplaced-exit", "status": "answered", "raised_at": yesterday.isoformat()},
        {"fqn": "retry", "waiting_for": "retry", "cause_at": yesterday.isoformat()},
        {"fqn": "reopened", "cause_at": yesterday.isoformat(), "reopened_at": T0.isoformat()},
    )
    await _requests(
        graph, "ClaimReviewProbe",
        {"fqn": "old-probe", "status": "answered", "answered_at": yesterday.isoformat()},
        {"fqn": "carried-probe", "status": "answered", "raised_at": T0.isoformat(),
         "answered_at": yesterday.isoformat(), "carried_from": "old-probe"},
    )
    diagnostics = await review_queue_diagnostics(graph, project_id=PID, now=now)
    yesterday_flow, today = diagnostics.days[-2:]
    assert yesterday_flow.date_utc == yesterday.date() and not yesterday_flow.partial
    assert today.date_utc == T0.date() and today.partial
    assert yesterday_flow.by_kind["first_full"].created == 1
    assert yesterday_flow.by_kind["pair"].other_exits == 3
    assert yesterday_flow.by_kind["pair"].unknown_exit_dates == 1
    assert yesterday_flow.by_kind["probe"].answered == 1
    assert today.by_kind["probe"].created is None
    assert today.by_kind["code_change"].created == today.by_kind["revision_conflict"].created == 1
    assert today.by_kind["first_full"].within_budget == 1
    assert today.by_kind["pair"].reopened == 1
    assert today.by_kind["pair"].other_exits == 1
    assert diagnostics.stock["pair"].waiting_for_retry == 1
    assert diagnostics.stock["unattributed"].unknown_dates == 1


async def _history(graph: Neo4jRepository, label: str, count: int) -> None:
    assert label in {"ClaimReviewRequest", "ClaimReviewProbe"}
    stamp = (T0 - timedelta(days=21)).isoformat()
    for start in range(0, count, 10_000):
        await graph.query(
            f"""UNWIND range($start, $end) AS i
            CREATE (:Entity:{label} {{
                fqn: $pid + $label + toString(i), project_id: $pid, raised_at: $stamp,
                task: 'pair', reasons: ['similar_entry'], taken_at: $stamp,
                status: CASE WHEN i % 2 = 0 THEN 'answered' ELSE 'obsolete' END,
                answered_at: CASE WHEN i % 2 = 0 THEN $stamp END,
                obsoleted_at: CASE WHEN i % 2 <> 0 THEN $stamp END
            }})""",
            pid=PID, label=label, start=start, end=min(start + 10_000, count) - 1, stamp=stamp,
        )


async def test_window_does_not_read_ten_times_the_retained_history(graph: WorkCountingRepository) -> None:
    now = T0 + timedelta(hours=2)
    open_count = REVIEW_QUEUE_OPEN_REQUESTS * HEADROOM
    await graph.query(
        """CREATE (:Entity:Branch {fqn: $pid + '/line', project_id: $pid, status: 'active', incarnation: '2'}),
                  (:Entity:KnowledgeEntry {fqn: $pid + '/entry', project_id: $pid})""",
        pid=PID,
    )
    for start in range(0, open_count, 10_000):
        await graph.query(
            """UNWIND range($start, $end) AS i
            CREATE (:Entity:ClaimReviewRequest {fqn: $pid + '/open/' + toString(i), project_id: $pid,
                raised_at: $raised, status: 'pending', task: 'pair', reasons: ['similar_entry'],
                line_fqn: $pid + '/line', incarnation: '2', entry_fqn: $pid + '/entry',
                other_entry_fqn: $pid + '/entry',
                not_before: CASE WHEN i % 4 = 0 THEN $due ELSE $later END})""",
            start=start, end=min(start + 10_000, open_count) - 1, pid=PID,
            raised=(T0 - timedelta(days=16)).isoformat(), due=T0.isoformat(),
            later=(T0 + timedelta(days=1)).isoformat(),
        )
    await _requests(
        graph, "ClaimReviewRequest",
        {"fqn": "control", "raised_at": T0.isoformat(), "status": "answered", "answered_at": T0.isoformat()},
        {"fqn": "other", "project_id": "other-kq", "raised_at": T0.isoformat(), "taken_at": T0.isoformat()},
    )
    async with graph.counting(PID) as before:
        initial = await review_queue_diagnostics(graph, project_id=PID, now=now)
        initial_batch = await review_queue_diagnostics_by_project(graph, [PID, "other-kq"], now=now)
    await _history(graph, "ClaimReviewRequest", HEADROOM * REVIEW_QUEUE_HISTORY_REQUESTS)
    await _history(graph, "ClaimReviewProbe", HEADROOM * REVIEW_QUEUE_HISTORY_PROBES)
    async with graph.counting(PID) as after:
        with_history = await review_queue_diagnostics(graph, project_id=PID, now=now)
        batch_with_history = await review_queue_diagnostics_by_project(graph, [PID, "other-kq"], now=now)

    assert initial.stock["pair"].ready == open_count // 4
    assert initial.stock["pair"].deferred == open_count * 3 // 4
    assert initial.days[-1].by_kind["pair"].answered == 1
    assert initial.today_spent == 0
    assert with_history == initial
    assert initial_batch[PID] == initial
    assert initial_batch["other-kq"].today_spent == 1
    assert batch_with_history == initial_batch
    flow = statement_name(FLOW_CYPHER)
    print(f"PROFILE {before.hits_by_statement} -> {after.hits_by_statement}")
    assert not after.store_wide
    assert after.by_statement == before.by_statement
    assert after.hits_by_statement[flow] <= before.hits_by_statement[flow] + 30
    assert after.db_hits <= before.db_hits * 1.05
