"""Follow-up search detector (AM-4.1).

A follow-up is the agent searching AGAIN, differently, shortly after — the clearest
available evidence that the first answer did not serve. Because it is a quality signal
about retrieval, the whole value sits in what it refuses to count:

* **A retry.** The same query twice is caution or a transport hiccup, not a failed
  answer. Compared by `args_hash`, so the query text never has to be stored.
* **An empty first result.** That is the search finding nothing — a fact about the
  index or the query, not about a reader handed something unhelpful. Counting it would
  blame the reader for a miss and quietly invert what the metric means.
* **A query that did not come from an agent.** A human clicking around a UI is not a
  failed retrieval.

Strip those away and the number means something. Leave them in and it measures
activity while looking like dissatisfaction, which is worse than having no metric.

## What "non-overlapping results" can be computed from

Disjoint results are the stronger signal: the agent went elsewhere instead of
narrowing. That is computable for knowledge tools, because AM-2.2 records which
entries were delivered as hashed identifiers.

It is NOT computable for `search_code`. AM-2.2 deliberately records no code-entity
identifiers at all, since those embed repository paths. So a code-search pair is
classified on time, difference and non-emptiness, and its overlap verdict is `None` —
not `False`. Reporting `False` would be a fabricated measurement: "the results did not
overlap" would be indistinguishable from "nobody knows whether they did".

## Emptiness obeys the same rule, and used not to

`result_fingerprint` exists only for calls made after the extractor shipped, so most
historical rows carry none. An earlier version read that absence as `result_entries=0`
and dropped the pair through the empty-result exclusion above. Measured on the live
corpus (2026-08-15): 2127 of 2485 candidate pairs were discarded that way — 86% — and
the metric reported roughly 0%, a number no amount of bad retrieval could have moved.

So emptiness is a tri-state too. `None` means nobody knows, those calls are counted in
`unmeasurable` rather than discarded, and the rate is reported over `eligible` — the
calls whose result IS known to be non-empty. A denominator computed anywhere else
would drift from its numerator; AM-7.2 already paid for that lesson by dividing
`corrected` by `call_count` and reporting 90% of history as healthy.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

__all__ = [
    "QUERY_TOOLS",
    "FOLLOWUP_WINDOW_SECONDS",
    "FollowupReport",
    "SearchEvent",
    "detect_followups",
    "entries_from_fingerprint",
    "summarise_pairs",
]

#: How close two searches must be to read as one line of enquiry. Long enough for the
#: agent to read an answer and decide it is wrong; short enough that unrelated work
#: later in the session is not swept in.
FOLLOWUP_WINDOW_SECONDS = 180

#: Tools that ask a QUESTION, as opposed to fetching a known thing. Only these can
#: fail to find the right answer, so only these can produce a follow-up.
#:
#: `get_knowledge` is deliberately absent, and measuring on live data is what showed
#: why: including it made 178 of 187 detected pairs `get_knowledge -> get_knowledge`,
#: inflating the metric roughly twentyfold. That pattern is an agent reading several
#: entries it had already chosen — sequential reading, not dissatisfaction. A fetch by
#: identifier cannot "fail to find"; the caller already knew what it wanted.
#:
#: Every unit test passed while the metric was meaningless, which is precisely what the
#: "compute it on live data" criterion exists to catch.
_QUERY_TOOLS = frozenset({
    "search_code",
    "grep_code",
    "list_knowledge",
    "find_similar_implementations",
    "ask_question",
    "brief_me_on",
    "brief_me_on_diff",
    "check_conventions_before_editing",
    "check_diff_conventions",
})

#: Tools whose results are recorded as identifiers, so overlap is knowable. Anything
#: else gets `disjoint: None` rather than a guess.
_OVERLAP_KNOWABLE = frozenset({
    "list_knowledge",
    "get_knowledge",
    "brief_me_on",
    "brief_me_on_diff",
    "check_conventions_before_editing",
    "check_diff_conventions",
    "find_similar_implementations",
})


@dataclass(frozen=True)
class SearchEvent:
    """One search call, as the rollup reads it out of `mcp_tool_call`.

    ``result_entries`` is ``None`` when the row carries no result fingerprint, which
    is not the same as a fingerprint reporting zero. See the module docstring.
    """

    session_id: str
    tool_name: str
    client_name: str
    started_at: datetime
    args_hash: str
    result_entries: int | None
    delivered: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class FollowupReport:
    """Follow-up pairs together with the denominator they must be read against.

    Keeping the two in one object is deliberate: a caller that fetches pairs here and
    counts searches somewhere else will eventually count a different population, and
    the resulting rate will look plausible while being wrong.
    """

    #: The three ``*_by_tool`` maps PARTITION every query-tool search the detector saw:
    #: each one is eligible, empty or unmeasurable, and never two of those. Totality is
    #: what lets the rollup treat "no rows for this day" as "this day had no searches"
    #: rather than "this day was never computed".
    pairs: list[dict[str, Any]]
    eligible_by_tool: dict[str, int]
    empty_by_tool: dict[str, int]
    unmeasurable_by_tool: dict[str, int]

    @property
    def eligible(self) -> int:
        """Searches whose result is known to be non-empty — the denominator."""
        return sum(self.eligible_by_tool.values())

    @property
    def empty(self) -> int:
        """Searches known to have found nothing — excluded, but not invisible."""
        return sum(self.empty_by_tool.values())

    @property
    def unmeasurable(self) -> int:
        """Searches nobody can judge, reported so the coverage gap is visible."""
        return sum(self.unmeasurable_by_tool.values())

    @property
    def searches(self) -> int:
        """Every query-tool search seen, across all three buckets."""
        return self.eligible + self.empty + self.unmeasurable


def _is_empty(event: SearchEvent) -> bool | None:
    """Did the search come back with nothing? ``None`` when that cannot be known.

    A delivery settles it on its own: entries were handed over, so the answer was not
    empty, whatever the fingerprint does or does not say.
    """
    if event.delivered:
        return False
    if event.result_entries is None:
        return None
    return event.result_entries <= 0


def _overlap_verdict(first: SearchEvent, second: SearchEvent) -> bool | None:
    """True when the two result sets share nothing; None when it cannot be known."""
    if first.tool_name not in _OVERLAP_KNOWABLE or second.tool_name not in _OVERLAP_KNOWABLE:
        return None
    if not first.delivered and not second.delivered:
        # Both are overlap-knowable tools that happened to record nothing, so there is
        # no evidence either way. Still not a claim.
        return None
    return not (set(first.delivered) & set(second.delivered))


def detect_followups(
    events: list[SearchEvent],
    *,
    counts_from: datetime | None = None,
    counts_until: datetime | None = None,
) -> FollowupReport:
    """Follow-up pairs within each session, plus the denominator to read them against.

    Pure, so the rule is testable without a database. Consecutive pairs only: a chain of
    three searches is two follow-ups, which is the honest reading — each step is one
    "that did not answer it" — rather than three pairwise combinations, which would
    inflate the count on any long session.

    The returned rows carry no query text and no identifiers, not even the args hash: a
    metric is not a transcript, and a hash of a query is still a handle on that query.

    ``counts_from`` / ``counts_until`` bound ATTRIBUTION, not visibility. An event
    outside them is context: it may close a pair that opened inside, but never opens one
    itself and never enters the denominator. The daily rollup needs exactly this — it
    reads a 180-second tail past midnight so a pair straddling the boundary survives,
    and those tail events must be counted against tomorrow rather than twice.
    """

    def _attributable(event: SearchEvent) -> bool:
        if counts_from is not None and event.started_at < counts_from:
            return False
        return not (counts_until is not None and event.started_at >= counts_until)

    # Every event is an agent's: a person's search goes through the REST gateway and never becomes
    # an MCP tool call, so no client name is judged here. A list of agent names did until
    # 2026-11-17, and once rows carried the client's own `clientInfo` it dropped Codex
    # (`codex-mcp-client`) and every client that names itself nowhere.
    agent_events = list(events)

    # The denominator is built from the same population the numerator is drawn from,
    # in the same pass, so the two cannot come to describe different sets of calls.
    eligible_by_tool: dict[str, int] = {}
    empty_by_tool: dict[str, int] = {}
    unmeasurable_by_tool: dict[str, int] = {}
    by_session: dict[str, list[SearchEvent]] = {}
    for event in agent_events:
        by_session.setdefault(event.session_id, []).append(event)
        if event.tool_name not in _QUERY_TOOLS or not _attributable(event):
            continue
        empty = _is_empty(event)
        bucket = (
            unmeasurable_by_tool if empty is None
            else empty_by_tool if empty
            else eligible_by_tool
        )
        bucket[event.tool_name] = bucket.get(event.tool_name, 0) + 1

    out: list[dict[str, Any]] = []
    for session_id, session_events in by_session.items():
        ordered = sorted(session_events, key=lambda e: e.started_at)
        for first, second in zip(ordered, ordered[1:], strict=False):
            gap = (second.started_at - first.started_at).total_seconds()
            if gap > FOLLOWUP_WINDOW_SECONDS:
                continue
            if not _attributable(first):
                continue  # context only: the day that owns this search counts the pair
            if first.args_hash and first.args_hash == second.args_hash:
                continue  # a retry
            if _is_empty(first) is not False:
                # Empty: the search failed, the answer did not. Unknown: it is already
                # counted in `unmeasurable`, and guessing here is what made this metric
                # unable to move.
                continue
            if first.tool_name not in _QUERY_TOOLS or second.tool_name not in _QUERY_TOOLS:
                continue  # a fetch by identifier is reading, not searching
            out.append({
                "session_id": session_id,
                "first_tool": first.tool_name,
                "second_tool": second.tool_name,
                "gap_seconds": int(gap),
                "disjoint": _overlap_verdict(first, second),
            })
    return FollowupReport(
        pairs=out,
        eligible_by_tool=eligible_by_tool,
        empty_by_tool=empty_by_tool,
        unmeasurable_by_tool=unmeasurable_by_tool,
    )

#: Public alias, so the metric's subject set is inspectable from a test.
QUERY_TOOLS = _QUERY_TOOLS


def summarise_pairs(
    pairs: list[dict[str, Any]],
) -> dict[tuple[str, str], dict[str, int]]:
    """Fold pairs into one row per ``(first_tool, second_tool)`` for storage.

    Kept pure and separate from the SQL so the one thing that can quietly go wrong here
    — collapsing an unknown overlap verdict into ``False`` — is under a test rather than
    inside a query. The three verdict counters always sum to ``followups``.
    """
    summary: dict[tuple[str, str], dict[str, int]] = {}
    for pair in pairs:
        key = (str(pair["first_tool"]), str(pair["second_tool"]))
        cell = summary.setdefault(
            key,
            {
                "followups": 0,
                "disjoint_true": 0,
                "disjoint_false": 0,
                "disjoint_unknown": 0,
            },
        )
        cell["followups"] += 1
        disjoint = pair.get("disjoint")
        if disjoint is None:
            cell["disjoint_unknown"] += 1
        elif disjoint:
            cell["disjoint_true"] += 1
        else:
            cell["disjoint_false"] += 1
    return summary


def entries_from_fingerprint(fingerprint: Mapping[str, Any] | None) -> int | None:
    """How many entries the answer had, as far as its result fingerprint knows.

    ``None`` means unknown, and every path that cannot answer returns it rather than
    guessing zero — guessing zero routes the call into the "the search found nothing"
    exclusion, which is how this metric spent its first two days unable to move.

    Only two keys are consulted, both generic: ``entries`` when the tool's extractor
    counts them, and the baseline ``empty`` flag otherwise (`search_code` and
    `grep_code` have no count, only the flag). Branching on the tool NAME here would be
    the hand-maintained registry the conventions forbid — and it would go stale the
    first time a tool gained a refined extractor.

    Values are strings: `result_fingerprint` keeps only shapes the PII filter can vouch
    for, so `"true"`/`"false"` rather than booleans.
    """
    if not fingerprint:
        return None
    raw_entries = fingerprint.get("entries")
    if raw_entries is not None:
        try:
            return int(str(raw_entries))
        except ValueError:
            # A count nobody can parse is not a count. Saying so beats inventing 0.
            return None
    raw_empty = fingerprint.get("empty")
    if raw_empty is None:
        return None
    # 1 is "at least one", not a measurement: the flag says content existed, and the
    # detector only ever asks whether the answer was empty.
    return 0 if str(raw_empty).lower() == "true" else 1
