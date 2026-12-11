"""Per-dialog-user MCP config for the spawned ``claude`` (RBAC scoping fix).

What it does NOT do: discover the server. The endpoint is the bridge's own setting
``mcp_server_url`` (default ``http://localhost:8090/mcp``, the port compose publishes for
mcp-server), exactly as ``api_gateway_url`` is: the bridge runs on the Council host, next to
the stack. A bridge started on another host than mcp-server must be told where it is
(``AI_COUNCIL_BRIDGE_MCP_SERVER_URL``); nothing here will find it, and the host's
``~/.claude.json`` registration is never read for it.

That registration belongs to the INTERACTIVE developer client and names the address THAT
client can reach — on a Council host usually the public one, through the reverse proxy.
Reading it as data broke the chat twice: on 2026-09-13 its ``type`` was copied and every chat
got a stdio server with no command; on 2026-10-01 its URL sent every chat MCP call out of the
host through hairpin NAT and the external proxy, which degraded to a 5 s TLS handshake, and the
CLI's ``tools/list`` timed out at 30 s while host jobs dialling ``localhost:8090`` connected in
0.15 s. Neither failure is possible without the read, so there is no read.

The host bridge would otherwise spawn ``claude`` against the ambient
``~/.claude.json`` ``ai-council`` server, whose ``Authorization`` header carries
a SINGLE shared ``aic_`` admin key (written by ``scripts/install-hooks.sh``). The
MCP server forwards that header verbatim to api-gateway, so EVERY user's AI Chat
is attributed to the admin and the gateway's RBAC (``role=admin`` bypass) exposes
ALL projects — regardless of who is actually chatting.

This module fixes that at the root: it renders a per-session MCP config whose
``ai-council`` server carries a token minted for the DIALOG USER (their id +
platform role + active company), so the gateway scopes exactly what that user may
see. The bridge spawns ``claude`` with ``--mcp-config <this file> --strict-mcp-config``
so the ambient admin server is ignored entirely.

The config is always the HTTP form: it names its session itself (``ws_id``) and talks to
the server directly, so the stdio session bridge (ADR-090), which exists to name
INTERACTIVE sessions, has nothing to add here.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING

import structlog
from ai_council_shared.auth import mint_session_token
from ai_council_shared.mcp_config import SPAWNER_SESSION_ENV, render_user_mcp_config

if TYPE_CHECKING:
    from claude_bridge.auth import AuthInfo
    from claude_bridge.config import BridgeSettings

logger = structlog.get_logger(__name__)


def mint_user_mcp_token(auth: AuthInfo, settings: BridgeSettings) -> str:
    """Mint a session token for the dialog user, carrying their role + company.

    Signed with the SAME ``jwt_secret`` api-gateway verifies with, so the MCP
    server can forward it and the gateway's RBAC scopes the call to exactly what
    this user may see. ``role``/``company_id`` are carried from the connect JWT
    (see :class:`ai_council_shared.auth.AuthInfo`) — dropping them would silently
    lose the caller's tenant/role and mis-scope the token.
    """
    return mint_session_token(
        auth.user_id,
        settings.jwt_secret,
        email=auth.email,
        role=auth.role,
        company_id=auth.company_id,
        ttl_seconds=settings.mcp_token_ttl_seconds,
    )


def dialog_hook_environment(
    auth: AuthInfo, settings: BridgeSettings, ws_id: str,
) -> dict[str, str]:
    """What the HOOKS of a chat's ``claude`` authenticate and report with: the dialog, not the host.

    The MCP config already speaks as the dialog user and names the dialog's session. The hooks of the
    same process did not: they read the host's shared key from ``settings.json`` and reported under
    the CLI's own session id, so the branch they measured beside every file the chat read was filed
    under an account and a session that the dialog's knowledge write never asks about — 10 refused
    writes of 1113 on production in a month (knowledge 0be73323). Minted afresh at each spawn, with
    the same subject, role and tenant as the MCP token of the turn.
    """
    return {
        "AI_COUNCIL_API_TOKEN": mint_user_mcp_token(auth, settings),
        SPAWNER_SESSION_ENV: ws_id,
    }


def config_path_for(settings: BridgeSettings, user_id: str, ws_id: str) -> Path:
    """Deterministic per-session config path: ``<root>/<user_id>/<ws_id>.json``.

    Namespaced by user so one user's token file is never reachable via another
    user's session directory.
    """
    return Path(settings.mcp_config_root) / user_id / f"{ws_id}.json"


def write_user_mcp_config(
    auth: AuthInfo, settings: BridgeSettings, ws_id: str,
) -> str:
    """Mint a fresh per-user token, render the config, write it, return the path.

    Idempotent per (user, session): overwrites the same path so it can be called
    before every turn to refresh the token (never expiring mid-conversation).
    The file holds a bearer token, so the directory is ``0700`` and the file is
    written ``0600``. Returns "" on any I/O failure — the caller then spawns
    without ``--mcp-config`` rather than failing the turn (Council MCP is
    unavailable that turn, surfaced by the model, but the chat still answers).
    """
    path = config_path_for(settings, auth.user_id, ws_id)
    url = settings.mcp_server_url
    token = mint_user_mcp_token(auth, settings)
    # ``ws_id`` is already this config's identity — it keys the path. Handing it
    # to the renderer is what makes it reach the server: since protocol
    # 2026-07-28 the transport carries no session of its own, so a tool call is
    # attributable only if the spawner names the session (ADR-069 sibling
    # finding, 2026-08-18).
    document = render_user_mcp_config(url, token, session_id=ws_id, run_kind="chat")
    try:
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        # Write via a private-mode temp file + atomic replace so a concurrent
        # ``claude`` read never sees a half-written config, and the token bytes
        # are never briefly world-readable.
        tmp = path.with_suffix(".json.tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, json.dumps(document).encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except OSError as exc:
        logger.warning(
            "per-user MCP config write failed — spawning without Council MCP "
            "this turn: %s", exc, ws_id=ws_id,
        )
        return ""
    return str(path)


def cleanup_user_mcp_config(settings: BridgeSettings, user_id: str, ws_id: str) -> None:
    """Delete a session's rendered config (best-effort; call on unregister)."""
    path = config_path_for(settings, user_id, ws_id)
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("per-user MCP config cleanup failed: %s", exc, ws_id=ws_id)


__all__ = [
    "cleanup_user_mcp_config",
    "config_path_for",
    "dialog_hook_environment",
    "mint_user_mcp_token",
    "render_user_mcp_config",
    "write_user_mcp_config",
]
