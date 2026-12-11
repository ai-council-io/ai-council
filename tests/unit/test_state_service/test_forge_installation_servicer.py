"""Unit tests for forge_installation servicer handlers (T1.5.e.iv.b.1, ADR-024)."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    DeleteForgeInstallationRequest,
    FindForgeInstallationsRequest,
    ListForgeInstallationsRequest,
    UpsertForgeInstallationRequest,
)
from state_service.models import ForgeInstallation
from state_service.servicer import StateServiceImpl


def _row(
    *,
    installation_id: str = "gh-inst-1",
    user_id: str = "u-1",
    provider: str = "github",
    repos: list[dict] | None = None,
) -> ForgeInstallation:
    return ForgeInstallation(
        id="row-uuid",
        user_id=user_id,
        provider=provider,
        installation_id=installation_id,
        repos=repos if repos is not None else [],
        created_at=datetime.now(UTC),
    )


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.upsert_forge_installation = AsyncMock(return_value=_row())
    repo.list_forge_installations = AsyncMock(return_value=[])
    repo.delete_forge_installation = AsyncMock(return_value=False)
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo_mock)


@pytest.mark.asyncio
class TestUpsertForgeInstallation:
    async def test_forwards_all_fields_and_parses_repos_json(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.upsert_forge_installation.return_value = _row(
            repos=[{"id": 1, "full_name": "acme/alpha"}],
        )
        resp = await servicer.upsert_forge_installation(
            UpsertForgeInstallationRequest(
                user_id="u-1",
                provider="github",
                installation_id="gh-inst-1",
                repos_json=json.dumps([{"id": 1, "full_name": "acme/alpha"}]),
            ),
        )
        kwargs = repo_mock.upsert_forge_installation.await_args.kwargs
        assert kwargs["user_id"] == "u-1"
        assert kwargs["provider"] == "github"
        assert kwargs["installation_id"] == "gh-inst-1"
        assert kwargs["repos"] == [{"id": 1, "full_name": "acme/alpha"}]
        # Response round-trips repos as JSON string.
        assert json.loads(resp.installation.repos_json) == [
            {"id": 1, "full_name": "acme/alpha"},
        ]

    async def test_empty_repos_json_defaults_to_empty_list(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """Empty string on the wire → ``[]`` at the repo seam."""
        await servicer.upsert_forge_installation(
            UpsertForgeInstallationRequest(
                user_id="u-1", provider="github",
                installation_id="gh-inst-1", repos_json="",
            ),
        )
        assert repo_mock.upsert_forge_installation.await_args.kwargs["repos"] == []

    async def test_invalid_repos_json_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.upsert_forge_installation(
                UpsertForgeInstallationRequest(
                    user_id="u-1", provider="github",
                    installation_id="gh-inst-1",
                    repos_json="not json {",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        repo_mock.upsert_forge_installation.assert_not_awaited()

    async def test_missing_installation_id_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.upsert_forge_installation(
                UpsertForgeInstallationRequest(
                    user_id="u-1", provider="github",
                    installation_id="", repos_json="[]",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_missing_user_id_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError):
            await servicer.upsert_forge_installation(
                UpsertForgeInstallationRequest(
                    user_id="", provider="github",
                    installation_id="gh-inst-1",
                ),
            )


@pytest.mark.asyncio
class TestListForgeInstallations:
    async def test_returns_empty_when_no_rows(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.list_forge_installations.return_value = []
        resp = await servicer.list_forge_installations(
            ListForgeInstallationsRequest(user_id="u-1", provider="github"),
        )
        assert list(resp.installations) == []

    async def test_maps_rows_to_proto(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.list_forge_installations.return_value = [
            _row(installation_id="a", repos=[{"id": 1}]),
            _row(installation_id="b", repos=[{"id": 2}]),
        ]
        resp = await servicer.list_forge_installations(
            ListForgeInstallationsRequest(user_id="u-1", provider="github"),
        )
        ids = [i.installation_id for i in resp.installations]
        assert ids == ["a", "b"]

    async def test_missing_user_or_provider_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError):
            await servicer.list_forge_installations(
                ListForgeInstallationsRequest(user_id="", provider="github"),
            )


@pytest.mark.asyncio
class TestDeleteForgeInstallation:
    async def test_returns_repo_bool(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.delete_forge_installation.return_value = True
        resp = await servicer.delete_forge_installation(
            DeleteForgeInstallationRequest(
                provider="github", installation_id="gh-inst-1",
            ),
        )
        assert resp.deleted is True

    async def test_returns_false_when_no_row(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.delete_forge_installation.return_value = False
        resp = await servicer.delete_forge_installation(
            DeleteForgeInstallationRequest(
                provider="github", installation_id="gh-inst-1",
            ),
        )
        assert resp.deleted is False

    async def test_missing_provider_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError):
            await servicer.delete_forge_installation(
                DeleteForgeInstallationRequest(
                    provider="", installation_id="x",
                ),
            )

    async def test_missing_installation_id_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError):
            await servicer.delete_forge_installation(
                DeleteForgeInstallationRequest(
                    provider="github", installation_id="",
                ),
            )


@pytest.mark.asyncio
class TestFindForgeInstallations:
    """Which of THESE installations Council recorded, and for whom (ADR-172).

    The question an admin asks of the GitHub App's own installation list: an App
    installed while its Setup URL was missing is on GitHub and not in Council.
    """

    async def test_names_the_recorded_rows_whoever_recorded_them(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.find_forge_installations = AsyncMock(return_value=[
            _row(installation_id="101", user_id="u-a"),
            _row(installation_id="102", user_id="u-b"),
        ])
        resp = await servicer.find_forge_installations(
            FindForgeInstallationsRequest(
                provider="github", installation_ids=["101", "102", "999"],
            ),
        )
        repo_mock.find_forge_installations.assert_awaited_once_with(
            "github", ["101", "102", "999"],
        )
        assert [(i.installation_id, i.user_id) for i in resp.installations] == [
            ("101", "u-a"), ("102", "u-b"),
        ]

    async def test_no_ids_answer_empty_rather_than_every_row(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # An empty filter must never widen into "all": the repository is not even asked.
        repo_mock.find_forge_installations = AsyncMock(return_value=[_row()])
        resp = await servicer.find_forge_installations(
            FindForgeInstallationsRequest(provider="github", installation_ids=[]),
        )
        assert list(resp.installations) == []
        repo_mock.find_forge_installations.assert_not_awaited()

    async def test_missing_provider_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.find_forge_installations = AsyncMock(return_value=[])
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.find_forge_installations(
                FindForgeInstallationsRequest(provider="", installation_ids=["1"]),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_more_ids_than_one_call_carries_are_refused(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        from state_service.connection_rpcs import FIND_FORGE_INSTALLATIONS_MAX

        repo_mock.find_forge_installations = AsyncMock(return_value=[])
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.find_forge_installations(
                FindForgeInstallationsRequest(
                    provider="github",
                    installation_ids=[str(i) for i in range(FIND_FORGE_INSTALLATIONS_MAX + 1)],
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert str(FIND_FORGE_INSTALLATIONS_MAX) in str(exc.value.message)
        repo_mock.find_forge_installations.assert_not_awaited()
