"""Tests for the local-HEAD enrichment that lives in state-service.

The git-HEAD read previously lived in api-gateway, which violated
``no-smart-api-gateway`` (sync filesystem call on the request path).
T-WD-003 close-out moved it to state-service, where the same module
already owns ``local_clone_path`` and the on-host ``/projects`` mount.
This file covers both the cheap-IO helper and the gRPC handlers'
enrichment wiring.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.common.v1 import Pagination
from ai_council_proto.ai_council.state.v1 import (
    GetProjectRequest,
    ListProjectsRequest,
)
from ai_council_shared.tenant_scope import scope_every_company
from state_service.models import Project, Repository
from state_service.project_rpcs import _read_local_head_branch, _read_local_head_branch_sync
from state_service.servicer import StateServiceImpl


def _project(
    *,
    id_: str = "p1",
    repository_url: str | None = None,
    provider: str = "local",
) -> Project:
    """M8.1.b: identity derives from the first repository — materialise
    one carrying the requested provider/path."""
    now = datetime.now(UTC)
    project = Project(
        id=id_,
        name="x",
        languages=[],
        local_clone_path=None,
        created_at=now,
        updated_at=now,
    )
    if provider != "local" or repository_url:
        project.repositories = [Repository(
            id=f"r-{id_}",
            project_id=id_,
            name="repo",
            provider=provider,
            canonical_url=(
                repository_url or f"https://gl.example/{id_}.git"
            ) if provider != "local" else f"local://r-{id_}",
            local_path=repository_url if provider == "local" else None,
            created_at=now,
        )]
    else:
        project.repositories = []
    return project


# ---------------------------------------------------------------------------
# Sync helper — full coverage of the cases the gateway used to host.
# ---------------------------------------------------------------------------


class TestReadLocalHeadBranchSync:
    """Failure mode is always empty string — gRPC field stays string,
    callers treat empty as «I don't know» and fall back to default_branch.
    """

    def test_normal_head_returns_branch_name(self, tmp_path) -> None:
        repo = tmp_path / "proj"
        (repo / ".git").mkdir(parents=True)
        (repo / ".git" / "HEAD").write_text("ref: refs/heads/stable\n")
        assert _read_local_head_branch_sync(str(repo)) == "stable"

    def test_detached_head_returns_empty(self, tmp_path) -> None:
        repo = tmp_path / "proj"
        (repo / ".git").mkdir(parents=True)
        (repo / ".git" / "HEAD").write_text(
            "0123456789abcdef0123456789abcdef01234567\n",
        )
        assert _read_local_head_branch_sync(str(repo)) == ""

    def test_worktree_follows_gitdir_indirection(self, tmp_path) -> None:
        """``.git`` as a file (worktree case) points at the real gitdir."""
        real_gitdir = tmp_path / "real-git"
        real_gitdir.mkdir()
        (real_gitdir / "HEAD").write_text("ref: refs/heads/feature/x\n")
        worktree = tmp_path / "wt"
        worktree.mkdir()
        (worktree / ".git").write_text(f"gitdir: {real_gitdir}\n")
        assert _read_local_head_branch_sync(str(worktree)) == "feature/x"

    def test_missing_repo_returns_empty(self, tmp_path) -> None:
        assert _read_local_head_branch_sync(str(tmp_path / "missing")) == ""

    def test_empty_path_returns_empty(self) -> None:
        assert _read_local_head_branch_sync("") == ""
        assert _read_local_head_branch_sync(None) == ""


# ---------------------------------------------------------------------------
# Async wrapper — confirms thread-offload is exercised end-to-end.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestReadLocalHeadBranchAsync:
    async def test_async_wrapper_delegates_to_sync(self, tmp_path) -> None:
        repo = tmp_path / "proj"
        (repo / ".git").mkdir(parents=True)
        (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        assert await _read_local_head_branch(str(repo)) == "main"

    async def test_async_short_circuits_on_empty_path(self) -> None:
        # No reason to schedule a worker thread for a known-empty input.
        assert await _read_local_head_branch("") == ""
        assert await _read_local_head_branch(None) == ""


# ---------------------------------------------------------------------------
# Servicer enrichment — the bug fix this whole file exists for.
# ---------------------------------------------------------------------------


@pytest.fixture
def repo_mock() -> MagicMock:
    return MagicMock()


@pytest.fixture
def servicer(repo_mock: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo_mock)


@pytest.mark.asyncio
class TestGetProjectEnrichment:
    async def test_local_project_populates_current_branch(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
        tmp_path,
    ) -> None:
        repo_path = tmp_path / "proj"
        (repo_path / ".git").mkdir(parents=True)
        (repo_path / ".git" / "HEAD").write_text("ref: refs/heads/stable\n")
        repo_mock.get_project = AsyncMock(
            return_value=_project(repository_url=str(repo_path), provider="local"),
        )

        resp = await servicer.get_project(GetProjectRequest(id="p1"))

        assert resp.project.current_branch == "stable"

    async def test_forge_project_leaves_current_branch_empty(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
    ) -> None:
        # Forge-backed project: no on-host working tree, so we MUST NOT
        # try to read one. Empty string is the wire signal for "unknown".
        repo_mock.get_project = AsyncMock(
            return_value=_project(
                repository_url="https://github.com/acme/x",
                provider="github",
            ),
        )

        resp = await servicer.get_project(GetProjectRequest(id="p1"))

        assert resp.project.current_branch == ""

    async def test_local_project_with_unreadable_head_returns_empty(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
        tmp_path,
    ) -> None:
        # Path exists in the model but the working tree was nuked under
        # us — this is the «I don't know» case the helper is built for.
        repo_mock.get_project = AsyncMock(
            return_value=_project(
                repository_url=str(tmp_path / "nonexistent"),
                provider="local",
            ),
        )

        resp = await servicer.get_project(GetProjectRequest(id="p1"))

        assert resp.project.current_branch == ""


@pytest.mark.asyncio
class TestListProjectsEnrichment:
    async def test_enriches_local_rows_only(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
        tmp_path,
    ) -> None:
        local_path = tmp_path / "local"
        (local_path / ".git").mkdir(parents=True)
        (local_path / ".git" / "HEAD").write_text("ref: refs/heads/feat-1\n")

        local_proj = _project(
            id_="p-local", repository_url=str(local_path), provider="local",
        )
        forge_proj = _project(
            id_="p-gh",
            repository_url="https://github.com/acme/y",
            provider="github",
        )
        repo_mock.list_projects = AsyncMock(
            return_value=[local_proj, forge_proj],
        )
        repo_mock.count_listed_projects = AsyncMock(return_value=2)

        resp = await servicer.list_projects(
            ListProjectsRequest(
                pagination=Pagination(page=1, page_size=50),
                scope=scope_every_company(),
            ),
        )

        # Order preserved; only the local row gets a populated branch.
        assert [p.id for p in resp.projects] == ["p-local", "p-gh"]
        assert resp.projects[0].current_branch == "feat-1"
        assert resp.projects[1].current_branch == ""

    async def test_empty_list_short_circuits_without_gather(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
    ) -> None:
        repo_mock.list_projects = AsyncMock(return_value=[])
        repo_mock.count_listed_projects = AsyncMock(return_value=0)

        resp = await servicer.list_projects(
            ListProjectsRequest(
                pagination=Pagination(page=1, page_size=50),
                scope=scope_every_company(),
            ),
        )

        assert resp.projects == []
