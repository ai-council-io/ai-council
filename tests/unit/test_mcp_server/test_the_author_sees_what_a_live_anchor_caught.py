"""The write receipt names the entities a multi-entity anchor reached.

The producing half — the Cypher, the linker and the three write responses — is pinned by
`tests/unit/test_graph_service/test_a_live_anchor_shows_the_author_what_it_caught.py`,
whose docstring carries the measurement this whole mechanism rests on. This file is the
LAST hop: a field that reaches the tool and is never printed is a field that did not
arrive, and this road has eaten four of them.

## The three rules, and each is a decision rather than a taste

1. **Fan 1 stays silent.** A pattern that reached exactly one entity is as addressed as a
   pattern can be, and on the live graph that is 2 892 of 4 645 bindings. Printing them
   would make this a report that fires on every write, which is the thing
   `fmt_dead_anchors` is careful not to be.
2. **A dead anchor is not named here.** It has its own block with its own repair, and
   saying it twice in two vocabularies makes the reader compare them.
3. **The count is what was BOUND, not what was matched.** They differ: the precision
   guard collapses a container and its members, so a pattern can match 30 and bind 4.
   The author is deciding about edges, so the receipt counts edges.
"""

from __future__ import annotations

from mcp_server.tools.formatters import fmt_bound_anchors

#: A real project prefix — the display cleaner strips a UUID, not a placeholder, so a
#: fixture without one cannot exercise the cleaning at all.
_PID = "a1000000-0000-4000-8000-000000000001"


def _binding(pattern: str, matched: int, verdict: str = "linked") -> dict:
    return {"pattern": pattern, "matched": matched, "verdict": verdict}


class TestItNamesWhatWasCaught:
    def test_a_pattern_with_several_entities_lists_them(self) -> None:
        lines = fmt_bound_anchors({
            "pattern_bindings": [_binding("branches.py", 13)],
            "bound_examples": {
                "branches.py": [
                    f"{_PID}::file/ai-council/services/graph-service/src/graph_service/domain/branches.py",
                    f"{_PID}::file/ai-council/services/orchestrator/src/orchestrator_service/activities/sync_branches.py",
                    f"{_PID}::file/ai-council/tests/unit/test_shared/test_git_branches.py",
                ],
            },
        })

        text = "\n".join(lines)
        assert 'pattern="branches.py"' in text
        assert 'bound="3"' in text, (
            "the receipt counts the entities it can name from this write, so the number "
            "and the list cannot disagree"
        )
        # Displayed FQNs, cleaned the way every other surface cleans them.
        assert "graph_service/domain/branches.py" in text
        assert "test_git_branches.py" in text
        assert _PID not in text, "the project prefix is display noise"

    def test_one_entity_says_nothing(self) -> None:
        """62 % of live bindings. A receipt that fires on all of them is wallpaper."""
        assert fmt_bound_anchors({
            "pattern_bindings": [_binding("ai_council_shared/git_branches.py", 1)],
            "bound_examples": {
                "ai_council_shared/git_branches.py": [f"{_PID}::file/x/git_branches.py"],
            },
        }) == []

    def test_a_dead_anchor_is_left_to_its_own_report(self) -> None:
        for verdict in ("no_match", "topic_word", "invalid_pattern"):
            assert fmt_bound_anchors({
                "pattern_bindings": [_binding("task", 631, verdict)],
                "bound_examples": {},
            }) == [], f"{verdict} is reported by fmt_dead_anchors, not here"

    def test_nothing_measured_prints_nothing(self) -> None:
        """An older graph-service, or an update that re-linked nothing.

        Absence must not be rendered as a finding: `bound_examples` missing means the
        call did not measure, which is a different sentence from "your anchor caught
        nothing" — and that one already has a home.
        """
        assert fmt_bound_anchors({"pattern_bindings": [_binding("x.py", 4)]}) == []
        assert fmt_bound_anchors({}) == []

    def test_the_list_is_capped_and_says_so(self) -> None:
        """A pattern may bind up to `MAX_PATTERN_MATCHES` entities; the receipt shows a
        few. Whatever it does NOT show has to be visible as a number, or the author
        reads three examples as the whole of it — which is the exact mistake that makes a
        wide pattern look narrow."""
        lines = fmt_bound_anchors({
            "pattern_bindings": [_binding("knowledge.py", 25)],
            "bound_examples": {
                "knowledge.py": [f"{_PID}::file/svc/mod{i}/knowledge.py" for i in range(3)],
            },
        })

        text = "\n".join(lines)
        assert 'matched="25"' in text, (
            "the author is choosing about 25 entities; showing 3 without the 25 makes an "
            "over-broad pattern read as a precise one"
        )


class TestItDoesNotSpeakForOthers:
    def test_a_pattern_with_no_examples_is_skipped_not_zeroed(self) -> None:
        """Two patterns, one measured. The unmeasured one must vanish rather than
        appear with an empty list, which reads as `bound 0`."""
        lines = fmt_bound_anchors({
            "pattern_bindings": [_binding("a.py", 4), _binding("b.py", 6)],
            "bound_examples": {"a.py": [f"{_PID}::file/x/a.py", f"{_PID}::file/y/a.py"]},
        })

        text = "\n".join(lines)
        assert 'pattern="a.py"' in text
        assert "b.py" not in text
