"""Temporal activity composing the brief an agent gets when its session is gone.

## The two stores that never met

Council persists every workspace turn into ``chat_messages`` — that is what the
human reads. The MODEL's context lives somewhere else entirely: in the vendor
CLI's own session file on the VM, re-entered only by ``--resume <session_id>``.
Nothing has ever converted one into the other. ``list_chat_messages`` is called
by three places and all three are api-gateway routes serving the frontend.

So when a resume dies — the session file gone with a rebuilt container, the
conversation expired server-side, the token refreshed mid-flight — council-agent
drops the flag and re-runs the turn, and the model starts from nothing but the
user's latest sentence. On 2026-08-21 that sentence was the single word
"continue", typed in Russian. The task had 684 persisted rows it could not see. It went looking
for context on the filesystem, found a NEIGHBOURING task's plan in the then-
shared ``~/.claude/plans``, and implemented that instead — two tasks building
one feature, twice, differently.

This activity is the missing conversion. See ADR-084.

## Why both ends of the transcript, and only both ends

A task's STATEMENT is not a column anywhere: ``task`` carries a name and a
branch, and the actual "here is what I want" is the first ``user_message`` row.
So a brief assembled from the tail alone is a brief that has lost the point of
the task — which is precisely the failure being fixed.

Reading the whole transcript to get it would put back the cost we just took out
of the UI (a 684-row task, re-fetched every turn). Both ends are reachable with
two BOUNDED reads instead:

* the tail — a plain windowed read;
* the head — ``before_seq = HEAD_ROWS + 1``, which returns rows 1..HEAD_ROWS.

That is the whole trick, and it is what a person summarising a long thread does
anyway: keep the ask, keep what just happened, and say plainly that the middle
was skipped rather than pretending it was read.
"""

from __future__ import annotations

import json
import logging

from ai_council_proto.ai_council.state.v1 import (
    ChatMessage,
    GetTaskRequest,
    ListChatMessagesRequest,
    StateServiceStub,
)
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_stub,
    deadline_for_budget,
)
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)

#: Wall-clock allowance for composing one brief, declared ONCE and used by both bounds in
#: the path: the workflow's ``start_to_close_timeout`` and the transport deadline derived
#: from it. Two numbers here would be two caps that drift, and the shorter one wins
#: silently — incident b2d6b03a, where a 120 s transport default killed a call the server
#: was allowed 3600 s for and reported it as a transport error.
#:
#: DELIBERATELY SHORT, and shorter than the generic gRPC default. This sits on the
#: critical path of every resumable turn and is optional by construction: without a brief
#: the turn behaves exactly as it did before ADR-084. So Temporal is the bound that fires
#: — a fallback able to delay the thing it is a fallback FOR is worse than no fallback.
#: Measured: on the generic retry policy an unregistered version of this activity turned
#: two tests about message ORDERING into timeouts, because the next turn queued behind a
#: brief nobody was waiting for.
#:
#: Two bounded reads of a transcript. 15 s is generous for that and still invisible
#: against a turn measured in minutes.
SESSION_RECOVERY_BRIEF_BUDGET_S = 15

#: Rows taken from the START of the transcript — enough to carry the task's
#: statement and the exchange that settled it, which is what the tail can never
#: recover.
HEAD_ROWS = 60
#: Rows taken from the END — the state of play the lost session was in.
TAIL_ROWS = 200
#: Ceiling on the composed text. A brief is an orientation, not a replay: past
#: a point it stops being cheaper than the work of re-reading the repository,
#: and it is competing for the same context window as the actual task.
MAX_BRIEF_CHARS = 12_000

#: Rows that say what a turn ASKED. Everything else is machinery.
_ASK_KINDS = frozenset({"user_message", "question_answered"})
#: Rows that say how a turn ENDED.
_TERMINAL_KINDS = frozenset({"turn_complete", "error"})


