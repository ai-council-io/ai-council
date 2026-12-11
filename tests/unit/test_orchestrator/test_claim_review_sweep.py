"""The knowledge-review sweep (ADR-195, KC-2.3): armed on the shipped configuration, one pass over
every project, and one project's failure stops nobody else's sweep.

The general gates read their rosters from ``main.py`` and cover this schedule too (registration,
switch, fail-fast, deadlines, replay); this file pins what is particular to it.
"""
from __future__ import annotations

import logging
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from ai_council_proto.ai_council.common.v1 import Fqn
from ai_council_proto.ai_council.graph.v1 import (
    CarryCandidate,
    CarryClaimReviewsResponse,
    CarryGround,
    CompletePendingChecksResponse,
    ConfirmRaisesResponse,
    EntryToPair,
    KnowledgeReviewCalibrationDrawn,
    ListCarryCandidatesResponse,
    ListEntriesToPairResponse,
    ListPendingChecksResponse,
    ListUnconfirmedRaisesResponse,
    PendingCheck,
    RaisePairReviewsResponse,
    SweepClaimReviewsResponse,
    UnconfirmedRaise,
)
from ai_council_proto.ai_council.state.v1 import Repository
from ai_council_proto.ai_council.telemetry.v1 import KnowledgeAccessEntry, ListKnowledgeAccessResponse
from ai_council_proto.ai_council.vector.v1 import (
    BulkFetchVectorsResponse,
    FetchedVector,
    SearchResponse,
    SearchResult,
)
from ai_council_shared.embedding_model import BGE_SMALL_EN, MULTILINGUAL_E5_LARGE, model_for
from ai_council_shared.grpc_client import deadline_for_budget
from ai_council_shared.knowledge_ids import knowledge_point_id
from ai_council_shared.retrieval_floors import pair_candidate_floor_for_model
from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION
from orchestrator_service.activities import claim_review_sweep
from orchestrator_service.activities.knowledge_review import KnowledgeReviewer
from orchestrator_service.config import Settings, settings
from orchestrator_service.main import (
    CLAIM_REVIEW_SWEEP_SCHEDULE_ID,
    ensure_claim_review_sweep_schedule,
)

pytestmark = pytest.mark.requirement("R-KR-04", "R-KR-37")

REPO = Path(__file__).resolve().parents[3]
_SWITCH = "AI_COUNCIL_CLAIM_REVIEW_SWEEP_ENABLED"


class TestTheSweepIsArmedOnTheShippedConfiguration:
    """R-KR-37: review is raised by this sweep and nothing else — off by default is never."""

    def test_the_setting_defaults_on(self) -> None:
        assert Settings.model_fields["claim_review_sweep_enabled"].default is True

    def test_compose_does_not_switch_it_off(self) -> None:
        compose = (REPO / "infrastructure" / "docker-compose.yml").read_text()
        defaults = re.findall(rf"{_SWITCH}:\s*\$\{{{_SWITCH}:-(\w+)\}}", compose)
        assert defaults == ["true"], defaults

    def test_the_switch_is_documented_for_an_operator(self) -> None:
        assert _SWITCH in (REPO / "infrastructure" / ".env.example").read_text()


class _FakeClient:
    def __init__(self) -> None:
        self.created: list[tuple[str, object]] = []
        self.deleted: list[str] = []

    async def create_schedule(self, schedule_id: str, schedule: object) -> None:
        self.created.append((schedule_id, schedule))

    def get_schedule_handle(self, schedule_id: str) -> _FakeHandle:
        return _FakeHandle(self, schedule_id)


class _FakeHandle:
    def __init__(self, client: _FakeClient, schedule_id: str) -> None:
        self._client, self._schedule_id = client, schedule_id

    async def delete(self) -> None:
        self._client.deleted.append(self._schedule_id)


@pytest.mark.asyncio
async def test_switching_it_off_removes_the_schedule(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "claim_review_sweep_enabled", False)
    client = _FakeClient()

    await ensure_claim_review_sweep_schedule(client)  # type: ignore[arg-type]

    assert (client.created, client.deleted) == ([], [CLAIM_REVIEW_SWEEP_SCHEDULE_ID])


@pytest.mark.asyncio
async def test_switched_on_it_fires_the_sweep_at_the_configured_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "claim_review_sweep_enabled", True)
    monkeypatch.setattr(settings, "claim_review_sweep_interval_seconds", 1234)
    client = _FakeClient()

    await ensure_claim_review_sweep_schedule(client)  # type: ignore[arg-type]

    assert [sid for sid, _ in client.created] == [CLAIM_REVIEW_SWEEP_SCHEDULE_ID]
    schedule = client.created[0][1]
    assert schedule.action.workflow == "ClaimReviewSweepWorkflow"  # type: ignore[attr-defined]
    assert schedule.action.id == f"{CLAIM_REVIEW_SWEEP_SCHEDULE_ID}-workflow"  # type: ignore[attr-defined]
    [interval] = schedule.spec.intervals  # type: ignore[attr-defined]
    assert interval.every.total_seconds() == 1234  # noqa: PLR2004


@dataclass
class _Project:
    id: str
    #: state-service's rows of the project's repositories, as `ListProjects` carries them (KR-12 reads
    #: each one's directory name from here).
    repositories: list[Any] = field(default_factory=list)


