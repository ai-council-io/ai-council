"""System Health's project-data routes (ADR-180): the orphan report, a purge by a person's click,
and the archives of deleted projects.

What is pinned:

* all four are the platform admin's — a company admin sees none of them;
* the report distinguishes "the sweep never looked" from "it looked and found nothing", and a
  scope with no write time shows no age rather than a fabricated one;
* a purge is the orchestrator's decision: its refusal (the project exists, something authored
  is there, it is not quiet yet) reaches the admin as the server said it, and a purge nobody
  refused is audited;
* the archive listing reads every company's archives, said out loud with ``scope_every_company``,
  and the download is the bundle byte for byte under the export's file-name rule, dated the day
  the archive was taken;
* the vector index report (ADR-191) tells "no pass ever ran" from "a pass removed nothing", keeps
  the last removal beside a quiet latest pass, and carries every field of a collection's tally —
  the fields are read off the generated message, so a field added to the proto and not to the
  view fails here;
* the knowledge review health (KC-2.9) carries every field of a project's health — read off the
  generated message — and a share of no verdicts arrives as null, never as zero;
* the proto messages in the doubles are the real generated ones, so a renamed field fails here.
"""

from __future__ import annotations

import dataclasses
import logging
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.common.v1 import KnowledgeReviewQueueDiagnostics
from ai_council_proto.ai_council.graph.v1 import (
    KnowledgeReviewCalibration,
    KnowledgeReviewHealthResponse,
    KnowledgeReviewProjectHealth,
)
from ai_council_proto.ai_council.orchestrator.v1 import PurgeOrphanScopeResponse
from ai_council_proto.ai_council.state.v1 import (
    GetOrphanSweepResponse,
    GetVectorReconcileResponse,
    ListProjectArchivesResponse,
    OrphanScope,
    ProjectArchive,
    ProjectArchiveInfo,
    VectorReconcileCollection,
    VectorReconcilePass,
)
from ai_council_proto.ai_council.vector.v1 import (
    CollectionGeneration,
    GenerationMove,
    ListGenerationsResponse,
    MoveFailure,
)
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes.project_data import router
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient

pytestmark = pytest.mark.asyncio

PID = "0a8f1c52-6b1e-4d0f-9d5e-3f9a1b2c4d5e"
ARCHIVE = "5b0c7a1e-2f3d-4e5f-8a9b-0c1d2e3f4a5b"
SWEPT_AT = int(datetime(2026, 9, 28, 12, 0, tzinfo=UTC).timestamp())
ARCHIVED_AT = int(datetime(2026, 9, 27, 18, 30, tzinfo=UTC).timestamp())


def _app(*, role: str = "admin") -> tuple[FastAPI, MagicMock]:
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()
    pool.state = AsyncMock()
    pool.orchestrator = AsyncMock()
    pool.graph = AsyncMock()
    pool.vector = AsyncMock()
    pool.vector.list_generations = AsyncMock(return_value=ListGenerationsResponse())
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = "admin-1"
        request.state.user_role = role
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(router)
    return app, pool


async def _call(app: FastAPI, method: str, path: str) -> Any:  # noqa: ANN401
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        return await client.request(method, path)


_ROUTES = [
    ("GET", "/api/v1/admin/orphan-data"),
    ("POST", f"/api/v1/admin/orphan-data/{PID}/purge"),
    ("GET", "/api/v1/admin/project-archives"),
    ("GET", f"/api/v1/admin/project-archives/{ARCHIVE}/download"),
    ("GET", "/api/v1/admin/vector-index"),
    ("GET", "/api/v1/admin/knowledge-review"),
]


@pytest.mark.parametrize(("method", "path"), _ROUTES)
async def test_only_the_platform_admin_reaches_them(method: str, path: str) -> None:
    app, pool = _app(role="user")
    resp = await _call(app, method, path)
    assert resp.status_code == 403
    assert not pool.state.mock_calls and not pool.orchestrator.mock_calls
    assert not pool.graph.mock_calls


