"""Which SOURCE a knowledge entry belongs to, and why the title is not enough (AF-147).

``upsert_by_title`` matches on ``(project_id, type, title)`` exactly, which is the
right idempotency for an agent re-storing its own note. It is the wrong identity
the moment two entries come from two different places and a machine picks their
titles.

That is not hypothetical. Ticket distillation asks the model for a stable title
``Ticket #<id>: <subject>``, and the requirement that the id be the model's OWN
lives in the prompt only — nothing on the write side checks it. On the live base,
tickets **10599 and 10622** both produced

    Ticket #10599: Fill in the missing fields      (the subject translated)

so the second distillation upserted over the first ticket's note, the orchestrator
attached a second ``DISTILLED_FROM`` edge to the surviving node, and the reconcile
sweep re-asserted that edge on every pass. One entry, two tickets, one body — and
the body that was overwritten is gone.

Two rules follow, and they are separate on purpose:

* :func:`source_key` — a title is a key only WITHIN one source. Entries from
  different sources may share a title; they are different things and an upsert
  must not cross between them.
* :func:`align_source_title` — when a title names its source in prose and the
  entry's structured tag names a different one, the STRUCTURED field wins. Both
  came from a model, but only one of them is a field the rest of the system
  already indexes and filters on, so the prose is the copy that gets corrected.

Neither rule invents an identity where none was declared: an entry with no source
tag and no work reference has no key, and behaves exactly as it always did.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

__all__ = [
    "TICKET_ID_TAG_PREFIX",
    "TICKET_REF_TAG_PREFIX",
    "align_source_title",
    "source_key",
    "source_keys",
    "ticket_id_from_tags",
    "ticket_ids_from_tags",
    "ticket_number_in_title",
    "ticket_ref_tags",
    "ticket_refs_from_tags",
]

#: The tag ticket distillation is told to write (ADR-056 §4).
TICKET_ID_TAG_PREFIX = "ticket_id="

#: The tag a unit of work writes for a ticket it merely NAMED (AF-160).
#:
#: Deliberately a DIFFERENT prefix from :data:`TICKET_ID_TAG_PREFIX`, and the difference is
#: the whole mechanism rather than a naming preference. `ticket_id=` is an upsert SLOT
#: (:func:`source_keys`): a later distillation of that ticket finds the entry and writes into
#: it. A merge request that says "closes #123" is not the ticket's note — it is a different
#: piece of work that answers it — so if the two shared a prefix, distilling ticket 123 would
#: upsert over the merge request's draft and the draft's body would be gone. That is the
#: 10599/10622 loss this module exists to prevent, arriving from the other side.
#:
#: The two therefore stay apart by CONSTRUCTION: every reader here matches on its own prefix,
#: so neither vocabulary can see the other and nobody has to remember the rule.
TICKET_REF_TAG_PREFIX = "ticket_ref="

#: `Ticket #<id>: <subject>` — the shape the distillation prompt asks for. Only the
#: id is claimed; the subject is the model's prose and is never touched.
_TICKET_TITLE_RE = re.compile(r"^(?P<head>Ticket\s+#)(?P<id>[^\s:]+)(?P<tail>\s*:.*)$", re.DOTALL)


def ticket_ids_from_tags(tags: Iterable[object]) -> tuple[str, ...]:
    """EVERY ``ticket_id=<id>`` tag on the entry, in order, deduplicated.

    Several is a normal state, not a corruption: ``merge_knowledge`` unions the tags of
    everything it absorbs, so an entry the curator assembled out of nine ticket notes
    carries nine of these. Measured on the live base, 12 entries carry more than one and
    one carries **62** — which is why nothing here may read "the ticket id" off the first
    match and act on it.
    """
    found: list[str] = []
    for tag in tags or ():
        text = str(tag)
        if not text.startswith(TICKET_ID_TAG_PREFIX):
            continue
        value = text[len(TICKET_ID_TAG_PREFIX):].strip()
        if value and value not in found:
            found.append(value)
    return tuple(found)


def ticket_id_from_tags(tags: Iterable[object]) -> str:
    """The entry's OWN ticket, or ``""`` when it does not have exactly one.

    Deliberately empty for an entry carrying several: "which ticket is this note about"
    has no answer for an assembly, and returning the first one is a guess that reads
    exactly like a fact. Live, that guess would have renamed
    ``Ticket #10415: …`` (an assembly of ~150 notes) to ``Ticket #10025: …``.
    """
    ids = ticket_ids_from_tags(tags)
    return ids[0] if len(ids) == 1 else ""


def ticket_number_in_title(title: str) -> str:
    """The ``<id>`` a ``Ticket #<id>: …`` title claims, or ``""`` if it claims none.

    Shared with the distillation activity on purpose: the worker checks a reported
    title against the id it asked for, and graph-service corrects the stored title
    against the tag. Two spellings of the same shape would drift, and the drift
    would be silent in the direction of accepting a wrong number.
    """
    match = _TICKET_TITLE_RE.match(title or "")
    return match.group("id") if match else ""


def source_keys(tags: Iterable[object] | None = None, work_ref: str = "") -> frozenset[str]:
    """EVERY slot this entry occupies — the CANDIDATE side of an upsert lookup.

    An entry assembled out of several ticket notes occupies all of their slots, so a
    later distillation of any one of them must still find it. Matching on a single key
    here would send that distillation off to create a duplicate beside the assembly.
    """
    slots = {f"ticket:{ticket}" for ticket in ticket_ids_from_tags(tags or ())}
    if work_ref:
        slots.add(f"work:{work_ref}")
    return frozenset(slots)


def source_key(tags: Iterable[object] | None = None, work_ref: str = "") -> str:
    """The one slot this entry claims — the WRITER's side of an upsert.

    A writer writes about one thing: a distillation names one ticket, a capture names one
    unit of work. Empty when the entry names several (see :func:`ticket_id_from_tags`) or
    none, and an empty key matches only other unslotted entries.

    ``work_ref`` first: it is the explicit slot AM-11.3 already established for
    machine drafts (one merge request, one draft), and an entry that names one has
    said outright which unit of work owns it. A ticket id is the same claim made
    through the tag vocabulary the distillation writes.

    An entry with neither is unslotted, and unslotted entries keep the old
    behaviour exactly: plain title upsert, no new refusals. That matters — most
    knowledge is written by an agent about the code in front of it and belongs to
    no external source at all.
    """
    if work_ref:
        return f"work:{work_ref}"
    ticket = ticket_id_from_tags(tags or ())
    if ticket:
        return f"ticket:{ticket}"
    return ""


def align_source_title(title: str, tags: Iterable[object] | None = None) -> tuple[str, str]:
    """Make a ``Ticket #<id>`` title agree with the entry's ``ticket_id`` tag.

    Returns ``(title, fix)``: the title to store, and a sentence for the writer
    when it had to be corrected (empty when nothing changed). The message goes back
    through the same ``fixes`` channel the diagram validator uses (ADR-054) — a
    silent correction would leave the next distillation making the same mistake.

    Only the id is rewritten, and only when both sides exist and disagree. A title
    that is not ticket-shaped, or an entry with no ticket tag, is returned
    untouched: this function corrects a contradiction, it does not impose a naming
    scheme on entries that never claimed one.
    """
    tagged = ticket_id_from_tags(tags or ())
    if not tagged:
        return title, ""
    match = _TICKET_TITLE_RE.match(title or "")
    if match is None or match.group("id") == tagged:
        return title, ""
    corrected = f"{match.group('head')}{tagged}{match.group('tail')}"
    fix = (
        f"title named ticket #{match.group('id')} while the entry is tagged "
        f"{TICKET_ID_TAG_PREFIX}{tagged} — the tag decides, so the title now reads "
        f"#{tagged}. A title carrying another ticket's number is the upsert key of "
        f"that ticket's note, and storing it overwrites the note."
    )
    return corrected, fix


def ticket_refs_from_tags(tags: Iterable[object] | None) -> tuple[str, ...]:
    """Tickets this entry's WORK named, in order, deduplicated (AF-160).

    Several is the ordinary answer, not a corruption — one merge request may answer three
    tickets — which is why there is no singular sibling here. :func:`ticket_id_from_tags`
    goes empty on several because "which ticket is this note ABOUT" has no answer for an
    assembly; "which tickets did this work touch" has one, and it is the whole list.
    """
    found: list[str] = []
    for tag in tags or ():
        text = str(tag)
        if not text.startswith(TICKET_REF_TAG_PREFIX):
            continue
        value = text[len(TICKET_REF_TAG_PREFIX):].strip()
        if value and value not in found:
            found.append(value)
    return tuple(found)


def ticket_ref_tags(external_ids: Iterable[object] | None) -> list[str]:
    """The tags to store for the tickets a unit of work resolved to.

    The inverse of :func:`ticket_refs_from_tags`, and it lives beside it so the prefix has
    exactly one spelling: two would drift, and the drift would be silent in the direction of
    an entry written with references nothing can read.

    An empty id is dropped rather than written as a bare ``ticket_ref=``, which would join to
    every ticket and to none — the same rule the work-reference slot follows, and for the same
    reason: a blank key is a SHARED key.
    """
    out: list[str] = []
    for value in external_ids or ():
        text = str(value).strip()
        if text and text not in out:
            out.append(text)
    return [f"{TICKET_REF_TAG_PREFIX}{value}" for value in out]
