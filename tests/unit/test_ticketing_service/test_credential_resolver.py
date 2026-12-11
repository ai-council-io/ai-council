"""Tests for the state-service-backed ticket credential resolver (ADR-056).

The one mocked boundary is the state-service stub; the resolver's job is to map
``GetTicketCredential`` outcomes to a ``TicketCredential | None`` the servicer
uses to decide NO_CREDENTIAL vs building an adapter.
"""

from __future__ import annotations

from typing import cast
from unittest.mock import AsyncMock, MagicMock

import grpclib
import grpclib.const
from ai_council_proto.ai_council.state.v1 import (
    GetTicketCredentialResponse,
    StateServiceStub,
    TicketCredentialEntry,
)
from ticketing_service.credential_resolver import (
    StateServiceCredentialResolver,
    TicketCredential,
)


def _resolver(*, resp: object = None, exc: Exception | None = None) -> StateServiceCredentialResolver:
    stub = MagicMock()
    stub.get_ticket_credential = (
        AsyncMock(side_effect=exc) if exc else AsyncMock(return_value=resp)
    )
    return StateServiceCredentialResolver(cast(StateServiceStub, stub))


class TestResolve:
    async def test_found_returns_credential(self) -> None:
        resp = GetTicketCredentialResponse(
            found=True,
            api_key="SECRET-KEY",
            entry=TicketCredentialEntry(base_url="https://redmine.example.net/"),
        )
        cred = await _resolver(resp=resp).resolve("u1", "redmine")
        assert cred == TicketCredential(
            base_url="https://redmine.example.net/", api_key="SECRET-KEY", account="",
        )

    async def test_the_account_beside_the_secret_reaches_the_adapter(self) -> None:
        # Jira Cloud signs in with the account's email AND an API token: a resolver that
        # dropped the email would leave the adapter half a credential, and every call 401.
        resp = GetTicketCredentialResponse(
            found=True,
            api_key="ATATT-token",
            entry=TicketCredentialEntry(
                base_url="https://acme.atlassian.net", account="dev@acme.example",
            ),
        )
        cred = await _resolver(resp=resp).resolve("u1", "jira")
        assert cred == TicketCredential(
            base_url="https://acme.atlassian.net", api_key="ATATT-token",
            account="dev@acme.example",
        )

    async def test_not_found_returns_none(self) -> None:
        resp = GetTicketCredentialResponse(found=False)
        assert await _resolver(resp=resp).resolve("u1", "redmine") is None

    async def test_found_but_empty_key_returns_none(self) -> None:
        # Defensive: found row but no decrypted key (mis-provisioned) → NO_CREDENTIAL.
        resp = GetTicketCredentialResponse(
            found=True, api_key="", entry=TicketCredentialEntry(base_url="x"),
        )
        assert await _resolver(resp=resp).resolve("u1", "redmine") is None

    async def test_grpc_error_degrades_to_none(self) -> None:
        exc = grpclib.GRPCError(grpclib.const.Status.UNAVAILABLE, "state down")
        assert await _resolver(exc=exc).resolve("u1", "redmine") is None