class TestTheReport:
    async def test_never_looked_is_not_an_empty_look(self) -> None:
        app, pool = _app()
        pool.state.get_orphan_sweep = AsyncMock(return_value=GetOrphanSweepResponse(swept=False))
        resp = await _call(app, "GET", "/api/v1/admin/orphan-data")
        assert resp.status_code == 200
        body = resp.json()
        assert body["swept"] is False and body["swept_at"] is None and body["orphans"] == []

    async def test_a_look_carries_every_scope_and_its_verdict(self) -> None:
        app, pool = _app()
        pool.state.get_orphan_sweep = AsyncMock(return_value=GetOrphanSweepResponse(
            swept=True, swept_at=SWEPT_AT, interval_seconds=21_600, scopes_seen=22,
            live_projects=4,
            orphans=[
                OrphanScope(
                    project_id=PID, nodes=78_204, overlay_nodes=78_204, analysis_nodes=0,
                    authored_nodes=0, last_write="2026-09-01T10:00:00",
                    nodes_by_kind={"Function": 50_000, "Class": 28_204},
                    verdict="purgeable", reason="quiet for 27 days, nothing authored",
                ),
                OrphanScope(
                    project_id="058d2152-0000-4000-8000-000000000000", nodes=43,
                    authored_nodes=43, last_write="", verdict="has_authored",
                    reason="holds 43 authored nodes",
                ),
            ],
        ))
        resp = await _call(app, "GET", "/api/v1/admin/orphan-data")
        body = resp.json()
        assert body["swept_at"] == "2026-09-28T12:00:00+00:00"
        assert (body["scopes_seen"], body["live_projects"], body["failure"]) == (22, 4, None)
        first, second = body["orphans"]
        assert first["nodes_by_kind"] == {"Function": 50_000, "Class": 28_204}
        assert (first["verdict"], first["last_write"]) == ("purgeable", "2026-09-01T10:00:00")
        # No write time is an unknown age — never shown as a date.
        assert (second["verdict"], second["last_write"]) == ("has_authored", None)

    async def test_a_look_that_failed_says_why(self) -> None:
        app, pool = _app()
        pool.state.get_orphan_sweep = AsyncMock(return_value=GetOrphanSweepResponse(
            swept=True, swept_at=SWEPT_AT, failure="graph-service did not answer the listing",
        ))
        body = (await _call(app, "GET", "/api/v1/admin/orphan-data")).json()
        assert body["failure"] == "graph-service did not answer the listing"


def _tally_with_every_field(name: str) -> VectorReconcileCollection:
    """A collection's tally whose every field holds a value of its own, read off the message."""
    values: dict[str, Any] = {}
    for number, field in enumerate(dataclasses.fields(VectorReconcileCollection), start=1):
        default = getattr(VectorReconcileCollection(), field.name)
        if isinstance(default, str):
            values[field.name] = f"value-{number}"
        elif isinstance(default, list):
            values[field.name] = [f"p::endpoint/e{number}"]
        else:
            values[field.name] = 1_000 + number
    return VectorReconcileCollection(**{**values, "name": name})


def _reconcile_pass(started_at: int, *collections: VectorReconcileCollection,
                    failure: str = "") -> VectorReconcilePass:
    return VectorReconcilePass(started_at=started_at, finished_at=started_at + 41,
                               interval_seconds=3_600, failure=failure, collections=list(collections))


