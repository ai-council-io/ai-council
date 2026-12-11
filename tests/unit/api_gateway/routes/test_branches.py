"""Branch-graph routes: read the picture, and ask for it to be refreshed.

ADR-061 B1.6.a (read) and B1.5.b (manual sweep). Both are thin proxies, so what
is worth testing here is exactly what a proxy can still get wrong: the gate it
applies, the budget it carries, and whether it passes bad news through or
quietly rounds it off.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.orchestrator.v1 import (
    SyncProjectBranchesResponse,
)
from api_gateway.routes.graph import router
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

PID = "11111111-1111-1111-1111-111111111111"


@dataclass
class _DomainJsonResponse:
    json_payload: str = ""


#: The REAL response the orchestrator returns, aliased rather than re-declared.
#:
#: It used to be a hand-written dataclass carrying the fields this file happened to need, and
#: that is a defect class this project has now met twice: adding two fields to the proto turned
#: six unrelated tests red with `'_SyncResponse' object has no attribute branches_pending`,
#: because a field missing from a double surfaces as an AttributeError somewhere else entirely
#: rather than as the missing field. A fixture standing in for another component's output is
#: checked against that output — here by BEING it.
_SyncResponse = SyncProjectBranchesResponse


def _app(pool: object) -> FastAPI:
    app = FastAPI()
    app.state.grpc_pool = pool
    app.include_router(router)
    return app


async def _get(pool: object, path: str) -> Any:
    async with AsyncClient(
        transport=ASGITransport(app=_app(pool)), base_url="http://t",
    ) as client:
        return await client.get(path)


async def _post(pool: object, path: str, body: dict[str, Any] | None = None) -> Any:
    async with AsyncClient(
        transport=ASGITransport(app=_app(pool)), base_url="http://t",
    ) as client:
        if body is None:
            return await client.post(path)
        return await client.post(path, json=body)


@pytest.mark.asyncio
class TestReadTheBranches:
    async def test_it_proxies_the_graph_payload_unchanged(self) -> None:
        payload = {
            "branches": [
                {
                    "name": "feat/x", "status": "active", "parent": "main",
                    "parent_inferred": True,
                },
            ],
        }
        pool = MagicMock()
        pool.graph = AsyncMock()
        pool.graph.get_branches = AsyncMock(
            return_value=_DomainJsonResponse(json_payload=json.dumps(payload)),
        )

        resp = await _get(pool, f"/api/v1/projects/{PID}/branches")

        assert resp.status_code == 200
        assert resp.json() == payload

    async def test_a_dead_graph_service_is_a_503(self) -> None:
        pool = MagicMock()
        pool.graph = AsyncMock()
        pool.graph.get_branches = AsyncMock(
            side_effect=RuntimeError("Circuit breaker open for service graph"),
        )

        resp = await _get(pool, f"/api/v1/projects/{PID}/branches")

        assert resp.status_code == 503


@pytest.mark.asyncio
class TestLastSweep:
    async def test_it_is_gated_on_reading_the_graph(self) -> None:
        """The report of the last sweep is part of the branch picture, so it takes
        the same grant as reading the branch list — and it checks it itself, because
        its data comes from state-service, not from the graph router's own RPCs."""
        from ai_council_proto.ai_council.state.v1 import GetLastBranchSyncRunResponse

        pool = MagicMock()
        pool.state = AsyncMock()
        pool.state.get_last_branch_sync_run = AsyncMock(
            return_value=GetLastBranchSyncRunResponse(found=False),
        )
        enforcer = AsyncMock()
        with patch("api_gateway.routes.graph.enforce_project_permission", enforcer):
            resp = await _get(pool, f"/api/v1/projects/{PID}/branches/last-sync")

        assert resp.status_code == 200
        assert resp.json() == {"found": False}
        call = enforcer.await_args
        assert call is not None, "the route never checked permission"
        assert call.kwargs == {"feature": "graph", "action": "view"}