@dataclass
class _Graph:
    """graph-service's SweepClaimReviews, answering per project — or failing for the ones named."""

    failing: set[str] = field(default_factory=set)
    asked: list[Any] = field(default_factory=list)
    #: What a project's sweep answers, when a test says; else two raised, one already, one obsoleted,
    #: three closed out of scope.
    answers: dict[str, SweepClaimReviewsResponse] = field(default_factory=dict)
    #: review-service, as the sweep reads each project's switch (KC-2.18): projects switched off,
    #: projects whose settings it cannot give, and every read with its transport deadline.
    off: set[str] = field(default_factory=set)
    unread: set[str] = field(default_factory=set)
    controls_asked: list[tuple[str, float | None]] = field(default_factory=list)
    #: KC-2.20: what each project lists to compare, and every raise of pair asks.
    to_pair: dict[str, list[EntryToPair]] = field(default_factory=dict)
    raised: list[Any] = field(default_factory=list)
    #: KR-12: what each project offers to the carry, every finding sent back, and the projects whose
    #: listing fails.
    to_carry: dict[str, list[CarryCandidate]] = field(default_factory=dict)
    carried: list[Any] = field(default_factory=list)
    carry_failing: set[str] = field(default_factory=set)
    carry_listed: list[str] = field(default_factory=list)
    #: KR-14: what each project lists to complete, every answer git gave sent back, the projects whose
    #: listing fails — and the order the pass asked graph-service in.
    pending: dict[str, list[PendingCheck]] = field(default_factory=dict)
    completed: list[Any] = field(default_factory=list)
    measure_failing: set[str] = field(default_factory=set)
    calls: list[str] = field(default_factory=list)
    #: KR-17: the code tasks each project lists for git to judge, every answer sent back, and the
    #: projects whose listing fails.
    unjudged: dict[str, list[UnconfirmedRaise]] = field(default_factory=dict)
    confirmed: list[Any] = field(default_factory=list)
    confirm_failing: set[str] = field(default_factory=set)

    async def sweep_claim_reviews(self, request: Any) -> SweepClaimReviewsResponse:  # noqa: ANN401
        self.asked.append(request)
        self.calls.append(f"sweep {request.project_id}")
        if request.project_id in self.failing:
            raise ConnectionRefusedError("graph-service is restarting")
        return self.answers.get(request.project_id) or SweepClaimReviewsResponse(
            raised=2, already=1, obsoleted=1, closed=3, paused=request.paused,
        )

    async def list_entries_to_pair(self, request: Any) -> ListEntriesToPairResponse:  # noqa: ANN401
        return ListEntriesToPairResponse(items=self.to_pair.get(request.project_id, []))

    async def raise_pair_reviews(self, request: Any) -> RaisePairReviewsResponse:  # noqa: ANN401
        self.raised.append(request)
        return RaisePairReviewsResponse(
            compared=len(request.items), raised=sum(len(i.candidates) for i in request.items),
        )

    async def list_carry_candidates(self, request: Any) -> ListCarryCandidatesResponse:  # noqa: ANN401
        self.carry_listed.append(request.project_id)
        self.calls.append(f"carry {request.project_id}")
        if request.project_id in self.carry_failing:
            raise RuntimeError("the listing broke")
        return ListCarryCandidatesResponse(candidates=self.to_carry.get(request.project_id, []))

    async def carry_claim_reviews(self, request: Any) -> CarryClaimReviewsResponse:  # noqa: ANN401
        self.carried.append(request)
        found = sum(1 for v in request.verdicts if v.found)
        return CarryClaimReviewsResponse(carried=found, refused=len(request.verdicts) - found)

    async def list_pending_checks(self, request: Any) -> ListPendingChecksResponse:  # noqa: ANN401
        self.calls.append(f"pending {request.project_id}")
        if request.project_id in self.measure_failing:
            raise RuntimeError("the listing broke")
        return ListPendingChecksResponse(checks=self.pending.get(request.project_id, []))

    async def complete_pending_checks(self, request: Any) -> CompletePendingChecksResponse:  # noqa: ANN401
        self.completed.append(request)
        unreadable = sum(1 for r in request.results if r.unreadable_reason)
        return CompletePendingChecksResponse(measured=len(request.results) - unreadable, unreadable=unreadable)

    async def list_unconfirmed_raises(self, request: Any) -> ListUnconfirmedRaisesResponse:  # noqa: ANN401
        self.calls.append(f"unconfirmed {request.project_id}")
        if request.project_id in self.confirm_failing:
            raise RuntimeError("the listing broke")
        return ListUnconfirmedRaisesResponse(raises=self.unjudged.get(request.project_id, []))

    async def confirm_raises(self, request: Any) -> ConfirmRaisesResponse:  # noqa: ANN401
        """Judged as graph-service would on a line whose moved code sits in ``ai-council/n.py``."""
        self.confirmed.append(request)
        unreadable = sum(1 for f in request.findings if f.unreadable_reason)
        confirmed = sum(1 for f in request.findings if "ai-council/n.py" in f.changed_paths)
        unconfirmed = len(request.findings) - unreadable - confirmed
        return ConfirmRaisesResponse(
            confirmed=confirmed, unconfirmed=unconfirmed, unreadable=unreadable, closed=unconfirmed,
        )

    async def controls(self, project_id: str, *, timeout: float | None) -> KnowledgeReviewer:
        self.controls_asked.append((project_id, timeout))
        if project_id in self.unread:
            raise ConnectionRefusedError("review-service is restarting")
        return KnowledgeReviewer(model="m", enabled=project_id not in self.off)


@dataclass
class _Vector:
    """vector-service as `tests/integration/test_a_point_s_neighbours_never_include_the_point_qdrant.py`
    measures it against a real Qdrant: a search by a point id answers the point's neighbours WITHOUT the
    point, a point that is not there answers nothing, and a bulk fetch names exactly the points that are
    there. ``neighbours`` holds the indexed entries — each with the neighbours a test gives it."""

    neighbours: dict[str, list[tuple[str, float]]] = field(default_factory=dict)
    asked: list[Any] = field(default_factory=list)
    fetched: list[Any] = field(default_factory=list)
    #: The model of the generation serving the index, which a real answer names (ADR-199).
    model: str = model_for(KNOWLEDGE_COLLECTION).name

    async def search(self, request: Any) -> SearchResponse:  # noqa: ANN401
        self.asked.append(request)
        entry = next((f for f in self.neighbours if knowledge_point_id(f) == request.point_id), "")
        return SearchResponse(results=[
            SearchResult(fqn=Fqn(value=fqn), score=score)
            for fqn, score in sorted(self.neighbours.get(entry, []), key=lambda n: -n[1]) if fqn != entry
        ], model=self.model)

    async def bulk_fetch_vectors(self, request: Any) -> BulkFetchVectorsResponse:  # noqa: ANN401
        self.fetched.append(request)
        present = {knowledge_point_id(f) for f in self.neighbours}
        return BulkFetchVectorsResponse(vectors=[FetchedVector(id=i) for i in request.point_ids if i in present])


@dataclass
class _Telemetry:
    """telemetry-service's access aggregate: each project's entries as `ListKnowledgeAccess` answers
    them — the message itself, every channel apart, by the hashed address it keeps — or a failure for
    the projects named."""

    entries: dict[str, list[KnowledgeAccessEntry]] = field(default_factory=dict)
    failing: set[str] = field(default_factory=set)
    asked: list[Any] = field(default_factory=list)

    async def list_knowledge_access(self, request: Any) -> ListKnowledgeAccessResponse:  # noqa: ANN401
        self.asked.append(request)
        if request.project_id in self.failing:
            raise ConnectionRefusedError("telemetry-service is restarting")
        return ListKnowledgeAccessResponse(entries=self.entries.get(request.project_id, []))