class TestTheVectorIndexReport:
    async def test_no_pass_ever_ran_is_not_a_pass_that_removed_nothing(self) -> None:
        app, pool = _app()
        pool.state.get_vector_reconcile = AsyncMock(
            return_value=GetVectorReconcileResponse(reconciled=False),
        )
        resp = await _call(app, "GET", "/api/v1/admin/vector-index")
        assert resp.status_code == 200
        assert resp.json() == {
            "reconciled": False, "latest": None, "last_removal": None,
            "generations": [], "generations_error": None,
        }

    async def test_every_field_of_a_collection_reaches_the_page(self) -> None:
        app, pool = _app()
        tally = _tally_with_every_field("code_elements")
        pool.state.get_vector_reconcile = AsyncMock(return_value=GetVectorReconcileResponse(
            reconciled=True,
            latest=_reconcile_pass(SWEPT_AT, tally),
            last_removal=_reconcile_pass(SWEPT_AT, tally),
        ))
        body = (await _call(app, "GET", "/api/v1/admin/vector-index")).json()
        latest = body["latest"]
        assert (latest["started_at"], latest["finished_at"]) == (
            "2026-09-28T12:00:00+00:00", "2026-09-28T12:00:41+00:00",
        )
        assert (latest["interval_seconds"], latest["failure"]) == (3_600, None)
        [shown] = latest["collections"]
        assert shown == {f.name: getattr(tally, f.name) for f in dataclasses.fields(tally)}, (
            "a field of the tally the page does not get reads there as 0 — nothing removed, "
            "nothing left unread — which a cleanup report must never invent"
        )

    async def test_a_quiet_pass_keeps_the_last_removal_beside_it(self) -> None:
        app, pool = _app()
        quiet = VectorReconcileCollection(name="architecture_insights", scanned=2_707, kept=2_707)
        cleaned = VectorReconcileCollection(
            name="architecture_insights", scanned=2_734, removed_absent=27, kept=2_707,
            removed_examples=["p::knowledge/note/gone"],
        )
        pool.state.get_vector_reconcile = AsyncMock(return_value=GetVectorReconcileResponse(
            reconciled=True,
            latest=_reconcile_pass(SWEPT_AT + 3_600, quiet,
                                   failure="code_elements: a page could not be read"),
            last_removal=_reconcile_pass(SWEPT_AT, cleaned),
        ))
        body = (await _call(app, "GET", "/api/v1/admin/vector-index")).json()
        assert body["latest"]["failure"] == "code_elements: a page could not be read"
        assert body["latest"]["collections"][0]["removed_absent"] == 0
        removal = body["last_removal"]
        assert removal["started_at"] == "2026-09-28T12:00:00+00:00"
        assert removal["collections"][0]["removed_examples"] == ["p::knowledge/note/gone"]

    async def test_a_report_with_no_removal_yet_says_none(self) -> None:
        app, pool = _app()
        pool.state.get_vector_reconcile = AsyncMock(return_value=GetVectorReconcileResponse(
            reconciled=True, latest=_reconcile_pass(SWEPT_AT),
        ))
        body = (await _call(app, "GET", "/api/v1/admin/vector-index")).json()
        assert body["last_removal"] is None, "no pass removed anything — not a removal in 1970"

    async def test_state_service_away_is_said_as_such(self) -> None:
        app, pool = _app()
        pool.state.get_vector_reconcile = AsyncMock(
            side_effect=GRPCError(GRPCStatus.UNAVAILABLE, "state-service is restarting"),
        )
        resp = await _call(app, "GET", "/api/v1/admin/vector-index")
        assert resp.status_code == 503
        assert resp.json()["detail"] == "state-service is restarting"


class TestTheGenerationsBesideTheReport:
    """ADR-199: what serves each collection, and the move to another model, on the same page."""

    async def test_every_field_of_a_collection_and_its_move_reaches_the_page(self) -> None:
        app, pool = _app()
        pool.state.get_vector_reconcile = AsyncMock(return_value=GetVectorReconcileResponse(reconciled=False))
        move = GenerationMove(
            physical="architecture_insights__e5", model="intfloat/multilingual-e5-large", stage="blocked",
            copied=6_890, failed=3, failures=[MoveFailure(point_id="p1", reason="no text")],
            last_error="ConnectionError: down", started_at="2026-10-08T19:00:00+00:00",
            updated_at="2026-10-08T19:12:00+00:00",
        )
        one = CollectionGeneration(
            collection="architecture_insights", physical="architecture_insights",
            model="BAAI/bge-small-en-v1.5", registered_model="intfloat/multilingual-e5-large", points=6_893,
            previous_physical="architecture_insights__old", previous_model="x/old", building=move,
        )
        pool.vector.list_generations = AsyncMock(return_value=ListGenerationsResponse(collections=[one]))

        [shown] = (await _call(app, "GET", "/api/v1/admin/vector-index")).json()["generations"]

        top = {f.name for f in dataclasses.fields(one)}
        assert top <= set(shown), f"dropped on the way: {sorted(top - set(shown))}"
        assert {f.name for f in dataclasses.fields(move)} <= set(shown["building"])
        assert shown["building"]["failures"] == [{"point_id": "p1", "reason": "no text"}]
        assert (shown["points"], shown["building"]["failed"], shown["building"]["stage"]) == (6_893, 3, "blocked")

    async def test_a_collection_with_no_move_and_an_uncountable_store_says_so(self) -> None:
        app, pool = _app()
        pool.state.get_vector_reconcile = AsyncMock(return_value=GetVectorReconcileResponse(reconciled=False))
        pool.vector.list_generations = AsyncMock(return_value=ListGenerationsResponse(collections=[
            CollectionGeneration(
                collection="code_elements", physical="code_elements", model="m", registered_model="m", points=-1,
            ),
        ]))

        [shown] = (await _call(app, "GET", "/api/v1/admin/vector-index")).json()["generations"]

        assert shown["building"] is None, "an unset message is no move, not a move to nowhere"
        assert shown["points"] is None, "a count that could not be read is not a count of zero"
        assert shown["previous_physical"] is None

    async def test_vector_service_away_leaves_the_reconcile_report_and_names_the_gap(self) -> None:
        app, pool = _app()
        pool.state.get_vector_reconcile = AsyncMock(return_value=GetVectorReconcileResponse(
            reconciled=True, latest=_reconcile_pass(SWEPT_AT),
        ))
        pool.vector.list_generations = AsyncMock(
            side_effect=GRPCError(GRPCStatus.UNAVAILABLE, "vector-service is restarting"),
        )

        body = (await _call(app, "GET", "/api/v1/admin/vector-index")).json()

        assert body["reconciled"] is True and body["latest"] is not None
        assert body["generations"] is None, "never an empty list: that would read as 'no collections'"
        assert "vector-service is restarting" in body["generations_error"]


