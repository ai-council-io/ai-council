"""What a write tells its author about how the entry will reach readers.

After a write, `_delivery_reach` says whether the entry is anchored to code at all, whether every
guessed anchor was refused, or whether it can be delivered (`REACH_*`); `_drop_unrescuable_guesses`
drops anchors that can never bind. `_delivery_crossing_result` says when an edit moved the entry
across the size a hook delivers whole (`READABLE_IN_ONE_CALL`), and `_correction_placement_result`
where a correction was placed. Nothing here writes; the writers live in
`graph_service.domain.knowledge.entries`.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from ai_council_shared.correction_placement import placement_of_new_correction
from ai_council_shared.embedding_text import body_budget_for
from ai_council_shared.vector_collections import ARCHITECTURE_INSIGHTS

from graph_service.domain.knowledge.linking import _link_and_record
from graph_service.domain.knowledge.queries import DELIVERY_BODY_BUDGET
from graph_service.domain.knowledge.rows import _knowledge_hash_from_row, _parse_tags
from graph_service.domain.pattern_bindings import LinkOutcome, PatternBinding, deliverable_guesses

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository


#: What an entry's anchors mean for whether it will ever be delivered.
#:
#: ``linked_count: 0`` cannot answer this on its own — it reads the same for "the author gave
#: no anchors" and "the author gave anchors and the guard refused every one". The two need
#: different repairs, from different people: the first is a missing field on a form, the
#: second is a pattern to narrow.
#:
#: Decided HERE, in the write operation, rather than in each surface that offers it. The
#: pattern-inference helper and the "no anchors" warning were built inside the MCP tool, so an
#: entry created through REST or the UI got neither: a person fills in title and body, leaves
#: the anchor field alone, and receives an entry no hook will ever deliver — with nothing
#: anywhere saying so (found by session 0d). Every new surface would reopen that hole; a
#: verdict on the operation cannot be forgotten by a caller that renders what it is given.
REACH_UNANCHORED = "unanchored"
REACH_ALL_REFUSED = "all_anchors_refused"
REACH_DELIVERABLE = "deliverable"


def _delivery_reach(patterns: list[str] | None, linked: int) -> str:
    """Whether this entry can reach code, and if not, whose problem it is."""
    if not patterns:
        return REACH_UNANCHORED
    return REACH_DELIVERABLE if linked > 0 else REACH_ALL_REFUSED


async def _drop_unrescuable_guesses(
    repo: Neo4jRepository, project_id: str, fqn: str, props: dict[str, Any], link: LinkOutcome,
) -> tuple[LinkOutcome, list[PatternBinding], list[str]]:
    """Take off the guessed anchors this write just measured as unrescuable (AF-212).

    Returns the links after, what was dropped, and the anchors the entry keeps. The hash covers
    `affected_patterns`, so it is rewritten in the statement that rewrites them and in ``props``,
    which the caller answers with — otherwise the node describes the anchors it no longer holds
    (ADR-053).
    """
    guesses = _parse_tags(props.get("affected_patterns"))
    kept, dropped = deliverable_guesses(guesses, link.bindings)
    if not dropped:
        return link, [], guesses
    link = await _link_and_record(repo, project_id, fqn, kept)
    props["content_hash"] = _knowledge_hash_from_row(props, affected_patterns=kept)
    await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) "
        "SET k.affected_patterns = $patterns, k.content_hash = $content_hash",
        fqn=fqn, patterns=json.dumps(kept), content_hash=props["content_hash"],
    )
    return link, dropped, kept


#: The widest body a reader can pull in ONE call, measured rather than assumed.
#:
#: Session 0d separated the pull channel's unit from the SUCCESS side: four reads above 51 200
#: BYTES but below 50 000 CHARACTERS all arrived whole, with no counterexample. So the pull
#: cliff is a character count near 50 000, five times the hook's. `get_knowledge` windows a
#: longer body rather than letting the client refuse or silently clip it, which costs the
#: reader one call per window.
READABLE_IN_ONE_CALL = 40_000


def _delivery_crossing_result(
    *, old_content: str, new_content: str, old_title: str = "", new_title: str = "",
) -> dict[str, Any]:
    """The thresholds this write moved the entry across, in either direction.

    Two limits matter to an author, and they are different questions:

        DELIVERY_BODY_BUDGET     above it, hook delivery cannot send the entry WHOLE
        READABLE_IN_ONE_CALL     above it, reading the entry takes more than one call

    What "cannot send it whole" costs has changed twice. Until 2026-09-08 the entry arrived as a
    bare NAME — a title and a pointer, no content at all. Then the renderer quoted its opening
    lines (about 560 characters: the name line, the quote's cap and the line declaring it a quote,
    `file_context.NAME_LINE_CHARS`, `QUOTE_CHARS`, `QUOTE_OVERHEAD`). Since KC-1.1 (2026-10-01)
    the hook names such an entry by its title and address again — the quote's price still decides
    which entries arrive whole, but nothing of the body is printed — while `brief_me_on` still
    quotes the opening. Worth telling an author: the first tier is where a reader gets the whole
    claim without asking, and below it the title is all the hook gives.

    Both directions are reported. Crossing DOWN is worth as much as crossing up — it is the
    only confirmation an author gets that the trimming they just did was enough, and session a4
    had to establish it by hand after trimming a chronicle from 53 189 to 39 664.

    ## The cost is the one the BUDGET charges, title included

    The first version measured `len(content)` while the file render's budget charges
    `len(content) + len(title)`. That left a silent band exactly the width of the title: 0d hit
    it within the hour with a body of 7 928 and a title of 106 — under the 8 000 the warning
    watched, over the 8 034 the budget charged. Their entry was named rather than delivered,
    twice in one turn, and nothing had told them.

    The band is not narrow in this base and it has been WIDENING: this project spent the same
    day lengthening titles so they name their subject, and a 150-200 character title is now
    ordinary. So the fix is not a different number — it is computing the same quantity the
    budget computes, which makes the two agree by construction rather than by care.
    """
    was = len(old_content or "") + len(old_title or "")
    now = len(new_content or "") + len(new_title or "")
    if was == now:
        return {}
    crossings = [
        {"limit": name, "at": limit, "was": was, "now": now,
         # The SUM names its addends. A reader who is over a threshold has to know WHICH half
         # to cut, and session a4 trimmed one entry three times in a row looking inside the
         # body for 168 characters that were in its title. Same duty as the coverage cap:
         # a bound states what it excluded in the sentence that states the bound.
         "now_body": len(new_content or ""), "now_title": len(new_title or ""),
         "headroom": limit - now,
         "direction": _direction(was, now, limit)}
        for name, limit in (
            ("delivered_whole_by_hooks", DELIVERY_BODY_BUDGET),
            ("readable_in_one_call", READABLE_IN_ONE_CALL),
        )
        if (was > limit) != (now > limit)
        or (was > limit and now > limit)
        # Landed UNDER, with less headroom than this very edit consumed. Calibrated by the
        # edit rather than by a constant nobody could defend: whatever size this author is
        # writing in, another one like it crosses. See `_direction`.
        or (now <= limit and limit - now < abs(now - was))
    ]
    return {"delivery_crossing": crossings} if crossings else {}


def _direction(was: int, now: int, limit: int) -> str:
    """Which of three things this edit did to ``limit`` — including staying put above it.

    ## Silence had two meanings, and the reader could only hear one

    The first version reported CROSSINGS only. An edit that began and ended above the limit
    said nothing, and session a4 read that nothing as "I trimmed enough":

        8841 -> 9378   silence      (not a crossing: both ends above)
        9378 -> 7551   "back under 8000"

    Their entry sat above the delivery cliff for two more edits on the strength of that
    silence. The mechanism answered "did you cross?"; the author was asking "where am I?".

    Nothing was wrong with the implementation — it did exactly what it declared. The defect is
    that the SAME silence meant "you are under the limit" and "you are over it and stayed
    there", and no reader can separate those. So the third state is now spoken. It costs a line
    only on bodies already over a threshold, which are exactly the ones whose author needs it.

    ## And a FOURTH, because the fix answered the question only for those already over

    2026-08-24, session a4: an append took an entry from 5 781 to 7 990 against a cap of 8 000.
    No crossing, so silence — correct by the contract above, and useless. **Ten characters of
    headroom is functionally "the next edit deletes this entry from hook delivery"**, and the
    author only learned it by measuring by hand and warning the other sessions.

    The same sentence as before applies one band lower: the mechanism answered "did you cross?"
    while the author was asking "where am I?". `still_above` gave that answer above the line;
    `near` gives it below.

    **The trigger is calibrated by the edit, not by a constant.** "Within 200 characters" would
    be a number nobody could defend and that would be wrong for both a one-line correction and a
    2 000-character append. "Less headroom than this edit just consumed" is made of observed
    quantities only, and it says exactly the thing worth saying: whatever size you are writing
    in, another one like it crosses.
    """
    if was <= limit < now:
        return "above"
    if now <= limit < was:
        return "below"
    if now > limit:
        return "still_above"
    return "near"


def _correction_placement_result(
    *, old_content: str, new_content: str, title: str, entry_type: str, old_title: str = "",
) -> dict[str, Any]:
    """The `correction_placement` key, or nothing at all when there is no verdict.

    Absent rather than null on the happy path: this key exists to be rendered, and a
    renderer that has to distinguish "no correction" from "not computed" would have to be
    told the difference. On this path "no verdict" and "nothing to say" are the same thing.

    Every write path is judged, not only the append. The first version fired on appends
    alone, and session a4 walked through the gap the same hour by rewriting a 33 KB entry
    with `content=` twice, adding correction text at the bottom each time, in silence. What
    is judged is the CHANGED REGION of the body — see `placement_of_new_correction`.
    """
    window = body_budget_for(
        ARCHITECTURE_INSIGHTS, title, f"type: {entry_type}" if entry_type else "",
    )
    placement = placement_of_new_correction(
        old_content, new_content, indexed_through=window, title=title,
        old_title=old_title,
    )
    if placement is None:
        return {}
    return {
        "correction_placement": {
            "at": placement.at,
            "indexed_through": placement.indexed_through,
            "markers": list(placement.markers),
            "title_tokens_in_changed_region": list(placement.title_tokens_in_changed_region),
        },
    }
