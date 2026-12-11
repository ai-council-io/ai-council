"""Pending-future map that bridges :class:`PermissionGate` (T7.2.e) and
:meth:`ClaudeCodeRunner.answer_permission` (T7.2.f).

Flow per request:

1. Hook → bridge socket (T7.2.d wire format).
2. ``PermissionGate.on_request`` callback runs in the bridge process;
   it registers a pending future via :meth:`PermissionRouter.await_decision`
   and emits ``permission_request`` to the UI over WebSocket.
3. UI displays the prompt; user clicks Approve/Deny; UI sends
   ``answer_permission`` envelope back over WS.
4. Bridge dispatcher routes the envelope to
   :meth:`ClaudeCodeRunner.answer_permission` which delegates to
   :meth:`PermissionRouter.answer`.
5. Future resolves; ``await_decision`` returns; the gate's callback
   replies on the socket; hook exits with ALLOW/DENY.

The router doesn't know about WebSockets, sockets, or hooks — it's a
pure async coordination primitive: register a future under an id, wait
for someone to resolve it. That keeps unit tests boundary-free.
"""

from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger(__name__)


_ALLOWED_DECISIONS = frozenset({"allow", "deny"})


class PermissionRouter:
    """Map of in-flight permission requests waiting on a UI decision."""

    def __init__(self) -> None:
        self._pending: dict[str, asyncio.Future[str]] = {}

    @property
    def pending(self) -> dict[str, asyncio.Future[str]]:
        """Read-only view (returns a reference; callers MUST NOT mutate).

        Exposed for tests and observability — production callers should
        only use :meth:`await_decision` and :meth:`answer`.
        """
        return self._pending

    async def await_decision(
        self, *, request_id: str, timeout: float,
    ) -> str:
        """Register a pending future under ``request_id``, await resolution.

        Args:
            request_id: Caller-generated identifier (uuid4 hex per
                T7.2.d). Re-using an in-flight id is a programmer bug
                and raises ``ValueError``.
            timeout: Seconds to wait before raising ``TimeoutError``.
                Cleanup is automatic on timeout/cancellation.

        Returns:
            ``"allow"`` or ``"deny"`` — whatever value :meth:`answer`
            placed on the future.

        Raises:
            ValueError: ``request_id`` is already pending.
            TimeoutError: no answer arrived within ``timeout``.
            asyncio.CancelledError: caller's task was cancelled.
        """
        if request_id in self._pending:
            msg = (
                f"request_id {request_id!r} is already pending — caller "
                "must generate fresh ids per request"
            )
            raise ValueError(msg)

        loop = asyncio.get_running_loop()
        future: asyncio.Future[str] = loop.create_future()
        self._pending[request_id] = future
        try:
            return await asyncio.wait_for(future, timeout=timeout)
        finally:
            # Cleanup on every exit path (success, timeout, cancel).
            self._pending.pop(request_id, None)

    def answer(self, *, request_id: str, decision: str) -> bool:
        """Resolve a pending future with ``decision``.

        Args:
            request_id: id passed to :meth:`await_decision`.
            decision: ``"allow"`` or ``"deny"`` — anything else raises.

        Returns:
            ``True`` if a pending future was resolved, ``False`` if no
            entry was found (already resolved, timed out, cancelled, or
            never registered). The False return lets callers ignore
            stale UI envelopes silently — late ``answer_permission``
            after a hook timeout is normal user behaviour.
        """
        if decision not in _ALLOWED_DECISIONS:
            msg = (
                f"Invalid decision {decision!r}; must be one of "
                f"{sorted(_ALLOWED_DECISIONS)}"
            )
            raise ValueError(msg)

        future = self._pending.get(request_id)
        if future is None or future.done():
            logger.debug(
                "PermissionRouter.answer: no pending future for "
                "request_id=%s (decision=%s) — silently ignored",
                request_id, decision,
            )
            return False

        future.set_result(decision)
        return True
