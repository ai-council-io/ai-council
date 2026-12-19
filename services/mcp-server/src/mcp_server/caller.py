"""Who is calling a tool, exactly as the REQUEST says — for every reader that is not telemetry.

## What this does not do

**It does not authenticate.** Every value here is set by a process on the caller's machine — the
stdio session bridge (the hook program's `council-hooks mcp-bridge`) or a spawner's MCP
config — and any process there can set any value. Access rights come from the bearer token and
nothing else (`ai_council_shared.mcp_config`). These values only NARROW a question the caller is
already entitled to ask, such as which of its own working trees a knowledge entry belongs to.

**It does not follow telemetry's session renames.** `SessionBoundaryDetector` names a session
`<id>-resumed-N` after half an hour of silence, so that `agent_session` rows follow real pauses.
That name is a telemetry row and nothing more: no hook reports a branch under it. Reading it for
anything else was a live defect — measured on production 2026-09-17, 18 of 32 tool calls under
such names were refused a knowledge write ("Two different branches"), and 0 of 49 under the real
id. `tests/unit/test_mcp_server/test_the_caller_is_read_from_its_own_headers.py` keeps the
telemetry session out of every module outside `mcp_server.telemetry`.

**It does not fall back to the transport's `mcp-session-id`.** Telemetry keeps that fallback so a
handshake-era client's calls still group into one session row. Here it would be an id no hook has
ever seen: it could not find a branch, and it would make a client that names no session look as if
it did — which is the one fact the branch refusal needs to get right to give the right advice.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from ai_council_shared.mcp_config import (
    BRANCH_HEADER,
    SESSION_ID_HEADER,
    SESSION_SOURCE_HEADER,
    TREE_HEADER,
)

from mcp_server.incoming import incoming_request

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CallerIdentity:
    """The identity headers of the tool call being served. Empty means the request did not say."""

    #: `X-AI-Council-Session-ID` — the id the caller's hooks report under, as the session bridge
    #: read it from the SessionStart marker, or as a spawner (chat bridge, job worker) named its run.
    session_id: str = ""
    #: `X-AI-Council-Session-Source` — who filled the id: `hook` / `hook-unverified` (the bridge
    #: read the live marker), `none` (a bridge runs and could not name the session). Empty means no
    #: bridge at all: the client talks to the server directly and cannot name itself.
    session_source: str = ""
    #: `X-AI-Council-Tree` — the working tree the client was STARTED in, as the hooks name it
    #: (`hook_tree_id`). Not necessarily where the session is now: a stdio bridge is spawned once,
    #: so a session that moves to another worktree keeps this value. Empty outside a working tree.
    tree_id: str = ""
    #: `X-AI-Council-Branch` — the branch git reads in that same tree, measured by the bridge on
    #: THIS call (`git rev-parse --abbrev-ref HEAD`). The hooks' own reading of the session's tree
    #: is finer and wins where the gateway has one; this fills the window between a session's start
    #: and its first file operation, where nothing else has measured anything (defect 09173aad).
    branch: str = ""


def caller_identity() -> CallerIdentity:
    """Read the identity headers of the current tool call; outside a served call, nobody."""
    request = incoming_request()
    if request is None:
        return CallerIdentity()
    return CallerIdentity(
        session_id=_header(request, SESSION_ID_HEADER),
        session_source=_header(request, SESSION_SOURCE_HEADER),
        tree_id=_header(request, TREE_HEADER),
        branch=_header(request, BRANCH_HEADER),
    )


def _header(request: object, name: str) -> str:
    """A header's trimmed value, or "" — a malformed request must not fail the tool it carries."""
    try:
        value = request.headers.get(name)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 — an unreadable header is an absent one
        logger.warning("could not read request header %s; treating it as absent", name, exc_info=True)
        return ""
    return value.strip() if isinstance(value, str) else ""


__all__ = ["CallerIdentity", "caller_identity"]