@pytest.fixture
def vector() -> _Vector:
    return _Vector()


@pytest.fixture
def telemetry() -> _Telemetry:
    return _Telemetry()


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, vector: _Vector, telemetry: _Telemetry) -> _Graph:
    graph = _Graph(failing={"p2"})

    def stub(cls: type, host: str, timeout: float | None = None) -> tuple[object, object]:
        _ = host, timeout
        served = {"GraphServiceStub": graph, "VectorServiceStub": vector, "TelemetryServiceStub": telemetry}
        return served.get(cls.__name__, object()), object()

    async def projects(state: object, *, include_deleting: bool) -> list[_Project]:
        _ = state
        assert include_deleting is False, "a project being deleted is not swept"
        return [_Project("p1"), _Project("p2"), _Project("p3")]

    async def close(channel: object) -> None:
        _ = channel

    monkeypatch.setattr(claim_review_sweep, "create_stub", stub)
    monkeypatch.setattr(claim_review_sweep, "every_project", projects)
    monkeypatch.setattr(claim_review_sweep, "close_channel_safely", close)
    monkeypatch.setattr(claim_review_sweep, "knowledge_review_controls", graph.controls)
    monkeypatch.setattr(claim_review_sweep.activity, "heartbeat", lambda *a: None)
    return graph


@pytest.mark.asyncio
async def test_every_project_is_swept_and_one_failure_stops_nobody(world: _Graph) -> None:
    result = await claim_review_sweep.sweep_claim_reviews()

    asked = [r.project_id for r in world.asked]
    assert asked == ["p1", "p2", "p2", "p2", "p3"], (
        "a refused connection is asked again, and the project after a failing one is still swept"
    )
    assert (result.projects, result.raised, result.already, result.obsoleted) == (3, 4, 2, 2)
    assert result.closed_out_of_scope == 6, "requests closed out of scope are counted across projects"
    assert len(result.failed) == 1 and result.failed[0].startswith("p2: ")
    assert {r.quiet_window_seconds for r in world.asked} == {settings.claim_review_quiet_window_seconds}
    assert {r.code_quiet_window_seconds for r in world.asked} == {
        settings.claim_review_code_quiet_window_seconds,
    }, "KR-6: the code window travels with every project's sweep, from the setting"
    assert {r.paused for r in world.asked} == {False}, "nobody switched their review off"


@pytest.mark.asyncio
@pytest.mark.requirement("R-KR-20")
async def test_the_pass_says_which_measurements_it_drew_and_closed(world: _Graph) -> None:
    closed = ["p0::knowledge-review-calibration/old"]
    world.answers = {
        "p1": SweepClaimReviewsResponse(
            # A set drawn again under the same reviewer (KC-2.36): its fixtures asked, the rest carried.
            calibration=KnowledgeReviewCalibrationDrawn(
                built=True, calibration_fqn="p1::knowledge-review-calibration/x", probes=371,
                replaced=27, judged=133, code_outdated=26, code_holds=38, fixtures=115, carried=256,
            ),
            calibrations_closed=closed,
        ),
        "p3": SweepClaimReviewsResponse(
            calibration=KnowledgeReviewCalibrationDrawn(built=False, reason="nothing declared"),
            calibrations_closed=closed,
        ),
    }

    result = await claim_review_sweep.sweep_claim_reviews()

    assert result.calibrations_drawn == [
        "p1::knowledge-review-calibration/x: 371 probes — pairs 27 replaced and 133 judged, code 26 outdated "
        "and 38 holding, 115 fixtures; 256 answers carried from the set before",
        "p3: nothing declared",
    ]
    assert result.calibrations_closed == ["p0::knowledge-review-calibration/old"]


@pytest.mark.asyncio
@pytest.mark.requirement("R-KR-50")
async def test_the_pass_says_how_many_pair_tasks_it_turned_to_their_newer_entry(
    world: _Graph, caplog: pytest.LogCaptureFixture,
) -> None:
    world.failing = set()
    world.answers = {
        "p1": SweepClaimReviewsResponse(pairs_reoriented=2),
        "p3": SweepClaimReviewsResponse(pairs_reoriented=1),
    }

    with caplog.at_level(logging.INFO, logger=claim_review_sweep.logger.name):
        result = await claim_review_sweep.sweep_claim_reviews()

    assert result.pairs_reoriented == 3  # noqa: PLR2004
    assert "moved=0 reoriented=3 " in caplog.text, "the pass's line does not say what it turned"


@pytest.mark.asyncio
@pytest.mark.requirement("R-KR-58")
async def test_the_pass_says_how_many_positions_the_code_does_not_check(
    world: _Graph, caplog: pytest.LogCaptureFixture,
) -> None:
    """A decision and a measurement take no code task (R-KR-58). The pass says how many positions
    it passed over — said even at zero, so «the rule spared nothing today» and «the rule is not
    running» cannot read alike."""
    world.failing = set()
    world.answers = {
        "p1": SweepClaimReviewsResponse(kind_exempt=7),
        "p3": SweepClaimReviewsResponse(kind_exempt=5),
    }

    with caplog.at_level(logging.INFO, logger=claim_review_sweep.logger.name):
        result = await claim_review_sweep.sweep_claim_reviews()

    assert result.kind_exempt == 12  # noqa: PLR2004
    assert "kind_exempt=12" in caplog.text, "the pass's line does not say what the code does not check"


def test_the_quiet_window_defaults_to_ten_minutes() -> None:
    assert Settings.model_fields["claim_review_quiet_window_seconds"].default == 600  # noqa: PLR2004


class TestTheDeliveryWindowIsOnTheShippedConfiguration:
    """KR-9: the queue weighs what the hook showed whole in the last fourteen days, with nothing
    switched on — the setting, what compose passes and what an operator is told are one number."""

    _VAR = "AI_COUNCIL_CLAIM_REVIEW_DELIVERY_WINDOW_DAYS"

    def test_the_setting_defaults_to_fourteen_days(self) -> None:
        assert Settings.model_fields["claim_review_delivery_window_days"].default == 14  # noqa: PLR2004

    def test_compose_ships_the_same_number(self) -> None:
        compose = (REPO / "infrastructure" / "docker-compose.yml").read_text()
        defaults = re.findall(rf"{self._VAR}:\s*\$\{{{self._VAR}:-(\d+)\}}", compose)
        assert defaults == [
            str(Settings.model_fields["claim_review_delivery_window_days"].default),
        ], defaults

    def test_an_operator_is_told_about_it(self) -> None:
        assert self._VAR in (REPO / "infrastructure" / ".env.example").read_text()


