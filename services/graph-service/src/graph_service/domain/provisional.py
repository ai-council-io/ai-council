"""The provisional knowledge layer: unverified entries with a lapse date (AM-6.1).

## Not the existing Draft Mode, and deliberately not sharing its fields

Draft Mode already ships — `is_draft` + `draft_owner_id`, filtered in every knowledge and
convention Cypher, with Approve and ClearAllDrafts RPCs. It answers "I am authoring privately
until I publish": gated on a per-user setting, visible to its owner, and permanent.

A provisional entry answers a different question — "a machine produced this and nobody has
checked it". It is outside the trusted layer no matter who asks, and it lapses on its own if
nobody promotes it. Reusing `is_draft` would mean a human's private authoring could expire
underneath them, so the stamp is separate.

## Expiry is a read-time predicate, never a deletion job

The programme's invariant is that knowledge is never auto-deleted. "Expires by itself" is
satisfied by comparing a timestamp AT READ TIME: an unpromoted draft stops being served while
remaining on disk, still promotable, still visible to anyone who explicitly asks for
provisional entries. There is no sweeper to get wrong, and nothing is lost.

Every uncertain case therefore fails toward keeping the entry visible — a missing stamp, an
unparseable one — because the opposite direction silently retires knowledge.

## The layer does not weaken the trusted one

An entry with no stamp is unaffected by every rule here. The default read filter keeps only
unstamped rows, so a provisional entry cannot reach an answer that was asked of the knowledge
base, whether it is fresh or lapsed: "recently written but unchecked" is not more deliverable
than "old and unchecked".
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

__all__ = [
    "DEFAULT_TTL_DAYS",
    "PROMOTED_AT",
    "PROMOTED_FROM_HASH",
    "PROVISIONAL_UNTIL",
    "is_expired",
    "promote_provisional",
    "provisional_filter",
    "provisional_stamp",
    "review_replaces_the_draft",
    "upsert_admits_candidate",
]

#: Node property holding the ISO-8601 instant after which a provisional entry stops being
#: served. Its PRESENCE is what marks an entry provisional — there is no separate boolean to
#: fall out of step with it.
PROVISIONAL_UNTIL = "provisional_until"

#: How long an unpromoted draft stays serveable. Two weeks is long enough for a human to come
#: past a review queue, short enough that a burst of machine-written drafts does not sit
#: around for a quarter.
DEFAULT_TTL_DAYS = 14


def provisional_stamp(now: datetime, ttl_days: int = DEFAULT_TTL_DAYS) -> dict[str, str]:
    """Properties marking a new entry provisional until ``now + ttl_days``.

    A non-positive TTL falls back to the default rather than producing an entry that is
    already expired when written: a birth-expired entry is a write that silently did nothing,
    which is worse than a wrong TTL because there is no trace of it.
    """
    days = ttl_days if ttl_days > 0 else DEFAULT_TTL_DAYS
    return {PROVISIONAL_UNTIL: (now + timedelta(days=days)).isoformat()}


def is_expired(provisional_until: str | None, now: datetime) -> bool:
    """Whether a provisional entry has lapsed.

    ``None`` or empty means the entry is not provisional at all, and a trusted entry must
    never be caught by this rule. An unparseable stamp is treated as live for the same
    reason: failing the other way would let a corrupted timestamp retire real knowledge.
    """
    if not provisional_until:
        return False
    try:
        deadline = datetime.fromisoformat(provisional_until)
    except (TypeError, ValueError):
        return False
    if deadline.tzinfo is None:
        # Older writes may carry a naive timestamp; assume UTC rather than raising on the
        # comparison, which would take out the whole listing for one bad row.
        deadline = deadline.replace(tzinfo=UTC)
    return deadline <= now


#: When a draft became trusted knowledge.
PROMOTED_AT = "promoted_at"

#: The body hash of the DRAFT at the moment of promotion — the provenance link. See
#: `promote_provisional` for why a hash rather than a node reference.
PROMOTED_FROM_HASH = "promoted_from_hash"


def promote_provisional(
    properties: dict[str, object],
    draft_hash: str,
    now: datetime,
) -> dict[str, object]:
    """Property changes turning a provisional entry into trusted knowledge (AM-6.2).

    Returns the properties to WRITE — ``PROVISIONAL_UNTIL`` mapped to ``None`` so the caller
    removes it — or an empty dict when the entry was never provisional.

    ## In place, not by copying

    ADR-053 makes an entry's identity (name, body hash). Copying a draft into a second
    trusted node would leave two entries saying the same thing plus a stale draft — the exact
    duplication a merge would later have to clean up. So the stamp is removed from the entry that
    already exists, and the entry keeps its identity.

    ## Which means the provenance link is a HASH, not a node reference

    With no second node there is nothing to point at. The meaningful record is the draft's
    body hash at promotion time: promotion is a review, so the text usually changes, and the
    hash says exactly which draft text this entry grew out of. Storing only "this was once
    provisional" would lose that, and the acceptance asks for the link.

    ## Re-promotion is a no-op, deliberately

    An entry that was never provisional gets no properties at all — not even a
    ``promoted_at``. Stamping a trusted entry as "promoted from a draft" would put a false
    origin on a record whose entire value is being trustworthy, and a sweep that promotes a
    mixed batch must not have to know which rows are already trusted.
    """
    if not properties.get(PROVISIONAL_UNTIL):
        return {}
    return {
        # `None` means "remove this property" to the caller; the entry must not keep a stamp
        # that would hold it out of every read after promotion.
        PROVISIONAL_UNTIL: None,
        PROMOTED_AT: now.isoformat(),
        PROMOTED_FROM_HASH: draft_hash,
    }


def provisional_filter(include_provisional: bool) -> str:
    """Cypher predicate keeping provisional entries out of a normal read.

    Returns a fragment for the caller to AND into its WHERE, or ``""`` when the caller has
    asked for provisional entries — asking widens the result, it does not invert it. There is
    nothing to bind: a fragment referencing an unbound parameter is a runtime error, and this
    one is used from several call sites that each build their own parameter map.

    When provisional entries ARE requested, expired ones come too, labelled rather than
    hidden. Hiding a lapsed draft from someone who explicitly asked for drafts would be a
    soft delete under another name.
    """
    if include_provisional:
        return ""
    return f"k.{PROVISIONAL_UNTIL} IS NULL"


def upsert_admits_candidate(
    incoming_source: str,
    occupied: frozenset[str] | set[str],
    *,
    candidate_is_provisional: bool,
    candidate_was_promoted: bool,
) -> bool:
    """May a write claiming ``incoming_source`` upsert onto this (title, type) candidate?

    Two rules of this project met here and disagreed, and AF-111 is where the owner settled
    which one gives way:

        knowledge_source_key   a title is a key only WITHIN one source, or a ticket's
                               distillation overwrites another ticket's note (10599/10622)
        AM-6.2                 writing over a provisional entry IS the review that promotes it

    **The provisional candidate is the one case where the source key yields.** An unslotted
    write — an agent's own note, which is the overwhelming majority — is admitted onto a
    provisional entry no matter which slot that draft claims, because refusing was what left
    a machine draft with no reachable promotion at all. Everywhere else the source key still
    decides, so the 10599/10622 loss it exists to prevent cannot come back: a TRUSTED entry
    belonging to another source is still refused.

    **A PROMOTED candidate yields for the same reason, and AF-385 is why it had to be said
    separately.** Promotion happens in place, so the entry stops being provisional and KEEPS
    the slot it inherited from the draft it superseded. Reading only ``candidate_is_provisional``
    therefore admitted the review and refused every edit after it: the reviewer's next write
    was blocked by a slot they never claimed, and ``create_knowledge`` forked a second entry
    under the same title while reporting success — the duplication the source key exists to
    prevent, arriving inside ONE source. Measured live on a throwaway Neo4j: store #1 promoted
    in place, store #2 produced a second node.

    The two flags are one idea read at two moments — an entry whose slot came from a draft
    rather than from this writer — and they are separate arguments because promotion clears
    the stamp it would otherwise be inferred from. Neither has a default: this predicate has
    one call site today, and a defaulted flag is how the next one silently inherits the
    behaviour being fixed here.

    The asymmetry is deliberate and one-directional: a write that DOES claim a slot gains
    nothing here. It matches only its own slot, exactly as before — widening that side would
    let one machine source upsert over another's draft, which is the original defect. Nor does
    a trusted entry that claimed its OWN slot yield: it was never provisional and never
    promoted, so the 10599/10622 loss stays prevented.

    ## What this predicate does NOT decide, and it is half the mechanism

    Admitting a candidate is not promoting it. On the title path the caller then calls
    :func:`promote_provisional`'s wrapper; on the FQN path (``update_knowledge``) admission
    does not apply at all, because there is no title to match — that path asks a different
    question, whether the writer can PROVE they read the draft. Reading this predicate as
    "who may promote" would give the wrong answer on the road that actually moves the count.
    """
    if incoming_source in occupied:
        return True
    if not incoming_source:
        return not occupied or candidate_is_provisional or candidate_was_promoted
    return False


def review_replaces_the_draft(*, stored: str, incoming: str | None) -> bool:
    """Does this write REPLACE the draft's text, or merely extend it?

    The second half of AF-111's discriminator, and it exists because the first half alone
    has a door beside it. Promotion asks for proof the writer READ the draft, and
    ``expected_content_hash`` is that proof — but on the append path the tool's own
    ``_compose_append`` reads the body and hands the hash back, so the guard verifies and the
    CALLER may never have seen a line of it. `47` found this by reading one sentence of the
    write-up rather than the code, which is the cheaper instrument and was the right one.

        content=          the hash is the CALLER's       -> they read it
        append_content=   the hash is the COMPOSER's     -> the server read it, nobody else

    So the hash alone puts the discriminator back on the FORM of the call — which parameter
    was chosen — and that is exactly what it was built to avoid.

    ## Why the answer is about SUBSTANCE rather than about plumbing

    An append leaves the machine's text in place and adds beneath it. Promoting on that would
    mark a body nobody vouched for as trusted knowledge because somebody added a paragraph —
    and the entry then carries ``promoted_from_hash`` pointing at text that is still sitting
    inside it, unreviewed. A replacement is the writer putting their own words where the
    machine's were, which is the act AM-6.2 describes.

    ``_compose_append`` builds ``body + separator + delta``, so an extension is exactly a
    prefix. That is a fact about the composer, not a heuristic about prose, and it needs no
    new field on any hop — graph-service already holds both bodies.

    A write that changes no body at all (a tag edit, ``content is None``) replaces nothing and
    promotes nothing: the entry's text is still the machine's.

    ## What this catches, and what it does NOT — read this before citing it as a guard

    Both limits are `47`'s, named the hour it shipped, and they belong here rather than in a
    write-up because a reader arriving at two conditions reads them as a boundary of trust.

    **It catches the ACCIDENTAL path, not an adversarial one.** A machine that wants to promote
    simply does not append: it sends a whole-body replacement and this costs it nothing. The
    threat it was built against — a distillation handed an FQN by a hook, adding a line, and
    promoting a draft nobody read — is closed completely. "Nothing can promote without meaning
    to" is what it does not say.

    **And it has a silent false negative.** A genuine reviewer who decides the draft is correct
    but incomplete, and sends ``content = <the draft> + <their addition>``, is indistinguishable
    from an append by the text alone. Their edit lands, the stamp stays, and nothing says why.
    The symptom reaches the person as "I reviewed it, why is it still provisional" with no
    visible cause. Telling deliberate extension from mechanical extension is not decidable from
    the body, and inventing a second parameter to declare intent would put the discriminator
    back on the FORM of the call — which is the thing this pair exists to avoid.
    """
    if incoming is None:
        return False
    if not stored:
        # Nothing to leave underneath. An empty stored body cannot be "extended", and
        # refusing here would make an empty draft unpromotable forever.
        return True
    return not incoming.startswith(stored)
