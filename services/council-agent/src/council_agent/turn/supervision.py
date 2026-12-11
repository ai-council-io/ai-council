"""The live mentor's part of a turn: who it acts as, its limits, what it reviews."""
from __future__ import annotations

import functools
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    ErrorEvent,
    GetDiffRequest,
    MentorMessageEvent,
    PromptEvent,
    RunPreCommitCheckRequest,
    RunPromptRequest,
)
from claude_bridge.oauth_health import auth_failure_is_terminal

from council_agent.handlers.get_diff import get_diff
from council_agent.handlers.run_precommit_check import (
    run_precommit_check as run_precommit_check_handler,
)
from council_agent.mentor_announcements import (
    PREPARING,
    PREPARING_TEXT,
    REVIEWING,
    REVIEWING_TEXT,
    ReviewTally,
    review_closing_line,
)
from council_agent.mentor_supervisor import (
    MentorSession,
    MentorSupervisor,
    MentorSupervisorHolder,
    build_mentor_session_ask,
)
from council_agent.task_identity import ActingAs
from council_agent.turn.context import RunPromptOutcome, Turn, _make_outcome, drain_undelivered
from council_agent.turn.legs import Leg, deliver_held_words, drive_leg

logger = structlog.get_logger(__name__)


def _mentor_acting_as(holder: MentorSupervisorHolder | None, request: RunPromptRequest) -> ActingAs:
    """Whom the task's mentor acts as: its holder says — the task's owner (RN-3.1). A holder made
    without it (only tests make one) leaves the mentor on the turn's own MCP config."""
    if holder is not None and holder.acting_as is not None:
        return holder.acting_as
    return ActingAs(mcp_config_path=request.mcp_config_path)


# Per-request cap on live mentor steers. The watch defaults to ON-TRACK so steers
# are rare; this is a backstop against a worker/mentor disagreement looping (the
# mentor steers → worker resists → mentor steers again). Past the cap the turn ends.
# Runaway backstop, NOT the operating limit.
#
# A fixed cap answers "how many corrections have there been?" when the question is
# "is this still going anywhere?", and those come apart in both directions. Three
# rounds that each fix something is a review converging — stopping it wastes the
# work. Two rounds of the same objection is already a deadlock — continuing it
# wastes money. Observed 2026-07-31 (task ef600040): a turn where every round
# landed a real fix was cut off at three with its last correction unverified, and
# the task went back to the human unfinished.
#
# The loop stops on evidence instead: the mentor repeating a correction it has
# already made. That is the one signal that reliably means "not converging" — a
# supervisor working through a list raises something DIFFERENT each round, and the
# loop already exits the moment it has nothing left to raise.
#
# Rejected on the way: "the round produced no file write". It reads as progress but
# is not — several legitimate corrections ask for prose, not edits ("state the
# blocker plainly", "say what you could not verify"), and gating on writes cuts
# those off as failures. Three existing tests said so immediately.
#
# This number only exists so a pathological case cannot spin forever.
_STEER_RUNAWAY_CEILING = 12

# Two corrections this alike are the same correction. Compared on normalised text
# via difflib rather than equality: a mentor restating its point rephrases it.
_STEER_REPEAT_RATIO = 0.85
# The mentor AUGMENT step is a HARD dependency (it loads the project's
# conventions/knowledge + decides task_mutates). On a transient failure (OAuth
# 401-after-idle, hang backstop, OOM) we retry with a FRESH mentor session up to
# this many times — each retry surfaces a visible row and re-triggers the
# runner's on-demand OAuth refresh. After exhausting them we surface an error +
# halt the turn (never run the worker unsupervised). Retries are SEQUENTIAL —
# concurrent mentor `claude` processes were the original OOM source.
_MAX_MENTOR_AUGMENT_ATTEMPTS = 3


# How much of the diff the reviewer is handed.
#
# Generous — a review that cannot see the change is worthless — but bounded: the
# reviewer is one LLM turn, and a 4 MB diff would cost more than the work it judges.
# Truncation is ANNOUNCED, never silent: a reviewer that believes it saw everything
# reports "no findings" over the part it never received.
_MAX_REVIEW_DIFF_CHARS = 60_000


