"""Unit tests for the commit-poll watermark RPC (T1.8.a, ADR-024).

Covers:

* ``_project_to_proto`` surfaces ``owner_id`` + ``last_polled_sha``.
* ``StateServiceImpl.create_project`` forwards ``owner_id`` to the repository.
* ``StateServiceImpl.set_project_last_polled_sha`` validates its inputs and
  threads results through the repository.
"""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    CreateProjectRequest,
    SetProjectLastBatchShaRequest,
    SetProjectLastPolledShaRequest,
)
from state_service.models import Project, Repository
from state_service.project_wire import _project_to_proto
from state_service.servicer import StateServiceImpl


def _project(
    *,
    id_: str = "proj-1",
    owner_id: str | None = None,
    last_polled_sha: str | None = None,
    last_batch_sha: str | None = None,
    provider: str = "local",
    canonical_url: str = "local://proj-1",
) -> Project:
    now = datetime.now(UTC)
    project = Project(
        id=id_,
        name="demo",
        languages=[],
        created_at=now,
        updated_at=now,
        owner_id=owner_id,
        last_batch_sha=last_batch_sha,
    )
    # M8.1.b: watermark/identity derive from the first repository.
    if provider != "local" or last_polled_sha:
        project.repositories = [Repository(
            id=f"r-{id_}",
            project_id=id_,
            name="repo",
            provider=provider,
            canonical_url=canonical_url,
            last_polled_sha=last_polled_sha,
            created_at=now,
        )]
    else:
        project.repositories = []
    return project


class TestProjectToProto:
    def test_surfaces_owner_id_and_last_polled_sha(self) -> None:
        orm = _project(
            owner_id="user-uuid-1",
            last_polled_sha="abc123def456",
            provider="github",
            canonical_url="https://github.com/acme/alpha",
        )
        proto = _project_to_proto(orm)
        assert proto.owner_id == "user-uuid-1"
        assert proto.last_polled_sha == "abc123def456"

    def test_empty_owner_id_passes_through_as_empty(self) -> None:
        orm = _project(owner_id=None)
        proto = _project_to_proto(orm)
        assert proto.owner_id == ""
        assert proto.last_polled_sha == ""

    def test_surfaces_last_batch_sha(self) -> None:
        # T11.3.b — the nightly-batch dedup watermark must reach the sweep via
        # ListProjects. Empty when never batched.
        assert _project_to_proto(_project(last_batch_sha="batch-sha-1")).last_batch_sha == "batch-sha-1"
        assert _project_to_proto(_project(last_batch_sha=None)).last_batch_sha == ""


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.create_project = AsyncMock(return_value=_project(owner_id="user-uuid-1"))
    repo.set_project_last_polled_sha = AsyncMock(return_value=True)
    repo.set_project_last_batch_sha = AsyncMock(return_value=True)
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo_mock)


@pytest.mark.asyncio
class TestCreateProjectForwardsOwnerId:
    async def test_forwards_owner_id_when_set(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        req = CreateProjectRequest(
            name="a", path="", languages=[], owner_id="user-uuid-1",
        )
        await servicer.create_project(req)
        repo_mock.create_project.assert_awaited_once()
        kwargs = repo_mock.create_project.await_args.kwargs
        assert kwargs["owner_id"] == "user-uuid-1"

    async def test_empty_owner_id_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # ADR-041: owner is mandatory — an empty owner_id is rejected with
        # INVALID_ARGUMENT before any insert (no more silent NULL owners).
        import grpclib
        from grpclib.const import Status as GRPCStatus

        req = CreateProjectRequest(name="a", path="", languages=[])
        with pytest.raises(grpclib.GRPCError) as ei:
            await servicer.create_project(req)
        assert ei.value.status == GRPCStatus.INVALID_ARGUMENT
        repo_mock.create_project.assert_not_awaited()


@pytest.mark.asyncio
class TestSetProjectLastPolledSha:
    async def test_forwards_to_repository_and_returns_updated_true(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        resp = await servicer.set_project_last_polled_sha(
            SetProjectLastPolledShaRequest(project_id="proj-1", sha="abc123"),
        )
        repo_mock.set_project_last_polled_sha.assert_awaited_once_with(
            "proj-1", "abc123",
        )
        assert resp.updated is True

    async def test_returns_updated_false_when_repo_did_not_match(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.set_project_last_polled_sha.return_value = False
        resp = await servicer.set_project_last_polled_sha(
            SetProjectLastPolledShaRequest(project_id="gone", sha="abc"),
        )
        assert resp.updated is False

    async def test_rejects_empty_project_id(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_project_last_polled_sha(
                SetProjectLastPolledShaRequest(project_id="", sha="abc"),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_rejects_empty_sha(self, servicer: StateServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_project_last_polled_sha(
                SetProjectLastPolledShaRequest(project_id="proj-1", sha=""),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_rejects_too_long_sha(self, servicer: StateServiceImpl) -> None:
        # Column capped at 64 chars — reject oversize before hitting the DB so
        # the Postgres error surface is not the user-facing validation.
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_project_last_polled_sha(
                SetProjectLastPolledShaRequest(
                    project_id="proj-1", sha="a" * 65,
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestSetProjectLastBatchSha:
    """T11.3.b — nightly-batch dedup watermark RPC (mirrors polled-sha)."""

    async def test_forwards_to_repository_and_returns_updated_true(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        resp = await servicer.set_project_last_batch_sha(
            SetProjectLastBatchShaRequest(project_id="proj-1", sha="batch-sha"),
        )
        repo_mock.set_project_last_batch_sha.assert_awaited_once_with(
            "proj-1", "batch-sha",
        )
        assert resp.updated is True

    async def test_returns_updated_false_when_repo_did_not_match(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # Project deleted mid-run — the workflow's best-effort stamp tolerates
        # this without an error (NOT_FOUND is not raised).
        repo_mock.set_project_last_batch_sha.return_value = False
        resp = await servicer.set_project_last_batch_sha(
            SetProjectLastBatchShaRequest(project_id="gone", sha="abc"),
        )
        assert resp.updated is False

    async def test_rejects_empty_project_id(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_project_last_batch_sha(
                SetProjectLastBatchShaRequest(project_id="", sha="abc"),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_allows_empty_sha_for_gitless_projects(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # Git-less LOCAL projects have no head SHA, but a complete batch/full run
        # must still stamp last_batch_at (the freshness banner). Empty sha is
        # forwarded to the repo, which sets last_batch_sha="" + last_batch_at=now.
        resp = await servicer.set_project_last_batch_sha(
            SetProjectLastBatchShaRequest(project_id="proj-local", sha=""),
        )
        repo_mock.set_project_last_batch_sha.assert_awaited_once_with(
            "proj-local", "",
        )
        assert resp.updated is True

    async def test_rejects_too_long_sha(self, servicer: StateServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_project_last_batch_sha(
                SetProjectLastBatchShaRequest(project_id="proj-1", sha="a" * 65),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
