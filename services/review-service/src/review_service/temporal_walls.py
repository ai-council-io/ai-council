"""Temporal's size walls, recognised by the words the server refuses with (ADR-169).

A message Temporal will not carry is refused by the SERVER — before anything runs when it is a
start, by terminating the execution when it is a result — and each wall answers in its own words.
Every module of this service that dispatches to Temporal reads a refusal through here, so a wall
named on one road is named on all of them: on 2026-09-25 the 4 MiB wall reached production
because one road of three knew even the 2 MiB one, and the others rendered either as "could not
reach the model", which sends a reader to check three healthy components.

The sentence is the discriminator and the status only narrows it: plenty of other refusals are
INVALID_ARGUMENT, and none of them say this. It is looked for along the whole cause chain,
because on the result leg ``str(exc)`` reads "Workflow execution failed" and the server's own
words are one ``__cause__`` down.

**What this does NOT do.** It weighs nothing and prevents nothing: a sender that bounds its
messages by construction never meets these walls, and this only makes a broken construction —
or a lowered server limit — say what it hit. The sentences are Temporal 1.29.7's, measured
(`tests/scale_profile.py` holds the probes); a server that rewords a refusal falls back to the
caller's generic sentence, loudly wrong rather than silently.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Wall:
    """One of Temporal's size walls: the words that identify it, and how to name it to a person."""

    #: What the server's refusal says, anywhere in the exception's cause chain.
    sentence: str
    #: The wall's size, as a reader would say it.
    size: str
    #: The server setting that decides it, for the reason's "Next step".
    knob: str


#: ``limit.blobSize.error``: INVALID_ARGUMENT "Blob data size exceeds limit." — measured
#: 2026-09-09 by starting a workflow with a 3 MiB argument on this stand's server.
BLOB_WALL = Wall(
    sentence="Blob data size exceeds limit",
    size="2 MiB",
    knob="`limit.blobSize.error`",
)

#: The frontend's gRPC receive limit, which a large enough start meets BEFORE the blob limit:
#: RESOURCE_EXHAUSTED "grpc: received message after decompression larger than max 4194304".
#: Production, 2026-09-25 21:10:24 UTC, a 12 939 026-byte start of a review of 270 files.
GRPC_WALL = Wall(
    sentence="received message after decompression larger than max",
    size="4 MiB",
    knob="the frontend's gRPC receive limit",
)

#: The blob limit met by a workflow's RESULT. The server terminates the execution —
#: ``WorkflowFailureError`` whose cause is ``TerminatedError('BadScheduleActivityAttributes:
#: CompleteWorkflowExecutionCommandAttributes.Result exceeds size limit.')``, measured
#: 2026-09-09 by running a workflow that returns 3 MiB — and the id is free again afterwards.
RESULT_WALL = Wall(
    sentence="Result exceeds size limit",
    size="2 MiB",
    knob="`limit.blobSize.error`",
)


def start_refused_at(exc: BaseException) -> Wall | None:
    """The wall a START was refused at, or ``None`` when *exc* is not a size refusal.

    A start refused at a wall never ran: nothing was judged and no model was called.
    """
    for wall in (BLOB_WALL, GRPC_WALL):
        if mentions(exc, wall.sentence):
            return wall
    return None


def result_refused(exc: BaseException) -> bool:
    """Whether *exc* is a workflow terminated because its RESULT was over the wall.

    The opposite of a refused start in the way that matters to a reader: the work WAS done,
    and its answer was destroyed on the way back.
    """
    return mentions(exc, RESULT_WALL.sentence)


def mentions(exc: BaseException, sentence: str) -> bool:
    """Does *sentence* appear anywhere in this exception's cause chain?

    Walking the chain is what makes a classifier read the CAUSE rather than the wrapper — the
    duty `orchestrator_service.failure_messages.activity_reason` carries on its side of the wire,
    which this service may not import. Cycle-safe: a looping chain would otherwise hang a
    failure handler.
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if sentence in str(current):
            return True
        current = current.__cause__
    return False


__all__ = [
    "BLOB_WALL",
    "GRPC_WALL",
    "RESULT_WALL",
    "Wall",
    "mentions",
    "result_refused",
    "start_refused_at",
]
