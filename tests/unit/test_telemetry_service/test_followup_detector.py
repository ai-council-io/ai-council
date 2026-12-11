"""Follow-up search detector (AM-4.1).

A follow-up is the agent searching AGAIN, differently, shortly after — the clearest
available evidence that the first answer did not serve. It is a quality signal about
retrieval, so the whole value lies in the three things it must NOT count:

* **A retry.** The same query twice is the transport or the agent being careful, not
  the answer failing. Same `args_hash` → not a follow-up.
* **An empty first result.** That is the search failing to find anything, which is a
  finding about the index or the query, not about a reader who was handed something
  unhelpful. Counting it would blame the reader for a miss.
* **A query that did not come from an agent.** A human clicking around a UI is not a
  failed retrieval — and never reaches this detector: a person's search goes through the
  REST gateway, and `mcp_tool_call` holds MCP tool calls only. So every client that calls a
  tool is an agent, whatever name it gives (since 2026-11-17 the row carries the client's own
  `clientInfo`, `codex-mcp-client` for Codex, and nothing when a client names itself nowhere).

Without those three, the metric measures activity and calls it dissatisfaction —
which is worse than having no metric, because it would look like one.

## What overlap can and cannot be computed from

Two searches are a stronger signal when their results are DISJOINT: the agent went
somewhere else entirely rather than refining. That is computable for knowledge tools,
because AM-2.2 records which entries were delivered (as hashed identifiers).

It is NOT computable for `search_code`: AM-2.2 deliberately records no code-entity
identifiers at all, because those embed repository paths. So a code search pair can be
classified on time, difference and non-emptiness, but never on overlap — and the
detector says so per pair rather than pretending the overlap check ran.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest
from ai_council_telemetry.storage.followup import (
    FOLLOWUP_WINDOW_SECONDS,
    QUERY_TOOLS,
    FollowupReport,
    SearchEvent,
    detect_followups,
    entries_from_fingerprint,
    summarise_pairs,
)

NOW = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)


@dataclass
class _Ev:
    """Convenience builder mirroring `SearchEvent`.

    ``entries=None`` means the call carries no result fingerprint at all — the
    overwhelmingly common case in historical telemetry, and the one the detector
    must not read as "the search found nothing".
    """

    seconds: float = 0
    args_hash: str = "h-a"
    entries: int | None = 3
    delivered: list[str] = field(default_factory=list)
    session: str = "s-1"
    tool: str = "list_knowledge"
    client: str = "ai-council-mcp"

    def build(self) -> SearchEvent:
        return SearchEvent(
            session_id=self.session,
            tool_name=self.tool,
            client_name=self.client,
            started_at=NOW + timedelta(seconds=self.seconds),
            args_hash=self.args_hash,
            result_entries=self.entries,
            delivered=list(self.delivered),
        )


def _report(*events: _Ev) -> FollowupReport:
    return detect_followups([e.build() for e in events])


def _detect(*events: _Ev) -> list[dict[str, object]]:
    return _report(*events).pairs


class TestTheExclusions:
    def test_the_same_query_repeated_is_a_retry_not_a_followup(self) -> None:
        found = _detect(
            _Ev(seconds=0, args_hash="same"),
            _Ev(seconds=5, args_hash="same"),
        )
        assert found == []

    def test_an_empty_first_result_is_a_search_failure_not_a_followup(self) -> None:
        """Blaming the reader for a miss would invert what the metric means."""
        found = _detect(
            _Ev(seconds=0, args_hash="h-a", entries=0, delivered=[]),
            _Ev(seconds=5, args_hash="h-b", entries=2, delivered=["k2"]),
        )
        assert found == []

    @pytest.mark.parametrize("client", ["codex-mcp-client", "claude-code", "", "ai-council-mcp"])
    def test_every_mcp_client_is_an_agent_whatever_name_it_gives(self, client: str) -> None:
        """A list of agent names dropped every client not on it: Codex's calls and a client
        that names itself nowhere would have left the metric unseen. `ai-council-mcp` is the
        name every row stored before 2026-11-17, and those rows still count."""
        found = _detect(
            _Ev(seconds=0, args_hash="h-a", client=client, delivered=["k1"]),
            _Ev(seconds=5, args_hash="h-b", client=client, delivered=["k2"]),
        )
        assert len(found) == 1


class TestWhatCounts:
    def test_a_different_query_soon_after_a_useful_one_counts(self) -> None:
        found = _detect(
            _Ev(seconds=0, args_hash="h-a", delivered=["k1"]),
            _Ev(seconds=20, args_hash="h-b", delivered=["k2"]),
        )
        assert len(found) == 1
        assert found[0]["disjoint"] is True

    def test_a_pair_outside_the_window_does_not_count(self) -> None:
        found = _detect(
            _Ev(seconds=0, args_hash="h-a"),
            _Ev(seconds=FOLLOWUP_WINDOW_SECONDS + 30, args_hash="h-b"),
        )
        assert found == []

    def test_pairs_are_within_one_session_only(self) -> None:
        """Two agents working at once are not one agent struggling."""
        found = _detect(
            _Ev(seconds=0, args_hash="h-a", session="s-1"),
            _Ev(seconds=5, args_hash="h-b", session="s-2"),
        )
        assert found == []

    def test_overlapping_results_are_reported_as_a_refinement(self) -> None:
        """Sharing a result means the agent narrowed, rather than going elsewhere."""
        found = _detect(
            _Ev(seconds=0, args_hash="h-a", delivered=["k1", "k2"]),
            _Ev(seconds=10, args_hash="h-b", delivered=["k2", "k3"]),
        )
        assert len(found) == 1
        assert found[0]["disjoint"] is False

    def test_a_chain_of_three_reports_two_pairs(self) -> None:
        found = _detect(
            _Ev(seconds=0, args_hash="h-a", delivered=["k1"]),
            _Ev(seconds=10, args_hash="h-b", delivered=["k2"]),
            _Ev(seconds=20, args_hash="h-c", delivered=["k3"]),
        )
        assert len(found) == 2


class TestOverlapIsHonestAboutWhatItKnows:
    def test_a_code_search_pair_reports_overlap_as_unknown(self) -> None:
        """AM-2.2 records no code-entity identifiers, so overlap cannot be computed.

        Reporting `False` here would be a fabricated measurement: "the results did not
        overlap" would be indistinguishable from "we have no idea whether they did".
        """
        found = _detect(
            _Ev(seconds=0, args_hash="h-a", tool="search_code", delivered=[]),
            _Ev(seconds=10, args_hash="h-b", tool="search_code", delivered=[]),
        )
        assert len(found) == 1
        assert found[0]["disjoint"] is None, (
            "overlap was asserted for a tool that records no identifiers"
        )

    def test_a_knowledge_pair_with_deliveries_reports_a_real_verdict(self) -> None:
        found = _detect(
            _Ev(seconds=0, args_hash="h-a", delivered=["k1"]),
            _Ev(seconds=10, args_hash="h-b", delivered=["k1"]),
        )
        assert found[0]["disjoint"] is False


class TestTheShapeOfTheResult:
    def test_each_pair_names_its_session_and_tools(self) -> None:
        found = _detect(
            _Ev(seconds=0, args_hash="h-a", tool="list_knowledge", delivered=["k1"]),
            _Ev(seconds=10, args_hash="h-b", tool="search_code", delivered=[]),
        )
        pair = found[0]
        assert pair["session_id"] == "s-1"
        assert pair["first_tool"] == "list_knowledge"
        assert pair["second_tool"] == "search_code"
        assert pair["gap_seconds"] == 10

    def test_no_query_text_or_identifier_leaks_into_the_metric(self) -> None:
        """It is a metric, not a transcript: nothing here may carry content."""
        found = _detect(
            _Ev(seconds=0, args_hash="h-a", delivered=["p::knowledge/note/habc"]),
            _Ev(seconds=10, args_hash="h-b", delivered=["p::knowledge/note/hdef"]),
        )
        blob = repr(found)
        assert "habc" not in blob
        assert "hdef" not in blob
        assert "h-a" not in blob, "the args hash identifies a query and is not needed"


class TestAFetchIsNotASearch:
    """Found by computing the metric on live data, not by a unit test (AM-4.1).

    Including `get_knowledge` made 178 of 187 detected pairs
    `get_knowledge -> get_knowledge` — an agent reading several entries it had already
    chosen, which is sequential reading rather than dissatisfaction. A fetch by
    identifier cannot "fail to find": the caller already knew what it wanted.
    """

    def test_two_fetches_in_a_row_are_not_a_followup(self) -> None:
        found = _detect(
            _Ev(seconds=0, args_hash="h-a", tool="get_knowledge", delivered=["k1"]),
            _Ev(seconds=10, args_hash="h-b", tool="get_knowledge", delivered=["k2"]),
        )
        assert found == []

    def test_a_search_followed_by_a_fetch_is_not_a_followup(self) -> None:
        """Reading what the search just offered is the system working."""
        found = _detect(
            _Ev(seconds=0, args_hash="h-a", tool="list_knowledge", delivered=["k1"]),
            _Ev(seconds=10, args_hash="h-b", tool="get_knowledge", delivered=["k1"]),
        )
        assert found == []

    def test_two_real_searches_still_count(self) -> None:
        found = _detect(
            _Ev(seconds=0, args_hash="h-a", tool="list_knowledge", delivered=["k1"]),
            _Ev(seconds=10, args_hash="h-b", tool="search_code", delivered=[]),
        )
        assert len(found) == 1

    def test_the_query_tool_set_is_inspectable_and_excludes_fetches(self) -> None:
        assert "get_knowledge" not in QUERY_TOOLS
        assert "search_code" in QUERY_TOOLS


class TestReadingEmptinessOutOfAFingerprint:
    """`result_fingerprint` is sanitised JSONB of STRINGS, never booleans (AM-2.1).

    Two generic keys answer the question, and neither is per-tool: `entries` when the
    extractor counts them, `empty` from the universal baseline otherwise. Reading a tool
    name here would be the hand-maintained registry the conventions forbid.
    """

    def test_no_fingerprint_at_all_is_unknown(self) -> None:
        assert entries_from_fingerprint(None) is None

    def test_an_explicit_entry_count_wins(self) -> None:
        assert entries_from_fingerprint({"entries": "7", "empty": "false"}) == 7
        assert entries_from_fingerprint({"entries": "0", "empty": "false"}) == 0

    def test_the_baseline_empty_flag_answers_when_there_is_no_count(self) -> None:
        """`search_code` and `grep_code` never report `entries` — only `empty`."""
        assert entries_from_fingerprint({"empty": "true", "chars": "0"}) == 0
        assert entries_from_fingerprint({"empty": "false", "chars": "812"}) == 1

    def test_a_fingerprint_that_answers_neither_is_unknown_not_empty(self) -> None:
        """The AF-10 shape: an extractor that replaced the baseline instead of refining.

        Guessing "empty" here would silently exclude every one of that tool's searches
        through the empty-result rule — the exact failure the tri-state exists to stop.
        """
        assert entries_from_fingerprint({"chars": "40", "corrected": "true"}) is None

    def test_a_malformed_count_is_unknown_rather_than_zero(self) -> None:
        assert entries_from_fingerprint({"entries": "lots"}) is None


class TestSummarisingPairsForStorage:
    """The daily aggregate keeps the matrix, and keeps `disjoint` a tri-state."""

    def test_pairs_are_grouped_by_the_tool_pair(self) -> None:
        summary = summarise_pairs([
            {"first_tool": "list_knowledge", "second_tool": "list_knowledge",
             "disjoint": True},
            {"first_tool": "list_knowledge", "second_tool": "list_knowledge",
             "disjoint": False},
            {"first_tool": "search_code", "second_tool": "grep_code",
             "disjoint": None},
        ])
        assert summary[("list_knowledge", "list_knowledge")] == {
            "followups": 2,
            "disjoint_true": 1,
            "disjoint_false": 1,
            "disjoint_unknown": 0,
        }
        assert summary[("search_code", "grep_code")] == {
            "followups": 1,
            "disjoint_true": 0,
            "disjoint_false": 0,
            "disjoint_unknown": 1,
        }

    def test_unknown_overlap_is_not_folded_into_false(self) -> None:
        """Folding them would report a measurement nobody made."""
        summary = summarise_pairs([
            {"first_tool": "search_code", "second_tool": "search_code",
             "disjoint": None},
        ])
        cell = summary[("search_code", "search_code")]
        assert cell["disjoint_false"] == 0
        assert cell["disjoint_unknown"] == 1

    def test_the_three_verdicts_always_add_up_to_the_pair_count(self) -> None:
        summary = summarise_pairs([
            {"first_tool": "a", "second_tool": "b", "disjoint": v}
            for v in (True, False, None, True)
        ])
        cell = summary[("a", "b")]
        assert (
            cell["disjoint_true"] + cell["disjoint_false"] + cell["disjoint_unknown"]
            == cell["followups"]
        )


class TestEmptinessIsATriState:
    """"Not measured" is not "found nothing" — the same rule `disjoint` already obeys.

    Measured on the live corpus (2026-08-15): of 2485 candidate pairs, 2127 had a first
    call with no `result_fingerprint` at all, because fingerprints only exist for calls
    made after the extractor shipped. Reading absence as emptiness discarded 86% of the
    corpus through the "the search failed, not the reader" exclusion, and the metric
    reported ~0% — a number that could not grow no matter how bad retrieval got.
    """

    def test_an_unmeasured_first_result_is_not_read_as_an_empty_one(self) -> None:
        report = _report(
            _Ev(seconds=0, args_hash="h-a", entries=None, delivered=[]),
            _Ev(seconds=10, args_hash="h-b", entries=None, delivered=[]),
        )
        assert report.pairs == [], "an unjudgeable pair must not be counted"
        assert report.unmeasurable == 2, "...nor silently vanish"
        assert report.eligible == 0

    def test_a_measured_empty_first_result_is_an_exclusion_not_a_coverage_gap(
        self,
    ) -> None:
        """The control case: this one IS known, and known to be empty."""
        report = _report(
            _Ev(seconds=0, args_hash="h-a", entries=0, delivered=[]),
            _Ev(seconds=10, args_hash="h-b", entries=2, delivered=["k2"]),
        )
        assert report.pairs == []
        assert report.unmeasurable == 0, (
            "a measured empty result is a decision, not an absence of evidence"
        )

    def test_a_measured_non_empty_first_result_still_counts(self) -> None:
        """The other control case: the tri-state did not break the ordinary path."""
        report = _report(
            _Ev(seconds=0, args_hash="h-a", entries=3, delivered=["k1"]),
            _Ev(seconds=10, args_hash="h-b", entries=3, delivered=["k2"]),
        )
        assert len(report.pairs) == 1
        assert report.eligible == 2
        assert report.unmeasurable == 0

    def test_a_delivery_proves_non_emptiness_without_a_fingerprint(self) -> None:
        """Entries delivered IS the evidence; the count is a second way to say it."""
        report = _report(
            _Ev(seconds=0, args_hash="h-a", entries=None, delivered=["k1"]),
            _Ev(seconds=10, args_hash="h-b", entries=None, delivered=["k2"]),
        )
        assert len(report.pairs) == 1
        assert report.unmeasurable == 0


class TestTheDenominatorTravelsWithTheNumerator:
    """A rate whose denominator is computed elsewhere is a rate that will drift.

    AM-7.2's lesson verbatim: dividing by `call_count` rather than `measured_count`
    reported 90% of the history as healthy answers.
    """

    def test_eligible_counts_searches_that_could_have_been_followed_up(self) -> None:
        report = _report(
            _Ev(seconds=0, args_hash="h-a", delivered=["k1"]),
            _Ev(seconds=10, args_hash="h-b", delivered=["k2"]),
            _Ev(seconds=900, args_hash="h-c", delivered=["k3"]),
        )
        assert report.eligible == 3, (
            "a search nobody followed up is the good outcome and belongs in the "
            "denominator; leaving it out would pin the rate at 100%"
        )
        assert len(report.pairs) == 1

    def test_the_denominator_excludes_what_the_numerator_excludes(self) -> None:
        report = _report(
            _Ev(seconds=0, tool="get_knowledge", delivered=["k1"]),
            _Ev(seconds=20, args_hash="h-c", entries=0),
        )
        assert report.eligible == 0, (
            "a fetch and an empty result are not eligible searches"
        )

    def test_a_context_event_can_close_a_pair_without_joining_the_denominator(
        self,
    ) -> None:
        """The day rollup reads a 180s tail past midnight so a pair is not cut in half.

        Those tail events belong to the NEXT day. They must be able to complete a pair
        that opened before midnight, and must not be counted twice — once as tomorrow's
        search and once as today's.
        """
        report = detect_followups(
            [
                _Ev(seconds=0, args_hash="h-a", delivered=["k1"]).build(),
                _Ev(seconds=60, args_hash="h-b", delivered=["k2"]).build(),
            ],
            counts_until=NOW + timedelta(seconds=30),
        )
        assert len(report.pairs) == 1, "the pair opened inside the window and stands"
        assert report.eligible == 1, "only the first search is this window's search"

    def test_an_event_outside_the_window_never_opens_a_pair(self) -> None:
        report = detect_followups(
            [
                _Ev(seconds=0, args_hash="h-a", delivered=["k1"]).build(),
                _Ev(seconds=60, args_hash="h-b", delivered=["k2"]).build(),
            ],
            counts_from=NOW + timedelta(seconds=30),
        )
        assert report.pairs == [], (
            "attributing this pair here would double-count it against the day that "
            "owns its first search"
        )
        assert report.eligible == 1

    def test_the_breakdown_is_per_tool_so_a_panel_can_attribute_the_rate(self) -> None:
        report = _report(
            _Ev(seconds=0, tool="list_knowledge", delivered=["k1"]),
            _Ev(seconds=10, tool="search_code", entries=2),
            _Ev(seconds=20, tool="search_code", entries=None),
        )
        assert report.eligible_by_tool == {"list_knowledge": 1, "search_code": 1}
        assert report.unmeasurable_by_tool == {"search_code": 1}

    def test_the_three_buckets_partition_every_search(self) -> None:
        """Totality is what lets the rollup read "no rows" as "no searches".

        While `empty` fell through the gaps, a day whose searches were ALL empty stored
        nothing, so the rollup could not tell it apart from a day it had never computed
        and recomputed it on every run, forever.
        """
        report = _report(
            _Ev(seconds=0, tool="list_knowledge", delivered=["k1"]),
            _Ev(seconds=10, tool="search_code", entries=0),
            _Ev(seconds=20, tool="grep_code", entries=None),
            _Ev(seconds=30, tool="get_knowledge", delivered=["k9"]),
        )
        assert (report.eligible, report.empty, report.unmeasurable) == (1, 1, 1)
        assert report.searches == 3, (
            "a fetch is not a search and belongs to no bucket"
        )

    def test_a_day_of_nothing_but_empty_searches_still_reports_them(self) -> None:
        report = _report(
            _Ev(seconds=0, tool="search_code", entries=0),
            _Ev(seconds=10, tool="search_code", entries=0),
        )
        assert report.empty_by_tool == {"search_code": 2}
        assert report.searches == 2
