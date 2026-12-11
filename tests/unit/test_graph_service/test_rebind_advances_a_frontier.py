"""A rebind pass that runs out of budget must ADVANCE, not repeat its own prefix.

The defect this was written for, measured 2026-08-23: the counting half of a rebind cost 1.59 s
per entry, so 991 entries needed ~26 minutes against an activity budget of two. Roughly 8 % fit.
That alone would be a performance note. What made it a memory defect was the combination:

* the caller swallowed the failure as ``"(non-critical)"``, so a rebind killed at 8 % logged
  nothing at all — no warning, no partial count;
* the pass was unordered, so Neo4j returned the same entries first every time and the same 8 %
  were rebound over and over while the rest were never reached.

Consequence in the live graph: an entry written 2026-04-26 carried **no** ``pattern_bindings``
after 1 440 completed analyses, 84 % of live entries had no verdict at all, and 11 sat at zero
edges while their anchors matched live code.

**The 26 minutes are gone** — a ``CONTAINS`` prefilter against the fqn TEXT index brought the
full pass to ~26 s, four times inside the budget, so on a healthy install nothing truncates any
more. These tests stay, and are worth more than when they were written:

* the budget and the coverage figure are what would REPORT a return to 26 minutes, and the index
  they depend on comes from a hand-maintained list whose creation was silenced by a bare
  ``except`` until the same night;
* the ordering costs nothing and is correct regardless of whether truncation happens;
* the count cache is measured separately and does not depend on any of it.

So read them as "what happens when a pass is cut short", not as "a pass cannot finish".
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from graph_service.domain import pattern_bindings, pattern_matching, rebind_budget
from graph_service.domain.knowledge import counting as knowledge_counting
from graph_service.domain.knowledge import linking as knowledge_linking
from graph_service.domain.knowledge import queries as knowledge_queries


class _Repo:
    """Records queries and answers the listing; every link call costs simulated time."""

    def __init__(self, entries: list[str], *, seconds_per_entry: float = 0.0) -> None:
        self._entries = entries
        self._seconds = seconds_per_entry
        self.linked: list[str] = []
        self.listing_cypher = ""
        self.clock = 0.0

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        if "RETURN k.fqn AS fqn, k.affected_patterns AS patterns" in cypher:
            self.listing_cypher = cypher
            return [
                {"fqn": f, "patterns": json.dumps(["Anchor"])} for f in self._entries
            ]
        if "DOCUMENTS" in cypher or "MERGE" in cypher or "collect(n)" in cypher:
            # The link and the release name the entry `k_fqn` — they replace its links (ADR-193).
            fqn = params.get("knowledge_fqn") or params.get("fqn") or params.get("k_fqn") or ""
            if fqn and fqn not in self.linked:
                self.linked.append(str(fqn))
                self.clock += self._seconds
            return []
        return []


@pytest.mark.asyncio
async def test_a_pass_that_runs_out_of_budget_returns_instead_of_being_killed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The caller must get an answer, not a corpse.

    Being killed is what hid the defect: the orchestrator's ``except Exception`` turns a killed
    activity into one swallowed warning about something else entirely.
    """
    repo = _Repo([f"e{i}" for i in range(50)], seconds_per_entry=10.0)
    monkeypatch.setattr(knowledge_linking, "REBIND_BUDGET_S", 100.0)
    monkeypatch.setattr(knowledge_linking.time, "monotonic", lambda: repo.clock)

    result = await knowledge_linking.rebind_all_knowledge(repo, "proj")  # type: ignore[arg-type]

    assert result["entries_available"] == 50
    assert 0 < result["entries_processed"] < 50, "must stop early, and must have done work"


