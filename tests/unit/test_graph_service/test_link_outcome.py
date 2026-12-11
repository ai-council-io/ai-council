"""The linker reports a verdict per pattern, stamps what produced each edge, and applies
ONE rule wherever it runs.

Three defects these gates stand on, all measured on this project's own base 2026-08-20:

1. 412 of 919 entries with patterns carry at least one dead anchor while reporting links, so
   the only signal that existed (``linked_count == 0``) covered 5 of the 417 entries that had
   something to say.
2. The incremental linker — which runs on EVERY file edit — never applied the precision
   guard, although its own comment claimed semantics identical to the full rebind. Measured:
   ``.*chat.*`` (568 matches, cap 30) explained 44 of one entry's 65 edges.
3. Nothing recorded WHICH pattern produced an edge, so no reader could tell a live anchor
   from a dead one.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from graph_service.domain.knowledge.linking import (
    LINK_DOCUMENTS_CYPHER,
    LINK_DOCUMENTS_NO_LITERAL_CYPHER,
    _link_to_entities,
    link_knowledge_for_entities,
)
from graph_service.domain.pattern_bindings import (
    BOUND,
    INVALID_PATTERN,
    MAX_PATTERN_MATCHES,
    NO_MATCH,
    TOPIC_WORD,
    UNKNOWN,
)

_FQN = "p::knowledge/note/x"
_BROKEN = "C# mis-routes to `cli` → 0 findings).\n2. Step 2.8 `get_enabled(project_id"


@pytest.fixture
def repo() -> AsyncMock:
    mock = AsyncMock()
    mock.query = AsyncMock()
    return mock


def _verdicts(outcome: Any) -> dict[str, str]:
    return {b.pattern: b.verdict for b in outcome.bindings}


@pytest.mark.asyncio
class TestPerPatternVerdict:
    async def test_every_pattern_gets_a_verdict_even_when_the_entry_has_links(
        self, repo: AsyncMock,
    ) -> None:
        # The case the old signal could not see at all: the entry is linked, so
        # `linked_count > 0`, and one of its anchors is nonetheless dead.
        repo.query.side_effect = [
            # One count per pattern, each bounded by its own time (ADR-137).
            [{"idx": 0, "cnt": 4}],
            [{"idx": 0, "cnt": 0}],
            [{"idx": 0, "cnt": 900}],
            # `GoneAway` matched nothing in the base, so the linker asks which branches have an
            # overlay to look in — none here, so no overlay query follows.
            [],
            [{"linked": 4}],
        ]
        outcome = await _link_to_entities(
            repo, "proj", _FQN, ["Specific", "GoneAway", "topicword"],
        )

        assert outcome.linked == 4
        assert _verdicts(outcome) == {
            "Specific": BOUND,
            "GoneAway": NO_MATCH,
            "topicword": TOPIC_WORD,
        }
        assert [b.pattern for b in outcome.dead] == ["GoneAway", "topicword"]

    async def test_match_counts_travel_with_the_verdict(self, repo: AsyncMock) -> None:
        # "Narrow it" is only actionable when the author is told HOW broad it was.
        repo.query.side_effect = [
            [{"idx": 0, "cnt": MAX_PATTERN_MATCHES + 538}],
            [{"linked": 0}],  # the release: nothing was kept, so the previous links go
        ]
        outcome = await _link_to_entities(repo, "proj", _FQN, [".*chat.*"])
        assert outcome.bindings[0].matched == MAX_PATTERN_MATCHES + 538

    async def test_unnormalisable_pattern_is_reported_not_silently_skipped(
        self, repo: AsyncMock,
    ) -> None:
        repo.query.side_effect = [
            [{"idx": 0, "cnt": 2}],
            [{"linked": 2}],
        ]
        outcome = await _link_to_entities(repo, "proj", _FQN, ["Specific", _BROKEN])

        assert _verdicts(outcome)[_BROKEN] == INVALID_PATTERN
        assert outcome.linked == 2, "one broken pattern must not sink the usable one"

    async def test_all_patterns_unnormalisable_still_reports_each(
        self, repo: AsyncMock,
    ) -> None:
        repo.query.side_effect = [[{"linked": 0}]]  # the release
        outcome = await _link_to_entities(repo, "proj", _FQN, [_BROKEN])
        assert outcome.linked == 0
        assert _verdicts(outcome) == {_BROKEN: INVALID_PATTERN}

    async def test_failed_count_claims_nothing(self, repo: AsyncMock) -> None:
        # The control case for `no_match`: an unreadable count must not be rendered as
        # "this pattern matches nothing", which would send the author to fix a good pattern.
        # The count fails, and the release that follows keeps what the pattern bound — none here.
        repo.query.side_effect = [Exception("neo4j down"), [{"linked": 0}]]
        outcome = await _link_to_entities(repo, "proj", _FQN, ["Specific"])

        assert outcome.linked == 0
        assert _verdicts(outcome) == {"Specific": UNKNOWN}
        assert outcome.dead == ()

    async def test_no_patterns_is_no_verdicts(self, repo: AsyncMock) -> None:
        repo.query.side_effect = [[{"linked": 0}]]  # the release
        outcome = await _link_to_entities(repo, "proj", _FQN, [])
        assert outcome.linked == 0
        assert outcome.bindings == ()


@pytest.mark.asyncio
class TestPrecisionGuardStillHolds:
    """The guard's behaviour is unchanged; only what it reports is new."""

    async def test_over_broad_pattern_creates_no_edges(self, repo: AsyncMock) -> None:
        repo.query.side_effect = [
            [{"idx": 0, "cnt": MAX_PATTERN_MATCHES + 100}],
            [{"linked": 0}],  # the release
        ]
        outcome = await _link_to_entities(repo, "proj", _FQN, ["examplepay"])
        assert outcome.linked == 0
        sent = [call.args[0] for call in repo.query.await_args_list]
        assert LINK_DOCUMENTS_CYPHER not in sent and LINK_DOCUMENTS_NO_LITERAL_CYPHER not in sent, (
            "no link query may run when nothing was kept"
        )

    async def test_at_the_cap_is_kept(self, repo: AsyncMock) -> None:
        repo.query.side_effect = [
            [{"idx": 0, "cnt": MAX_PATTERN_MATCHES}],
            [{"linked": MAX_PATTERN_MATCHES}],
        ]
        outcome = await _link_to_entities(repo, "proj", _FQN, ["at_the_cap"])
        assert outcome.linked == MAX_PATTERN_MATCHES


