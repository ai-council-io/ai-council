"""What mcp-server adds to a request it sends api-gateway, beyond the caller's credential.

The credential is ``gateway_client._request``'s own business; this is the rest, written once for
every gateway call.
"""

from __future__ import annotations

from ai_council_shared.peer_wait import PEER_WAIT_HEADER
from opentelemetry import propagate

from mcp_server.incoming import incoming_context

# How long a tool call lets api-gateway wait for a gRPC peer that is restarting
# (ai_council_shared.peer_wait). Below gateway_client.DEFAULT_TIMEOUT with room for the call
# itself; the numbers it was chosen against are in the knowledge base (defect b1646087).
PEER_WAIT_S = 20.0


def stamp_outgoing(headers: dict[str, str]) -> None:
    """Add the peer wait (inside an MCP request only) and the current trace to ``headers``."""
    # Only inside an MCP request: its caller stays on the line, and gateway_client never repeats a
    # request that timed out. A hook route has no MCP request — its client gives up in seconds and
    # asks again, so a gateway that waited for it would run the first request after the second.
    if incoming_context() is not None:
        headers.setdefault(PEER_WAIT_HEADER, f"{PEER_WAIT_S:g}")
    # Carry the current tool call's trace to the gateway. Without it every gateway request a tool
    # makes starts a trace of its own, and the agent's request is cut in two at this hop. Outside a
    # span this writes nothing, so no trace is invented for a call that has none.
    propagate.inject(headers)
