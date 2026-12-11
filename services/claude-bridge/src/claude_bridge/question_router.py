"""Pending-future map for the workspace ``question_raised`` flow — the
free-text/structured sibling of :class:`PermissionRouter` (Mode 5 control
protocol).

When the worker calls ``AskUserQuestion`` (or the plan-approval surface), the
runner's ``can_use_tool`` handler registers a pending future here, emits a
``question_raised`` event to the UI, and awaits the human's answer. The UI's
``answer_question`` envelope is routed to :meth:`QuestionRouter.answer`, which
resolves the future; the handler then writes the ``control_response`` carrying
the answer back to the CLI.

Identical coordination primitive to :class:`PermissionRouter`, but the resolved
value is an arbitrary answer string (not the ``allow``/``deny`` enum) — questions
and plan feedback are free text. Unlike permissions, the wait is effectively
unbounded: a human can take minutes/hours, and the control protocol imposes no
timeout (proven in the Mode 5 spike). Callers may still pass a timeout as a
backstop; ``None`` waits indefinitely.

Boundary-free by design: it knows nothing about WebSockets, sockets, or the CLI
— register a future under an id, wait for someone to resolve it.
"""

from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger(__name__)


class QuestionRouter:
    """Map of in-flight ``question_raised`` requests awaiting a UI answer."""

    def __init__(self) -> None:
        self._pending: dict[str, asyncio.Future[str]] = {}
        # Terminal flag (set by :meth:`detach`): once the human channel is gone
        # for good (the chat WS closed), no real answer can ever arrive, so new
        # questions resolve immediately with "" rather than block a doomed turn.
        self._detached = False

    @property
    def pending(self) -> dict[str, asyncio.Future[str]]:
        """Read-only view (returns a reference; callers MUST NOT mutate).

        Exposed for tests and observability — production callers should only
        use :meth:`await_answer` and :meth:`answer`.
        """
        return self._pending

    async def await_answer(
        self, *, question_id: str, timeout: float | None = None,
    ) -> str:
        """Register a pending future under ``question_id``, await its answer.

        Args:
            question_id: Caller-generated identifier (unique per in-flight
                question). Re-using an in-flight id is a programmer bug and
                raises ``ValueError``.
            timeout: Seconds to wait before raising ``TimeoutError``. ``None``
                (default) waits indefinitely — the control protocol does not
                time the human out, so the natural default is "wait forever".
                Cleanup is automatic on every exit path.

        Returns:
            The answer string :meth:`answer` placed on the future (may be empty
            — an empty answer means "no additional context").

        Raises:
            ValueError: ``question_id`` is already pending.
            TimeoutError: ``timeout`` elapsed with no answer.
            asyncio.CancelledError: the caller's task was cancelled (turn
                cancelled / subprocess died).
        """
        if self._detached:
            # The human channel is gone (WS closed): don't block a doomed turn —
            # answer "" ("no additional context") so the model proceeds and the
            # turn completes + persists rather than hanging on a future no one
            # can ever resolve.
            return ""

        if question_id in self._pending:
            msg = (
                f"question_id {question_id!r} is already pending — caller must "
                "generate fresh ids per question"
            )
            raise ValueError(msg)

        loop = asyncio.get_running_loop()
        future: asyncio.Future[str] = loop.create_future()
        self._pending[question_id] = future
        try:
            if timeout is None:
                return await future
            return await asyncio.wait_for(future, timeout=timeout)
        finally:
            self._pending.pop(question_id, None)

    def answer(self, *, question_id: str, answer: str) -> bool:
        """Resolve a pending future with ``answer``.

        Args:
            question_id: id passed to :meth:`await_answer`.
            answer: the human's answer string (empty allowed).

        Returns:
            ``True`` if a pending future was resolved, ``False`` if no entry was
            found (already resolved, timed out, cancelled, or never registered).
            The ``False`` return lets callers ignore a stale/late UI envelope
            silently — a late ``answer_question`` after the turn moved on is
            normal user behaviour.
        """
        future = self._pending.get(question_id)
        if future is None or future.done():
            logger.debug(
                "QuestionRouter.answer: no pending future for question_id=%s "
                "(answer_len=%d) — silently ignored",
                question_id, len(answer),
            )
            return False

        future.set_result(answer)
        return True

    def resolve_pending(self, answer: str = "") -> int:
        """Resolve EVERY currently-pending future with ``answer`` (default "").

        Used to unblock a turn that is waiting on a human answer when that wait
        can no longer be satisfied interactively — a user ``cancel`` or a new
        message superseding the turn. Transient (unlike :meth:`detach`): the
        router stays usable for the connection's next turn.

        Returns the number of futures resolved.
        """
        resolved = 0
        for future in list(self._pending.values()):
            if not future.done():
                future.set_result(answer)
                resolved += 1
        return resolved

    def detach(self) -> int:
        """Terminally detach the human channel (the chat WS closed).

        Resolves all pending futures with "" AND latches :attr:`_detached` so
        any FURTHER question in the dying turn also resolves immediately — the
        turn then unwinds to completion (persisting its assistant side) instead
        of hanging forever on a socket no one is reading.

        Returns the number of pending futures resolved.
        """
        self._detached = True
        return self.resolve_pending("")
