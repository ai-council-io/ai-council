"""Per-user ticket credential resolution (ADR-056).

The servicer resolves a user's ticket-system credential (base URL, secret, and the
account it signs in as where the tracker asks for one) before building an adapter. The
authoritative store is state-service (``ticket_credential``), which returns the decrypted
``api_key`` to internal callers only. :class:`StateServiceCredentialResolver` is the production resolver;
:class:`NullCredentialResolver` is a bootable no-credential stub used only in
tests / degraded configs.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol

import grpclib
from ai_council_proto.ai_council.state.v1 import (
    GetTicketCredentialRequest,
    StateServiceStub,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class TicketCredential:
    """A resolved per-user credential for one ticket source.

    ``account`` is who ``api_key`` signs in as, for a tracker that asks for it beside the
    secret — the Atlassian account's email for Jira Cloud — and ``""`` for the rest.
    """

    base_url: str
    api_key: str
    account: str = ""


class CredentialResolver(Protocol):
    async def resolve(self, user_id: str, provider: str) -> TicketCredential | None:
        """Return the user's credential for ``provider``, or ``None`` when the user has
        none configured.
        """
        ...


class StateServiceCredentialResolver:
    """Resolves a user's ticket credential from state-service (``ticket_credential``).

    state-service returns the DECRYPTED ``api_key`` to internal callers (the
    forge/docsource model); the base URL rides on the entry. A missing row is a
    clean ``None`` (→ NO_CREDENTIAL). A transport/gRPC failure is logged with its
    cause and also degrades to ``None`` rather than crashing the RPC — the probe
    then reports NO_CREDENTIAL, and the next poll retries once state-service is
    back.
    """

    def __init__(self, state_client: StateServiceStub) -> None:
        self._state = state_client

    async def resolve(self, user_id: str, provider: str) -> TicketCredential | None:
        try:
            resp = await self._state.get_ticket_credential(
                GetTicketCredentialRequest(user_id=user_id, provider=provider),
            )
        except grpclib.GRPCError:
            logger.warning(
                "GetTicketCredential failed (user=%s provider=%s)",
                user_id,
                provider,
                exc_info=True,
            )
            return None
        if not resp.found or not resp.api_key:
            return None
        return TicketCredential(
            base_url=resp.entry.base_url, api_key=resp.api_key, account=resp.entry.account,
        )


class NullCredentialResolver:
    """No-credential stub: always ``None`` → every RPC reports NO_CREDENTIAL.
    Used in tests and degraded configs; production uses
    :class:`StateServiceCredentialResolver`.
    """

    async def resolve(self, user_id: str, provider: str) -> TicketCredential | None:
        return None
