"""A token connector for flow-source doubles that have no pasted tokens (ADR-213).

The servicer's roads ask every user-scoped forge how a person connected; a double that
predates pasted tokens answers "not with one" — the state of every user before the first
token connection.
"""
from __future__ import annotations

from ai_council_proto.ai_council.forge.v1 import ConnectWithTokenRequest, ForgeUserConnection
from ai_council_shared.forge_providers import AuthMethod


class NoTokenConnector:
    """Nobody connected with a pasted token; connecting one is not this double's business."""

    async def method_of(self, provider: str, user_id: str) -> AuthMethod | None:  # noqa: ARG002
        return None

    async def connect(
        self, provider: str, req: ConnectWithTokenRequest,  # noqa: ARG002
    ) -> ForgeUserConnection:
        raise AssertionError("unreachable: this double connects no tokens")

    async def disconnect(self, provider: str, user_id: str) -> bool:  # noqa: ARG002
        raise AssertionError("unreachable: this double holds no tokens")