class TestThePurge:
    async def test_it_is_handed_over_and_audited(self, caplog: pytest.LogCaptureFixture) -> None:
        app, pool = _app()
        pool.orchestrator.purge_orphan_scope = AsyncMock(return_value=PurgeOrphanScopeResponse(
            workflow_id=f"orphan-purge-{PID}", started=True,
        ))
        with caplog.at_level(logging.WARNING, logger="api_gateway.routes.project_data"):
            resp = await _call(app, "POST", f"/api/v1/admin/orphan-data/{PID}/purge")
        assert resp.status_code == 202
        assert resp.json() == {"workflow_id": f"orphan-purge-{PID}", "started": True}
        asked = pool.orchestrator.purge_orphan_scope.await_args_list[-1].args[0]
        assert (asked.project_id, asked.confirmed_by) == (PID, "admin-1")
        assert any(
            r.getMessage().startswith("Orphan data purge requested:") and PID in r.getMessage()
            for r in caplog.records
        )

    @pytest.mark.parametrize(
        ("status", "said", "http"),
        [
            (GRPCStatus.FAILED_PRECONDITION, "not purged — the scope holds 43 authored nodes", 409),
            (GRPCStatus.NOT_FOUND, "nothing is left under this project id", 404),
            (GRPCStatus.UNAVAILABLE, "state-service did not confirm the project is gone", 503),
        ],
    )
    async def test_a_refusal_reaches_the_admin_as_it_was_said(
        self, status: GRPCStatus, said: str, http: int,
    ) -> None:
        app, pool = _app()
        pool.orchestrator.purge_orphan_scope = AsyncMock(side_effect=GRPCError(status, said))
        resp = await _call(app, "POST", f"/api/v1/admin/orphan-data/{PID}/purge")
        assert resp.status_code == http
        assert resp.json()["detail"] == said

    async def test_an_id_that_is_not_a_project_id_never_leaves_the_gateway(self) -> None:
        app, pool = _app()
        resp = await _call(app, "POST", "/api/v1/admin/orphan-data/undefined/purge")
        assert resp.status_code == 404
        assert not pool.orchestrator.mock_calls


def _archive_info(**fields: Any) -> ProjectArchiveInfo:  # noqa: ANN401
    return ProjectArchiveInfo(**{
        "id": ARCHIVE, "project_id": PID, "project_name": "keycloak (old)", "company_id": "co-1",
        "archived_by": "admin-1", "reason": "delete", "archived_at": ARCHIVED_AT,
        "knowledge_entries": 14, "conventions": 29, "bundle_bytes": 3, **fields,
    })