def _is_repeat_steer(current: str, previous: str) -> bool:
    """Whether the mentor is making the same point again.

    Not equality: a supervisor restating an unmet objection rephrases it. Compared
    on normalised text so casing and wrapping do not hide a repeat.
    """
    if not previous:
        return False
    def _norm(text: str) -> str:
        return " ".join(text.lower().split())
    return SequenceMatcher(
        None, _norm(current), _norm(previous),
    ).ratio() >= _STEER_REPEAT_RATIO


async def _diff_for_review(task_id: str, work_dir: Path) -> str:
    """The turn's change, as the reviewer must see it: including NEW files.

    Untracked files are not optional here — they are usually where the new logic
    lives. Measured 2026-07-30, the helper carrying the defect the review exists to
    catch was a brand-new file, invisible to a plain `git diff`.

    Reuses the GetDiff handler rather than shelling out again: it already collapses
    artifact directories and bounds the expansion, so a package store cannot crowd
    the real change out of the reviewer's window.
    """
    try:
        outcome = await get_diff(
            GetDiffRequest(task_id=task_id, include_untracked=True),
            work_dir=work_dir,
        )
    except Exception:  # noqa: BLE001 — review is best-effort, never fatal to a turn
        logger.warning("review: could not compute the diff", exc_info=True)
        return ""
    if outcome.error:
        logger.warning("review: diff unavailable", error=outcome.error)
        return ""
    text = outcome.response.diff
    if len(text) > _MAX_REVIEW_DIFF_CHARS:
        return (
            text[:_MAX_REVIEW_DIFF_CHARS]
            + "\n\n[diff truncated here — you have NOT seen the whole change; "
              "do not report 'no findings' about what is missing]"
        )
    return text


async def emit_mentor_message(turn: Turn, variant: str, content: str) -> None:
    """Put the mentor's intervention into the WORKER turn's stream (same request_id), so it
    streams live and is persisted as a mentor chat row beside the worker's output."""
    await turn.send(AgentMessage(prompt_event=PromptEvent(
        request_id=turn.request_id,
        mentor_message=MentorMessageEvent(
            request_id=turn.request_id, variant=variant, content=content,
        ),
    )))


def build_mentor_session(turn: Turn) -> MentorSession:
    """The mentor's conversation, which persists across the task's turns (its memory).

    Built on the first supervised turn (it needs the provider and settings) and reused
    after; a failed AUGMENT rebuilds it — a fresh ``claude`` run re-triggers the runner's
    on-demand OAuth refresh.
    """
    return MentorSession(
        build_mentor_session_ask(
            provider=turn.request.provider,
            model=turn.request.model,
            settings=turn.settings,
            acting_as=_mentor_acting_as(turn.mentor_holder, turn.request),
            project_path=str(turn.target_dir),
        ),
        task_id=turn.request.task_id,
    )


def _attach_supervisor(
    turn: Turn, holder: MentorSupervisorHolder, session: MentorSession,
) -> None:
    """A per-turn supervisor watching this turn's stream; the per-task holder routes the
    control protocol's permission decider and plan triage to it."""
    holder.mentor_session = session
    turn.supervisor = MentorSupervisor(session=session)
    holder.supervisor = turn.supervisor


async def prepare_supervision(turn: Turn) -> RunPromptOutcome | None:
    """Attach the live mentor and run AUGMENT; an outcome when the turn must halt.

    AUGMENT feeds the person's message into the mentor's persistent session (so it is
    remembered for the whole task) and returns whether the request MUTATES plus the
    project's relevant conventions as notes; the request itself stays verbatim. The
    mentor is a HARD dependency: a failure is retried with a fresh session, visibly, and
    when every attempt fails the turn halts — the worker never runs unsupervised.
    """
    holder = turn.mentor_holder
    assert holder is not None  # noqa: S101 — the caller attaches a mentor only with a holder
    session = holder.mentor_session
    if session is None:
        session = build_mentor_session(turn)
    _attach_supervisor(turn, holder, session)
    holder.announce = functools.partial(emit_mentor_message, turn)
    await emit_mentor_message(turn, PREPARING, PREPARING_TEXT)
    augmented = await _augment_with_retries(turn)
    if not augmented.ok:
        return await _halt_unsupervised(turn, augmented)
    await _announce_guidance(turn, augmented.notes)
    return None