@pytest.mark.asyncio
class TestManualSweep:
    def _pool(self, response: _SyncResponse) -> MagicMock:
        pool = MagicMock()
        pool.orchestrator = AsyncMock()
        pool.orchestrator.sync_project_branches = AsyncMock(return_value=response)
        return pool

    async def _sync(
        self,
        pool: MagicMock,
        enforcer: AsyncMock | None = None,
        body: dict[str, Any] | None = None,
    ) -> Any:
        with patch(
            "api_gateway.routes.graph.enforce_project_permission",
            enforcer or AsyncMock(),
        ):
            return await _post(pool, f"/api/v1/projects/{PID}/branches/sync", body)

    async def test_it_is_gated_on_editing_the_graph(self) -> None:
        """Reading the branch list needs ``graph:view`` (router-level). Rewriting the
        graph is a different act and takes ``graph:edit`` — the same split the
        analysis trigger makes with ``quality``. The grant was called ``c4`` until
        ADR-114 removed the C4 page it was named after."""
        enforcer = AsyncMock()
        await self._sync(self._pool(_SyncResponse()), enforcer)

        call = enforcer.await_args
        assert call is not None, "the route never checked permission"
        _req, project_id = call.args
        assert project_id == PID
        assert call.kwargs == {"feature": "graph", "action": "edit"}

    async def test_the_transport_deadline_is_derived_from_the_budget(self) -> None:
        """The call tells the server how long it may take. Leaving the generic
        120s default on it would be a SECOND, shorter deadline that kills a
        healthy sweep and reads as a hang (grpc-deadline convention, case 3)."""
        pool = self._pool(_SyncResponse())
        await self._sync(pool)

        call = pool.orchestrator.sync_project_branches.await_args
        assert call is not None, "the route never reached the orchestrator"
        budget = call.args[0].timeout_seconds
        assert budget > 0, "a zero budget means 'server picks' — say what we want"
        assert call.kwargs["timeout"] > budget, (
            "the transport deadline must outlive the budget it carries"
        )

    async def test_the_caller_rides_along_for_the_forge_token(self) -> None:
        pool = self._pool(_SyncResponse())

        async def _grant(request: Any, _pid: str, **_kw: Any) -> None:
            request.state.user_id = "clicker-9"

        await self._sync(pool, AsyncMock(side_effect=_grant))

        req = pool.orchestrator.sync_project_branches.await_args.args[0]
        assert req.user_id == "clicker-9"

    async def test_refusals_and_errors_reach_the_caller(self) -> None:
        """A refusal means the graph protected itself from an empty report. Folded
        into a count it would read as a clean sweep of a project that has no
        branches — the exact confusion the refusal exists to prevent."""
        pool = self._pool(
            _SyncResponse(
                repos_synced=1,
                branches_upserted=4,
                refused=["web: empty branch report"],
                errors=["api: clone unreadable"],
            ),
        )

        resp = await self._sync(pool)

        body = resp.json()
        assert body["refused"] == ["web: empty branch report"]
        assert body["errors"] == ["api: clone unreadable"]
        assert body["branches_upserted"] == 4

    async def test_what_the_refresh_left_for_later_reaches_the_caller(self) -> None:
        """The bound on an automatic overlay refresh is only honest if it is visible.

        Five rebuilt out of ninety, reported as "5", reads as "five branches lag" — and this
        route is the hop where the other eighty-five would be easiest to drop.
        """
        pool = self._pool(
            _SyncResponse(
                repos_synced=1,
                overlays_ordered=5,
                overlays_rebuilt=3,
                overlays_deferred=84,
                overlays_dormant=690,
                overlays_inactive=5,
            ),
        )

        body = (await self._sync(pool)).json()

        assert (
            body["overlays_ordered"],
            body["overlays_rebuilt"],
            body["overlays_deferred"],
            body["overlays_dormant"],
            body["overlays_inactive"],
        ) == (5, 3, 84, 690, 5)
        # A pass that swept something is not one that had nothing to sweep (audit AF-255).
        assert body["nothing_to_sweep"] is False

    async def test_a_sweep_that_outlives_its_budget_is_not_an_error(self) -> None:
        """The workflow keeps running; the counters are simply not final. Turning
        that into a 500 would tell the user the sweep failed when it did not."""
        resp = await self._sync(self._pool(_SyncResponse(still_running=True)))

        assert resp.status_code == 200
        assert resp.json()["still_running"] is True

    async def test_a_dead_orchestrator_is_a_503(self) -> None:
        pool = MagicMock()
        pool.orchestrator = AsyncMock()
        pool.orchestrator.sync_project_branches = AsyncMock(
            side_effect=RuntimeError("Circuit breaker open for service orchestrator"),
        )

        resp = await self._sync(pool)

        assert resp.status_code == 503

    async def test_a_caller_following_a_run_names_it_and_starts_nothing(self) -> None:
        """The run id comes back in every answer, and a caller told "still running" hands it
        back: without it, asking again after the pass had died started a new pass (ADR-168)."""
        pool = self._pool(_SyncResponse(still_running=True, run_id="run-7"))

        first = await self._sync(pool)
        await self._sync(pool, body={"follow_run_id": first.json()["run_id"]})

        calls = pool.orchestrator.sync_project_branches.await_args_list
        assert [call.args[0].follow_run_id for call in calls] == ["", "run-7"]

    async def test_a_key_the_route_does_not_know_is_refused(self) -> None:
        """A misspelled field would otherwise be ignored in silence, and the caller would start
        a new pass while believing it followed the old one."""
        pool = self._pool(_SyncResponse())

        resp = await self._sync(pool, body={"follow_run": "run-7"})

        assert resp.status_code == 422
        pool.orchestrator.sync_project_branches.assert_not_awaited()

    async def test_a_failed_pass_is_an_answer_not_an_error(self) -> None:
        """The pass failing is what the caller asked about, not a fault of this route."""
        sentence = "the branch sweep went silent for 10 minutes while on \"content merges\""
        pool = self._pool(_SyncResponse(failed=True, failure=sentence, run_id="run-7"))

        resp = await self._sync(pool)

        assert resp.status_code == 200
        body = resp.json()
        assert (body["failed"], body["failure"], body["run_id"]) == (True, sentence, "run-7")

    async def test_every_answer_field_reaches_the_caller(self) -> None:
        """Derived from the message the orchestrator returns, not from a list: a hand-written
        dict is a filter, and the field it forgets is dropped without a word."""
        from ai_council_proto.ai_council.orchestrator.v1 import SyncProjectBranchesResponse

        body = (await self._sync(self._pool(_SyncResponse(failed=True)))).json()

        missing = set(SyncProjectBranchesResponse.__dataclass_fields__) - set(body)
        assert missing == set(), f"dropped by the gateway: {sorted(missing)}"


