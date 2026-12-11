"""What a turn shares with the dispatcher and the handlers that reach a running turn.

The ledgers the dispatcher hands every turn, the human's held words, and the outcome
the dispatcher wraps into the terminal ``RpcResponse``.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    RunPromptRequest,
    RunPromptResponse,
    UndeliveredMessage,
)
from claude_bridge.config import BridgeSettings
from claude_bridge.runner_protocol import Runner

from council_agent.mentor_supervisor import MentorSupervisor, MentorSupervisorHolder
from council_agent.turn.events import _TurnState

logger = structlog.get_logger(__name__)

# Type alias — matches ``dispatcher.SendCallback``.
SendCallback = Callable[[AgentMessage], Awaitable[None]]


# Public contract: dispatcher hands a registry dict on every call.
# Key = ``request_id`` of the in-flight RunPrompt op (same id used by
# api-gateway for ``StreamPromptEvents`` correlation).  Value = the
# active :class:`Runner` instance — answer/cancel handlers look up
# this map and delegate to ``runner.answer_*`` / ``runner.cancel``.
RunnerRegistry = dict[str, Runner]

# prompt_request_id → what the human said that could NOT be handed to a live
# runner leg (the mentor was reviewing, or the worker was between legs).
#
# It is held rather than dropped because "the worker happened to be between
# legs" is invisible to the person typing, and because it must not be turned
# into a fresh turn behind their back: they were speaking to work in progress.
# The review-steer loop drains this FIRST, ahead of any mentor correction —
# a human watching the screen outranks the supervisor watching the stream.
@dataclass(frozen=True)
class HeldDirective:
    """One mid-turn human message, with the chat row it already owns.

    The id travels because the message's ``user_message`` row was written the
    moment it was submitted. Handing the words back to Council WITHOUT it would
    force a second row for the same sentence; with it, the message simply runs
    under the row the person is already looking at.
    """

    prompt_request_id: str
    content: str


HumanDirectiveRegistry = dict[str, list[HeldDirective]]

# prompt_request_id of every turn that has reached its runner legs — i.e. a
# turn that can still consume a held directive before it ends.
#
# Before this marker, ``interject`` could claim ``queued_for_next_leg`` for a
# turn whose legs would never start (the sign-in gate returns early, ahead of
# every drain site), and the workflow counted that claim as delivery: the
# user's message vanished with no turn and no trace. The agent may only promise
# what it is in a position to keep.
LegsStartedRegistry = set[str]

# prompt_request_id of every turn that has already told the person WHY it is
# waiting.
#
# A deferred turn is re-offered under the SAME id every 30 s until the sign-in
# it waits on settles, and each offer reaches this handler afresh. Without a
# memo the same notice would be written to the chat up to thirty times, which
# turns "here is why nothing is happening" into noise the reader scrolls past.
# Said once, it is information; repeated, it is the reason nobody reads it.
DeferralNoticeRegistry = set[str]

#: ``RunPromptResponse.deferred_reason`` — a turn that never ran because a
#: Claude sign-in card is open in another turn holding the credentials lock.
#: MIRRORS ``ai_council_shared.prompt_events.DEFER_SIGN_IN_IN_PROGRESS``;
#: council-agent stays free of ``ai_council_shared`` (VM install minimality,
#: see ``council_agent/git_http.py``), so the pair is pinned by
#: ``tests/unit/test_council_agent/test_deferral_vocabulary.py``.
DEFER_SIGN_IN_IN_PROGRESS = "sign_in_in_progress"


@dataclass
class RunPromptOutcome:
    """Internal handler return type — dispatcher wraps into RpcResponse.

    ``error`` is populated when the run hit an unrecoverable failure
    (provider unknown, task dir missing, runner raised, etc.).
    Successful runs leave it empty; ``response.session_id`` carries
    the runner's reported session id.
    """

    response: RunPromptResponse
    error: str = ""


def _make_outcome(
    error: str, undelivered: list[UndeliveredMessage] | None = None,
) -> RunPromptOutcome:
    """Failure outcome with empty response payload + the given error.

    ``undelivered`` carries back any mid-turn human messages the turn accepted
    but never handed to a leg — a failed turn is exactly when they must not be
    dropped.
    """
    return RunPromptOutcome(
        RunPromptResponse(undelivered_messages=undelivered or []), error=error,
    )


@dataclass
class Ledgers:
    """The per-task state the dispatcher hands every turn; ``None`` where it hands none."""

    runners: RunnerRegistry
    held: HumanDirectiveRegistry | None
    legs_started: LegsStartedRegistry | None
    notices: DeferralNoticeRegistry | None


@dataclass
class Turn:
    """One ``RunPrompt`` in flight: what every step reads, and what a step may replace.

    ``runner``, ``state`` and ``supervisor`` are REPLACED mid-turn: a retry of the first
    attempt starts a fresh state on a fresh runner, and a failed AUGMENT restarts the
    mentor. Read them through the turn at the moment of use; a step that keeps one in a
    local acts on the one that was replaced.
    """

    request: RunPromptRequest
    request_id: str
    send: SendCallback
    work_dir: Path
    target_dir: Path
    settings: BridgeSettings
    runner: Runner
    ledgers: Ledgers
    mentor_holder: MentorSupervisorHolder | None
    runner_resetter: Callable[..., Awaitable[Runner]] | None
    now: Callable[[], int]
    # A per-task runner provided by the dispatcher outlives the RPC; a runner built
    # for this RPC alone is cancelled when the turn ends.
    persistent: bool = False
    state: _TurnState = field(default_factory=_TurnState)
    supervisor: MentorSupervisor | None = None
    # The message the worker runs: the person's words, plus what AUGMENT added.
    worker_message: str = ""
    task_mutates: bool = False
    permission_mode: str = ""
    attachment_paths: list[tuple[str, str, str]] | None = None
    undelivered: list[UndeliveredMessage] = field(default_factory=list)

    @property
    def mentor_triage(self) -> Callable[[str], Awaitable[Any]] | None:
        """Routes the control protocol's PLAN triage (ExitPlanMode) to the task's mentor."""
        return self.mentor_holder.triage_plan if self.mentor_holder is not None else None


def drain_undelivered(turn: Turn) -> list[UndeliveredMessage]:
    """Take back what the human said that no runner leg ever consumed.

    The held-directive ledger lives in this process's memory and dies with
    the turn. Council owns the queue and can still run these, so they go
    home with the response instead of being logged into oblivion — which is
    how a user's second message vanished with no turn and no trace.
    """
    if turn.ledgers.held is None:
        return []
    leftover = turn.ledgers.held.pop(turn.request_id, [])
    if leftover:
        logger.warning(
            "RunPrompt: turn ended still holding human messages — "
            "handing them back to Council",
            task_id=turn.request.task_id, held=len(leftover),
        )
    return [
        UndeliveredMessage(
            prompt_request_id=held.prompt_request_id, content=held.content,
        )
        for held in leftover
    ]