@dataclass(frozen=True)
class _Augmented:
    ok: bool = False
    notes: str = ""
    error: str = ""
    # Non-empty when the credential was rejected as revoked: retrying cannot help.
    dead_credentials: str = ""


async def _augment_with_retries(turn: Turn) -> _Augmented:
    """AUGMENT, retried on a fresh session — SEQUENTIALLY: concurrent mentor ``claude``
    processes were the original OOM source."""
    failure = _Augmented()
    for attempt in range(1, _MAX_MENTOR_AUGMENT_ATTEMPTS + 1):
        assert turn.supervisor is not None  # noqa: S101 — attached before AUGMENT
        try:
            turn.task_mutates, notes = await turn.supervisor.augment(turn.request.message)
        except Exception as exc:  # noqa: BLE001 — surface + retry, never swallow
            failure = _failed_augment(turn, exc, attempt)
            if failure.dead_credentials:
                return failure
            if attempt < _MAX_MENTOR_AUGMENT_ATTEMPTS:
                await _restart_mentor(turn, attempt, failure.error)
            continue
        return _Augmented(ok=True, notes=notes)
    return failure


def _failed_augment(turn: Turn, exc: Exception, attempt: int) -> _Augmented:
    """What one failed AUGMENT means.

    A credential dead ON DISK never gets here — ``reauth_gate`` ended the turn. What it
    cannot see is a token the SERVER revoked: the file looks healthy and only an attempt
    reveals it. Once is enough.
    """
    error = f"{type(exc).__name__}: {exc}"
    logger.warning(
        "RunPrompt: mentor augment failed",
        task_id=turn.request.task_id,
        attempt=attempt,
        max_attempts=_MAX_MENTOR_AUGMENT_ATTEMPTS,
        error=error,
    )
    if not auth_failure_is_terminal(error):
        return _Augmented(error=error)
    logger.error(
        "RunPrompt: mentor auth failure is terminal; not retrying",
        task_id=turn.request.task_id, error=error,
    )
    dead = (
        "the Claude credentials were rejected as revoked, so "
        "restarting the mentor cannot help. Sign in again "
        "(re-send this message to get a sign-in card, or "
        "re-authenticate on the VM as the agent's service user), "
        "then re-send."
    )
    return _Augmented(error=dead, dead_credentials=dead)


async def _restart_mentor(turn: Turn, attempt: int, error: str) -> None:
    """A fresh session runs a fresh ``claude``, re-triggering the on-demand OAuth refresh
    that clears a 401-after-idle."""
    await emit_mentor_message(
        turn,
        "retry",
        f"Mentor unavailable (attempt {attempt}/"
        f"{_MAX_MENTOR_AUGMENT_ATTEMPTS}): {error}. "
        f"Restarting the mentor and retrying…",
    )
    holder = turn.mentor_holder
    assert holder is not None  # noqa: S101 — only a supervised turn restarts its mentor
    _attach_supervisor(turn, holder, build_mentor_session(turn))


async def _halt_unsupervised(turn: Turn, failure: _Augmented) -> RunPromptOutcome:
    """End the turn without running the worker: a terminal error so the UI clears the
    streaming state and shows why, and the human's held words back to Council — no leg
    took them. The turn's release lets go of the rest, as on every other way out."""
    text, code = _halt_text(failure)
    await emit_mentor_message(turn, "error", text)
    await _send_halt_error(turn, text, code)
    return _make_outcome(
        f"mentor unavailable after {_MAX_MENTOR_AUGMENT_ATTEMPTS} attempts: "
        f"{failure.error}",
        drain_undelivered(turn),
    )


def _halt_text(failure: _Augmented) -> tuple[str, str]:
    """Two failures, two messages: "after N attempts … re-send to retry" is false and
    useless when the credential is dead — N attempts were not spent, and re-sending
    cannot work until someone re-authenticates."""
    if failure.dead_credentials:
        return f"Mentor cannot run: {failure.dead_credentials}", "mentor_auth_unrecoverable"
    return (
        f"Mentor unavailable after {_MAX_MENTOR_AUGMENT_ATTEMPTS} "
        f"attempts: {failure.error}. The turn is paused — re-send "
        f"your message to retry."
    ), "mentor_unavailable"


