"""How a host job reaches Council's MCP server: one address, one private config file.

Ingest, ticket distillation and code review each carried their own copy of both before the
knowledge reviewer would have been the fourth (ADR-195, KC-2.4). One copy keeps the address and
the file's privacy from drifting apart between jobs.

The address is host-local: this worker runs on the host, beside the stack that publishes the MCP
server on port 8090. The token is minted in-stack for each dispatch and arrives as an argument —
the worker holds no Council secret (ADR-055).
"""

from __future__ import annotations

import json
import os
import tempfile

from ai_council_shared.mcp_config import render_user_mcp_config

LOCAL_MCP_URL = "http://localhost:8090/mcp"


def write_mcp_config(mcp_token: str, *, prefix: str, session_id: str = "") -> str:
    """Render the ``--mcp-config`` for ``mcp_token`` and write it privately; return its path.

    A ``0600`` file in the system temp directory — OUTSIDE the agent's working directory, because
    an agent holding ``Read`` in a real tree could otherwise read the bearer and quote it into its
    answer. The caller deletes it after the run.

    ``session_id`` names the run's MCP session: protocol 2026-07-28 made every request
    self-contained, so the transport carries no session and the spawner is the only party that
    knows which run a tool call belongs to. Without it the calls land unattributed.
    """
    document = render_user_mcp_config(
        LOCAL_MCP_URL, mcp_token, session_id=session_id, run_kind="job",
    )
    fd, path = tempfile.mkstemp(prefix=prefix, suffix=".json")
    try:
        os.write(fd, json.dumps(document).encode("utf-8"))
    finally:
        os.close(fd)
    return path
