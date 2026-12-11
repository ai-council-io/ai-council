"""The per-user ticket credential servicer (ADR-056, ADR-173, Jira): what a save requires and keeps.

A ticket credential is an address, a secret and — for a tracker that signs in with one beside the
secret, Jira Cloud — the account the secret belongs to. The repository is a stand-in here, but the
row it returns is the real ORM model, so the projection reads the columns the table has; that the
table keeps and replaces them is pinned on PostgreSQL in
``tests/integration/test_migration_077_jira_tickets_postgres.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import UpsertTicketCredentialRequest
from ai_council_shared.ticket_providers import TICKET_PROVIDER_KEYS
from cryptography.fernet import Fernet
from state_service.crypto import SystemConfigCipher
from state_service.models import TicketCredential
from state_service.servicer import StateServiceImpl

_UID = "11111111-1111-1111-1111-111111111111"
_CIPHER = SystemConfigCipher([Fernet.generate_key().decode()])


def _saved_row(**saved: object) -> TicketCredential:
    return TicketCredential(user_id=_UID, updated_at=datetime(2026, 10, 22, tzinfo=UTC), **saved)


def _servicer() -> tuple[StateServiceImpl, MagicMock]:
    repo = MagicMock()

    async def upsert(**kwargs: object) -> TicketCredential:
        return _saved_row(**{k: v for k, v in kwargs.items() if k != "user_id"})

    repo.upsert_ticket_credential = AsyncMock(side_effect=upsert)
    return StateServiceImpl(repo, system_config_cipher=_CIPHER), repo


def _request(**overrides: str) -> UpsertTicketCredentialRequest:
    fields = {
        "user_id": _UID, "provider": "jira", "base_url": "https://acme.atlassian.net",
        "api_key": "ATATT-token", "account": "dev@acme.example",
    }
    return UpsertTicketCredentialRequest(**{**fields, **overrides})


async def test_every_listed_tracker_is_accepted_and_its_account_comes_back_trimmed() -> None:
    servicer, repo = _servicer()
    for provider in sorted(TICKET_PROVIDER_KEYS):
        resp = await servicer.upsert_ticket_credential(
            _request(provider=provider, account="  dev@acme.example\n"),
        )
        kwargs = repo.upsert_ticket_credential.call_args.kwargs
        assert kwargs["provider"] == provider
        assert kwargs["account"] == "dev@acme.example", "a pasted email loses its whitespace"
        assert _CIPHER.decrypt(kwargs["api_key_enc"]) == "ATATT-token"
        assert (resp.entry.account, resp.entry.has_key) == ("dev@acme.example", True)


async def test_a_tracker_that_signs_in_with_the_secret_alone_saves_no_account() -> None:
    servicer, repo = _servicer()
    resp = await servicer.upsert_ticket_credential(_request(provider="redmine", account=""))
    assert repo.upsert_ticket_credential.call_args.kwargs["account"] == ""
    assert resp.entry.account == ""


@pytest.mark.parametrize(
    ("overrides", "sentence"),
    [
        ({"base_url": ""}, "base_url is required"),
        ({"api_key": ""}, "api_key is required"),
        ({"user_id": ""}, "user_id is required"),
        ({"provider": "youtrack"}, "unsupported ticketing provider: 'youtrack'"),
    ],
    ids=["no-address", "no-secret", "no-user", "unlisted-tracker"],
)
async def test_an_incomplete_save_is_refused_by_name_and_writes_nothing(
    overrides: dict[str, str], sentence: str,
) -> None:
    servicer, repo = _servicer()
    with pytest.raises(grpclib.GRPCError) as refused:
        await servicer.upsert_ticket_credential(_request(**overrides))
    assert refused.value.status is grpclib.Status.INVALID_ARGUMENT
    assert refused.value.message == sentence
    repo.upsert_ticket_credential.assert_not_awaited()


async def test_without_the_encryption_keys_nothing_is_saved() -> None:
    repo = MagicMock()
    repo.upsert_ticket_credential = AsyncMock()
    servicer = StateServiceImpl(repo, system_config_cipher=None)
    with pytest.raises(grpclib.GRPCError) as refused:
        await servicer.upsert_ticket_credential(_request())
    assert refused.value.status is grpclib.Status.FAILED_PRECONDITION
    repo.upsert_ticket_credential.assert_not_awaited()