class TestTheArchives:
    async def test_the_listing_reads_every_company_said_out_loud(self) -> None:
        app, pool = _app()
        pool.state.list_project_archives = AsyncMock(
            return_value=ListProjectArchivesResponse(archives=[_archive_info()]),
        )
        resp = await _call(app, "GET", "/api/v1/admin/project-archives")
        assert resp.status_code == 200
        asked = pool.state.list_project_archives.await_args_list[-1].args[0]
        assert asked.scope.all_companies is True
        (archive,) = resp.json()["archives"]
        assert archive == {
            "id": ARCHIVE, "project_id": PID, "project_name": "keycloak (old)",
            "company_id": "co-1", "archived_by": "admin-1", "reason": "delete",
            "archived_at": "2026-09-27T18:30:00+00:00", "knowledge_entries": 14,
            "conventions": 29, "bundle_bytes": 3,
        }

    async def test_the_download_is_the_bundle_named_for_its_day(self) -> None:
        app, pool = _app()
        bundle = b'{"format": "ai-council-knowledge", "version": "1.0"}\n'
        pool.state.get_project_archive = AsyncMock(
            return_value=ProjectArchive(info=_archive_info(), bundle=bundle),
        )
        resp = await _call(app, "GET", f"/api/v1/admin/project-archives/{ARCHIVE}/download")
        assert resp.status_code == 200
        assert resp.content == bundle
        assert resp.headers["content-type"].startswith("application/json")
        disposition = resp.headers["content-disposition"]
        assert disposition.startswith("attachment;")
        # The export's rule, dated the day the archive was taken — not the day it is fetched.
        assert "ai-council-knowledge-keycloak-old-0a8f1c52-20260927.json" in disposition
        assert pool.state.get_project_archive.await_args_list[-1].args[0].archive_id == ARCHIVE

    async def test_a_missing_archive_is_404(self) -> None:
        app, pool = _app()
        pool.state.get_project_archive = AsyncMock(
            side_effect=GRPCError(GRPCStatus.NOT_FOUND, f"archive not found: {ARCHIVE}"),
        )
        resp = await _call(app, "GET", f"/api/v1/admin/project-archives/{ARCHIVE}/download")
        assert resp.status_code == 404

    async def test_an_id_that_is_not_an_archive_id_never_leaves_the_gateway(self) -> None:
        app, pool = _app()
        resp = await _call(app, "GET", "/api/v1/admin/project-archives/undefined/download")
        assert resp.status_code == 404
        assert not pool.state.mock_calls


def _off_default(message: type[Any], **fields: Any) -> Any:  # noqa: ANN401
    """A message with every field off its default — a nested message too — so a dropped field shows."""
    values: dict[str, Any] = {}
    for index, f in enumerate(dataclasses.fields(message)):
        kind = str(f.type)
        if "KnowledgeReviewCalibration" in kind:
            values[f.name] = _off_default(KnowledgeReviewCalibration)
        elif "KnowledgeReviewQueueDiagnostics" in kind:
            values[f.name] = KnowledgeReviewQueueDiagnostics(as_of="2026-10-01T09:00:00+00:00", unique_entries=21)
        elif "bool" in kind:
            values[f.name] = True
        elif "float" in kind:
            values[f.name] = round(0.05 + index / 100, 2)
        elif "List" in kind or "list" in kind:
            values[f.name] = [f"{f.name}-first", f"{f.name}-second"]
        elif "Dict" in kind or "dict" in kind:
            values[f.name] = {f"{f.name}-key": 7 + index}
        elif f.type in ("int", int) or kind.endswith("Optional[int]"):
            values[f.name] = 7 + index
        else:
            values[f.name] = f"{f.name}-value"
    values.update(fields)
    return message(**values)


def _project_health(project_id: str, **fields: Any) -> KnowledgeReviewProjectHealth:  # noqa: ANN401
    """A project's health with every field off its default, so a field the route drops shows."""
    return _off_default(KnowledgeReviewProjectHealth, project_id=project_id, **fields)


