"""Which knowledge entry gets a body, which gets a quote, and which gets a name.

**What this does not do.** It does not measure whether an entry is USEFUL. Nothing here
observes a reader; every signal below is a property of the graph, available before anyone
has read anything. The project has a measured usefulness reward (`recall_trigger_bench.py`,
`knowledge/decision/eac6cc9e…`: 12 % pickup against a 1 % random control) and it is
deliberately NOT wired in here — its weights cannot be trained until the vocabulary-size
correction of §15.3–15.4 is applied, or the ranker would learn "long entries containing
identifiers" and call that quality. So this is a mechanics ranker, and the ceiling on how
well it can do is set by that.

**One implementation, two paths, on purpose.** Context delivery (graph-service, pushed by
the hook) and the brief (`rag-service`) both rank knowledge, and until 2026-09-08 they did
it with different code: the store sorted `ORDER BY k.updated_at DESC` in Cypher, the brief
scored in Python with a table of its own. Two answers to one question drift, and the drift
is invisible because each looks right on its own.

**Why `updated_at` stopped being the criterion.** It moves on ANY write, so "somebody
re-verified this claim" and "a bot appended a line" are the same number. Measured over ten
days on the live channel: 100.9 MB delivered, 96.7 % of it knowledge, and **70 % of
everything delivered was four curatorial changelogs** — the entries rewritten most often,
therefore always the newest, therefore always first. Freshness is not discarded; it is
demoted to a tiebreak, which is the project's recorded position
(`knowledge/note/04991dd75664427fbe4d7298b254964d` §6.2) and the one place a rewrite cannot buy rank.

**What has and has not been shown about this order, measured by a peer session 2026-09-08.**
Two things, and they answer different questions.

*Mechanically it does what it was built to do, and this is measured.* Replaying real
deliveries under both orders, an entry the agent went on to fetch sits at mean relative
position 0.37 under this ranker against 0.52 under `updated_at DESC`, and one it ignored at
0.46 against 0.63. Pointer-only entries move UP within their own delivery. That is a property
of the ordering and does not depend on any outcome measure.

*Whether it makes readers follow through more is NOT shown, and the run cannot show it.* Over
45 follow-throughs in 6 sessions the observed effect was -0.067 for this order and -0.090 for
`updated_at DESC` — this order slightly WORSE — with a permutation null band of ±0.10 covering
both. The instrument is alive rather than dead: an ORACLE order (entries actually fetched
sorted to the front) scores -0.405 and its mirror +0.405, so it registers a real effect and
registers it symmetrically. But -0.405 is the ceiling — a delivery holds few followed entries
among many — and against that ceiling the null band is 25 % of the available signal while both
orders sit near 16-22 % of it. **The experiment's detection floor is above both effects**, so
the correct reading is "this corpus cannot resolve a difference this size", not "the two orders
are the same". Settling it needs far more than 45 hits; more care with the same 45 will not.

**The superseded term below is nearly inert on today's graph** — stated here rather than in a
report, because a reader tuning weights will otherwise tune a dial connected to nothing:
`:CONTRADICTS` exists 8 times in the whole graph, so it almost never fires. Over 25 082 scored
views the score took only 10 distinct values (0..9), carried almost entirely by type,
anchored-vs-touched, breadth and age — measured while a freshness term still stood beside
them; it read a stamp one entry in ten carried, and went with the curator that wrote it
(KC-2.21). Adding a term is cheap here and changes nothing until the property it reads exists.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Protocol

__all__ = [
    "AGE_PENALTY_CAP",
    "AGE_PENALTY_STEP_DAYS",
    "KNOWLEDGE_TYPE_PRIORITY",
    "knowledge_rank_score",
    "rank_knowledge_entries",
]

#: What kind of entry answers a question about code best. Carried over UNCHANGED from
#: `rag_service.enforcement._KNOWLEDGE_TYPE_PRIORITY`, which ranked briefs by it from
#: 2026-08: the point of moving the ranker is that two paths agree, and a table that
#: changed on the way across would defeat the move while looking like it worked.
KNOWLEDGE_TYPE_PRIORITY: dict[str, int] = {
    "decision": 4,
    "note": 3,
    "changelog": 2,
    "diagram": 1,
}

#: An author's anchor beats a coincidence the tooling recorded.
#:
#: `:DOCUMENTS` says "this entry is about that entity" and a person typed it. `:TOUCHED`
#: says "work that produced this entry edited that file" and nobody asserted anything. The
#: renderer already prints the difference; without it in the RANK a touched-only entry can
#: still take the one full-body slot from an entry whose author aimed it here.
ANCHORED_BONUS = 2

#: Breadth bands. Harm is fan times size, and breadth is the half of it visible here.
#:
#: Bounds chosen to match the write-time guard rather than invented: `MAX_PATTERN_MATCHES`
#: (30) is where `store_knowledge` already refuses to build `:DOCUMENTS` edges and calls the
#: pattern a topic word. Live distribution, ai-council 2026-09-08, 1 526 entries:
#: ≤5 → 866, 6–30 → 524, 31–100 → 129, >100 → 7 (widest 341). Every band populated, which
#: is the only property that makes the term capable of ordering anything.
BREADTH_BANDS: tuple[tuple[int, int], ...] = ((5, 2), (30, 1), (100, 0))
BREADTH_BELOW_ALL = -2

#: Ageing, charged to the old and never credited to the new — the asymmetry IS the rule.
#:
#: A bonus for newness is earned by whatever rewrote a line most recently, which is the
#: defect this module exists to remove; a penalty for age is earned by a claim that has
#: actually been sitting there unexamined. `rag-service` had it the other way (+2 under 7
#: days, +1 under 30) and that is not carried over.
#:
#: A STEP rather than named bands, because named bands go dead. Live ages on ai-council
#: (2026-09-08, 1 526 entries): ≤30 d → 820, 31–90 → 334, 91–180 → 372, **oldest 168 days**.
#: Bands at the obvious 180/365 would have scored every entry on this base identically —
#: a term with no variance ranks nothing, and it would have looked implemented.
#:
#: The cap is not a rounding detail either: past it, age stops separating entries. That is
#: correct rather than regrettable — among claims that are all old, age is not the thing
#: that tells them apart, and the remaining signals decide.
AGE_PENALTY_STEP_DAYS = 60
AGE_PENALTY_CAP = 3

#: An entry another entry has retired. Heavier than any other penalty here because it is
#: the one case that is not a matter of degree: the reader is steered to a conclusion the
#: project explicitly replaced. Travels as a `:CONTRADICTS` edge already on every row.
SUPERSEDED_PENALTY = -4


class _Temporal(Protocol):
    """The one method this module needs from a driver's own date-time type.

    Declared structurally rather than imported: `ai_council_shared` is on the import path
    of services that never open a Neo4j session, and a package-level dependency on the
    driver to name a parameter would be paid by all of them. `neo4j.time.DateTime`
    satisfies it; so does anything else that can hand over a stdlib datetime.
    """

    def to_native(self) -> datetime: ...


def _as_datetime(value: str | datetime | _Temporal | None) -> datetime | None:
    """A timestamp from any of the three shapes the delivery paths actually carry.

    `created_at` is an ISO string on all 3 923 live nodes; `updated_at` is a Neo4j
    `DateTime` since the 2026-09-08 migration (`knowledge/decision/cfefc529…`); tests and
    the gateway hand over stdlib `datetime`. Refusing any of them here would take the hook
    down for every file the entry touches, so an unreadable value is None and the term it
    feeds contributes nothing.

    The parameter names those three and not `Any`, but every caller reads out of a
    `Mapping[str, Any]`, so the annotation buys documentation rather than enforcement — a
    fourth shape would arrive here unannounced. That is why the body still guards each
    branch instead of trusting the type: an int, a `None` from `to_native`, or a string
    that is not a date all leave through the same `return None`.
    """
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    to_native = getattr(value, "to_native", None)
    if callable(to_native):
        try:
            native = to_native()
        except (ValueError, TypeError, OverflowError):
            return None
        if isinstance(native, datetime):
            return native if native.tzinfo else native.replace(tzinfo=UTC)
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except (ValueError, TypeError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _age_penalty(entry: Mapping[str, Any], now: datetime) -> int:
    created = _as_datetime(entry.get("created_at"))
    if created is None:
        return 0
    age_days = (now - created).days
    if age_days <= 0:
        return 0
    return -min(age_days // AGE_PENALTY_STEP_DAYS, AGE_PENALTY_CAP)


def _breadth_score(entry: Mapping[str, Any]) -> int:
    raw = entry.get("anchor_breadth")
    if raw is None:
        return 0
    try:
        breadth = int(raw)
    except (ValueError, TypeError):
        return 0
    for ceiling, score in BREADTH_BANDS:
        if breadth <= ceiling:
            return score
    return BREADTH_BELOW_ALL


def _superseded_score(entry: Mapping[str, Any]) -> int:
    """`SUPERSEDED_PENALTY` when another entry retired this one, else nothing.

    Only the retired side pays. Every `:CONTRADICTS` edge left is a declared supersession and
    names its stale end, so the other row on the same edge — `sibling_is_stale` — is the
    REPLACEMENT: penalising it would sink the very entry the project chose over the old one.
    """
    rows = entry.get("contradictions") or []
    if not isinstance(rows, (list, tuple)):
        return 0
    if any(isinstance(row, Mapping) and row.get("direction") == "this_is_stale" for row in rows):
        return SUPERSEDED_PENALTY
    return 0


def knowledge_rank_score(entry: Mapping[str, Any], *, now: datetime | None = None) -> int:
    """The mechanics score for one entry — higher is delivered more fully.

    Every term is an integer and every term is named, so a delivery that surprises someone
    can be explained by reading five numbers rather than by re-deriving a weighting. Size
    is deliberately absent: the brief ranker used to award +1 for a body over 200
    characters, and the measured correlation between an entry's vocabulary size and its
    pickup is +0.28 — a length bonus teaches "long entries with identifiers", not "useful".
    Length breaks ties and does nothing else.
    """
    if now is None:
        now = datetime.now(UTC)
    return (
        KNOWLEDGE_TYPE_PRIORITY.get(str(entry.get("type") or ""), 0)
        + (0 if entry.get("touched_only") else ANCHORED_BONUS)
        + _breadth_score(entry)
        + _age_penalty(entry, now)
        + _superseded_score(entry)
    )


def rank_knowledge_entries(
    entries: Sequence[Mapping[str, Any]],
    *,
    now: datetime | None = None,
    top_n: int | None = None,
) -> list[dict[str, Any]]:
    """Order `entries` best-first, cutting to `top_n` AFTER ranking and never before.

    Ties fall to the most recently touched, then to the shorter body — recency where it
    cannot be gamed, and after that a preference for the entry that costs the channel less.

    **The tiebreak reads `updated_at` and falls back to `created_at`, and today the fallback
    is defensive.** It was written for a column asymmetry — one delivery query projecting
    `updated_at` and not `created_at`, the other the reverse — that never shipped: both
    project both through `KNOWLEDGE_RANKING_SIGNALS_PROJECTION`, and every live entry carries
    both (local stand 2026-09-22, ``MATCH (k:KnowledgeEntry) RETURN count(k),
    count(k.updated_at), count(k.created_at)`` → 4 289, 4 289, 4 289). What it still
    catches is an `updated_at` that `_as_datetime` cannot read: the entry then competes on
    its `created_at`. Only when neither names an instant does the tiebreak score zero, and
    the entry sinks below every dated equal — erring toward hiding the unreadable one, never
    toward promoting it.
    """
    if now is None:
        now = datetime.now(UTC)
    epoch = datetime(1970, 1, 1, tzinfo=UTC)

    def key(entry: Mapping[str, Any]) -> tuple[int, float, int]:
        touched = _as_datetime(entry.get("updated_at")) or _as_datetime(
            entry.get("created_at"),
        )
        recency = (touched - epoch).total_seconds() if touched else 0.0
        return (
            -knowledge_rank_score(entry, now=now),
            -recency,
            len(str(entry.get("content") or "")),
        )

    ranked = sorted((dict(e) for e in entries), key=key)
    return ranked[:top_n] if top_n is not None else ranked
