"""What decides which knowledge entry gets a body and which gets a name.

Until 2026-09-08 the answer was `ORDER BY k.updated_at DESC` — a field that moves on ANY
write, so "somebody re-verified this claim" and "a bot appended a line" were the same
number. Measured cost on the live base over ten days: the channel carried 100.9 MB, 96.7 %
of it knowledge, and **70 % of everything delivered was four curatorial changelogs** — the
class of entry that is rewritten most often and is therefore always the newest.

These tests pin the replacement. Each one is written so the OLD rule answers it wrongly:
every pair below is ordered one way by `updated_at DESC` and the other way by the ranker,
so a revert to the date cannot leave them green. That is the point of the file — see
`a-check-runs-on-an-input-where-the-broken-version-can-answer-wrongly`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from ai_council_shared.knowledge_ranking import (
    KNOWLEDGE_TYPE_PRIORITY,
    knowledge_rank_score,
    rank_knowledge_entries,
)

NOW = datetime(2026, 9, 8, 12, 0, 0, tzinfo=UTC)


def _entry(fqn: str, **over: object) -> dict[str, object]:
    """A neutral entry: every signal at its no-op value, so a test varies exactly one."""
    base: dict[str, object] = {
        "fqn": fqn,
        "type": "note",
        "title": fqn,
        "content": "x" * 500,
        "touched_only": False,
        "anchor_breadth": 10,
        "created_at": (NOW - timedelta(days=10)).isoformat(),
        "updated_at": NOW - timedelta(days=10),
        "contradictions": [],
    }
    base.update(over)
    return base


def _order(*entries: dict[str, object]) -> list[str]:
    return [str(e["fqn"]) for e in rank_knowledge_entries(entries, now=NOW)]


# ---------------------------------------------------------------------------
# The defect that motivated the change
# ---------------------------------------------------------------------------

def test_a_changelog_rewritten_today_does_not_outrank_a_decision_from_last_month() -> None:
    """The 70 %-of-channel measurement, expressed as two rows.

    `updated_at DESC` puts the changelog first and it is not close: it was written
    minutes ago. Nothing about being rewritten makes it more useful to a reader of this
    file, and the four entries that ate the channel were all of this shape.
    """
    changelog = _entry("changelog", type="changelog", updated_at=NOW)
    decision = _entry("decision", type="decision", updated_at=NOW - timedelta(days=30))

    assert _order(changelog, decision) == ["decision", "changelog"]


def test_the_type_priority_is_the_one_the_brief_path_already_used() -> None:
    """Unification, not invention. rag-service ranked briefs by this table since 2026-08.

    Pinned because the whole point of moving the ranker into `ai_council_shared` is that
    two paths stop ranking differently; a table that quietly changed on the way across
    would defeat the move while looking like it succeeded.
    """
    assert KNOWLEDGE_TYPE_PRIORITY == {
        "decision": 4,
        "note": 3,
        "changelog": 2,
        "diagram": 1,
    }


# ---------------------------------------------------------------------------
# Graph mechanics
# ---------------------------------------------------------------------------

def test_an_entry_the_author_anchored_here_outranks_one_the_work_merely_touched() -> None:
    """`:DOCUMENTS` is a claim; `:TOUCHED` is a coincidence that happened to be recorded.

    The `touched_only` flag already exists and already reaches the renderer, which prints
    a disclaimer beside it. Ranking is where the distinction earns its keep: with the
    disclaimer alone, a touched-only entry could still take the only full-body slot.
    """
    touched = _entry("touched", touched_only=True, updated_at=NOW)
    anchored = _entry("anchored", touched_only=False, updated_at=NOW - timedelta(days=60))

    assert _order(touched, anchored) == ["anchored", "touched"]


def test_a_pattern_that_caught_the_whole_repository_ranks_below_a_narrow_one() -> None:
    """Harm is fan times size, so breadth is the half of it the ranker can see.

    An entry anchored to 300 entities is making a claim about the whole project; one
    anchored to 3 is making a claim about this file. On any given file the second is the
    better answer, and the first arrives on every file whether or not it belongs.
    """
    broad = _entry("broad", anchor_breadth=300, updated_at=NOW)
    narrow = _entry("narrow", anchor_breadth=3, updated_at=NOW - timedelta(days=60))

    assert _order(broad, narrow) == ["narrow", "broad"]


def test_an_entry_another_entry_calls_stale_ranks_below_it() -> None:
    """Supersession travels as a `:CONTRADICTS` edge, and it is already on every row.

    7 such edges exist on this base — small, and the one case where showing the wrong
    entry is not a matter of degree: the reader is steered to a conclusion the project
    has explicitly retired.
    """
    stale = _entry(
        "stale",
        updated_at=NOW,
        contradictions=[{"direction": "this_is_stale", "fqn": "fresher", "title": "fresher"}],
    )
    fresher = _entry(
        "fresher",
        updated_at=NOW - timedelta(days=90),
        contradictions=[{"direction": "sibling_is_stale", "fqn": "stale", "title": "stale"}],
    )

    assert _order(stale, fresher) == ["fresher", "stale"]


def test_the_replacement_pays_nothing_for_the_edge_it_shares_with_what_it_replaced() -> None:
    """Both ends of a declared supersession carry the same `:CONTRADICTS` edge on their row.

    The read is undirected, so the replacement arrives with a `sibling_is_stale` row. The
    ranker used to charge any row that was not `this_is_stale` as a lesser contradiction —
    a branch for the judge's undirected verdicts. With the judge gone (KC-2.21) every edge
    left names its stale end, and that branch charged exactly one entry: the one the
    project chose. Scored against an entry with no edge at all, it must come out equal.
    """
    replacement = _entry(
        "replacement",
        contradictions=[{"direction": "sibling_is_stale", "fqn": "old", "title": "old"}],
    )
    unrelated = _entry("unrelated")

    assert knowledge_rank_score(replacement, now=NOW) == knowledge_rank_score(unrelated, now=NOW)


# ---------------------------------------------------------------------------
# Ageing — the axis the user asked to keep, expressed as a penalty
# ---------------------------------------------------------------------------

def test_age_is_charged_to_the_old_and_never_credited_to_the_new() -> None:
    """Asymmetry is the whole point, and it is what the old brief ranker had backwards.

    rag-service granted +2 for an entry younger than 7 days and +1 under 30. A bonus for
    newness is earned by the bot that rewrote a line; a penalty for age is earned by a
    claim that has actually been sitting there. Two entries a week apart in a young
    cohort must therefore score the SAME, while a two-year-old one must score less.
    """
    today = _entry("today", created_at=NOW.isoformat())
    last_week = _entry("last_week", created_at=(NOW - timedelta(days=6)).isoformat())
    two_years = _entry("two_years", created_at=(NOW - timedelta(days=730)).isoformat())

    assert knowledge_rank_score(today, now=NOW) == knowledge_rank_score(last_week, now=NOW)
    assert knowledge_rank_score(two_years, now=NOW) < knowledge_rank_score(today, now=NOW)


def test_recency_breaks_a_tie_and_decides_nothing_else() -> None:
    """The project's recorded position (`knowledge/note/04991dd75664427fbe4d7298b254964d` §6.2), pinned.

    Freshness is not discarded — it is demoted to where it cannot be gamed by a rewrite:
    it separates entries the mechanics score equally, and never overrides them.
    """
    older = _entry("older", updated_at=NOW - timedelta(days=5))
    newer = _entry("newer", updated_at=NOW - timedelta(days=1))
    assert _order(older, newer) == ["newer", "older"]

    # …and one point of mechanical difference is enough to overrule it.
    outranked_newer = _entry("newer", updated_at=NOW - timedelta(days=1), touched_only=True)
    assert _order(older, outranked_newer) == ["older", "newer"]


# ---------------------------------------------------------------------------
# Size is a tiebreak, not a signal
# ---------------------------------------------------------------------------

def test_a_long_body_earns_no_points_for_being_long() -> None:
    """The brief ranker gave +1 for a body over 200 characters. That is the bias §15.3 warns of.

    The measured correlation between an entry's vocabulary size and its pickup is +0.28,
    so a length bonus teaches the ranker "long entries with identifiers" rather than
    "useful entries". Length is allowed to break a tie — cheaper to deliver first — and
    nothing more.
    """
    short = _entry("short", content="x" * 100)
    long_body = _entry("long", content="x" * 50_000)

    assert knowledge_rank_score(short, now=NOW) == knowledge_rank_score(long_body, now=NOW)


def test_an_unknown_type_scores_below_every_known_one() -> None:
    """A type nobody taught the table must not silently rank as a decision."""
    unknown = _entry("unknown", type="freeform")
    diagram = _entry("diagram", type="diagram")
    assert _order(unknown, diagram) == ["diagram", "unknown"]


# ---------------------------------------------------------------------------
# Shape
# ---------------------------------------------------------------------------

def test_top_n_cuts_after_ranking_and_never_before() -> None:
    entries = [
        _entry("changelog", type="changelog", updated_at=NOW),
        _entry("note", type="note", updated_at=NOW - timedelta(days=1)),
        _entry("decision", type="decision", updated_at=NOW - timedelta(days=2)),
    ]
    assert [e["fqn"] for e in rank_knowledge_entries(entries, now=NOW, top_n=1)] == ["decision"]


def test_ranking_does_not_mutate_what_it_was_given() -> None:
    entries = [_entry("a", type="changelog"), _entry("b", type="decision")]
    before = [e["fqn"] for e in entries]
    rank_knowledge_entries(entries, now=NOW)
    assert [e["fqn"] for e in entries] == before


@pytest.mark.parametrize("missing", ["type", "created_at", "updated_at", "contradictions"])
def test_a_row_missing_any_signal_still_ranks(missing: str) -> None:
    """A delivery must not fail because one column was not projected.

    Three of the six queries that reach this function project different columns, and a
    KeyError here would take down the hook for every file the entry touches.
    """
    entry = _entry("partial")
    del entry[missing]
    assert rank_knowledge_entries([entry], now=NOW)[0]["fqn"] == "partial"


def test_the_tiebreak_falls_back_to_created_at_on_the_path_that_has_no_updated_at() -> None:
    """The brief query projects `created_at`; the delivery query projects `updated_at`.

    Neither projects both. Without the fallback the brief's tiebreak would be a constant
    zero and equal-scoring entries would silently order by body length — which looks like
    it works, because a ranked list still comes back.
    """
    older = {**_entry("older", created_at=(NOW - timedelta(days=20)).isoformat()), "content": "x"}
    newer = {**_entry("newer", created_at=(NOW - timedelta(days=2)).isoformat()), "content": "x" * 9}
    del older["updated_at"]
    del newer["updated_at"]

    assert _order(older, newer) == ["newer", "older"]