@activity.defn
async def build_session_recovery_brief(task_id: str) -> str:
    """Compose the recovery brief for ``task_id``; ``""`` when there is nothing.

    Never raises for lack of history: a task whose transcript cannot be read is
    a task whose agent gets no brief, which is exactly today's behaviour and
    strictly better than failing the turn. Transport failures DO propagate so
    the caller's retry policy can try again.
    """
    if not task_id:
        raise ValueError("task_id is required")

    # Derived from the activity's own budget, so Temporal's start_to_close is the bound
    # that fires first and the failure names the operation rather than the transport.
    # ``deadline_for_budget`` never returns less than the generic default, so this is
    # 120 s today — the point is that raising the budget raises it too, automatically.
    stub, channel = create_stub(
        StateServiceStub,
        settings.state_service_host,
        timeout=deadline_for_budget(SESSION_RECOVERY_BRIEF_BUDGET_S),
    )
    try:
        # ``ListChatMessages`` demands a user_id — a defence-in-depth filter on
        # top of api-gateway's ownership check. There is no ambient caller
        # here, so the task row is where the owner comes from; passing an empty
        # one would be asking state-service to drop its own guard.
        task_resp = await stub.get_task(GetTaskRequest(task_id=task_id))
        owner_id = task_resp.task.user_id if task_resp.task else ""
        if not owner_id:
            logger.warning(
                "session recovery brief: task %s has no owner — no brief",
                task_id,
            )
            return ""
        tail = await stub.list_chat_messages(
            ListChatMessagesRequest(
                task_id=task_id, user_id=owner_id, limit=TAIL_ROWS,
            ),
        )
        head_rows: list[ChatMessage] = []
        if tail.has_more_before:
            head = await stub.list_chat_messages(
                ListChatMessagesRequest(
                    task_id=task_id,
                    user_id=owner_id,
                    limit=HEAD_ROWS,
                    # Rows with seq < HEAD_ROWS + 1 — i.e. the first HEAD_ROWS
                    # of the task. Reaching the head needs no separate read
                    # shape; the page-back cursor already expresses it.
                    before_seq=HEAD_ROWS + 1,
                ),
            )
            head_rows = list(head.messages)
    finally:
        await close_channel_safely(channel)

    tail_rows = list(tail.messages)
    if not tail_rows and not head_rows:
        return ""
    skipped = max(0, tail.total_count - len(head_rows) - len(tail_rows))
    return _compose(head_rows, tail_rows, skipped=skipped)


def _compose(
    head: list[ChatMessage],
    tail: list[ChatMessage],
    *,
    skipped: int,
) -> str:
    """Render the brief. Pure — every test drives this directly."""
    parts: list[str] = [
        "[SESSION RECOVERY]",
        "",
        "Your previous session for this task is gone and could not be resumed, "
        "so this conversation starts empty. What follows is this task's own "
        "history, reconstructed from Council's transcript.",
        "",
        "Two rules while you re-orient:",
        "  1. Take context from THIS brief and from your working tree. Do not "
        "go looking for it elsewhere on the filesystem — files outside your "
        "working tree belong to other work and are not about your task.",
        "  2. If the history below does not tell you what to do next, ask. "
        "Guessing at a half-recovered task is how one task's work ends up "
        "inside another's.",
        "",
    ]

    if head:
        parts += ["## How this task started", "", *_render(head), ""]
    if skipped:
        parts += [
            f"## ({skipped} rows of history omitted from the middle)",
            "",
        ]
    if tail:
        parts += ["## Where it left off", "", *_render(tail), ""]

    text = "\n".join(parts)
    if len(text) <= MAX_BRIEF_CHARS:
        return text
    # Trim from the MIDDLE. The ask at the top and the most recent exchange at
    # the bottom are the two things a resumed agent cannot do without; the
    # machinery between them is what a summary is allowed to lose.
    keep = MAX_BRIEF_CHARS // 2
    return (
        text[:keep]
        + "\n\n… (brief truncated in the middle) …\n\n"
        + text[-keep:]
    )


def _render(rows: list[ChatMessage]) -> list[str]:
    """One line per row that carries meaning; machinery collapsed to counts.

    A transcript is mostly tool traffic. Replaying it verbatim would spend the
    whole budget on what the agent already re-derives by looking at the repo,
    and bury the sentences a person actually wrote — which are the only part
    that cannot be re-derived from anywhere.
    """
    lines: list[str] = []
    pending_tools = 0

    def _flush() -> None:
        nonlocal pending_tools
        if pending_tools:
            lines.append(f"  … {pending_tools} tool call(s)")
            pending_tools = 0

    for row in rows:
        if row.kind in _ASK_KINDS:
            _flush()
            who = "You were asked" if row.kind == "user_message" else "Answer"
            lines.append(f"{who}: {_one_line(row.content)}")
        elif row.kind == "assistant_text":
            _flush()
            lines.append(f"You replied: {_one_line(row.content)}")
        elif row.kind == "question_raised":
            _flush()
            lines.append(f"You asked: {_one_line(row.content)}")
        elif row.kind in _TERMINAL_KINDS:
            _flush()
            lines.append(f"— turn ended: {row.kind}{_terminal_detail(row)}")
        else:
            pending_tools += 1
    _flush()
    return lines


def _terminal_detail(row: ChatMessage) -> str:
    """The error code on a failed turn — why it ended matters, not just that."""
    if row.kind != "error":
        return ""
    try:
        payload = json.loads(row.payload_json or "{}")
    except ValueError:
        return ""
    code = payload.get("code") if isinstance(payload, dict) else None
    return f" ({code})" if code else ""


def _one_line(text: str, limit: int = 600) -> str:
    """Collapse a row's text to a single readable line."""
    flat = " ".join((text or "").split())
    if len(flat) <= limit:
        return flat
    return flat[:limit] + " …"
