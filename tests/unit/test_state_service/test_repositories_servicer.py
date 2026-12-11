"""Unit tests for repository CRUD servicer handlers (M1.3, ADR-046)."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    AddRepositoryRequest,
    ListRepositoriesRequest,
    RemoveRepositoryRequest,
    RepositorySpec,
    SetRepositoryLastBatchShaRequest,
    SetRepositoryLastPolledShaRequest,
    UpdateRepositoryRequest,
)
from state_service.models import Project, Repository
from state_service.servicer import StateServiceImpl


def _row(
    *,
    repo_id: str = "r-1",
    project_id: str = "p-1",
    name: str = "airflow",
    provider: str = "gitlab",
    canonical_url: str = "https://gl.example.com/org/airflow.git",
    local_path: str | None = None,
) -> Repository:
    return Repository(
        id=repo_id,
        project_id=project_id,
        name=name,
        description="",
        provider=provider,
        canonical_url=canonical_url,
        provider_repo_id="42",
        default_branch="main",
        local_path=local_path,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )


def _holder(
    *,
    project_id: str = "p-2",
    project_name: str = "dwh/airflow",
    company_id: str = "co-1",
    canonical_url: str = "https://gl.example.com/org/airflow.git",
) -> Repository:
    """A repository row whose ``project`` relationship is populated.

    Models the lookup that turns "already exists" into a message naming the
    project that actually holds the URL.
    """
    row = _row(repo_id="r-9", project_id=project_id, canonical_url=canonical_url)
    row.project = Project(id=project_id, name=project_name, company_id=company_id)
    return row


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.add_repository = AsyncMock(return_value=_row())
    repo.update_repository = AsyncMock(return_value=_row())
    repo.remove_repository = AsyncMock(return_value=True)
    repo.list_repositories = AsyncMock(return_value=[_row()])
    repo.set_repository_last_polled_sha = AsyncMock(return_value=True)
    repo.set_repository_last_batch_sha = AsyncMock(return_value=True)
    repo.get_project = AsyncMock(
        return_value=Project(id="p-1", name="target", company_id="co-1"),
    )
    repo.get_repository_by_canonical_url = AsyncMock(return_value=None)
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo_mock)


def _forge_spec(**overrides: str) -> RepositorySpec:
    fields: dict[str, str] = {
        "provider": "gitlab",
        "canonical_url": "https://gl.example.com/org/airflow.git",
        "provider_repo_id": "42",
        "default_branch": "main",
    }
    fields.update(overrides)
    return RepositorySpec(**fields)


@pytest.mark.asyncio
class TestAddRepository:
    async def test_forwards_spec_to_repo_layer(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        resp = await servicer.add_repository(
            AddRepositoryRequest(project_id="p-1", spec=_forge_spec()),
        )
        assert resp.repository.name == "airflow"
        repo_mock.add_repository.assert_awaited_once_with(
            "p-1",
            name="",
            description="",
            provider="gitlab",
            canonical_url="https://gl.example.com/org/airflow.git",
            provider_repo_id="42",
            default_branch="main",
            local_path="",
        )

    async def test_missing_project_id_invalid_argument(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as err:
            await servicer.add_repository(
                AddRepositoryRequest(project_id="", spec=_forge_spec()),
            )
        assert err.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_unknown_provider_invalid_argument(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as err:
            await servicer.add_repository(
                AddRepositoryRequest(
                    project_id="p-1", spec=_forge_spec(provider="svn"),
                ),
            )
        assert err.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_forge_without_canonical_url_invalid_argument(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as err:
            await servicer.add_repository(
                AddRepositoryRequest(
                    project_id="p-1", spec=_forge_spec(canonical_url=""),
                ),
            )
        assert err.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_local_without_path_invalid_argument(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as err:
            await servicer.add_repository(
                AddRepositoryRequest(
                    project_id="p-1",
                    spec=RepositorySpec(provider="local"),
                ),
            )
        assert err.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_unknown_project_not_found(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.add_repository.return_value = None
        with pytest.raises(grpclib.GRPCError) as err:
            await servicer.add_repository(
                AddRepositoryRequest(project_id="ghost", spec=_forge_spec()),
            )
        assert err.value.status == grpclib.const.Status.NOT_FOUND

    async def test_duplicate_canonical_url_already_exists(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.add_repository.side_effect = Exception(
            'duplicate key value violates unique constraint '
            '"uq_repositories_canonical_url"',
        )
        with pytest.raises(grpclib.GRPCError) as err:
            await servicer.add_repository(
                AddRepositoryRequest(project_id="p-1", spec=_forge_spec()),
            )
        assert err.value.status == grpclib.const.Status.ALREADY_EXISTS
        # Even with no holder found, the URL is named — the caller must be
        # able to tell WHICH repository of a multi-repo request collided.
        assert "https://gl.example.com/org/airflow.git" in str(err.value.message)

    async def test_duplicate_names_the_holding_project_in_the_same_company(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.add_repository.side_effect = Exception(
            'duplicate key value violates unique constraint '
            '"uq_repositories_canonical_url"\nDETAIL:  Key (canonical_url)='
            '(https://gl.example.com/org/airflow.git) already exists.',
        )
        repo_mock.get_repository_by_canonical_url.return_value = _holder(
            project_name="dwh/airflow", company_id="co-1",
        )
        with pytest.raises(grpclib.GRPCError) as err:
            await servicer.add_repository(
                AddRepositoryRequest(project_id="p-1", spec=_forge_spec()),
            )
        message = str(err.value.message)
        assert err.value.status == grpclib.const.Status.ALREADY_EXISTS
        assert "dwh/airflow" in message
        assert "p-2" in message

    async def test_duplicate_hides_a_holder_from_another_company(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # ``canonical_url`` is unique install-wide, so the blocker may sit in
        # a tenant the caller cannot see. Report the fact, never the name.
        repo_mock.add_repository.side_effect = Exception(
            'duplicate key value violates unique constraint '
            '"uq_repositories_canonical_url"\nDETAIL:  Key (canonical_url)='
            '(https://gl.example.com/org/airflow.git) already exists.',
        )
        repo_mock.get_repository_by_canonical_url.return_value = _holder(
            project_name="secret/other-tenant", company_id="co-OTHER",
        )
        with pytest.raises(grpclib.GRPCError) as err:
            await servicer.add_repository(
                AddRepositoryRequest(project_id="p-1", spec=_forge_spec()),
            )
        message = str(err.value.message)
        assert err.value.status == grpclib.const.Status.ALREADY_EXISTS
        assert "secret/other-tenant" not in message
        assert "another company" in message
        assert "https://gl.example.com/org/airflow.git" in message


@pytest.mark.asyncio
class TestUpdateRepository:
    async def test_forwards_optional_fields(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        await servicer.update_repository(
            UpdateRepositoryRequest(
                repository_id="r-1", description="dwh pipelines",
            ),
        )
        repo_mock.update_repository.assert_awaited_once_with(
            "r-1", description="dwh pipelines", default_branch=None,
        )

    async def test_not_found(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.update_repository.return_value = None
        with pytest.raises(grpclib.GRPCError) as err:
            await servicer.update_repository(
                UpdateRepositoryRequest(repository_id="ghost"),
            )
        assert err.value.status == grpclib.const.Status.NOT_FOUND


@pytest.mark.asyncio
class TestRemoveAndList:
    async def test_remove_returns_flag(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.remove_repository.return_value = False
        resp = await servicer.remove_repository(
            RemoveRepositoryRequest(repository_id="ghost"),
        )
        assert resp.removed is False

    async def test_list_converts_rows(
        self, servicer: StateServiceImpl,
    ) -> None:
        resp = await servicer.list_repositories(
            ListRepositoriesRequest(project_id="p-1"),
        )
        assert [r.name for r in resp.repositories] == ["airflow"]


@pytest.mark.asyncio
class TestRepositoryWatermarks:
    @pytest.mark.parametrize("sha", ["", "x" * 65])
    async def test_polled_sha_validation(
        self, servicer: StateServiceImpl, sha: str,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as err:
            await servicer.set_repository_last_polled_sha(
                SetRepositoryLastPolledShaRequest(repository_id="r-1", sha=sha),
            )
        assert err.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_polled_sha_updates(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        resp = await servicer.set_repository_last_polled_sha(
            SetRepositoryLastPolledShaRequest(repository_id="r-1", sha="abc"),
        )
        assert resp.updated is True
        repo_mock.set_repository_last_polled_sha.assert_awaited_once_with(
            "r-1", "abc",
        )

    async def test_batch_sha_missing_repo_returns_false(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.set_repository_last_batch_sha.return_value = False
        resp = await servicer.set_repository_last_batch_sha(
            SetRepositoryLastBatchShaRequest(repository_id="ghost", sha="abc"),
        )
        assert resp.updated is False
