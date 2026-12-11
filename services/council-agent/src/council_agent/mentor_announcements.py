"""What the mentor says on a task's chat stream about its OWN work.

It decides nothing: every line reports state ``run_prompt`` already holds. A
person reads each of them, and the UI reads the phase announcements to name
who is working while the worker waits.

Two kinds of line:

* a phase announcement (``preparing``, ``triaging``, ``reviewing``) streamed when the mentor
  starts work the worker waits on. Without it the stream is silent for as long
  as the mentor takes (2 min 10 s before the first guidance in task 6a5c67d4),
  and the screen can only guess "queued";
* the closing line of a supervised turn: whether the review that ran settled.
  Why each closing case has its own line — silence read as "never checked", a
  steer that was satisfied but never said so, an unread reply counted as a
  verdict — is recorded in the knowledge base (the live-mentor WATCH visibility
  decision and the AF-149 / AF-150 note), not repeated here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from council_agent.mentor_supervisor import MentorSupervisor

# Variants of a phase announcement. The UI hides these rows and shows who is
# working instead; state-service stores them as ``mentor_note`` with the variant
# in the payload, like every variant it has no kind of its own for.
PREPARING = "preparing"
TRIAGING = "triaging"
REVIEWING = "reviewing"

PREPARING_TEXT = "Mentor is reading the project's knowledge and conventions for this request."
TRIAGING_TEXT = "Mentor is reviewing the worker's plan."
REVIEWING_TEXT = "Mentor is reviewing the finished work."


@dataclass(frozen=True)
class ReviewTally:
    """How the turn-end review loop ended."""

    steers: int
    settled: bool
    stop_reason: str
    last_steer: str


def review_closing_line(
    supervisor: MentorSupervisor, tally: ReviewTally,
) -> tuple[str, str] | None:
    """The ``(variant, text)`` that closes a reviewed turn, or None for silence.

    Called only for a turn that ended without an error of its own.
    """
    if supervisor.final_error:
        return ("note", (
            f"Mentor could not review the finished turn ({supervisor.final_error})"
            " — this turn closed UNCHECKED. Treat its conclusions as unverified."
        ))
    if supervisor.watch_eval_count > 0:
        return _watched_turn_line(tally, supervisor.offgrammar_eval_count)
    unread = supervisor.offgrammar_eval_count
    if unread > 0:
        return ("note", (
            f"Mentor answered {unread}x this turn and not one reply matched the shape"
            " its own instructions ask for, so nothing it said could be acted on —"
            " this turn closed UNCHECKED. Treat its conclusions as unverified."
        ))
    return None


def _watched_turn_line(tally: ReviewTally, unreadable: int) -> tuple[str, str]:
    caveat = _unread_caveat(unreadable)
    if tally.settled and tally.steers == 0:
        return ("review_ok", f"Mentor watched this turn — no concerns.{caveat}")
    if tally.settled:
        return ("review_ok", (
            f"Mentor steered {tally.steers}x, then reviewed the corrected turn"
            f" — no further concerns.{caveat}"
        ))
    reason = (
        "the mentor was restating the same point, so the exchange had stopped converging"
        if tally.stop_reason == "repeat"
        else "the runaway ceiling stopped the loop — this many rounds on one turn is"
        " itself the anomaly"
    )
    tail = f"\n\nNever re-checked: {tally.last_steer}" if tally.last_steer else ""
    return ("note", (
        f"Mentor steered {tally.steers}x and the last correction was delivered but"
        f" never verified — {reason}.{tail}"
    ))


def _unread_caveat(unreadable: int) -> str:
    """Name the replies that are NOT part of a "no concerns" verdict."""
    if not unreadable:
        return ""
    noun = "reply" if unreadable == 1 else "replies"
    return (
        f" {unreadable} further {noun} came back in a shape this product could not"
        " read and are NOT part of that verdict."
    )
