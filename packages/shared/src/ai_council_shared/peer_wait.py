"""How long a caller of api-gateway stays on the line for a gRPC peer that is restarting.

A caller that waits for its answer — mcp-server on a tool call — sends ``PEER_WAIT_HEADER`` with
the seconds it will spend. api-gateway then waits out a peer that refuses connections, for at most
that long counted from when the peer began refusing, and sends the call once it listens: a call
refused at the connection never left, so sending it later duplicates nothing.

What it does not cover, and who must not use it: a caller that gives up on a short timeout and
asks again (a hook) must NOT send the header — uvicorn finishes a request whose client has gone,
so the gateway would deliver the first request after the second had arrived. A call that broke
after it was sent is never replayed, whatever the header says.

The gateway reads the header in ``api_gateway.middleware.peer_wait``; the measurements behind the
numbers are in the knowledge base (defect b1646087).
"""

from __future__ import annotations

import math

PEER_WAIT_HEADER = "X-AI-Council-Peer-Wait"

#: The gateway honours at most this much, whatever a caller asks: every waiting request holds a
#: coroutine in the gateway, and nginx gives ``/api/`` 60 s for the wait and the call together.
MAX_PEER_WAIT_S = 30.0


def parse_peer_wait(value: str | None) -> float:
    """The declared seconds, within ``[0, MAX_PEER_WAIT_S]``; anything unreadable is 0 (no wait)."""
    if not value:
        return 0.0
    try:
        seconds = float(value.strip())
    except ValueError:
        return 0.0
    if not math.isfinite(seconds) or seconds <= 0:
        return 0.0
    return min(seconds, MAX_PEER_WAIT_S)
