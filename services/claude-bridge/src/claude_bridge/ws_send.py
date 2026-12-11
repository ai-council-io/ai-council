"""Frames the bridge sends a chat socket, each naming the conversation it belongs to.

One socket carries the turns of every conversation a tab works in, so a frame of a turn names its
``conversation_id``: the page shows a live answer only for the conversation it is streaming, and a
frame of another conversation's turn is not mistaken for it. A frame with no ``conversation_id`` is
about the connection itself (``session_init``, a refused sign-in).

The socket is a best-effort sink: a send that fails says so (``False``) and never raises — a turn
keeps running and persisting when the page is gone (ADR-043, I1).
"""

from __future__ import annotations

import json
from typing import Any

import websockets
from websockets.asyncio.server import ServerConnection

from claude_bridge.protocol import (
    CancelAckResponse,
    ErrorResponse,
    ServerMessage,
    WarningResponse,
    serialize_server_message,
)
from claude_bridge.runner_protocol import CancelOutcome


def turn_frame(msg: ServerMessage, conversation_id: str = "") -> str:
    """The wire text of ``msg``, tagged with its conversation when it has one."""
    if not conversation_id:
        return serialize_server_message(msg)
    return json.dumps({**dict(msg), "conversation_id": conversation_id}, ensure_ascii=False)


async def send_frame(ws: ServerConnection, msg: ServerMessage, conversation_id: str = "") -> bool:
    """Send one frame; False when the socket is gone."""
    try:
        await ws.send(turn_frame(msg, conversation_id))
    except websockets.exceptions.ConnectionClosed:
        return False
    return True


async def stream_frame(
    ws: ServerConnection, msg: ServerMessage, conversation_id: str, log: Any,  # noqa: ANN401 — structlog or stdlib
) -> bool:
    """Send one frame of a running turn; False once the socket must be treated as dead.

    ANY send failure (a closed socket, an unexpected socket error, a frame that would not
    serialize) ends the live stream and NOT the turn: persistence is decoupled from the socket,
    so the answer is still written and the person sees it on reload.
    """
    try:
        await ws.send(turn_frame(msg, conversation_id))
    except websockets.exceptions.ConnectionClosed:
        log.info("chat WS closed mid-stream — finishing the turn so the assistant side is still persisted")
        return False
    except Exception as exc:  # noqa: BLE001 — see docstring: the sink is best-effort
        log.warning(
            "chat WS send failed (%s) — finishing the turn so the assistant side is still persisted", exc,
        )
        return False
    return True


async def send_error(ws: ServerConnection, message: str, code: str, conversation_id: str = "") -> None:
    """An error the client shows; before a turn's ack it refuses the message itself."""
    await send_frame(ws, ErrorResponse(type="error", message=message, code=code), conversation_id)


async def send_warning(ws: ServerConnection, message: str, code: str, conversation_id: str = "") -> None:
    """A non-fatal notice: it does NOT reset the chat on the client and does NOT become an
    assistant bubble — the UI shows it as a banner, or under the composer when it refuses the
    message (empty, oversize, too many answers running)."""
    await send_frame(ws, WarningResponse(type="warning", message=message, code=code), conversation_id)


async def send_cancel_ack(
    ws: ServerConnection, outcome: CancelOutcome, message: str, conversation_id: str = "",
) -> None:
    """Deliver the cancel verdict to the client that asked for it."""
    await send_frame(
        ws, CancelAckResponse(type="cancel_ack", outcome=outcome.value, message=message), conversation_id,
    )