class TestTheCodeWindowIsOnTheShippedConfiguration:
    """KR-6: a code task waits six hours after the commit that raised it, with nothing switched on
    — the setting, what compose passes and what an operator is told are one number."""

    _VAR = "AI_COUNCIL_CLAIM_REVIEW_CODE_QUIET_WINDOW_SECONDS"

    def test_the_setting_defaults_to_six_hours(self) -> None:
        default = Settings.model_fields["claim_review_code_quiet_window_seconds"].default
        assert default == 21_600  # noqa: PLR2004

    def test_compose_ships_the_same_number(self) -> None:
        compose = (REPO / "infrastructure" / "docker-compose.yml").read_text()
        defaults = re.findall(rf"{self._VAR}:\s*\$\{{{self._VAR}:-(\d+)\}}", compose)
        assert defaults == [
            str(Settings.model_fields["claim_review_code_quiet_window_seconds"].default),
        ], defaults

    def test_an_operator_is_told_about_it(self) -> None:
        assert self._VAR in (REPO / "infrastructure" / ".env.example").read_text()

    @pytest.mark.asyncio
    async def test_a_pair_ask_carries_no_code_window(self, world: _Graph, vector: _Vector) -> None:
        """The control on the assertion above: pairs have no code event, so the field is absent from
        their message by construction rather than left at zero by an oversight."""
        world.failing = set()
        world.to_pair = {"p1": [
            EntryToPair(entry_fqn=E1, line_fqn="p1::branch/r/main", entry_hash="h1"),
        ]}
        vector.neighbours = {E1: [(OLD, 0.9)]}

        await claim_review_sweep.sweep_claim_reviews()

        assert world.raised, "the pass compared nothing, so this proves nothing"
        assert not any(
            hasattr(ask, "code_quiet_window_seconds") for ask in world.raised
        ), "RaisePairReviewsRequest must not grow a field nothing produces"


@pytest.mark.asyncio
@pytest.mark.requirement("R-KR-52")
async def test_a_project_that_switched_its_review_off_is_swept_as_paused(world: _Graph) -> None:
    world.failing, world.off = set(), {"p1"}

    result = await claim_review_sweep.sweep_claim_reviews()

    assert {r.project_id: r.paused for r in world.asked} == {"p1": True, "p2": False, "p3": False}
    assert (result.projects, result.paused, result.failed) == (3, 1, [])
    deadline = deadline_for_budget(claim_review_sweep.CLAIM_REVIEW_SWEEP_BUDGET_S)
    assert {timeout for _, timeout in world.controls_asked} == {deadline}, (
        "the switch is read under the sweep's own budget (case 4)"
    )


@pytest.mark.asyncio
@pytest.mark.requirement("R-KR-52")
async def test_a_project_whose_switch_cannot_be_read_is_not_swept_and_is_named(world: _Graph) -> None:
    """Unknown is neither on nor off: sweeping it either way would move its health wrongly."""
    world.failing, world.unread = set(), {"p2"}

    result = await claim_review_sweep.sweep_claim_reviews()

    assert [r.project_id for r in world.asked] == ["p1", "p3"]
    assert [pid for pid, _ in world.controls_asked].count("p2") == 3, "asked again across a restart"
    [failed] = result.failed
    assert failed.startswith("p2: its knowledge review settings could not be read")
    assert "review-service is restarting" in failed


