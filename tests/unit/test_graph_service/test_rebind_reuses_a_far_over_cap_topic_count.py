"""A rebind pass does not recount a pattern it already knows is far too broad — for a while.

Measured 2026-09-29 on ai-council (job 8316eda9): the knowledge rebind stopped at its 100 s budget
having covered 184 of 1 949 entries, and 64 of those 96 seconds went to 24 entries whose 40
over-broad patterns (``.*knowledge.*`` 660 matches, ``.*mcp.*`` 360, ``.*entity.*`` 417) were
counted to the end and then dropped by the precision guard (cap 30). A count of 660 decides the
same thing on every pass; paying for it on every pass is what kept the frontier short.

So a stored ``topic_word`` verdict is reused WITHOUT a query when it is far over the cap
(``TOPIC_WORD_REUSE_MARGIN`` × the cap) and was counted recently (``TOPIC_WORD_RECOUNT_AFTER``).
Its ``counted_at`` is carried forward, not refreshed — otherwise the pattern would never be
counted again. Everything else is counted as before.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from graph_service.domain.knowledge import linking as knowledge_linking
from graph_service.domain.pattern_bindings import (
    BOUND,
    MAX_PATTERN_MATCHES,
    TOPIC_WORD,
    TOPIC_WORD_RECOUNT_AFTER,
    TOPIC_WORD_REUSE_MARGIN,
    PatternBinding,
    parse_bindings,
    reusable_topic_counts,
    serialise_bindings,
)
from graph_service.domain.pattern_matching import normalize_pattern_for_match

NOW = datetime(2026, 9, 29, 12, 0, tzinfo=UTC)
FRESH = (NOW - timedelta(days=1)).isoformat()
STALE = (NOW - TOPIC_WORD_RECOUNT_AFTER - timedelta(hours=1)).isoformat()
FAR = TOPIC_WORD_REUSE_MARGIN * MAX_PATTERN_MATCHES


def _rx(pattern: str) -> str:
    regex = normalize_pattern_for_match(pattern)
    assert regex is not None
    return regex


class TestWhichStoredCountsMayBeReused:
    def test_a_far_over_cap_fresh_topic_word_is_reused_with_its_own_timestamp(self) -> None:
        stored = [PatternBinding(".*knowledge.*", 660, TOPIC_WORD, counted_at=FRESH)]
        assert reusable_topic_counts(stored, bound_at="", now=NOW) == {
            _rx(".*knowledge.*"): (660, FRESH),
        }

    def test_a_count_older_than_the_window_is_counted_again(self) -> None:
        stored = [PatternBinding(".*knowledge.*", 660, TOPIC_WORD, counted_at=STALE)]
        assert reusable_topic_counts(stored, bound_at="", now=NOW) == {}

    @pytest.mark.parametrize("matched", [MAX_PATTERN_MATCHES + 1, FAR - 1])
    def test_a_count_near_the_cap_is_counted_again(self, matched: int) -> None:
        """Ordinary churn can carry a count of 35 under 30 in a day; it cannot carry 660."""
        stored = [PatternBinding(".*install.*", matched, TOPIC_WORD, counted_at=FRESH)]
        assert reusable_topic_counts(stored, bound_at="", now=NOW) == {}

    def test_the_margin_itself_is_reused(self) -> None:
        stored = [PatternBinding(".*install.*", FAR, TOPIC_WORD, counted_at=FRESH)]
        assert _rx(".*install.*") in reusable_topic_counts(stored, bound_at="", now=NOW)

    def test_only_a_topic_word_is_reused(self) -> None:
        stored = [PatternBinding("formatters", 11, BOUND, counted_at=FRESH)]
        assert reusable_topic_counts(stored, bound_at="", now=NOW) == {}

    def test_a_verdict_written_before_counted_at_existed_is_dated_by_the_entrys_bound_at(
        self,
    ) -> None:
        """Before this field, every stored count was taken in the same pass that stamped
        ``bound_at`` — so for those rows ``bound_at`` IS when the count was taken."""
        legacy = parse_bindings(json.dumps(
            [{"pattern": ".*mcp.*", "matched": 360, "verdict": TOPIC_WORD}],
        ))
        assert reusable_topic_counts(legacy, bound_at=FRESH, now=NOW) == {
            _rx(".*mcp.*"): (360, FRESH),
        }
        assert reusable_topic_counts(legacy, bound_at=STALE, now=NOW) == {}
        assert reusable_topic_counts(legacy, bound_at="", now=NOW) == {}, "undated: count it"

    def test_counted_at_survives_serialisation(self) -> None:
        stored = [PatternBinding(".*knowledge.*", 660, TOPIC_WORD, counted_at=FRESH)]
        assert parse_bindings(serialise_bindings(stored))[0].counted_at == FRESH


class _Repo:
    """One entry; answers counts, records which regexes were counted and what was stored."""

    def __init__(self, patterns: list[str], stored: list[PatternBinding], bound_at: str) -> None:
        self._patterns = patterns
        self._stored = stored
        self._bound_at = bound_at
        self.counted: list[str] = []
        self.written: list[PatternBinding] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        if "RETURN k.fqn AS fqn, k.affected_patterns AS patterns" in cypher:
            return [{
                "fqn": "proj::knowledge/note/e1",
                "patterns": json.dumps(self._patterns),
                "bindings": serialise_bindings(self._stored),
                "bound_at": self._bound_at,
            }]
        if "AS cnt" in cypher:
            self.counted.extend(params["regexes"])
            broad = {".*knowledge.*": 660, ".*install.*": 45}
            counts = {_rx(p): n for p, n in broad.items()}
            return [{"idx": 0, "cnt": counts.get(params["regexes"][0], 3)}]
        if "k.pattern_bindings = $bindings" in cypher:
            self.written = parse_bindings(params["bindings"])
            return [{"ok": 1}]
        return []


@pytest.mark.asyncio
class TestThePassUsesIt:
    async def test_a_far_over_cap_count_costs_no_query_and_keeps_its_date(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(knowledge_linking, "_rebind_now", lambda: NOW)
        stored = [
            PatternBinding(".*knowledge.*", 660, TOPIC_WORD, counted_at=FRESH),
            PatternBinding(".*install.*", 45, TOPIC_WORD, counted_at=FRESH),
            PatternBinding("formatters", 3, BOUND, counted_at=FRESH),
        ]
        repo = _Repo([".*knowledge.*", ".*install.*", "formatters"], stored, bound_at=FRESH)

        result = await knowledge_linking.rebind_all_knowledge(repo, "proj")  # type: ignore[arg-type]

        assert result["entries_processed"] == 1
        assert _rx(".*knowledge.*") not in repo.counted, "660 against a cap of 30 decides nothing new"
        assert _rx(".*install.*") in repo.counted, "45 is near enough the cap to be counted again"
        assert _rx("formatters") in repo.counted, "a bound pattern is always counted"
        by_pattern = {b.pattern: b for b in repo.written}
        assert by_pattern[".*knowledge.*"].verdict == TOPIC_WORD
        assert by_pattern[".*knowledge.*"].matched == 660
        assert by_pattern[".*knowledge.*"].counted_at == FRESH, "reused: the date travels on"
        assert by_pattern[".*install.*"].counted_at == NOW.isoformat(), "recounted: dated now"

    async def test_a_stale_count_is_taken_again(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(knowledge_linking, "_rebind_now", lambda: NOW)
        stored = [PatternBinding(".*knowledge.*", 660, TOPIC_WORD, counted_at=STALE)]
        repo = _Repo([".*knowledge.*"], stored, bound_at=STALE)

        await knowledge_linking.rebind_all_knowledge(repo, "proj")  # type: ignore[arg-type]

        assert repo.counted == [_rx(".*knowledge.*")]
        assert repo.written[0].counted_at == NOW.isoformat()
