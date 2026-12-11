"""The task's working note (AM-12.1): "where am I, mid-task".

Neither conventions nor knowledge entries are this place. A convention is authored intent,
delivered on a pattern match; a knowledge entry is verified truth, written deliberately. What an
agent lacks is a scratch area that survives a session and is mixed in ALWAYS rather than by
coincidence — the project's own `feedback_deferred_handoff` rule ("put deferred work in ≥2 durable
places") is a workaround for the absence of exactly this.

## It is not knowledge, and that holds structurally

The note lives in the task's row in PostgreSQL. The knowledge base is Neo4j. There is no code
path from one to the other, so "it must not reach the knowledge base" is a property of where it
lives rather than a rule someone has to respect — the same reasoning that kept `tvalid` off
overlay edges in ADR-063 and access counts out of `select_stale` in AM-10.3.

## Overflow REFUSES rather than truncates

Silent truncation loses the agent's own work at the moment it is writing it down, and the loss is
invisible: the note still reads plausibly. Refusing with the size and the cap lets the agent trim
deliberately — it knows which half matters and the caller does not.

## A replace reports what it replaced

The operation is a full replace, because "freely editable" means the agent restructures the note
rather than appending forever. That makes an accidental wipe possible, so the result carries the
previous length: an agent that meant to add a line and sent one instead can see it did.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["MAX_NOTE_CHARS", "NoteWriteResult", "NoteTooLargeError", "prepare_note"]

#: Chosen to hold a page of orientation — what is done, what is next, what is blocked — and not
#: a transcript. A note that can grow without bound stops being read, which costs more than the
#: refusal does.
MAX_NOTE_CHARS = 4000


class NoteTooLargeError(ValueError):
    """The note exceeds the cap. Carries both numbers so the agent can trim knowingly."""

    def __init__(self, size: int, cap: int) -> None:
        super().__init__(
            f"the note is {size} characters, above the {cap} allowed — trim it rather than "
            "letting it be cut, because you know which half matters",
        )
        self.size = size
        self.cap = cap


@dataclass(frozen=True)
class NoteWriteResult:
    """What was stored, and what it replaced."""

    content: str
    size: int
    previous_size: int

    @property
    def replaced_content(self) -> bool:
        """True when a non-empty note was overwritten — how a wipe becomes visible."""
        return self.previous_size > 0


def prepare_note(
    content: str, previous: str = "", cap: int = MAX_NOTE_CHARS,
) -> NoteWriteResult:
    """Validate and normalise a note write. Raises `NoteTooLargeError` above ``cap``.

    Trailing whitespace is stripped so an agent re-sending the same text does not register as a
    change; the body is otherwise untouched, because a working note is the agent's own format and
    reformatting it would be this function deciding what the agent meant.
    """
    body = (content or "").strip()
    if len(body) > cap:
        raise NoteTooLargeError(size=len(body), cap=cap)
    return NoteWriteResult(
        content=body, size=len(body), previous_size=len((previous or "").strip()),
    )