class TestTheQueueGoesFirstToWhatTheHookShowedWhole:
    """KR-9, R-KR-07: graph-service queues first the requests whose entry the hook showed agents whole
    or quoted in the last `claim_review_delivery_window_days` days, and the weights are telemetry's —
    read before each project's sweep, as telemetry keeps them (hashed addresses)."""

    pytestmark = pytest.mark.requirement("R-KR-07")

    READ, LISTED, NAMED = "p1::knowledge/note/hread", "p1::knowledge/note/hlisted", "p1::knowledge/note/hnamed"

    def _entries(self) -> list[KnowledgeAccessEntry]:
        """Three entries the channels tell apart: one the hook showed whole and quoted (and a tool
        named, and the hook named), one only tools named — `list_knowledge` titles, 68 % of
        `tool_count` (measured 2026-10-21) — and one the hook delivered by name only."""
        return [
            KnowledgeAccessEntry(
                fqn=self.READ, access_count=50, tool_count=30, hook_count=20,
                shown_whole=3, shown_quoted=2, shown_named=7, not_shown=1,
            ),
            KnowledgeAccessEntry(fqn=self.LISTED, access_count=40, tool_count=40),
            KnowledgeAccessEntry(fqn=self.NAMED, access_count=6, hook_count=6, shown_named=6),
        ]

    @pytest.mark.asyncio
    async def test_the_weight_is_what_the_hook_showed_whole_or_quoted(
        self, world: _Graph, telemetry: _Telemetry,
    ) -> None:
        """Not `tool_count` (any MCP tool that named the entry, with no tier of what it showed), not
        `access_count` (lifetime, both channels), not `shown_named` (a name carries no stale text)."""
        world.failing = set()
        telemetry.entries = {"p1": self._entries(), "p3": []}

        await claim_review_sweep.sweep_claim_reviews()

        handed = {r.project_id: dict(r.deliveries.by_identifier) for r in world.asked}
        assert handed == {"p1": {self.READ: 5}, "p2": {}, "p3": {}}
        assert [(a.project_id, a.limit) for a in telemetry.asked] == [("p1", 0), ("p2", 0), ("p3", 0)], (
            "every row the aggregate gives, one read per project"
        )
        assert {a.scope.all_companies for a in telemetry.asked} == {True}, (
            "a sweep has no tenant: the lens is every company, narrowed to the project (ADR-065)"
        )

    @pytest.mark.asyncio
    async def test_the_window_is_the_setting_s_and_travels_with_the_weights(
        self, world: _Graph, telemetry: _Telemetry, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The aggregate is read over the setting's window, and graph-service is told which window the
        weights cover — the page says «in the last N days» from it, never from a number of its own."""
        monkeypatch.setattr(settings, "claim_review_delivery_window_days", 3)
        world.failing = set()
        telemetry.entries = {"p1": self._entries()}

        await claim_review_sweep.sweep_claim_reviews()

        assert {a.window_days for a in telemetry.asked} == {3}
        assert {r.deliveries.window_days for r in world.asked} == {3}

    @pytest.mark.asyncio
    async def test_a_pair_task_is_weighed_by_the_same_reading(
        self, world: _Graph, telemetry: _Telemetry, vector: _Vector,
    ) -> None:
        """Pairs are raised after the sweep (`RaisePairReviews`) and carry the weights the sweep read;
        a project whose counts could not be read raises its pairs with none, as its sweep did."""
        world.failing, telemetry.failing = set(), {"p3"}
        telemetry.entries = {"p1": self._entries()}
        world.to_pair = {
            pid: [EntryToPair(entry_fqn=f"{pid}::knowledge/note/e", line_fqn=f"{pid}::branch/r/main", entry_hash="h")]
            for pid in ("p1", "p3")
        }
        vector.neighbours = {
            f"{pid}::knowledge/note/e": [(f"{pid}::knowledge/note/other", 0.95)] for pid in ("p1", "p3")
        }

        await claim_review_sweep.sweep_claim_reviews()

        weights = {r.project_id: r.deliveries for r in world.raised}
        assert set(weights) == {"p1", "p3"}, "both projects raised their pairs"
        assert dict(weights["p1"].by_identifier) == {self.READ: 5}
        assert weights["p1"].window_days == settings.claim_review_delivery_window_days
        assert weights["p3"] is None, "unread is not «nobody read anything»"

    @pytest.mark.asyncio
    async def test_counts_that_cannot_be_read_queue_no_old_base_and_are_named(
        self, world: _Graph, telemetry: _Telemetry,
    ) -> None:
        """Unread is not «nobody read anything»: that would queue the old base in an order nobody
        asked for. The project is still swept for everything else."""
        world.failing, telemetry.failing = set(), {"p3"}

        result = await claim_review_sweep.sweep_claim_reviews()

        assert {r.project_id: r.deliveries is None for r in world.asked} == {"p1": False, "p2": False, "p3": True}
        assert [a.project_id for a in telemetry.asked].count("p3") == 3, "asked again across a restart"
        [skipped] = result.old_base_skipped
        assert skipped.startswith("p3: the delivery counts could not be read")
        assert "telemetry-service is restarting" in skipped
        assert result.failed == [], "the rest of the project's sweep ran"

    @pytest.mark.asyncio
    async def test_a_switched_off_project_s_counts_are_not_read(self, world: _Graph, telemetry: _Telemetry) -> None:
        world.failing, world.off = set(), {"p1"}

        result = await claim_review_sweep.sweep_claim_reviews()

        assert [a.project_id for a in telemetry.asked] == ["p2", "p3"]
        assert result.old_base_skipped == [], "a paused sweep raises nothing, the old base included"

    @pytest.mark.asyncio
    async def test_what_the_old_base_did_reaches_the_result(self, world: _Graph) -> None:
        world.failing = set()
        world.answers = {
            "p1": SweepClaimReviewsResponse(
                found={"old_base": 5, "code_changed": 1}, old_base_left=2, old_base_waiting=3,
            ),
            "p3": SweepClaimReviewsResponse(
                found={"old_base": 1}, old_base_waiting=4, old_base_skipped="graph said why",
            ),
        }

        result = await claim_review_sweep.sweep_claim_reviews()

        assert (result.old_base_queued, result.old_base_left, result.old_base_waiting) == (6, 2, 7)
        assert result.old_base_skipped == ["p3: graph said why"]


E1, E2, OLD = "p1::knowledge/note/e1", "p1::knowledge/note/e2", "p1::knowledge/note/old"


@pytest.mark.asyncio
@pytest.mark.requirement("R-KR-01", "R-KR-43")
async def test_new_entries_are_compared_with_their_nearest_neighbours(world: _Graph, vector: _Vector) -> None:
    """KC-2.20: each listed entry's neighbours come from the index by the entry's own vector, above
    the model's pair bar; the entry itself and points that are not knowledge are not candidates."""
    world.failing = set()
    world.to_pair = {"p1": [EntryToPair(entry_fqn=E1, line_fqn="p1::branch/r/main", entry_hash="h1")]}
    below = pair_candidate_floor_for_model(model_for(KNOWLEDGE_COLLECTION).name) - 0.01
    vector.neighbours = {E1: [(OLD, 0.9), ("p1::python_function/m.f", 0.88), (E2, below)]}

    result = await claim_review_sweep.sweep_claim_reviews()

    [fetch] = vector.fetched
    assert (fetch.collection_name, list(fetch.point_ids)) == (KNOWLEDGE_COLLECTION, [knowledge_point_id(E1)])
    [search] = vector.asked
    assert (search.collection_name, search.point_id, search.filter) == (
        KNOWLEDGE_COLLECTION, knowledge_point_id(E1), {"project_id": "p1"},
    )
    [raise_] = world.raised
    [item] = raise_.items
    assert [(c.entry_fqn, round(c.score, 2)) for c in item.candidates] == [(OLD, 0.9)]
    assert (item.line_fqn, item.entry_hash) == ("p1::branch/r/main", "h1")
    assert (result.pairs_compared, result.pairs_raised, result.failed) == (1, 1, [])


@pytest.mark.asyncio
async def test_an_entry_with_no_vector_yet_is_not_compared(world: _Graph, vector: _Vector) -> None:
    """Whether an entry has a point is the bulk fetch's answer — a search by a point id answers the
    point's neighbours without the point, and a missing point with nothing, so its answer cannot tell.
    Recording an unindexed entry compared with nothing would lose its comparison for good."""
    world.failing = set()
    world.to_pair = {"p1": [
        EntryToPair(entry_fqn=E1, line_fqn="p1::branch/r/main", entry_hash="h1"),
        EntryToPair(entry_fqn=E2, line_fqn="p1::branch/r/main", entry_hash="h1"),
    ]}
    vector.neighbours = {E1: [(OLD, 0.9)]}

    result = await claim_review_sweep.sweep_claim_reviews()

    [raise_] = world.raised
    assert [i.entry_fqn for i in raise_.items] == [E1]
    assert [r.point_id for r in vector.asked] == [knowledge_point_id(E1)], "an unindexed entry is not searched"
    assert result.pairs_unindexed == 1


@pytest.mark.asyncio
async def test_an_indexed_entry_with_no_neighbour_above_the_bar_is_compared_with_nothing(
    world: _Graph, vector: _Vector,
) -> None:
    """The stand on 2026-10-07: every new entry was taken for unindexed because its own point was not
    in the answer, and no pair was ever raised. Indexed and alone is a comparison — recorded, nothing
    raised — not a missing vector."""
    world.failing = set()
    world.to_pair = {"p1": [EntryToPair(entry_fqn=E1, line_fqn="p1::branch/r/main", entry_hash="h1")]}
    vector.neighbours = {E1: []}

    result = await claim_review_sweep.sweep_claim_reviews()

    [raise_] = world.raised
    [item] = raise_.items
    assert (item.entry_fqn, list(item.candidates)) == (E1, [])
    assert result.pairs_unindexed == 0


@pytest.mark.asyncio
async def test_a_switched_off_project_compares_nothing(world: _Graph, vector: _Vector) -> None:
    world.failing, world.off = set(), {"p1"}
    world.to_pair = {"p1": [EntryToPair(entry_fqn=E1, line_fqn="p1::branch/r/main", entry_hash="h1")]}

    await claim_review_sweep.sweep_claim_reviews()

    assert (vector.asked, world.raised) == ([], [])


@pytest.mark.asyncio
@pytest.mark.requirement("R-KR-01")
async def test_the_pair_bar_is_the_answering_models_not_the_registrys(world: _Graph, vector: _Vector) -> None:
    """ADR-199: during a move the registry names one model and the generation serving the index
    another; the cosines are on the generation's scale, so its bar decides. 0.85 clears bge-small's
    0.815 and not e5-large's 0.886: the registry says bge, the answer says e5 — no pair is asked."""
    world.failing = set()
    world.to_pair = {"p1": [EntryToPair(entry_fqn=E1, line_fqn="p1::branch/r/main", entry_hash="h1")]}
    vector.neighbours = {E1: [(OLD, 0.85)]}
    vector.model = MULTILINGUAL_E5_LARGE.name

    await claim_review_sweep.sweep_claim_reviews()

    [raise_] = world.raised
    [item] = raise_.items
    assert item.candidates == [], "an e5 cosine was read on bge-small's scale"


@pytest.mark.asyncio
async def test_the_control_on_the_registered_model_asks_the_same_pair(world: _Graph, vector: _Vector) -> None:
    world.failing = set()
    world.to_pair = {"p1": [EntryToPair(entry_fqn=E1, line_fqn="p1::branch/r/main", entry_hash="h1")]}
    vector.neighbours = {E1: [(OLD, 0.85)]}
    vector.model = BGE_SMALL_EN.name

    await claim_review_sweep.sweep_claim_reviews()

    [raise_] = world.raised
    assert [c.entry_fqn for c in raise_.items[0].candidates] == [OLD]


def _git(tree: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(tree), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Project p1's clone of repository ``r1`` (directory ``ai-council``), where the orchestrator keeps
    clones, with ``m.py`` committed — the commit returned."""
    monkeypatch.setattr(settings, "clones_dir", tmp_path)
    tree = tmp_path / "p1" / "ai-council"
    tree.mkdir(parents=True)
    _git(tree, "init", "-q", "-b", "main")
    _git(tree, "config", "user.email", "t@example.com")
    _git(tree, "config", "user.name", "t")
    (tree / "m.py").write_text("def g(x):\n    return x + 1\n")
    _git(tree, "add", ".")
    _git(tree, "commit", "-q", "-m", "first")
    return _git(tree, "rev-parse", "HEAD")


def _offered(sha: str, quote: str, fqn: str = "p1::claim-review/1", repo_id: str = "r1") -> CarryCandidate:
    return CarryCandidate(
        request_fqn=fqn, repo_id=repo_id, branch="main", sha=sha,
        grounds=[CarryGround(source="code", ref="m.py", quote=quote)],
    )


@pytest.fixture
def carrying(world: _Graph, monkeypatch: pytest.MonkeyPatch) -> _Graph:
    """The world with p1 holding repository ``r1`` named ``ai-council`` — nothing else differs."""
    async def projects(state: object, *, include_deleting: bool) -> list[_Project]:
        del state, include_deleting
        return [_Project("p1", [Repository(id="r1", name="ai-council")]), _Project("p3")]

    monkeypatch.setattr(claim_review_sweep, "every_project", projects)
    world.failing = set()
    return world


@pytest.mark.requirement("R-KR-16")
class TestTheCarryReadsTheQuotesAgain:
    """KR-12: after a project's sweep, the verdicts it offered to the carry have their quotes read again
    from the clone at the commit the carry would stand on, and graph-service is told what was found."""

    @pytest.mark.asyncio
    async def test_quotes_found_are_carried(self, carrying: _Graph, clone: str) -> None:
        carrying.to_carry = {"p1": [_offered(clone, "def g(x):")]}

        result = await claim_review_sweep.sweep_claim_reviews()

        [sent] = carrying.carried
        assert sent.project_id == "p1"
        assert [(v.request_fqn, v.found) for v in sent.verdicts] == [("p1::claim-review/1", True)]
        assert (result.carried, result.carry_refused) == (1, 0)

    @pytest.mark.asyncio
    async def test_a_quote_not_found_is_refused_with_what_was_not_there(self, carrying: _Graph, clone: str) -> None:
        carrying.to_carry = {"p1": [_offered(clone, "return x + 2")]}

        result = await claim_review_sweep.sweep_claim_reviews()

        [verdict] = carrying.carried[0].verdicts
        assert verdict.found is False and "m.py" in verdict.why and "return x + 2" in verdict.why
        assert (result.carried, result.carry_refused) == (0, 1)

    @pytest.mark.asyncio
    async def test_a_clone_that_cannot_be_read_judges_nothing_and_says_why(
        self, carrying: _Graph, clone: str, caplog: pytest.LogCaptureFixture,
    ) -> None:
        carrying.to_carry = {"p1": [
            _offered(clone, "def g(x):", "p1::claim-review/1", repo_id="r9"),
            _offered(clone, "def g(x):", "p1::claim-review/2", repo_id="r9"),
        ]}

        with caplog.at_level(logging.WARNING, logger=claim_review_sweep.logger.name):
            result = await claim_review_sweep.sweep_claim_reviews()

        assert all(not r.verdicts for r in carrying.carried), "a candidate whose code nobody read is not judged"
        assert result.carry_unreadable == 2  # noqa: PLR2004
        assert "r9" in caplog.text and "no repository" in caplog.text

    @pytest.mark.asyncio
    async def test_a_switched_off_project_carries_nothing(self, carrying: _Graph, clone: str) -> None:
        carrying.off = {"p1"}
        carrying.to_carry = {"p1": [_offered(clone, "def g(x):")]}

        await claim_review_sweep.sweep_claim_reviews()

        assert "p1" not in carrying.carry_listed

    @pytest.mark.asyncio
    async def test_a_project_whose_carry_is_paused_carries_nothing(self, carrying: _Graph, clone: str) -> None:
        carrying.answers = {"p1": SweepClaimReviewsResponse(carry_paused=True, carry_answered=40, carry_agreed=35)}
        carrying.to_carry = {"p1": [_offered(clone, "def g(x):")]}

        result = await claim_review_sweep.sweep_claim_reviews()

        assert ("p1" not in carrying.carry_listed, result.carry_paused) == (True, 1)

    @pytest.mark.asyncio
    async def test_a_failed_carry_is_named_and_the_pass_goes_on(self, carrying: _Graph, clone: str) -> None:
        del clone
        carrying.carry_failing = {"p1"}

        result = await claim_review_sweep.sweep_claim_reviews()

        assert [f for f in result.failed if f.startswith("p1: ")] == ["p1: carrying verdicts: the listing broke"]
        assert "p3" in carrying.carry_listed, "the project after it is still carried"

    @pytest.mark.asyncio
    async def test_the_pass_says_what_it_carried_even_at_zero(
        self, carrying: _Graph, caplog: pytest.LogCaptureFixture,
    ) -> None:
        carrying.answers = {
            "p1": SweepClaimReviewsResponse(carry_candidates=4, carry_holdouts=1),
            "p3": SweepClaimReviewsResponse(carry_candidates=2),
        }

        with caplog.at_level(logging.INFO, logger=claim_review_sweep.logger.name):
            result = await claim_review_sweep.sweep_claim_reviews()

        assert (result.carry_candidates, result.carry_holdouts) == (6, 1)
        assert (
            "carried=0 carry_refused=0 carry_stale=0 carry_candidates=6 carry_holdouts=1 carry_paused=0 "
            "carry_unreadable=0" in caplog.text
        ), "the pass's line does not say what the carry did"


def _pending(from_sha: str, to_sha: str, fqn: str = "p1::claim/a", repo_id: str = "r1") -> PendingCheck:
    return PendingCheck(claim_fqn=fqn, repo_id=repo_id, branch="main", from_sha=from_sha, to_sha=to_sha)


@pytest.fixture
def outran(carrying: _Graph, clone: str, tmp_path: Path) -> tuple[_Graph, str, str]:
    """p1's clone moved on from ``clone`` to a commit that changed ``n.py`` only: (world, from, to)."""
    tree = tmp_path / "p1" / "ai-council"
    (tree / "n.py").write_text("def h():\n    return 2\n")
    _git(tree, "add", ".")
    _git(tree, "commit", "-q", "-m", "second")
    return carrying, clone, _git(tree, "rev-parse", "HEAD")


@pytest.mark.requirement("R-KR-13")
class TestACheckTheLineOutranIsCompletedFirst:
    """KR-14: before a project's sweep, the positions whose check names code never compared are listed,
    git is asked once per pair of commits which files changed, and graph-service completes each check
    from the rest — so the sweep after it sees the completed check."""

    @pytest.mark.asyncio
    async def test_the_changed_files_reach_graph_service_as_the_graph_spells_them(
        self, outran: tuple[_Graph, str, str],
    ) -> None:
        world, first, second = outran
        world.pending = {"p1": [_pending(first, second), _pending(first, second, "p1::claim/b")]}

        result = await claim_review_sweep.sweep_claim_reviews()

        [sent] = [c for c in world.completed if c.project_id == "p1"]
        told = [(r.claim_fqn, list(r.changed_paths), r.from_sha, r.to_sha, r.unreadable_reason) for r in sent.results]
        assert told == [
            ("p1::claim/a", ["ai-council/n.py"], first, second, ""),
            ("p1::claim/b", ["ai-council/n.py"], first, second, ""),
        ]
        assert (result.checks_pending, result.checks_measured, result.checks_unreadable) == (2, 2, 0)

    @pytest.mark.asyncio
    async def test_the_completion_runs_before_the_sweep_of_its_project(self, outran: tuple[_Graph, str, str]) -> None:
        world, first, second = outran
        world.pending = {"p1": [_pending(first, second)]}

        await claim_review_sweep.sweep_claim_reviews()

        assert world.calls.index("pending p1") < world.calls.index("sweep p1")

    @pytest.mark.asyncio
    async def test_a_clone_that_cannot_say_is_sent_as_unreadable_with_why(
        self, outran: tuple[_Graph, str, str],
    ) -> None:
        world, _, second = outran
        world.pending = {"p1": [_pending("0" * 40, second), _pending("0" * 40, second, "p1::claim/x", repo_id="r9")]}

        result = await claim_review_sweep.sweep_claim_reviews()

        [sent] = [c for c in world.completed if c.project_id == "p1"]
        reasons = [r.unreadable_reason for r in sent.results]
        assert reasons[0].startswith("git diff ") and "no repository r9" in reasons[1]
        assert all(not r.changed_paths for r in sent.results)
        assert result.checks_unreadable == 2  # noqa: PLR2004

    @pytest.mark.asyncio
    async def test_a_pass_with_nothing_pending_still_says_so_to_graph_service(self, carrying: _Graph) -> None:
        """What the last pass could not read is the panel's: a pass that read everything clears it."""
        await claim_review_sweep.sweep_claim_reviews()

        assert {c.project_id: list(c.results) for c in carrying.completed} == {"p1": [], "p3": []}

    @pytest.mark.asyncio
    async def test_a_switched_off_project_completes_nothing(self, outran: tuple[_Graph, str, str]) -> None:
        world, first, second = outran
        world.off = {"p1"}
        world.pending = {"p1": [_pending(first, second)]}

        await claim_review_sweep.sweep_claim_reviews()

        assert "pending p1" not in world.calls

    @pytest.mark.asyncio
    async def test_a_failed_completion_is_named_and_the_sweep_still_runs(self, carrying: _Graph) -> None:
        carrying.measure_failing = {"p1"}

        result = await claim_review_sweep.sweep_claim_reviews()

        assert [f for f in result.failed if f.startswith("p1: ")] == ["p1: completing checks: the listing broke"]
        assert "sweep p1" in carrying.calls and "pending p3" in carrying.calls

    @pytest.mark.asyncio
    async def test_the_pass_says_what_it_completed_even_at_zero(
        self, carrying: _Graph, caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.INFO, logger=claim_review_sweep.logger.name):
            await claim_review_sweep.sweep_claim_reviews()

        assert "checks_pending=0 checks_measured=0 checks_still_pending=0 checks_unreadable=0" in caplog.text


def _raise(from_sha: str, to_sha: str, fqn: str = "p1::claim-review/r", repo_id: str = "r1") -> UnconfirmedRaise:
    return UnconfirmedRaise(request_fqn=fqn, claim_fqn="p1::claim/a", repo_id=repo_id, from_sha=from_sha, to_sha=to_sha)


@pytest.mark.requirement("R-KR-02")
class TestARaiseIsConfirmedByGitBeforeTheCarry:
    """KR-17: after a project's sweep and before its carry, the code tasks git has not judged are listed,
    git is asked once per pair of commits which files changed between the commit the verdict was checked
    on and the line's, and graph-service keeps or closes each — so the carry reads only what git saw."""

    @pytest.mark.asyncio
    async def test_the_files_git_says_changed_reach_graph_service_as_the_graph_spells_them(
        self, outran: tuple[_Graph, str, str],
    ) -> None:
        world, first, second = outran
        world.unjudged = {"p1": [_raise(first, second), _raise(first, first, "p1::claim-review/s")]}

        result = await claim_review_sweep.sweep_claim_reviews()

        [sent] = [c for c in world.confirmed if c.project_id == "p1"]
        told = [
            (f.request_fqn, list(f.changed_paths), f.from_sha, f.to_sha, f.unreadable_reason) for f in sent.findings
        ]
        assert told == [
            ("p1::claim-review/r", ["ai-council/n.py"], first, second, ""),
            ("p1::claim-review/s", [], first, first, ""),
        ], "a pair of one commit changed nothing: git says so, and graph-service closes the task"
        assert (result.raised_confirmed, result.raised_unconfirmed, result.raised_unreadable) == (1, 1, 0)

    @pytest.mark.asyncio
    async def test_git_is_asked_once_per_pair_of_commits(
        self, outran: tuple[_Graph, str, str], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        world, first, second = outran
        world.unjudged = {"p1": [_raise(first, second, f"p1::claim-review/{i}") for i in range(3)]}
        asked: list[tuple[str, str]] = []
        real = claim_review_sweep.changed_paths

        async def counted(repo_dir: Path, base: str, head: str) -> tuple[tuple[str, ...], str]:
            asked.append((base, head))
            return await real(repo_dir, base, head)

        monkeypatch.setattr(claim_review_sweep, "changed_paths", counted)

        await claim_review_sweep.sweep_claim_reviews()

        assert asked.count((first, second)) == 1

    @pytest.mark.asyncio
    async def test_the_confirmation_runs_after_the_sweep_and_before_the_carry(
        self, outran: tuple[_Graph, str, str],
    ) -> None:
        world, first, second = outran
        world.unjudged = {"p1": [_raise(first, second)]}

        await claim_review_sweep.sweep_claim_reviews()

        assert world.calls.index("sweep p1") < world.calls.index("unconfirmed p1") < world.calls.index("carry p1"), (
            "git judges what the sweep raised, and the carry reads git's answer"
        )

    @pytest.mark.asyncio
    async def test_a_clone_that_cannot_say_is_sent_as_unreadable_with_why(
        self, outran: tuple[_Graph, str, str],
    ) -> None:
        world, _, second = outran
        world.unjudged = {"p1": [_raise("0" * 40, second), _raise("0" * 40, second, "p1::claim-review/x", "r9")]}

        result = await claim_review_sweep.sweep_claim_reviews()

        [sent] = [c for c in world.confirmed if c.project_id == "p1"]
        reasons = [f.unreadable_reason for f in sent.findings]
        assert reasons[0].startswith("git diff ") and "no repository r9" in reasons[1]
        assert result.raised_unreadable == 2  # noqa: PLR2004

    @pytest.mark.asyncio
    async def test_a_switched_off_or_paused_project_confirms_nothing(self, outran: tuple[_Graph, str, str]) -> None:
        world, first, second = outran
        world.off = {"p1"}
        world.unjudged = {"p1": [_raise(first, second)]}

        await claim_review_sweep.sweep_claim_reviews()

        assert "unconfirmed p1" not in world.calls

    @pytest.mark.asyncio
    async def test_a_failed_confirmation_is_named_and_the_pass_goes_on(self, carrying: _Graph) -> None:
        carrying.confirm_failing = {"p1"}

        result = await claim_review_sweep.sweep_claim_reviews()

        assert [f for f in result.failed if f.startswith("p1: ")] == ["p1: confirming raises by git: the listing broke"]
        assert "unconfirmed p3" in carrying.calls and "p1" in carrying.carry_listed

    @pytest.mark.asyncio
    async def test_the_pass_says_what_git_confirmed_even_at_zero(
        self, carrying: _Graph, caplog: pytest.LogCaptureFixture,
    ) -> None:
        carrying.answers = {"p1": SweepClaimReviewsResponse(borrowed_same_commit=2)}

        with caplog.at_level(logging.INFO, logger=claim_review_sweep.logger.name):
            result = await claim_review_sweep.sweep_claim_reviews()

        assert result.borrowed_same_commit == 2  # noqa: PLR2004
        assert (
            "raised_confirmed=0 raised_unconfirmed=0 raised_unreadable=0 borrowed_same_commit=2" in caplog.text
        ), "the pass's line does not say what git confirmed"


@pytest.mark.requirement("R-KR-04")
class TestThePassSaysWhichLinesItServed:
    """KR-16: what a project's sweep did not serve — lines nobody works on — and what it closed on them
    is summed across projects and said on the pass's line, even at zero: a pass that served every line
    and a pass that never judged one must not read alike."""

    @pytest.mark.asyncio
    async def test_the_lines_nobody_works_on_and_the_tasks_closed_on_them_are_said(
        self, world: _Graph, caplog: pytest.LogCaptureFixture,
    ) -> None:
        world.answers = {
            "p1": SweepClaimReviewsResponse(lines=86, lines_inactive=80, closed_line_inactive=2),
            "p3": SweepClaimReviewsResponse(lines=4, lines_inactive=1, closed_line_inactive=5),
        }

        with caplog.at_level(logging.INFO, logger=claim_review_sweep.logger.name):
            result = await claim_review_sweep.sweep_claim_reviews()

        assert (result.lines_inactive, result.closed_line_inactive) == (81, 7)
        assert "lines_inactive=81 closed_line_inactive=7" in caplog.text, "the pass's line does not say it"

    @pytest.mark.asyncio
    async def test_the_line_says_it_at_zero(self, world: _Graph, caplog: pytest.LogCaptureFixture) -> None:
        with caplog.at_level(logging.INFO, logger=claim_review_sweep.logger.name):
            await claim_review_sweep.sweep_claim_reviews()

        assert "lines_inactive=0 closed_line_inactive=0" in caplog.text