async def _send_halt_error(turn: Turn, text: str, code: str) -> None:
    try:
        await turn.send(AgentMessage(prompt_event=PromptEvent(
            request_id=turn.request_id,
            at_unix_nanos=turn.now(),
            error=ErrorEvent(message=text, code=code),
        )))
        # An error IS a terminal: the turn's release must not add a second.
        turn.state.error_emitted = True
    except Exception as send_exc:  # noqa: BLE001 — best-effort emit
        logger.warning(
            "RunPrompt: failed to emit mentor-unavailable ErrorEvent",
            task_id=turn.request.task_id, error=str(send_exc),
        )


async def _announce_guidance(turn: Turn, notes: str) -> None:
    if notes and notes.upper() != "NONE":
        turn.worker_message = (
            f"{turn.request.message}\n\n---\n"
            f"[Mentor guidance — project conventions & knowledge to respect "
            f"for this task]\n{notes}"
        )
        # The person's own message is the row above this one; the row carries
        # only what the mentor added to it.
        await emit_mentor_message(turn, "improved", notes)
        return
    # Nothing to add (a read-only / Q&A task): a compact marker, because total silence
    # reads as "the mentor never ran".
    await emit_mentor_message(
        turn,
        "checked",
        "Mentor reviewed — no additional project conventions for this task.",
    )


async def run_quality_gate(turn: Turn, supervisor: MentorSupervisor) -> None:
    """Run the project's own check and hand the result to the mentor.

    The RunPreCommitCheck handler verbatim — the commit station and this gate must run
    the SAME command the same way, or "green here" and "green there" mean different
    things. Never raises: a gate that cannot run leaves FINAL without a result rather
    than wedging the turn.
    """
    outcome = await _gate_outcome(turn)
    if outcome is None:
        return
    exit_code = outcome.response.exit_code
    # Only the TAIL on failure: the mentor needs the failing lines, not a whole test log.
    tail = ""
    if exit_code != 0:
        tail = "\n".join(outcome.response.output.splitlines()[-25:])
    logger.info(
        "RunPrompt: project quality gate finished",
        task_id=turn.request.task_id, exit_code=exit_code,
    )
    supervisor.record_quality_gate(turn.request.precommit_command, exit_code, tail)


async def _gate_outcome(turn: Turn) -> Any | None:  # noqa: ANN401 — a RunPreCommitCheck outcome
    try:
        outcome = await run_precommit_check_handler(
            RunPreCommitCheckRequest(
                task_id=turn.request.task_id, command=turn.request.precommit_command,
            ),
            work_dir=turn.work_dir,
        )
    except Exception:  # noqa: BLE001 — the gate must never wedge a turn
        logger.warning(
            "RunPrompt: quality gate raised — turn continues ungated",
            task_id=turn.request.task_id, exc_info=True,
        )
        return None
    if outcome.error:
        logger.warning(
            "RunPrompt: quality gate could not run",
            task_id=turn.request.task_id, error=outcome.error,
        )
        return None
    return outcome


@dataclass
class _Review:
    steers: int = 0
    # Whether the loop ended because the mentor was SATISFIED — from outside, running
    # out of steers looks the same, and only one of the two is an approval.
    settled: bool = False
    # The last correction handed to the worker. At the cap it was DELIVERED but never
    # re-evaluated, and that is what a human deciding whether to re-drive needs to read.
    last_steer: str = ""
    stop_reason: str = ""
    prev_steer: str = ""


