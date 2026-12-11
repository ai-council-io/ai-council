"""Why each ``affected_patterns`` entry did or did not become a ``:DOCUMENTS`` edge.

A knowledge entry names patterns; the linker turns each into edges to code. Until now the
only thing that survived that step was a total — ``linked_count`` — and a total cannot say
*which* anchor is dead. Measured on this project's own base (2026-08-20, 919 entries with
patterns against 54 144 entities): **412 entries carry at least one pattern that binds
nothing while the entry as a whole reports links**, so the all-or-nothing warning that fires
at ``linked_count == 0`` covered 5 of the 417 entries that had something to be told about.
18 % of all pattern occurrences were dead.

Three causes, three different repairs, and collapsing them into "no links" hides which one
you have:

* :data:`TOPIC_WORD` — the pattern matches MORE than :data:`MAX_PATTERN_MATCHES` entities.
  It is a subject word, not a reference, and binding it would flood the graph. The repair is
  to narrow it.
* :data:`NO_MATCH` — nothing in the project matches. The file was renamed, deleted, or the
  path was written from memory. The repair is to correct it (or to re-analyse, if the graph
  is stale) — unless the linker found it on a live branch (``on_branches``, ADR-134), where
  there is nothing to repair and the anchor is therefore not dead.
* :data:`INVALID_PATTERN` — the string cannot be normalised into a regex at all. Seen live:
  a whole document body reached ``affected_patterns`` and was split on commas into 17 "patterns".

The vocabulary lives here rather than in :mod:`graph_service.domain.knowledge` because two
readers need it — the linker that decides, and :mod:`graph_service.domain.ticket_links`,
which explains an empty ticket with the same words. A second copy of these strings would
drift from the rule that produces them, which is the exact failure that convention
"Correctness must not depend on a hand-maintained registry" is written about.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from graph_service.domain.pattern_matching import normalize_pattern_for_match

__all__ = [
    "BOUND",
    "COUNT_UNKNOWN",
    "INVALID_PATTERN",
    "MAX_PATTERN_MATCHES",
    "NO_MATCH",
    "PATTERN_BINDINGS",
    "SEVERED",
    "TOPIC_WORD",
    "TOPIC_WORD_RECOUNT_AFTER",
    "TOPIC_WORD_REUSE_MARGIN",
    "UNKNOWN",
    "UNRESCUABLE_GUESS",
    "LinkOutcome",
    "PatternBinding",
    "classify",
    "deliverable_guesses",
    "normalise_with_verdicts",
    "parse_bindings",
    "reusable_topic_counts",
    "serialise_bindings",
    "unusable_patterns",
]

#: Precision guard for ``affected_patterns`` → ``:DOCUMENTS`` links. A pattern matching MORE
#: entities than this is treated as a TOPIC, not a precise "this entry is about X" reference,
#: and creates no links (a subsystem word like "examplepay" substring-matches hundreds of FQNs
#: and would flood the graph, so a click "which knowledge touches this file" returns every
#: examplepay ticket). Specific patterns — a module/class/file name — match few entities and are
#: kept. Applies to ALL knowledge (distill, analysis, user), so it does not special-case
#: tickets or change the documented substring-matching contract; it only refuses to build
#: noise edges from a pattern that clearly isn't identifying entities.
MAX_PATTERN_MATCHES = 30

#: The pattern produced edges.
BOUND = "linked"
#: The pattern matched more entities than the precision guard allows and was dropped.
TOPIC_WORD = "topic_word"
#: The pattern matched nothing in this project.
NO_MATCH = "no_match"
#: The pattern cannot be turned into a regex at all, so it can never produce a link.
INVALID_PATTERN = "invalid_pattern"
#: The linker bound this pattern, and the edges are gone anyway — a re-analysis recreated the
#: entities under new nodes and took the inbound edges with them. A DIFFERENT diagnosis from
#: "matched nothing", and the difference is the whole point: this pattern is good, and telling
#: its author to fix it would send them to correct working text. Only a READ can see this
#: state, because it is the disagreement between a stored decision and the live edges.
SEVERED = "severed"
#: The count could not be read, so no verdict is claimed. NOT the same as "matched nothing":
#: a failed count and an empty count lead to opposite repairs, and reporting the first as the
#: second is how a diagnosis starts lying.
UNKNOWN = "unknown"

#: ``matched`` when the count is not known. Negative rather than 0 for the reason above — a
#: plausible-looking zero is indistinguishable from a real one.
COUNT_UNKNOWN = -1

#: Node property holding the linker's per-pattern decision, as JSON.
#:
#: This is the DECISION and its reason, taken when the entry was last linked in full. It is
#: not a second copy of "what is bound now" — that lives on the edges, which a re-analysis can
#: sever without anyone rewriting the entry. The two answer different questions on purpose,
#: and a reader that sees a stored ``linked`` verdict beside zero edges is looking at exactly
#: the severed-links case the update path already warns about.
PATTERN_BINDINGS = "pattern_bindings"


@dataclass(frozen=True)
class PatternBinding:
    """One author-written pattern and what the linker decided about it."""

    pattern: str
    #: Entities matching it project-wide, or :data:`COUNT_UNKNOWN`.
    matched: int
    verdict: str
    #: For :data:`NO_MATCH` only: the live branches whose overlay DOES hold a match, as found
    #: when the entry was last linked. Knowledge binds to the base graph alone, so the verdict
    #: stays true — and the repair is the opposite of a typo's: nothing is wrong with the
    #: pattern, the code has not reached the base yet (production 2026-09-22: three anchors on
    #: files of branch `PROJ-10454` were reported as "matches nothing" and sent to the typo advice).
    #: Empty means "no branch recorded", which includes "never looked" on older rows.
    on_branches: tuple[str, ...] = ()
    #: When ``matched`` was COUNTED, ISO-8601 — not when the entry was last stamped: a count the
    #: background pass reuses keeps the date it was taken on (see :func:`reusable_topic_counts`).
    #: Empty on rows written before the field existed; their count dates from ``bound_at``.
    counted_at: str = ""

    @property
    def is_dead(self) -> bool:
        """Did this pattern fail to produce links for a reason the author can fix?

        :data:`UNKNOWN` is NOT dead: nothing was measured, so nothing is claimed. Nor is a
        :data:`NO_MATCH` the linker found on a live branch (``on_branches``, ADR-134): the
        pattern is right and binds once the branch reaches the base, so there is nothing to
        fix. Counting it here made the curation report call such an anchor dead while the
        entry's own panel, reading the same verdicts, did not (seen 2026-09-23).

        Not dead is not the same as not shown. :data:`SEVERED` and a branch-only
        :data:`NO_MATCH` deliver nothing, and the entry's panel and the write receipt
        (`fmt_dead_anchors`) tell the author so — with no repair to make.
        """
        if self.verdict == NO_MATCH and self.on_branches:
            return False
        return self.verdict in (TOPIC_WORD, NO_MATCH, INVALID_PATTERN)

    @property
    def is_refused(self) -> bool:
        """Did the precision guard decide this pattern must not bind?

        The one decision the incremental linker (`link_knowledge_for_entities`) reads off the
        entry instead of recounting (AF-210). A :data:`NO_MATCH` is not a decision: it is what
        the graph held when the entry was written, and a file created since then is exactly
        what the incremental path exists to reach. An :data:`INVALID_PATTERN` never gets that
        far — it does not normalise into a regex at all.
        """
        return self.verdict == TOPIC_WORD

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "pattern": self.pattern, "matched": self.matched, "verdict": self.verdict,
        }
        if self.on_branches:
            out["on_branches"] = list(self.on_branches)
        if self.counted_at:
            out["counted_at"] = self.counted_at
        return out


@dataclass(frozen=True)
class LinkOutcome:
    """What one linking run produced: the edge count and the reason for every pattern.

    Callers that only need the number read :attr:`linked`; the field exists so that adding
    the verdicts did not force every call site to change meaning.
    """

    linked: int
    bindings: tuple[PatternBinding, ...] = ()
    #: Up to a few of the entities each BOUND pattern actually reached, as
    #: ``((pattern, (fqn, ...)), ...)``.
    #:
    #: Deliberately NOT part of :meth:`as_json` and never written to
    #: ``k.pattern_bindings``. A stored example is a fact about the graph at one instant:
    #: entities are renamed and deleted, and a stale example reads exactly like a live
    #: one. This exists to be shown to the author in the receipt for THIS write, while
    #: they can still change the pattern, and then to be forgotten.
    #:
    #: Empty is "not reported", never "reached nothing" — a deployment mid-upgrade
    #: answers without it, and its edge count is still true.
    bound_examples: tuple[tuple[str, tuple[str, ...]], ...] = ()
    #: Why the entry's links could not be replaced, or ``""`` when they were. The replacement is
    #: one statement (ADR-193), so a failed one changed nothing: the entry keeps the links it had,
    #: :attr:`linked` counts THOSE, and the verdicts above describe patterns the store has not
    #: applied yet — the rebind after the next analysis applies them.
    error: str = ""

    @property
    def dead(self) -> tuple[PatternBinding, ...]:
        return tuple(b for b in self.bindings if b.is_dead)

    def as_json(self) -> str:
        return serialise_bindings(self.bindings)


def classify(matched: int) -> str:
    """The single rule that turns a match count into a verdict.

    One function rather than an ``if`` chain per call site: the linker, the incremental
    linker and the ticket diagnosis all have to agree on where the line falls, and three
    copies of ``cnt > MAX_PATTERN_MATCHES`` is three places to change it in.
    """
    if matched < 0:
        return UNKNOWN
    if matched == 0:
        return NO_MATCH
    if matched > MAX_PATTERN_MATCHES:
        return TOPIC_WORD
    return BOUND


def normalise_with_verdicts(
    patterns: list[str],
) -> tuple[list[tuple[str, str]], list[PatternBinding]]:
    """Split patterns into ``(original, regex)`` pairs and the ones that never had a chance.

    Returned together because the caller needs both halves in the same order of thought: what
    can be counted, and what is already decided. Previously the unusable half was dropped
    after a log line, so the author of a malformed pattern was told nothing at all.
    """
    usable: list[tuple[str, str]] = []
    unusable: list[PatternBinding] = []
    for pattern in patterns:
        safe = normalize_pattern_for_match(pattern)
        if safe is None:
            unusable.append(PatternBinding(pattern, 0, INVALID_PATTERN))
        else:
            usable.append((pattern, safe))
    return usable, unusable


#: Verdicts under which a GUESS is not worth keeping, because no later analysis can rescue it.
#:
#: `NO_MATCH` is deliberately absent, and that is the whole substance of the rule. A pattern
#: naming a class the agent has only just written matches nothing today and matches after the
#: next analysis — this project has a separate finding for exactly that ("affected_patterns
#: cannot link to uncommitted code"). Dropping those would delete the guesses most likely to be
#: right about work in progress.
#:
#: `TOPIC_WORD` and `INVALID_PATTERN` are the opposite: over-broad gets WORSE as the graph
#: grows, and a pattern that does not compile never will. Both are measured by the write itself,
#: in the same breath that produced the guess.
UNRESCUABLE_GUESS: tuple[str, ...] = (TOPIC_WORD, INVALID_PATTERN)


def deliverable_guesses(
    patterns: list[str], bindings: tuple[PatternBinding, ...] | list[PatternBinding],
) -> tuple[list[str], list[PatternBinding]]:
    """Split INFERRED anchors into the ones worth storing and the ones to report and drop.

    **Only ever applied to guesses.** An author's own words are never dropped silently: they
    are a statement of intent, and the author has to be told, not edited. A guess is the
    system's own output, judged by the system's own measurement in the same call — keeping one
    it already knows can never deliver is noise the author then has to read and sort. That cost
    is why `MAX_INFERRED_PATTERNS` exists at all ("ten wrong anchors can be read and corrected;
    fifty cannot").

    Returns `(kept, dropped)`. Order is preserved, and a pattern with no binding is KEPT —
    absence of a verdict is not a verdict (`UNKNOWN` is not death, and neither is silence).
    """
    verdict_of = {b.pattern: b for b in bindings}
    kept: list[str] = []
    dropped: list[PatternBinding] = []
    for pattern in patterns:
        binding = verdict_of.get(pattern)
        if binding is not None and binding.verdict in UNRESCUABLE_GUESS:
            dropped.append(binding)
        else:
            kept.append(pattern)
    return kept, dropped


def unusable_patterns(patterns: list[str]) -> set[str]:
    """The subset that cannot be normalised — for callers that only need to skip them."""
    return {p for p in patterns if normalize_pattern_for_match(p) is None}


def serialise_bindings(bindings: tuple[PatternBinding, ...] | list[PatternBinding]) -> str:
    """Bindings as the JSON string stored on the node."""
    return json.dumps([b.as_dict() for b in bindings], ensure_ascii=False)


def parse_bindings(raw: object) -> list[PatternBinding]:
    """Stored bindings back into objects, tolerating anything a property can hold.

    An entry written before this property existed, or by an older deployment, simply has
    nothing to say — which must read as "no decision recorded", never as an exception on a
    read path.
    """
    if isinstance(raw, str):
        if not raw:
            return []
        try:
            raw = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return []
    if not isinstance(raw, list):
        return []
    out: list[PatternBinding] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        pattern = str(item.get("pattern", ""))
        if not pattern:
            continue
        try:
            matched = int(item.get("matched", COUNT_UNKNOWN))
        except (TypeError, ValueError):
            matched = COUNT_UNKNOWN
        branches = item.get("on_branches")
        out.append(PatternBinding(
            pattern, matched, str(item.get("verdict", UNKNOWN)),
            tuple(str(b) for b in branches if b) if isinstance(branches, list) else (),
            counted_at=str(item.get("counted_at") or ""),
        ))
    return out


#: How far over :data:`MAX_PATTERN_MATCHES` a stored count must sit before the background pass
#: trusts it without asking again: twice the cap, so 60 today.
#:
#: The reason is churn, not arithmetic. A pattern counted at 35 can fall to 29 when a module is
#: split or a directory deleted, and then it should bind — so it is counted on every pass. One
#: counted at 660 (``.*knowledge.*`` on ai-council, 2026-09-29) cannot lose nine in ten of its
#: matches between two analyses without somebody rewriting the project, and recounting it decides
#: nothing new. Measured the same day: 64 of a pass's 96 seconds went to 24 entries whose 40
#: over-broad patterns were counted to the end and then dropped.
TOPIC_WORD_REUSE_MARGIN = 2

#: How long a reused far-over-cap count stays trusted before it is counted again anyway.
#:
#: A week, so the graph shrinking under a broad pattern is found by the next pass after it — not
#: never. The reused count keeps its ORIGINAL ``counted_at``; refreshing it on reuse would make
#: the window slide forever and the pattern would never be counted again.
TOPIC_WORD_RECOUNT_AFTER = timedelta(days=7)


def _parse_instant(raw: str) -> datetime | None:
    if not raw:
        return None
    try:
        at = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return at if at.tzinfo is not None else None


def reusable_topic_counts(
    stored: list[PatternBinding], *, bound_at: str, now: datetime,
) -> dict[str, tuple[int, str]]:
    """Stored counts the background pass may use without asking the graph: regex → (count, date).

    Only a :data:`TOPIC_WORD` at least :data:`TOPIC_WORD_REUSE_MARGIN` × the cap, counted within
    :data:`TOPIC_WORD_RECOUNT_AFTER`. A row written before ``counted_at`` existed is dated by the
    entry's ``bound_at``: until then every stored count was taken in the pass that stamped it.
    A row that cannot be dated is counted — reusing what nobody can date would trust it forever.

    What this does NOT do: notice a broad pattern whose graph shrank below the cap sooner than the
    window lets it be counted again. By construction — that delay is the price of not counting it
    on every pass. And it is never used on a write path: an author who just wrote the pattern is
    told what it matches now.
    """
    floor = TOPIC_WORD_REUSE_MARGIN * MAX_PATTERN_MATCHES
    reusable: dict[str, tuple[int, str]] = {}
    for binding in stored:
        if binding.verdict != TOPIC_WORD or binding.matched < floor:
            continue
        dated = binding.counted_at or bound_at
        at = _parse_instant(dated)
        if at is None or now - at >= TOPIC_WORD_RECOUNT_AFTER:
            continue
        regex = normalize_pattern_for_match(binding.pattern)
        if regex is not None:
            reusable[regex] = (binding.matched, dated)
    return reusable