@pytest.mark.asyncio
async def test_the_result_states_its_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    """``entries_processed`` alone reads like success at any size.

    "Rebound 75 entries" is indistinguishable from a finished pass until you also know there
    were 991 — which is precisely the sentence nobody had.
    """
    repo = _Repo([f"e{i}" for i in range(20)], seconds_per_entry=10.0)
    monkeypatch.setattr(knowledge_linking, "REBIND_BUDGET_S", 50.0)
    monkeypatch.setattr(knowledge_linking.time, "monotonic", lambda: repo.clock)

    result = await knowledge_linking.rebind_all_knowledge(repo, "proj")  # type: ignore[arg-type]

    assert "entries_available" in result, "a count without its denominator states nothing"
    assert result["entries_available"] == 20


@pytest.mark.asyncio
async def test_a_pass_within_budget_still_covers_everything(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The bound must not become a cap on small projects."""
    repo = _Repo([f"e{i}" for i in range(5)], seconds_per_entry=1.0)
    monkeypatch.setattr(knowledge_linking, "REBIND_BUDGET_S", 100.0)
    monkeypatch.setattr(knowledge_linking.time, "monotonic", lambda: repo.clock)

    result = await knowledge_linking.rebind_all_knowledge(repo, "proj")  # type: ignore[arg-type]

    assert result["entries_processed"] == result["entries_available"] == 5


@pytest.mark.asyncio
async def test_the_listing_is_ordered_so_the_unbound_go_first() -> None:
    """Without an ordering the same prefix is rebound forever and the tail is never reached.

    Asserted on the query the domain actually sends rather than on a fake's return value: a fake
    hands back whatever order it was given, so it cannot tell an ordered pass from an unordered
    one. What decides the frontier is what the STORE is asked for.
    """
    repo = _Repo(["a", "b"])

    await knowledge_linking.rebind_all_knowledge(repo, "proj")  # type: ignore[arg-type]

    cypher = repo.listing_cypher
    assert "ORDER BY" in cypher, "an unordered pass repeats itself forever"
    assert pattern_bindings.PATTERN_BINDINGS in cypher.split("ORDER BY", 1)[1], (
        "entries never evaluated must sort first"
    )
    assert "bound_at" in cypher.split("ORDER BY", 1)[1], (
        "among evaluated entries, least-recently-bound first"
    )


def test_the_domain_budget_stays_under_the_activity_budget() -> None:
    """The relationship, not either number — raising one must not silently invert it.

    If the domain function's budget ever reaches the activity's, the function is killed again and
    the coverage line disappears again. The whole fix is that the function returns FIRST.
    """
    from orchestrator_service.workflows.analyze_project import REBIND_ACTIVITY_BUDGET

    assert REBIND_ACTIVITY_BUDGET.total_seconds() > rebind_budget.REBIND_BUDGET_S, (
        "the domain pass must finish before its caller gives up on it"
    )


def test_the_stamp_the_ordering_depends_on_is_actually_written() -> None:
    """An ordering keyed on a property nobody writes is an ordering by nothing.

    Derived from the write path rather than restated: the frontier only advances if each linked
    entry records WHEN it was linked.
    """
    assert "bound_at" in knowledge_linking._STORE_BINDINGS_CYPHER


# ---------------------------------------------------------------------------
# A count is a property of the pattern and the graph, never of the entry carrying it.
#
# Measured 2026-08-23: 991 entries carry 6 395 pattern occurrences over 3 456 distinct
# patterns — 1.85 duplicates each — and counting is ~91 % of a rebind's cost (0d, by timing one
# pattern at 217 ms and multiplying; independently agreeing with the 26 minutes measured with a
# stopwatch). Asking twice for the same answer therefore throws away nearly half the pass.
# ---------------------------------------------------------------------------


class _CountingRepo(_Repo):
    """Counts how many times the guard's count query is issued, and with which regexes."""

    def __init__(self, entries: list[str], patterns: dict[str, list[str]]) -> None:
        super().__init__(entries)
        self._patterns = patterns
        self.count_calls = 0
        self.regexes_asked: list[str] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        if "RETURN k.fqn AS fqn, k.affected_patterns AS patterns" in cypher:
            self.listing_cypher = cypher
            return [
                {"fqn": f, "patterns": json.dumps(self._patterns[f])} for f in self._entries
            ]
        if "AS idx" in cypher and "AS cnt" in cypher:
            self.count_calls += 1
            regexes = list(params.get("regexes") or [])
            self.regexes_asked.extend(regexes)
            return [{"idx": i, "cnt": 1} for i in range(len(regexes))]
        return await super().query(cypher, **params)


@pytest.mark.asyncio
async def test_a_pattern_shared_by_two_entries_is_counted_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The expensive half of the pass must not repeat itself.

    Asserted on what the STORE was asked for rather than on wall-clock: timing is flaky and
    says nothing about why. If the same regex is sent twice, the cache is not working, however
    fast the test happens to run.
    """
    repo = _CountingRepo(
        ["a", "b"],
        {"a": ["Shared", "OnlyA"], "b": ["Shared", "OnlyB"]},
    )
    monkeypatch.setattr(knowledge_linking, "REBIND_BUDGET_S", 1000.0)
    monkeypatch.setattr(knowledge_linking.time, "monotonic", lambda: repo.clock)

    await knowledge_linking.rebind_all_knowledge(repo, "proj")  # type: ignore[arg-type]

    shared = [rx for rx in repo.regexes_asked if "Shared" in rx]
    assert len(shared) == 1, f"the shared pattern was counted {len(shared)} times"
    assert len(repo.regexes_asked) == 3, "three distinct patterns, three counts"


@pytest.mark.asyncio
async def test_every_entry_still_gets_a_count_for_every_pattern(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deduplicating the QUESTION must not deduplicate the ANSWER.

    The failure this guards against is silent and severe: a cached pattern skipped on the
    second entry would leave that entry's verdict short a pattern, and a missing verdict is
    exactly what makes the incremental linker bind unguarded.
    """
    repo = _CountingRepo(
        ["a", "b"],
        {"a": ["Shared"], "b": ["Shared"]},
    )
    monkeypatch.setattr(knowledge_linking, "REBIND_BUDGET_S", 1000.0)
    monkeypatch.setattr(knowledge_linking.time, "monotonic", lambda: repo.clock)

    result = await knowledge_linking.rebind_all_knowledge(repo, "proj")  # type: ignore[arg-type]

    assert result["entries_processed"] == 2, "both entries must be decided, not just the first"
    assert repo.count_calls == 1, "and the second must be decided from the cache"


@pytest.mark.asyncio
async def test_the_cache_does_not_leak_between_passes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Between passes the graph has moved, and a stale count is worse than a slow one.

    The precision guard's whole job is to know how broad a pattern is RIGHT NOW; handing it
    yesterday's number would refuse a pattern that has since narrowed, or admit one that has
    since flooded.
    """
    monkeypatch.setattr(knowledge_linking, "REBIND_BUDGET_S", 1000.0)

    first = _CountingRepo(["a"], {"a": ["Shared"]})
    monkeypatch.setattr(knowledge_linking.time, "monotonic", lambda: first.clock)
    await knowledge_linking.rebind_all_knowledge(first, "proj")  # type: ignore[arg-type]

    second = _CountingRepo(["a"], {"a": ["Shared"]})
    monkeypatch.setattr(knowledge_linking.time, "monotonic", lambda: second.clock)
    await knowledge_linking.rebind_all_knowledge(second, "proj")  # type: ignore[arg-type]

    assert second.count_calls == 1, "a new pass must ask the graph again"


# ---------------------------------------------------------------------------
# "Not reached" and "nothing to reach" are different outcomes and must stay apart.
#
# Measured on a real rebind run 2026-08-23 (0d, isolated copy of the graph): a completely
# successful pass — 967 entries, 967 verdicts, 13 753 edges, 31.6 s — logged
#
#     WARNING  Knowledge rebind covered 967 of 994 entries — the remaining 27 keep the
#              bindings they already had. … the next run advances the frontier.
#
# Both halves wrong. The 27 are entries whose ``affected_patterns`` is empty: not a coverage
# gap, and no future pass will ever "advance" to them, because there is nothing to bind.
#
# The obvious fix — drop them from the denominator and go quiet — is the defect this whole
# investigation is about, introduced by a noise cleanup: all 27 hold zero :DOCUMENTS edges,
# and three are ``decision`` and two ``procedure``, the types written to be delivered. They
# reach no hook. A tidier log would make that permanently invisible.
# ---------------------------------------------------------------------------


class _MixedRepo(_Repo):
    """Some entries have patterns, some carry an empty list."""

    def __init__(self, with_patterns: list[str], anchorless: list[str]) -> None:
        super().__init__(with_patterns + anchorless)
        self._anchorless = set(anchorless)

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        if "RETURN k.fqn AS fqn, k.affected_patterns AS patterns" in cypher:
            self.listing_cypher = cypher
            return [
                {
                    "fqn": f,
                    "patterns": json.dumps([] if f in self._anchorless else ["Anchor"]),
                }
                for f in self._entries
            ]
        return await super().query(cypher, **params)


@pytest.mark.asyncio
async def test_coverage_counts_only_what_could_be_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A finished pass must report itself finished, not "967 of 994"."""
    repo = _MixedRepo(["a", "b", "c"], ["x", "y"])
    monkeypatch.setattr(knowledge_linking, "REBIND_BUDGET_S", 1000.0)
    monkeypatch.setattr(knowledge_linking.time, "monotonic", lambda: repo.clock)

    result = await knowledge_linking.rebind_all_knowledge(repo, "proj")  # type: ignore[arg-type]

    assert result["entries_processed"] == 3
    assert result["entries_available"] == 3, (
        "entries with nothing to bind are not a coverage gap — counting them as one makes "
        "every successful pass look partial"
    )


@pytest.mark.asyncio
async def test_entries_with_no_anchors_are_still_reported(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Removed from the denominator, NOT from the output.

    This is the half a noise cleanup would delete. Without it the log gets tidier and the
    entries stay undeliverable, which is the exact trade this codebase has already made three
    times tonight.
    """
    repo = _MixedRepo(["a"], ["x", "y", "z"])
    monkeypatch.setattr(knowledge_linking, "REBIND_BUDGET_S", 1000.0)
    monkeypatch.setattr(knowledge_linking.time, "monotonic", lambda: repo.clock)

    with caplog.at_level("INFO"):
        await knowledge_linking.rebind_all_knowledge(repo, "proj")  # type: ignore[arg-type]

    said = " ".join(r.getMessage() for r in caplog.records)
    assert "3" in said and "affected_patterns" in said, (
        f"entries with no anchors were not named; log said: {said!r}"
    )


@pytest.mark.asyncio
async def test_a_healthy_pass_does_not_warn(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A warning on the healthy path is the background everything else has to be read against.

    Once a successful run warns every time, the one run that should have warned says nothing
    new — which is how a rebind reaching 8 % of the base went unnoticed for 1 440 analyses.
    """
    repo = _MixedRepo(["a", "b"], ["x"])
    monkeypatch.setattr(knowledge_linking, "REBIND_BUDGET_S", 1000.0)
    monkeypatch.setattr(knowledge_linking.time, "monotonic", lambda: repo.clock)

    with caplog.at_level("WARNING"):
        await knowledge_linking.rebind_all_knowledge(repo, "proj")  # type: ignore[arg-type]

    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert not warnings, f"a complete pass warned: {warnings}"


# ---------------------------------------------------------------------------
# The budget is checked BETWEEN entries — and one entry can outlast what is left of it.
#
# Production, 2026-09-20 … 22 (Prometheus `activity_timeout`, read-only): `rebind_knowledge` hit its
# two-minute `start_to_close` in every analysis of big-crm and odoo/northwind, although the pass
# stops itself at `REBIND_BUDGET_S`. Measured on big-crm the same night: one pattern count costs
# ~0.45 s (the planner seeks the project's 176 712 entities instead of the fqn TEXT index), so an
# entry started at 99 s with forty uncounted patterns ends at ~117 s, and its link at ~120 s. The
# activity is killed, the "(non-critical)" swallow eats it, and the coverage line never prints.
#
# Counting is ~91 % of an entry's cost and touches nothing, so it is done FIRST, one pattern at a
# time and against the deadline — before the entry's edges are deleted. An entry whose counts do
# not fit is not started, and the pass returns with its coverage.
# ---------------------------------------------------------------------------


class _TimedCountRepo:
    """Every pattern counted costs simulated time; records which entries had their edges touched."""

    def __init__(self, entries: dict[str, list[str]], *, seconds_per_pattern: float) -> None:
        self._entries = entries
        self._seconds = seconds_per_pattern
        self.clock = 0.0
        self.touched: list[str] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        if "RETURN k.fqn AS fqn, k.affected_patterns AS patterns" in cypher:
            return [
                {"fqn": fqn, "patterns": json.dumps(patterns)}
                for fqn, patterns in self._entries.items()
            ]
        if cypher == knowledge_counting._COUNT_MATCHES_CYPHER:  # noqa: SLF001
            self.clock += self._seconds * len(params["regexes"])
            return [{"idx": i, "cnt": 1} for i in range(len(params["regexes"]))]
        # An entry is touched when its links are replaced — by the link statement or, with nothing
        # to link, by the release (ADR-193: the old links go inside either).
        if cypher in (
            knowledge_linking.LINK_DOCUMENTS_CYPHER, knowledge_linking.LINK_DOCUMENTS_NO_LITERAL_CYPHER,
            knowledge_queries.RELEASE_DOCUMENTS_CYPHER,
        ):
            self.touched.append(str(params["k_fqn"]))
        return []


@pytest.mark.asyncio
async def test_an_entry_whose_counts_do_not_fit_is_not_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _TimedCountRepo(
        {"small": ["Alpha"], "wide": [f"Pattern{i}" for i in range(8)]},
        seconds_per_pattern=10.0,
    )
    monkeypatch.setattr(knowledge_linking, "REBIND_BUDGET_S", 40.0)
    monkeypatch.setattr(knowledge_linking.time, "monotonic", lambda: repo.clock)

    result = await knowledge_linking.rebind_all_knowledge(repo, "proj")  # type: ignore[arg-type]

    assert repo.touched == ["small"], (
        "the wide entry's edges were deleted although its counts could not finish in the budget"
    )
    assert result["entries_processed"] == 1
    assert repo.clock <= 40.0 + 10.0, (
        f"the pass ran {repo.clock:.0f} s against a 40 s budget — past it by more than one count"
    )


@pytest.mark.asyncio
async def test_the_control_with_room_every_entry_is_linked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without it, a pass that stopped before every entry would satisfy the test above."""
    repo = _TimedCountRepo(
        {"small": ["Alpha"], "wide": [f"Pattern{i}" for i in range(8)]},
        seconds_per_pattern=10.0,
    )
    monkeypatch.setattr(knowledge_linking, "REBIND_BUDGET_S", 1000.0)
    monkeypatch.setattr(knowledge_linking.time, "monotonic", lambda: repo.clock)

    result = await knowledge_linking.rebind_all_knowledge(repo, "proj")  # type: ignore[arg-type]

    assert repo.touched == ["small", "wide"]
    assert result["entries_processed"] == 2


# ---------------------------------------------------------------------------
# An entry whose count never ends must not hold the frontier.
#
# Measured on big-crm, 2026-09-23 (read-only): `code-review-rules` carried `[".*"]` and had
# never been decided, so it sorted FIRST. Its count ran past five minutes (all 176 712 entities
# match, and the container collapse is quadratic in them); the activity was killed at two; the
# entry was never stamped; the next pass began with it again. Zero entries rebound, every pass.
#
# Two outcomes of a cut count, and they must stay apart. The PATTERN's own bound ran out: that is a
# fact about the pattern, recorded `unknown`, and the entry is decided and stamped. The PASS ran
# out: that says nothing about the pattern, so nothing is recorded and the entry is not started.
# ---------------------------------------------------------------------------


class _PoisonRepo:
    """The count of `.*` never returns; every other count answers at once."""

    POISON = pattern_matching.normalize_pattern_for_match(".*")  # noqa: SLF001

    def __init__(self, entries: dict[str, list[str]]) -> None:
        self._entries = entries
        self.touched: list[str] = []
        self.stored: dict[str, list[dict[str, Any]]] = {}

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        if "RETURN k.fqn AS fqn, k.affected_patterns AS patterns" in cypher:
            return [
                {"fqn": fqn, "patterns": json.dumps(patterns)}
                for fqn, patterns in self._entries.items()
            ]
        if cypher in (knowledge_counting._COUNT_MATCHES_CYPHER, knowledge_counting._COUNT_MATCHES_NO_LITERAL_CYPHER):  # noqa: SLF001
            regexes = list(params["regexes"])
            if self.POISON in regexes:
                await asyncio.Event().wait()
            return [{"idx": i, "cnt": 1} for i in range(len(regexes))]
        # An entry is touched when its links are replaced — by the link statement or, with nothing
        # to link, by the release (ADR-193: the old links go inside either).
        if cypher in (
            knowledge_linking.LINK_DOCUMENTS_CYPHER, knowledge_linking.LINK_DOCUMENTS_NO_LITERAL_CYPHER,
            knowledge_queries.RELEASE_DOCUMENTS_CYPHER,
        ):
            self.touched.append(str(params["k_fqn"]))
        if cypher == knowledge_linking._STORE_BINDINGS_CYPHER:  # noqa: SLF001
            self.stored[str(params["fqn"])] = json.loads(str(params["bindings"]))
        return []


@pytest.mark.asyncio
async def test_an_entry_whose_count_never_ends_does_not_hold_the_frontier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _PoisonRepo({"poison": [".*"], "a": ["Alpha"], "b": ["Beta"]})
    monkeypatch.setattr(knowledge_counting, "PATTERN_COUNT_BUDGET_S", 0.05)

    result = await asyncio.wait_for(
        knowledge_linking.rebind_all_knowledge(repo, "proj"),  # type: ignore[arg-type]
        timeout=5,
    )

    assert result["entries_processed"] == 3, "the entries behind the poison must be reached"
    assert [(b["pattern"], b["verdict"]) for b in repo.stored["poison"]] == [(".*", "unknown")], (
        "the poison is decided — unknown, not no_match — and stamped, so the next pass does not "
        "begin with it again"
    )
    assert set(repo.stored) == {"poison", "a", "b"}


@pytest.mark.asyncio
async def test_the_pass_running_out_mid_count_decides_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control for the test above: here the PASS is what ran out, which says nothing about
    the pattern — so no verdict, no stamp, and the entry's edges untouched."""
    repo = _PoisonRepo({"poison": [".*"], "a": ["Alpha"]})
    monkeypatch.setattr(knowledge_linking, "REBIND_BUDGET_S", 0.05)

    result = await asyncio.wait_for(
        knowledge_linking.rebind_all_knowledge(repo, "proj"),  # type: ignore[arg-type]
        timeout=5,
    )

    assert result["entries_processed"] == 0
    assert repo.stored == {}, "a verdict recorded here would claim the pattern cannot be counted"
    assert repo.touched == []
