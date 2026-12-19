"""Who may see an entry — one definition, for every query that asks.

Draft Mode is a private authoring stand: a `:Convention` or `:KnowledgeEntry`
written with `is_draft` is its author's scratch, not the project's policy, and
the domain enforces that in two ways. Mutations check ownership (only the owner
approves, deletes or archives their own draft), and every READ carries the
predicate below.

It used to be written out twice — once per label — and the second copy is how
the rule reached everything except the one path that leaves the project. The
canonical export ran its own Cypher with no `$uid` at all, so a bundle carried
every user's private drafts, complete with the owner's email (AF-123). The
predicate was not wrong anywhere; it simply was not applied where nobody had
thought of it as a read.

So it lives here, built for whatever alias the query uses, and there is one
place to look when the question "who sees this?" comes up again.

**Fail-closed on an empty `$uid`.** A caller who names no user sees non-drafts
only. That is the honest default for a machine path (a sweep, a backup's
metadata pass, an unauthenticated internal read): a missing identity must never
widen what is returned. Where a caller genuinely needs every draft — a backup is
the one real case, because a backup that omits rows is not a backup — it says so
explicitly rather than by leaving the identity blank.
"""

from __future__ import annotations


def draft_visibility_filter(alias: str) -> str:
    """The WHERE predicate that hides other people's drafts.

    ``alias`` is the variable the query binds the node to (``k``, ``c``, …).
    The query must bind ``$uid``; an empty value returns non-drafts only.
    An empty owner yields null, keeping ownerless drafts out of negated reads too.

    A CASE and not an OR on purpose: beside an index seek Neo4j may answer a
    disjunction with one seek per branch, and on an index sampled empty the
    statistics do not say which plan it takes
    (knowledge/note/9bdce8a557d84e7abda3ef48fe905b4c).
    """
    return (
        f"(CASE WHEN {alias}.is_draft = 'true' "
        f"THEN CASE {alias}.draft_owner_id WHEN '' THEN null ELSE {alias}.draft_owner_id = $uid END "
        "ELSE true END)"
    )


def delivery_visibility_filter(alias: str, *, draft_stamp: str = "", admit_held: bool = False) -> str:
    """The full predicate a DELIVERY read carries — every term, in one place.

    Four independent rules decide whether an entry reaches a reader, and each
    one was learned separately: soft-delete (`deleted_at`), archive
    (`archived_at`, kept apart from delete on purpose — see
    `ARCHIVE_KNOWLEDGE_CYPHER`), the provisional layer's read-time expiry
    (`provisional_until`), and draft ownership. A reader that carries three of
    the four does not fail; it answers, and the answer is wrong.

    Spelled out inline it drifted exactly that way: `EXPLAIN_OPTION_CYPHER`
    carried the two stamps and neither the provisional term nor the draft term,
    so "why was X chosen" could answer from an unadopted machine draft or
    somebody else's private one — with the `caller_user_id` it needed already
    on the request and unused. That is the same shape as AF-123 and the 2026-08-02
    briefing leak, and the reason this is a function rather than a habit.

    The query must bind ``$uid``; an empty value returns non-drafts only
    (fail-closed, see :func:`draft_visibility_filter`).

    ``draft_stamp`` replaces the provisional term for a reader that chooses an entry's text
    (``revision_select.DRAFT_HEAD_HAS_A_REVISION``): the stamp is the head's, and a review from
    another line is that line's revision without it (ADR-233, BR-4.3c-2b-2).

    ``admit_held`` drops the held term for the one reader whose job is to settle a hold: the knowledge review
    (`claim_reviews.reviewable`, HK-D25 — a held entry is resolved by the review, never by a person). Every
    other term stays; no delivery read passes it.
    """
    held = "" if admit_held else f"AND {alias}.held_reason IS NULL "
    return (
        f"{alias}.deleted_at IS NULL AND {alias}.archived_at IS NULL "
        f"AND {draft_stamp or f'{alias}.provisional_until IS NULL'} "
        # HK-D25: a held entry's line is not established, so it is no line's knowledge yet (`domain/held.py`).
        f"{held}"
        f"AND {draft_visibility_filter(alias)}"
    )


__all__ = ["delivery_visibility_filter", "draft_visibility_filter"]
