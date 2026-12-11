"""``OrchestratorServiceImpl.seed_project_knowledge`` — the button behind the seed (AF-3).

Two things this RPC has to get right, and both were wrong in the first live run.

**"Started" must not mean "I attached to yours."** `USE_EXISTING` joins a running workflow
silently: it neither raises nor reports which happened, so a flag derived from the start call
reads `true` in both cases. Pressing the button twice reported "started" twice. A value that
cannot tell the two outcomes apart is not a signal — the same failure the seed's own report
already made once, counting skips as captures.

**A refusal must name what is missing.** "No forge repository" and "no owner with forge
credentials" have different fixes, and neither of them is "try again".
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import grpclib
import grpclib.const
import pytest
from ai_council_proto.ai_council.orchestrator.v1 import SeedProjectKnowledgeRequest
from orchestrator_service.activities.seed_runs import RepositorySeedTarget, SeedTargets
from orchestrator_service.servicer import OrchestratorServiceImpl
from temporalio.client import WorkflowExecutionStatus
from temporalio.service import RPCError, RPCStatusCode

pytestmark = pytest.mark.asyncio

PID = "11111111-1111-1111-1111-111111111111"


def _target(owner: str = "owner-1") -> RepositorySeedTarget:
    return RepositorySeedTarget(
        project_id=PID,
        repository_id="repo-1",
        provider="gitlab",
        provider_repo_id="42",
        repository_name="api",
        owner_id=owner,
    )


def _servicer(
    monkeypatch: pytest.MonkeyPatch,
    targets: SeedTargets,
    *,
    running: bool | None = False,
) -> tuple[OrchestratorServiceImpl, MagicMock]:
    """Servicer with a stubbed roster and a describable workflow handle.

    ``running=None`` means the workflow id has never been used — `describe` raises NOT_FOUND,
    exactly as Temporal does for a workflow that does not exist.
    """
    from orchestrator_service import servicer as mod

    async def _list(_project_id: str, _include_seeded: bool) -> SeedTargets:  # noqa: FBT001
        return targets

    monkeypatch.setattr(mod, "list_repositories_to_seed", _list)

    handle = MagicMock()
    if running is None:
        handle.describe = AsyncMock(
            side_effect=RPCError("not found", RPCStatusCode.NOT_FOUND, b""),
        )
    else:
        described = MagicMock()
        described.status = (
            WorkflowExecutionStatus.RUNNING if running
            else WorkflowExecutionStatus.COMPLETED
        )
        handle.describe = AsyncMock(return_value=described)

    client = MagicMock()
    client.get_workflow_handle = MagicMock(return_value=handle)
    client.start_workflow = AsyncMock()
    return OrchestratorServiceImpl(temporal_client=client), client  # type: ignore[arg-type]


class TestStartedMeansStarted:
    async def test_a_first_press_starts_and_says_so(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer, client = _servicer(
            monkeypatch, SeedTargets(targets=[_target()]), running=None,
        )
        resp = await servicer.seed_project_knowledge(
            SeedProjectKnowledgeRequest(project_id=PID, user_id="u-1"),
        )
        assert resp.started is True
        assert resp.repositories == 1
        assert client.start_workflow.await_count == 1

    async def test_a_press_while_it_runs_reports_that_it_joined(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The control case, and the one the live run got wrong."""
        servicer, client = _servicer(
            monkeypatch, SeedTargets(targets=[_target()]), running=True,
        )
        resp = await servicer.seed_project_knowledge(
            SeedProjectKnowledgeRequest(project_id=PID),
        )
        assert resp.started is False
        assert client.start_workflow.await_count == 0, (
            "a rival run was started beside the one already going"
        )

    async def test_a_finished_run_can_be_started_again(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Seeding is idempotent by construction, so a re-run must not be refused."""
        servicer, client = _servicer(
            monkeypatch, SeedTargets(targets=[_target()]), running=False,
        )
        resp = await servicer.seed_project_knowledge(
            SeedProjectKnowledgeRequest(project_id=PID),
        )
        assert resp.started is True
        assert client.start_workflow.await_count == 1

    async def test_the_workflow_id_is_per_project(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer, _client = _servicer(
            monkeypatch, SeedTargets(targets=[_target()]), running=None,
        )
        resp = await servicer.seed_project_knowledge(
            SeedProjectKnowledgeRequest(project_id=PID),
        )
        assert resp.workflow_id.endswith(PID)


class TestARefusalNamesWhatIsMissing:
    async def test_a_project_with_no_forge_repository(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer, client = _servicer(monkeypatch, SeedTargets(targets=[]), running=None)
        with pytest.raises(grpclib.GRPCError) as excinfo:
            await servicer.seed_project_knowledge(
                SeedProjectKnowledgeRequest(project_id=PID),
            )
        assert excinfo.value.status == grpclib.const.Status.FAILED_PRECONDITION
        assert "forge repository" in str(excinfo.value.message)
        assert client.start_workflow.await_count == 0

    async def test_a_project_whose_owner_has_no_credentials(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A different fix from the one above — connect an owner, not a repository."""
        servicer, _client = _servicer(
            monkeypatch, SeedTargets(targets=[_target(owner="")]), running=None,
        )
        with pytest.raises(grpclib.GRPCError) as excinfo:
            await servicer.seed_project_knowledge(
                SeedProjectKnowledgeRequest(project_id=PID),
            )
        assert excinfo.value.status == grpclib.const.Status.FAILED_PRECONDITION
        assert "owner" in str(excinfo.value.message)

    async def test_an_unreadable_roster_is_not_a_refusal(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """"I could not find out" is ours to fix, not the caller's — 503, not 409."""
        servicer, _client = _servicer(
            monkeypatch,
            SeedTargets(resolved=False, error="state-service unreachable"),
            running=None,
        )
        with pytest.raises(grpclib.GRPCError) as excinfo:
            await servicer.seed_project_knowledge(
                SeedProjectKnowledgeRequest(project_id=PID),
            )
        assert excinfo.value.status == grpclib.const.Status.UNAVAILABLE

    async def test_an_empty_project_id_is_refused_locally(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer, _client = _servicer(
            monkeypatch, SeedTargets(targets=[_target()]), running=None,
        )
        with pytest.raises(grpclib.GRPCError) as excinfo:
            await servicer.seed_project_knowledge(SeedProjectKnowledgeRequest())
        assert excinfo.value.status == grpclib.const.Status.INVALID_ARGUMENT