async def review_until_settled(turn: Turn) -> None:
    """The turn-end review: the mentor judges the COMPLETE turn and may steer the worker
    with a follow-up MESSAGE (mode-independent; a can_use_tool deny is inert under
    bypassPermissions), each steer leg reviewed in turn, until it has nothing to raise.

    Only for a turn that mutates: steering pure Q&A was the old runaway source.
    """
    supervisor = turn.supervisor
    assert supervisor is not None  # noqa: S101 — the caller reviews only a supervised turn
    review = _Review()
    while review.steers < _STEER_RUNAWAY_CEILING and not turn.state.last_error_code:
        await emit_mentor_message(turn, REVIEWING, REVIEWING_TEXT)
        await supervisor.settle()  # let the in-flight watch eval finish
        # FINAL judges an observed exit code, not the worker's word — only after a turn
        # that changed code, and only when the project configured a command.
        if turn.request.precommit_command and supervisor.changed_code:
            await run_quality_gate(turn, supervisor)
        # THE HUMAN GOES FIRST: ahead of the diff, final_review and any steer. The worker
        # has just acted on their words, and that new work still deserves review.
        if await deliver_held_words(
            turn, "RunPrompt: delivering the human's words ahead of review",
        ):
            continue
        steer = await _mentor_verdict(supervisor, turn)
        if not _accepts(review, steer):
            break
        await _steer_the_worker(turn, review, steer)
    await _close_review(turn, review)


async def _mentor_verdict(supervisor: MentorSupervisor, turn: Turn) -> str:
    """The mentor's correction, or "" when it has none. Content review comes BEFORE the
    process gate: a defect in the code outranks whether knowledge was written, and the
    reviewer is the only job that ever sees the code."""
    if supervisor.changed_code:
        await supervisor.review_changes(
            await _diff_for_review(turn.request.task_id, turn.work_dir),
        )
    if not supervisor.has_pending_steer:
        await supervisor.final_review()
    return supervisor.take_pending_steer()


def _accepts(review: _Review, steer: str) -> bool:
    """Whether this steer goes to the worker; records why the loop stops when not."""
    if not steer:
        review.settled = True
        return False
    if _is_repeat_steer(steer, review.prev_steer):
        # The mentor is restating: the last round did not land, and another identical
        # exchange costs a full worker turn and changes nothing.
        review.stop_reason = "repeat"
        review.last_steer = steer
        return False
    review.prev_steer = steer
    review.steers += 1
    review.last_steer = steer
    return True


async def _steer_the_worker(turn: Turn, review: _Review, steer: str) -> None:
    logger.info(
        "RunPrompt: mentor steering the worker",
        task_id=turn.request.task_id, steer_round=review.steers,
    )
    await emit_mentor_message(turn, "note", steer)
    # Each leg reports only its own runner turn; the turn sums them. ``terminal_emitted``
    # is already False under ``defer_terminal`` — reset anyway: on 2026-07-27 (task
    # e5b40966) a re-driven turn streamed 178 events over 13 minutes without its own
    # ``turn_complete``, and a flag left set by the earlier leg kept the fallback silent.
    turn.state.terminal_emitted = False
    turn.state.runner_terminal_seen = False
    await drive_leg(turn, Leg(turn.state.session_id, message=steer, final=True))


async def _close_review(turn: Turn, review: _Review) -> None:
    """Close the live review visibly, whichever way it closed."""
    if turn.state.last_error_code:
        return
    assert turn.supervisor is not None  # noqa: S101 — reviewed turns are supervised
    closing = review_closing_line(turn.supervisor, ReviewTally(
        steers=review.steers, settled=review.settled,
        stop_reason=review.stop_reason, last_steer=review.last_steer,
    ))
    if closing is not None:
        await emit_mentor_message(turn, *closing)


async def declare_unread_augment(turn: Turn) -> None:
    """AF-149: an AUGMENT reply nobody could read must not close a turn in silence.

    ``task_mutates`` is False both when the mentor SAID the task does not mutate and when
    its reply carried no ``MUTATES:`` marker — and that flag gates the review, including
    the rows that report an unsupervised turn. Deliberately not a halt: the turn proceeds
    on the cheap path, and the reader is told which of the two Falses this was.
    """
    supervisor = turn.supervisor
    if supervisor is None or turn.task_mutates or not supervisor.augment_reply_unread:
        return
    await emit_mentor_message(
        turn,
        "note",
        "The mentor's opening reply carried no MUTATES marker, so this turn "
        "ran WITHOUT the plan gate and without the turn-end review — not "
        "because the mentor judged the task read-only, but because its answer "
        "could not be read. Treat this turn as unsupervised.",
    )
