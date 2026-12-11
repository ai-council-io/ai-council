"""A user's forge connection as the browser receives it (ADR-213).

One projection for every route that answers with a connection — the list behind Settings →
Git Forges and the connect of a pasted token — so a field forge-service adds to
``ForgeUserConnection`` is declared here once rather than dropped by whichever route was
forgotten. ``connected_at`` is flattened to epoch seconds for rendering.
"""
from __future__ import annotations

from ai_council_proto.ai_council.forge.v1 import ForgeUserConnection


def connection_dto(conn: ForgeUserConnection) -> dict[str, object]:
    return {
        "provider": conn.provider,
        "installation_id": conn.installation_id,
        "repos_count": conn.repos_count,
        "scopes": list(conn.scopes),
        "connected_at": conn.connected_at.seconds,
        # How the person connected, the account the forge named, and the login a pasted token
        # is presented with (not a secret: the card fills it in again on a replace) — empty
        # from a forge-service older than these fields.
        "auth_method": conn.auth_method,
        "account_username": conn.account_username,
        "token_login": conn.token_login,
    }


__all__ = ["connection_dto"]
