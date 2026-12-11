"""What a ticket's status MEANS, decided per source rather than guessed (ADR-112).

## What this does NOT do

It does not read a status NAME. The vocabulary of a Redmine installation is arbitrary and
translated ("Отклонён", "Rejected", "Won't do"), so name matching would be a guess with a
lookup table's confidence. The operator maps ids, and an id the operator has not classified
falls back to the tracker's own `is_closed` bit — marked as such, never as their decision.

It also decides nothing about a ticket whose status id the tracker never reported: those exist
(a `:Ticket` node projected before the tracker's classification was carried, ADR-108), and
`is_closed` is `False` on every one of them. Reading that as "open" would present an unmeasured
row as an open ticket — the shape this project keeps finding, where a zero means "nobody
looked" and is rendered as a fact.

## When the tracker says more than the bit (ADR-173)

Some trackers say themselves how a ticket ended: GitHub closes an issue as `completed`,
`not_planned` or `duplicate`. That is the tracker's own statement, not a guess from a name,
so it answers before the bare bit — but after the operator's mapping, which remains the
installation's final word about its own workflow.

## Why the verdict carries who produced it

`is_closed` answers "is this status a closing one". It cannot separate DONE from REJECTED,
because a rejected ticket is closed, and it cannot see AWAITING ACCEPTANCE, because a ticket
on acceptance is open. Those two are exactly the cases where a distilled note goes wrong — it
records a feature that was never built, or reports as pending work that shipped. So the reader
is told which of the two sources answered, and a `tracker` verdict is a default rather than a
statement about this installation's workflow.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

#: The states an operator may assign to a tracker status. Deliberately four, and
#: deliberately not the tracker's own vocabulary: they are what a READER of the ticket
#: needs to know — did this happen, is it waiting on someone, is it still work, was it
#: turned down.
LIFECYCLE_STATES = ("open", "awaiting_acceptance", "done", "rejected")

#: Who produced the verdict. `mapping` — this installation's own classification;
#: `tracker_reason` — the tracker's own word on how the ticket ended (GitHub's close
#: reason), which DOES tell done from rejected; `tracker` — the tracker's `is_closed` bit,
#: which cannot see rejection or acceptance; `unknown` — nothing could answer, and the
#: state is empty rather than guessed.
DECIDED_BY_MAPPING = "mapping"
DECIDED_BY_TRACKER_REASON = "tracker_reason"
DECIDED_BY_TRACKER = "tracker"
DECIDED_BY_UNKNOWN = "unknown"


@dataclass(frozen=True)
class TicketLifecycle:
    """One verdict about one ticket, with its provenance.

    ``state`` is empty exactly when ``decided_by`` is ``unknown``; the two are kept as
    separate fields rather than one optional value because every reader needs both, and
    an optional that readers unwrap with a default re-creates the guess.
    """

    state: str
    decided_by: str


def classify_ticket_lifecycle(
    *,
    status_id: int,
    is_closed: bool,
    mapping: Mapping[str, str] | None,
    tracker_lifecycle: str = "",
) -> TicketLifecycle:
    """Where this ticket stands: the operator's mapping, else the tracker's own word on
    how the ticket ended (``tracker_lifecycle``), else the tracker's closed bit."""
    if not status_id or status_id <= 0:
        # The tracker did not report which status this is, so `is_closed` is a default
        # rather than an observation. Saying "open" here would be the guess this module
        # exists to remove.
        return TicketLifecycle(state="", decided_by=DECIDED_BY_UNKNOWN)

    assigned = (mapping or {}).get(str(status_id), "")
    if assigned in LIFECYCLE_STATES:
        return TicketLifecycle(state=assigned, decided_by=DECIDED_BY_MAPPING)

    # An entry outside the vocabulary is treated as no entry: a stored row written by an
    # older version (or by hand) must not put an arbitrary string in front of a reader.
    if tracker_lifecycle in LIFECYCLE_STATES:
        return TicketLifecycle(state=tracker_lifecycle, decided_by=DECIDED_BY_TRACKER_REASON)
    return TicketLifecycle(
        state="done" if is_closed else "open",
        decided_by=DECIDED_BY_TRACKER,
    )


def parse_status_mapping(raw: object) -> tuple[dict[str, str], list[str]]:
    """Validate a status mapping, returning ``(mapping, rejected)``.

    One implementation, two policies, because they are one idea: the WRITE hop refuses
    when ``rejected`` is non-empty — an entry silently dropped there would leave the
    operator with a rule they believe they set and that governs nothing — while a READ
    of an already-stored row keeps what is usable and lets the tracker answer the rest.

    Each rejection is a sentence naming the offending key or value, because the person
    reading it is fixing a form, not a stack trace.
    """
    if raw is None:
        return {}, []
    if not isinstance(raw, Mapping):
        return {}, [
            f"status_mapping must be an object of status id to state, got "
            f"{type(raw).__name__}",
        ]

    mapping: dict[str, str] = {}
    rejected: list[str] = []
    for key, value in raw.items():
        status_id = str(key).strip()
        state = str(value).strip()
        if not status_id.isdigit():
            rejected.append(
                f"{status_id!r} is not a Redmine status id — the keys are the tracker's "
                f"numeric status ids, so a rename in the tracker cannot unmap a status "
                f"you have already classified",
            )
            continue
        if state not in LIFECYCLE_STATES:
            rejected.append(
                f"{state!r} is not a state (status id {status_id}); the states are "
                f"{', '.join(LIFECYCLE_STATES)}",
            )
            continue
        mapping[status_id] = state
    return mapping, rejected
