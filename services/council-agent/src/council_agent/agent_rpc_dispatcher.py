"""Agent-side dispatcher for the agent-initiated RPC direction (T8.3.0.b).

ADR-024 §4 «Gitpod/Coder pattern» — agent fetches push credentials
just-in-time at the moment it runs ``git push``, rather than receiving
them embedded in a server-initiated request envelope. The wire framing
landed in T8.3.0.a (``AgentRpcRequest`` / ``AgentRpcResponse`` with
new oneof branches in ``AgentMessage`` / ``CouncilMessage``); this
module is the agent-side correlation registry that owns the awaiting
futures.

Architecture invariants (per knowledge `Agent-initiated RPC framing`):

  * **Separate request_id namespace from forward direction.** The
    dispatcher's ``_pending`` dict is independent of any Council →
    agent request bookkeeping. Forward-direction frames go nowhere
    near this dispatcher.
  * **Stream-agnostic.** Send is a callable injected at construction —
    the dispatcher doesn't know whether it talks to a real grpclib
    stream or a test queue. Production wires it to ``StreamClient``'s
    outbound queue's ``put`` (T8.3.0.b client.py integration).
  * **Late-response tolerance.** A Council reply that arrives after
    the agent timed out / cancelled MUST be silently dropped. Having
    one stray frame tear down the inbound handler would be a fragile
    state machine; we treat dropped futures as "operator already gave
    up on this request".

Failure model:

  * ``AgentRpcTimeout`` — local timeout exceeded waiting for response
    (default 60s). Pending entry is removed from registry. Future
    Council reply for this id is silently dropped.
  * ``AgentRpcError`` — Council responded with ``response.error``
    non-empty. Wraps the message verbatim so the operator sees the
    same string Council logged.
  * Cancellation (``asyncio.CancelledError``) — registry entry
    removed; future Council reply is silently dropped. Cancellation
    propagates to the caller normally.
"""
from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Mapping

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    AgentRpcRequest,
    AgentRpcResponse,
    FilterLiveTasksRequest,
    RequestPushCredentialRequest,
    RequestTaskIdentityRequest,
    TaskDiffChangedRequest,
)

logger = structlog.get_logger(__name__)


# Local alias — same shape as ``client.SendCallback`` but defined here
# to avoid a circular import (``client.py`` will import this module to
# wire dispatcher into the stream session).
SendCallback = Callable[[AgentMessage], Awaitable[None]]


_DEFAULT_TIMEOUT_SECONDS = 60.0


class AgentRpcTimeoutError(TimeoutError):
    """Raised when ``call()`` exceeds the supplied (or default) timeout.

    The pending future is removed from the registry before the
    exception bubbles, so a late Council reply will be silently
    dropped rather than crash ``handle_response``.
    """


class AgentRpcError(RuntimeError):
    """Raised when Council returns a non-empty ``AgentRpcResponse.error``.

    Wraps the Council-side error string verbatim so the operator-facing
    message matches Council's log line. Distinct from ``AgentRpcTimeout``
    so the caller can differentiate "Council said no" from "Council
    didn't reply in time".
    """


class AgentRpcDispatcher:
    """Owns the agent-side pending-future registry for AgentRpcRequest.

    One instance per stream session. ``handle_response`` is wired into
    the StreamClient's inbound handler (T8.3.0.b client.py integration);
    ``call`` is invoked by op-helper modules (T8.3.1+).
    """

    def __init__(
        self,
        *,
        send: SendCallback,
        default_timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._send = send
        self.default_timeout_seconds = default_timeout_seconds
        # request_id → pending future. Future resolves to the matching
        # AgentRpcResponse on success; cancelled OR removed before
        # ``handle_response`` lands → late reply dropped silently.
        self._pending: dict[str, asyncio.Future[AgentRpcResponse]] = {}

    @property
    def pending_count(self) -> int:
        """Number of in-flight requests — useful for tests + telemetry."""
        return len(self._pending)

    async def call(
        self,
        *,
        timeout: float | None = None,
        request_push_credential: RequestPushCredentialRequest | None = None,
        task_diff_changed: TaskDiffChangedRequest | None = None,
        filter_live_tasks: FilterLiveTasksRequest | None = None,
        request_task_identity: RequestTaskIdentityRequest | None = None,
    ) -> AgentRpcResponse:
        """Send an agent-initiated RPC and await Council's reply.

        Exactly one of the op-payload kwargs must be set; each is named as its field of the
        ``AgentRpcRequest.payload`` oneof, so adding an op adds a kwarg and nothing else.

        Raises:
            AgentRpcTimeout: timeout exceeded.
            AgentRpcError: Council returned a non-empty error.
            ValueError: zero or multiple payloads supplied.
        """
        request_id = uuid.uuid4().hex
        envelope = self._build_request(request_id, {
            "request_push_credential": request_push_credential,
            "task_diff_changed": task_diff_changed,
            "filter_live_tasks": filter_live_tasks,
            "request_task_identity": request_task_identity,
        })

        future: asyncio.Future[AgentRpcResponse] = asyncio.get_event_loop().create_future()
        self._pending[request_id] = future

        try:
            await self._send(AgentMessage(agent_rpc_request=envelope))
            response = await asyncio.wait_for(
                future, timeout=timeout or self.default_timeout_seconds,
            )
        except TimeoutError as exc:
            self._discard(request_id)
            msg = (
                f"agent-initiated RPC {request_id} timed out after "
                f"{timeout or self.default_timeout_seconds}s"
            )
            raise AgentRpcTimeoutError(msg) from exc
        except asyncio.CancelledError:
            self._discard(request_id)
            raise
        # Success path — registry entry already removed by
        # ``handle_response`` setting the future. Belt-and-suspenders:
        self._discard(request_id)

        if response.error:
            raise AgentRpcError(response.error)
        return response

    def handle_response(self, response: AgentRpcResponse) -> None:
        """Resolve the matching pending future, if any.

        Called by the StreamClient inbound handler when a
        ``CouncilMessage(agent_rpc_response=...)`` frame arrives.
        Unknown / late ids are silently dropped (with a debug log) —
        see late-response-tolerance invariant in the module docstring.
        """
        future = self._pending.pop(response.request_id, None)
        if future is None:
            logger.debug(
                "agent_rpc_response with unknown request_id — dropped",
                request_id=response.request_id,
            )
            return
        if future.done():
            # Already cancelled OR already set somehow — drop silently.
            logger.debug(
                "agent_rpc_response landed on already-done future — dropped",
                request_id=response.request_id,
            )
            return
        future.set_result(response)

    def _discard(self, request_id: str) -> None:
        """Remove a pending entry; safe to call multiple times."""
        self._pending.pop(request_id, None)

    def _build_request(
        self, request_id: str, payloads: Mapping[str, object],
    ) -> AgentRpcRequest:
        """Build the ``AgentRpcRequest`` envelope; rejects ambiguity.

        Exactly one payload must be non-None — the proto's oneof is enforced server-side, but
        enforcing it here too gives the caller a fast ValueError at the agent boundary instead
        of an opaque "Council says: invalid request" round-trip. A payload is set by its name,
        which is its field in the oneof.
        """
        given = [(name, payload) for name, payload in payloads.items() if payload is not None]
        if not given:
            msg = "AgentRpcDispatcher.call: no payload supplied"
            raise ValueError(msg)
        if len(given) > 1:
            msg = f"AgentRpcDispatcher.call: exactly one payload kwarg may be supplied, got {[n for n, _ in given]}"
            raise ValueError(msg)
        envelope = AgentRpcRequest(request_id=request_id)
        setattr(envelope, *given[0])
        return envelope