class TestTheKnowledgeReviewHealth:
    async def test_every_field_of_a_project_s_health_reaches_the_page(self) -> None:
        app, pool = _app()
        full = _project_health(PID)
        pool.graph.get_knowledge_review_health = AsyncMock(return_value=KnowledgeReviewHealthResponse(
            projects=[full], window_seconds=604800,
            as_of="2026-10-01T09:00:00+00:00", precision_confidence=0.95,
        ))

        body = (await _call(app, "GET", "/api/v1/admin/knowledge-review")).json()

        [project] = body["projects"]
        for f in dataclasses.fields(KnowledgeReviewProjectHealth):
            expected = getattr(full, f.name)
            if dataclasses.is_dataclass(expected) and not isinstance(expected, type):
                expected = dataclasses.asdict(expected)
            assert project[f.name] == expected, f.name
        assert (body["window_seconds"], body["as_of"]) == (604800, "2026-10-01T09:00:00+00:00")
        assert not {"target_seconds", "alarm_seconds"} & body.keys(), "no deadline since KC-2.21"
        assert body["precision_confidence"] == 0.95
        assert not {"agreement_floor", "precision_floor"} & body.keys(), (
            "no floor gates a mark since KC-2.19; the page must not be handed one to show as a rule"
        )

    async def test_a_reviewer_never_measured_reads_null_not_an_empty_measurement(self) -> None:
        app, pool = _app()
        pool.graph.get_knowledge_review_health = AsyncMock(return_value=KnowledgeReviewHealthResponse(
            projects=[_project_health(PID, calibration=None)],
        ))

        body = (await _call(app, "GET", "/api/v1/admin/knowledge-review")).json()

        assert body["projects"][0]["calibration"] is None

    async def test_a_bound_that_is_not_measured_reads_null_not_zero(self) -> None:
        app, pool = _app()
        running = _off_default(
            KnowledgeReviewCalibration, state="running", tpr_lower=None, fpr_upper=None, precision_lower=None,
        )
        pool.graph.get_knowledge_review_health = AsyncMock(return_value=KnowledgeReviewHealthResponse(
            projects=[_project_health(PID, calibration=running)],
        ))

        body = (await _call(app, "GET", "/api/v1/admin/knowledge-review")).json()

        calibration = body["projects"][0]["calibration"]
        assert (calibration["tpr_lower"], calibration["fpr_upper"], calibration["precision_lower"]) == (
            None, None, None,
        )

    async def test_an_agreement_of_nothing_compared_is_null_not_zero(self) -> None:
        app, pool = _app()
        pool.graph.get_knowledge_review_health = AsyncMock(return_value=KnowledgeReviewHealthResponse(
            projects=[_project_health(PID, compared=0, agreed=0, agreement=None,
                                      agreement_lower_bound=None)],
        ))

        body = (await _call(app, "GET", "/api/v1/admin/knowledge-review")).json()

        assert (body["projects"][0]["agreement"], body["projects"][0]["agreement_lower_bound"]) == (
            None, None,
        )

    async def test_a_count_no_pass_measured_is_null_not_zero(self) -> None:
        """KR-37: the number of positions naming code not compared yet is the last pass's; a project no pass
        has counted says so — null — and a counted zero stays a zero with the pass's time."""
        app, pool = _app()
        pool.graph.get_knowledge_review_health = AsyncMock(return_value=KnowledgeReviewHealthResponse(
            projects=[
                _project_health(
                    PID, checks_pending=None, checks_pending_at="", oversized_entries=None, oversized_at="",
                ),
                _project_health(
                    "p2", checks_pending=0, checks_pending_at="2026-11-09T09:00:31+00:00",
                    oversized_entries=27, oversized_at="2026-11-16T10:00:12+00:00",
                ),
            ],
            entry_max_chars=160_000,
        ))

        body = (await _call(app, "GET", "/api/v1/admin/knowledge-review")).json()

        unmeasured, counted = body["projects"]
        assert (unmeasured["checks_pending"], unmeasured["checks_pending_at"]) == (None, "")
        assert (counted["checks_pending"], counted["checks_pending_at"]) == (0, "2026-11-09T09:00:31+00:00")
        # KR-49: the same for the count of entries too long for one review, and the bound travels beside it.
        assert (unmeasured["oversized_entries"], unmeasured["oversized_at"]) == (None, "")
        assert (counted["oversized_entries"], counted["oversized_at"]) == (27, "2026-11-16T10:00:12+00:00")
        assert body["entry_max_chars"] == 160_000

    async def test_an_unreachable_queue_is_said_as_such(self) -> None:
        app, pool = _app()
        pool.graph.get_knowledge_review_health = AsyncMock(
            side_effect=GRPCError(GRPCStatus.UNAVAILABLE, "graph-service is restarting"),
        )

        resp = await _call(app, "GET", "/api/v1/admin/knowledge-review")

        assert resp.status_code == 503
        assert "graph-service is restarting" in resp.text

