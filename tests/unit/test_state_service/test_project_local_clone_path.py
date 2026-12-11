"""Unit tests for ``SetProjectLocalClonePath`` RPC + ``_project_to_proto``
local_clone_path surface (T2.5.a, ADR-024).

Covers:

* ``_project_to_proto`` exposes ``local_clone_path`` and falls back ``path``
  to the new column when populated, retaining ``repository_url`` legacy
  semantics for ``provider='local'`` rows.
* ``StateServiceImpl.set_project_local_clone_path`` validates inputs and
  threads results through the repository.
"""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    SetProjectLocalClonePathRequest,
)
from state_service.models import Project, Repository
from state_service.project_wire import _project_to_proto
from state_service.servicer import StateServiceImpl


def _project(
    *,
    id_: str = "proj-1",
    repository_url: str | None = None,
    local_clone_path: str | None = None,
    provider: str = "github",
    canonical_url: str = "https://github.com/acme/alpha",
) -> Project:
    now = datetime.now(UTC)
    project = Project(
        id=id_,
        name="demo",
        languages=[],
        created_at=now,
        updated_at=now,
        local_clone_path=local_clone_path,
    )
    # M8.1.b: path derives from local_clone_path, else the first repo's
    # local_path (local provider).
    if provider != "local":
        project.repositories = [Repository(
            id=f"r-{id_}", project_id=id_, name="repo",
            provider=provider, canonical_url=canonical_url,
            created_at=now,
        )]
    elif repository_url:
        project.repositories = [Repository(
            id=f"r-{id_}", project_id=id_, name="repo",
            provider="local", canonical_url=f"local://r-{id_}",
            local_path=repository_url, created_at=now,
        )]
    else:
        project.repositories = []
    return project


class TestProjectToProtoLocalClonePath:
    def test_surfaces_local_clone_path_when_set(self) -> None:
        orm = _project(local_clone_path="/clones/proj-1")
        proto = _project_to_proto(orm)
        assert proto.local_clone_path == "/clones/proj-1"

    def test_path_prefers_local_clone_path_over_repository_url(self) -> None:
        # Forge-origin row that has been cloned: repository_url is empty
        # (forge projects don't carry one); local_clone_path drives ``path``.
        orm = _project(repository_url=None, local_clone_path="/clones/proj-1")
        proto = _project_to_proto(orm)
        assert proto.path == "/clones/proj-1"

    def test_path_falls_back_to_repository_url_for_legacy_local(self) -> None:
        # Legacy provider='local' row — local_clone_path is NULL and
        # repository_url remains the on-host filesystem path.
        orm = _project(
            provider="local",
            repository_url="/var/projects/legacy",
            local_clone_path=None,
        )
        proto = _project_to_proto(orm)
        assert proto.path == "/var/projects/legacy"
        assert proto.local_clone_path == ""

    def test_path_empty_when_neither_set(self) -> None:
        # Forge-origin row pre-clone: neither column populated.
        orm = _project(repository_url=None, local_clone_path=None)
        proto = _project_to_proto(orm)
        assert proto.path == ""
        assert proto.local_clone_path == ""


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.set_project_local_clone_path = AsyncMock(return_value=True)
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo_mock)


@pytest.mark.asyncio
class TestSetProjectLocalClonePath:
    async def test_forwards_to_repository_and_returns_updated_true(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        resp = await servicer.set_project_local_clone_path(
            SetProjectLocalClonePathRequest(
                project_id="proj-1",
                local_clone_path="/clones/proj-1",
            ),
        )
        repo_mock.set_project_local_clone_path.assert_awaited_once_with(
            "proj-1", "/clones/proj-1",
        )
        assert resp.updated is True

    async def test_returns_updated_false_when_repo_did_not_match(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # Race with project deletion — clone activity must not error out.
        repo_mock.set_project_local_clone_path.return_value = False
        resp = await servicer.set_project_local_clone_path(
            SetProjectLocalClonePathRequest(
                project_id="gone", local_clone_path="/clones/gone",
            ),
        )
        assert resp.updated is False

    async def test_rejects_empty_project_id(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_project_local_clone_path(
                SetProjectLocalClonePathRequest(
                    project_id="", local_clone_path="/clones/x",
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_rejects_empty_local_clone_path(
        self, servicer: StateServiceImpl,
    ) -> None:
        # Clearing the path is destructive — no current caller needs it.
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_project_local_clone_path(
                SetProjectLocalClonePathRequest(
                    project_id="proj-1", local_clone_path="",
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_rejects_oversize_local_clone_path(
        self, servicer: StateServiceImpl,
    ) -> None:
        # Column capped at 1024 — reject before the DB so the user-facing
        # error is the validation message, not a Postgres data-too-long.
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_project_local_clone_path(
                SetProjectLocalClonePathRequest(
                    project_id="proj-1", local_clone_path="/" + "a" * 1024,
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