@pytest.mark.asyncio
class TestEdgeCarriesItsPattern:
    """An edge that cannot name its producer cannot be judged by a reader."""

    async def test_link_query_sends_the_author_spelling_beside_the_regex(
        self, repo: AsyncMock,
    ) -> None:
        repo.query.side_effect = [
            # One count per pattern (ADR-137).
            [{"idx": 0, "cnt": 3}],
            [{"idx": 0, "cnt": 900}],
            [{"linked": 3}],
        ]
        await _link_to_entities(repo, "proj", _FQN, ["Kept", "toobroad"])

        link_call = repo.query.await_args_list[2]
        cypher = link_call.args[0]
        assert "r.patterns" in cypher, "the edge must record which pattern produced it"
        # The AUTHOR's spelling travels, not the normalised regex: a reader comparing this
        # to `affected_patterns` would otherwise never match.
        assert link_call.kwargs["patterns"] == ["Kept"]
        assert link_call.kwargs["regexes"] != ["Kept"]
        assert "toobroad" not in link_call.kwargs["patterns"]


@pytest.mark.asyncio
class TestOneRuleAcrossLinkers:
    """The incremental path is bound by the same guard as the full one (AF-210)."""

    async def test_incremental_path_skips_a_pattern_the_writer_dropped(
        self, repo: AsyncMock,
    ) -> None:
        # The entry's stored decision says `.*chat.*` is a topic word. The incremental
        # relink must not resurrect it just because it is cheap to match here.
        repo.query.side_effect = [
            [{
                "fqn": _FQN,
                "patterns": '["Specific", ".*chat.*"]',
                "bindings": (
                    '[{"pattern": "Specific", "matched": 3, "verdict": "linked"},'
                    ' {"pattern": ".*chat.*", "matched": 568, "verdict": "topic_word"}]'
                ),
            }],
            [{"linked": 1}],
        ]
        await link_knowledge_for_entities(repo, "proj", ["p::file/a.py"])

        link_call = repo.query.await_args_list[1]
        sent = [pair["pattern"] for pair in link_call.kwargs["pairs"]]
        assert sent == ["Specific"], (
            "a pattern the write path refuses must not be bound by the incremental path"
        )

    async def test_incremental_path_offers_a_pattern_that_matched_nothing_when_written(
        self, repo: AsyncMock,
    ) -> None:
        # The incremental path exists for a file that did not exist before (per-file
        # reanalysis → RebindEntities). An entry anchored on it in advance carries `no_match`
        # — a measurement of the old graph, not a refusal — and so does one anchored on a
        # branch-only file (ADR-134). Refusing them kept the new file unreached until the next
        # full analysis. The read path already trusts an edge over a stored verdict.
        repo.query.side_effect = [
            [{
                "fqn": _FQN,
                "patterns": '["Specific", "new_module.py", "on_branch.py", ".*chat.*"]',
                "bindings": (
                    '[{"pattern": "Specific", "matched": 3, "verdict": "linked"},'
                    ' {"pattern": "new_module.py", "matched": 0, "verdict": "no_match"},'
                    ' {"pattern": "on_branch.py", "matched": 0, "verdict": "no_match",'
                    '  "on_branches": ["feature/x"]},'
                    ' {"pattern": ".*chat.*", "matched": 568, "verdict": "topic_word"}]'
                ),
            }],
            [{"linked": 2}],
        ]
        await link_knowledge_for_entities(repo, "proj", ["p::file/new_module.py"])

        sent = [p["pattern"] for p in repo.query.await_args_list[1].kwargs["pairs"]]
        assert sent == ["Specific", "new_module.py", "on_branch.py"], (
            "only the guard's refusal (topic_word) is withheld from the incremental path"
        )

    async def test_incremental_path_stamps_the_edge_like_the_full_one(
        self, repo: AsyncMock,
    ) -> None:
        repo.query.side_effect = [
            [{"fqn": _FQN, "patterns": '["Specific"]', "bindings": ""}],
            [{"linked": 1}],
        ]
        await link_knowledge_for_entities(repo, "proj", ["p::file/a.py"])

        link_call = repo.query.await_args_list[1]
        assert "r.patterns" in link_call.args[0]
        pair = link_call.kwargs["pairs"][0]
        assert pair["pattern"] == "Specific"
        assert pair["regex"] != "Specific"

    async def test_entry_with_no_recorded_decision_binds_as_before(
        self, repo: AsyncMock,
    ) -> None:
        # Entries written before the property existed must keep working: no decision on
        # record is "nothing to skip", not "skip everything".
        repo.query.side_effect = [
            [{"fqn": _FQN, "patterns": '["Specific", "Other"]'}],
            [{"linked": 2}],
        ]
        result = await link_knowledge_for_entities(repo, "proj", ["p::file/a.py"])

        sent = [p["pattern"] for p in repo.query.await_args_list[1].kwargs["pairs"]]
        assert sorted(sent) == ["Other", "Specific"]
        assert result["entries_processed"] == 1
