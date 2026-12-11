"""Unit tests for the project forge-identity fields on state-service.

T2.1 of the workspace roadmap, `knowledge/note/22e46db9d2f748d8b6475262d79d8eba` (ADR-024, ADR-025). Covers:

* ``_project_to_proto`` surfaces ``canonical_url`` / ``provider`` /
  ``provider_project_id`` / ``default_branch``.
* ``StateServiceImpl.create_project`` forwards forge-identity fields from
  the request to the repository.
* Legacy create calls (no forge fields on the request) keep working — the
  repository is called without forge kwargs so the auto-synthesis path
  in the repository takes over.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.state.v1 import (
    CreateProjectRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    Project as ProtoProject,
)
from state_service.models import Project, Repository
from state_service.project_wire import _project_to_proto
from state_service.servicer import StateServiceImpl


def _project(
    *,
    id_: str = "proj-1",
    name: str = "demo",
    repository_url: str | None = None,
    canonical_url: str = "local://proj-1",
    provider: str = "local",
    provider_project_id: str | None = None,
    default_branch: str = "main",
    languages: list[str] | None = None,
) -> Project:
    """M8.1.b: the identity columns are gone — the helper materialises a
    FIRST REPOSITORY carrying the requested identity so ``_project_to_proto``
    derives the same wire fields the old column-based tests asserted."""
    now = datetime.now(UTC)
    project = Project(
        id=id_,
        name=name,
        languages=languages or [],
        created_at=now,
        updated_at=now,
    )
    if provider and provider != "local":
        repo = Repository(
            id=f"repo-{id_}",
            project_id=id_,
            name="repo",
            provider=provider,
            canonical_url=canonical_url,
            provider_repo_id=provider_project_id,
            default_branch=default_branch,
            created_at=now,
        )
        project.repositories = [repo]
    elif repository_url:
        repo = Repository(
            id=f"repo-{id_}",
            project_id=id_,
            name="repo",
            provider="local",
            canonical_url=f"local://repo-{id_}",
            local_path=repository_url,
            default_branch=default_branch,
            created_at=now,
        )
        project.repositories = [repo]
    else:
        project.repositories = []
    return project


class TestProjectToProto:
    def test_includes_forge_fields_for_gitlab_project(self) -> None:
        orm = _project(
            repository_url="https://gitlab.com/acme/alpha.git",
            canonical_url="https://gitlab.com/acme/alpha",
            provider="gitlab",
            provider_project_id="42",
            default_branch="develop",
        )

        proto = _project_to_proto(orm)

        assert proto.canonical_url == "https://gitlab.com/acme/alpha"
        assert proto.provider == "gitlab"
        assert proto.provider_project_id == "42"
        assert proto.default_branch == "develop"

    def test_defaults_provider_to_local_on_falsy_orm_value(self) -> None:
        # Model invariant says provider is NOT NULL, but belt-and-braces on
        # the serializer — prefer "local" over leaking an empty string to
        # callers that branch on provider.
        orm = _project(provider="")
        proto = _project_to_proto(orm)
        assert proto.provider == "local"

    def test_empty_provider_project_id_passes_through_as_empty(self) -> None:
        orm = _project(provider_project_id=None)
        proto = _project_to_proto(orm)
        assert proto.provider_project_id == ""

    def test_zero_repo_project_synthesises_local_identity(self) -> None:
        # M8.1.b: no repositories → the derived identity is the synthetic
        # local URL (never an empty string on the wire).
        orm = _project()
        proto = _project_to_proto(orm)
        assert proto.provider == "local"
        assert proto.canonical_url == f"local://{orm.id}"


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.create_project = AsyncMock(
        return_value=_project(
            canonical_url="https://github.com/acme/alpha",
            provider="github",
            provider_project_id="acme/alpha",
            default_branch="main",
        ),
    )
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo_mock)


@pytest.mark.asyncio
class TestCreateProject:
    async def test_forwards_forge_fields_when_request_sets_them(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
    ) -> None:
        req = CreateProjectRequest(
            name="alpha",
            path="",
            languages=["python"],
            canonical_url="https://github.com/acme/alpha",
            provider="github",
            provider_project_id="acme/alpha",
            default_branch="main",
            owner_id="u1",
        )

        resp = await servicer.create_project(req)

        repo_mock.create_project.assert_awaited_once_with(
            name="alpha",
            repository_url="",
            languages=["python"],
            canonical_url="https://github.com/acme/alpha",
            provider="github",
            provider_project_id="acme/alpha",
            default_branch="main",
            owner_id="u1",
        )
        assert isinstance(resp.project, ProtoProject)
        assert resp.project.provider == "github"
        assert resp.project.canonical_url == "https://github.com/acme/alpha"

    async def test_legacy_request_omits_forge_kwargs(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
    ) -> None:
        # CreateProjectRequest default-initialises forge strings to "" — the
        # servicer must treat empty as "not set" so the repository can
        # auto-synthesise ``local://<id>`` without an explicit override.
        req = CreateProjectRequest(
            name="legacy", path="/tmp/legacy", languages=[], owner_id="u1",
        )

        await servicer.create_project(req)

        kwargs = repo_mock.create_project.await_args.kwargs
        assert kwargs == {
            "name": "legacy",
            "repository_url": "/tmp/legacy",
            "languages": [],
            "owner_id": "u1",
        }
        assert "canonical_url" not in kwargs
        assert "provider" not in kwargs
        assert "provider_project_id" not in kwargs
        assert "default_branch" not in kwargs

    async def test_partial_forge_request_only_forwards_set_fields(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
    ) -> None:
        # canonical_url + provider supplied, but no provider_project_id /
        # default_branch — the omitted pair must not appear as empty-string
        # kwargs, otherwise the repo layer would persist an empty string
        # instead of letting the model default apply.
        req = CreateProjectRequest(
            name="partial",
            path="",
            languages=[],
            canonical_url="https://gitlab.com/acme/beta",
            provider="gitlab",
            owner_id="u1",
        )

        await servicer.create_project(req)

        kwargs = repo_mock.create_project.await_args.kwargs
        assert kwargs["canonical_url"] == "https://gitlab.com/acme/beta"
        assert kwargs["provider"] == "gitlab"
        assert "provider_project_id" not in kwargs
        assert "default_branch" not in kwargs
