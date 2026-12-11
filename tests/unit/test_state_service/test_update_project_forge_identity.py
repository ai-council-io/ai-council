"""Unit tests for ``UpdateProjectForgeIdentity`` (T2.4, ADR-024)."""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import UpdateProjectForgeIdentityRequest
from state_service.models import Project
from state_service.servicer import StateServiceImpl


def _project(
    *,
    id_: str = "proj-1",
    provider: str = "github",
    canonical_url: str = "https://github.com/acme/alpha",
    provider_project_id: str | None = "acme/alpha",
    default_branch: str = "main",
    owner_id: str | None = "user-1",
) -> Project:
    now = datetime.now(UTC)
    return Project(
        id=id_,
        name="demo",
        owner_id=owner_id,
        languages=[],
        created_at=now,
        updated_at=now,
    )


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.update_project_forge_identity = AsyncMock(return_value=_project())
    # M8.1: the servicer also upserts the identity onto the first repo and
    # re-reads the project for the derived wire fields.
    repo.upsert_first_repo_forge_identity = AsyncMock(return_value=None)
    repo.get_project = AsyncMock(return_value=_project())
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo_mock)


def _req(**overrides: object) -> UpdateProjectForgeIdentityRequest:
    defaults: dict[str, object] = {
        "project_id": "proj-1",
        "provider": "github",
        "canonical_url": "https://github.com/acme/alpha",
        "provider_project_id": "acme/alpha",
        "default_branch": "main",
        "owner_id": "user-1",
    }
    defaults.update(overrides)
    return UpdateProjectForgeIdentityRequest(**defaults)  # type: ignore[arg-type]


@pytest.mark.asyncio
class TestHappyPath:
    async def test_upserts_identity_onto_first_repo(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
    ) -> None:
        """M8.1.b: the identity lands on the REPOSITORY; the project row
        only receives the optional owner transfer."""
        resp = await servicer.update_project_forge_identity(_req())
        repo_mock.upsert_first_repo_forge_identity.assert_awaited_once_with(
            "proj-1",
            provider="github",
            canonical_url="https://github.com/acme/alpha",
            provider_repo_id="acme/alpha",
            default_branch="main",
        )
        # owner transfer requested → the only project-level update.
        _, updates = repo_mock.update_project_forge_identity.await_args.args
        assert updates == {"owner_id": "user-1"}
        assert resp.project.id == "proj-1"

    async def test_no_owner_transfer_skips_project_update(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
    ) -> None:
        await servicer.update_project_forge_identity(
            _req(default_branch="", owner_id=""),
        )
        repo_mock.update_project_forge_identity.assert_not_awaited()
        repo_mock.upsert_first_repo_forge_identity.assert_awaited_once()

    async def test_local_provider_skips_repo_upsert(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
    ) -> None:
        # Migrating back to 'local' has no forge identity to stamp.
        await servicer.update_project_forge_identity(
            _req(provider="local", provider_project_id=""),
        )
        repo_mock.upsert_first_repo_forge_identity.assert_not_awaited()


@pytest.mark.asyncio
class TestValidation:
    async def test_rejects_empty_project_id(self, servicer: StateServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.update_project_forge_identity(_req(project_id=""))
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_rejects_unknown_provider(self, servicer: StateServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.update_project_forge_identity(_req(provider="no-such-forge"))
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_rejects_empty_canonical_url(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.update_project_forge_identity(_req(canonical_url=""))
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_forge_provider_requires_provider_project_id(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.update_project_forge_identity(
                _req(provider="github", provider_project_id=""),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestRepoFailures:
    async def test_not_found_raises_grpc_not_found(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
    ) -> None:
        repo_mock.update_project_forge_identity.return_value = None
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.update_project_forge_identity(_req())
        assert exc_info.value.status == grpclib.const.Status.NOT_FOUND

    async def test_duplicate_canonical_url_maps_to_already_exists(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
    ) -> None:
        # M8.1.b: the unique constraint lives on repositories now; the
        # servicer must translate the repo-upsert violation rather than
        # leak the DB-layer error.
        repo_mock.upsert_first_repo_forge_identity.side_effect = RuntimeError(
            "(psycopg2.errors.UniqueViolation) duplicate key value violates "
            "unique constraint 'uq_repositories_canonical_url'",
        )
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.update_project_forge_identity(_req())
        assert exc_info.value.status == grpclib.const.Status.ALREADY_EXISTS

    async def test_other_errors_propagate(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
    ) -> None:
        # Unrelated DB failures should NOT be swallowed as ALREADY_EXISTS.
        repo_mock.update_project_forge_identity.side_effect = RuntimeError(
            "connection reset",
        )
        with pytest.raises(RuntimeError, match="connection reset"):
            await servicer.update_project_forge_identity(_req())
