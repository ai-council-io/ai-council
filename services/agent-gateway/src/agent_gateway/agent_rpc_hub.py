"""Council-side handler hub for agent-initiated RPC (T8.3.0.c).

Mirror of the agent-side ``AgentRpcDispatcher`` (T8.3.0.b), but with
intentionally **no pending-future registry**: Council doesn't await
its own outbound responses, it just dispatches → handles → builds
``AgentRpcResponse`` → pushes onto the session's outbound queue. The
agent owns the awaiting future on the other side.

This is the conscious asymmetry vs T3.6.c forward-direction
``InFlightRegistry``. That registry exists because the *initiator*
(Council via DispatchToAgent) has to wait for the responder. Here
the initiator is the agent; Council is the responder and just emits
its reply when ready.

Wire flow per session:

    1. Servicer's ControlChannel inbound loop reads
       ``AgentMessage(agent_rpc_request=…)`` from the agent.
    2. Servicer calls ``hub.dispatch(request, vm_id=…, session=…)``.
    3. Hub identifies the populated oneof branch in ``request.payload``,
       looks up the matching handler in ``_handlers``, invokes it with
       ``(payload, vm_id)``.
    4. Hub wraps the handler's return value (or exception) in an
       ``AgentRpcResponse`` envelope with ``request_id`` echoed
       verbatim, then ``await session.outbound.put(CouncilMessage(...))``.
    5. Servicer's outbound writer task drains the queue into the gRPC
       stream — already existing infra.

Handler registration is per-op via typed methods (``register_request_push_credential``
etc.) rather than a generic ``register(name, callable)``. This keeps
the hub's public surface narrowly typed and forces new ops to land
both a registration method here AND a proto branch + protocol bump.
The gain over a generic dict is small but real: typos in op-name
strings cannot silently bypass dispatch.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    AgentRpcRequest,
    AgentRpcResponse,
    CouncilMessage,
    RequestPushCredentialRequest,
    RequestPushCredentialResponse,
)

from agent_gateway.registry import StreamSession

logger = structlog.get_logger(__name__)


# Handler signature for agent-initiated ops:
# (payload, vm_id) -> Awaitable[response]. The hub catches exceptions
# and surfaces them as error responses, so handlers may raise freely
# rather than returning sentinel values.
_RequestPushCredentialHandler = Callable[
    [RequestPushCredentialRequest, str],
    Awaitable[RequestPushCredentialResponse],
]


def _current_oneof(msg: object, group: str) -> str | None:
    """Return the populated oneof field name in ``group``, or ``None``.

    betterproto exposes ``_group_current: dict[str, str]`` on each
    message instance, mapping group name → selected field name. When
    no field in the oneof is set, the group key is absent.
    """
    groups: dict[str, str] = getattr(msg, "_group_current", {})
    return groups.get(group)


class AgentRpcHandlerHub:
    """Routes agent-initiated RPC requests to per-op handlers.

    Stateless w.r.t. requests — there is no pending-future tracking
    on this side. Each ``dispatch`` invocation is independent.
    """

    def __init__(self) -> None:
        # Op name (oneof branch field name) → async handler. Empty by
        # default; ops register themselves at startup wiring time.
        self._handlers: dict[str, Callable[..., Awaitable[Any]]] = {}

    # ------------------------------------------------------------------
    # Registration (per-op typed methods)
    # ------------------------------------------------------------------

    def register_request_push_credential(
        self, handler: _RequestPushCredentialHandler
    ) -> None:
        """Register the handler for the ``request_push_credential`` op.

        Wired at agent-gateway startup (T8.3.1) to a forge-service-backed
        handler that mints a short-lived push credential. Tests inject
        their own callable.
        """
        self._handlers["request_push_credential"] = handler

    def register_task_diff_changed(
        self,
        handler: Callable[..., Awaitable[Any]],
    ) -> None:
        """Register the handler for the ``task_diff_changed`` op (T-WD-010).

        Wired at agent-gateway startup to a NATS-publishing handler that
        forwards the agent's working-tree-changed notification onto the
        ``task.diff_changed`` subject (consumed by task-workspace-service
        for cache eviction).  Ack-only response.
        """
        self._handlers["task_diff_changed"] = handler

    def register_filter_live_tasks(
        self,
        handler: Callable[..., Awaitable[Any]],
    ) -> None:
        """Register the handler for the ``filter_live_tasks`` op.

        Answers the agent's orphan sweep: of the stands it holds, which still
        belong to a task? Council is the only authority on that and keeps no
        inventory of stands, so the question can only come from the agent.
        """
        self._handlers["filter_live_tasks"] = handler

    def register_request_task_identity(
        self,
        handler: Callable[..., Awaitable[Any]],
    ) -> None:
        """Register the handler for the ``request_task_identity`` op (RN-3.1, RN-D20).

        The agent starting a task's claude asks what that task acts as — its owner, never the
        machine. Wired at startup to ``handlers.request_task_identity``.
        """
        self._handlers["request_task_identity"] = handler

    def has_handler(self, op_name: str) -> bool:
        """True iff a handler is registered for ``op_name``.

        Mostly for tests / observability — production dispatch path
        doesn't need this; missing handlers surface as error responses.
        """
        return op_name in self._handlers

    # ------------------------------------------------------------------
    # Dispatch
    # ------------------------------------------------------------------

    async def dispatch(
        self,
        request: AgentRpcRequest,
        *,
        vm_id: str,
        session: StreamSession,
    ) -> None:
        """Route ``request`` to its handler, push response onto outbound.

        Failure modes — all surface as ``AgentRpcResponse`` with
        non-empty ``error`` field, NEVER as raised exceptions out of
        this method (which would tear down the inbound loop):

          * No payload oneof set on the request — protocol error.
          * No handler registered for the op — startup wiring bug.
          * Handler raises — exception's str() ends up in ``error``.
        """
        op = _current_oneof(request, "payload")
        if op is None:
            await self._push_error(
                request.request_id, session,
                "AgentRpcRequest has empty payload (no oneof field set)",
            )
            return

        handler = self._handlers.get(op)
        if handler is None:
            logger.warning(
                "no handler registered for agent-initiated op",
                op=op, vm_id=vm_id, request_id=request.request_id,
            )
            await self._push_error(
                request.request_id, session,
                f"no handler registered for op {op!r}",
            )
            return

        # Extract the payload corresponding to the populated oneof
        # branch — betterproto exposes it as an attribute matching the
        # field name. Cast through Any to keep this method op-agnostic.
        payload: Any = getattr(request, op)
        try:
            response_payload = await handler(payload, vm_id)
        except Exception as exc:  # noqa: BLE001 — surface to wire
            logger.exception(
                "agent-initiated handler raised",
                op=op, vm_id=vm_id, request_id=request.request_id,
            )
            await self._push_error(request.request_id, session, str(exc))
            return

        # Success — wrap the handler's response in AgentRpcResponse
        # with the matching oneof branch populated.
        response = AgentRpcResponse(request_id=request.request_id, error="")
        # Set the oneof branch by attribute name (matches the request's
        # branch). betterproto handles the oneof bookkeeping.
        setattr(response, op, response_payload)
        await session.outbound.put(CouncilMessage(agent_rpc_response=response))

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    async def _push_error(
        self, request_id: str, session: StreamSession, error: str
    ) -> None:
        """Push an error AgentRpcResponse with the given ``error`` string.

        The op-specific payload field is left unpopulated — the agent's
        AgentRpcDispatcher checks ``response.error`` first and raises
        ``AgentRpcError`` before looking at the payload.
        """
        response = AgentRpcResponse(request_id=request_id, error=error)
        await session.outbound.put(CouncilMessage(agent_rpc_response=response))