@pytest.mark.asyncio
class TestLastSweepCarriesWhatTheJournalHolds:
    """Every field of the journal row reaches the branches page — derived from the proto message
    the servicer returns, not from a list somebody keeps (ADR-167 added three, and a hand list is
    how a route drops the fourth)."""

    #: Deliberate omissions, each with its reason: the project is the URL the caller asked about,
    #: and the row id is the journal's own key, which nothing on the branches page acts on.
    _NOT_FORWARDED = frozenset({"id", "project_id"})

    async def test_every_journal_field_is_forwarded(self) -> None:
        from ai_council_proto.ai_council.state.v1 import (
            BranchSyncRun,
            GetLastBranchSyncRunResponse,
        )

        pool = MagicMock()
        pool.state = AsyncMock()
        pool.state.get_last_branch_sync_run = AsyncMock(
            return_value=GetLastBranchSyncRunResponse(
                found=True,
                run=BranchSyncRun(
                    project_id=PID, trigger="sweep",
                    anchors_readmitted=20, anchors_undecided=0, deletions_deferred=138,
                    content_merges_unchecked=4,
                ),
            ),
        )
        with patch("api_gateway.routes.graph.enforce_project_permission", AsyncMock()):
            body = (await _get(pool, f"/api/v1/projects/{PID}/branches/last-sync")).json()

        missing = set(BranchSyncRun.__dataclass_fields__) - self._NOT_FORWARDED - set(body)
        assert missing == set(), f"dropped by the gateway: {sorted(missing)}"
        assert (body["anchors_readmitted"], body["anchors_undecided"],
                body["deletions_deferred"], body["content_merges_unchecked"]) == (20, 0, 138, 4)
