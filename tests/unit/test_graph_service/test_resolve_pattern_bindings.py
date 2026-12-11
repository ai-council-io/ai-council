"""What a READER is told about each anchor — and what a read is NOT allowed to spend to say it.

The read path answers from two things that are already written down: the ``:DOCUMENTS`` edges,
and the verdict the linker stored when the entry was last written or rebound. It never measures
an anchor itself. An anchor neither source explains reads as ``unknown``, which is the honest
answer — "nobody has evaluated this one yet" — and never as ``no_match``, which would blame a
pattern nothing has looked at.

That restraint is the subject of ``TestAReadNeverScansTheGraph`` and it is not a micro-optimisation.
Counting an anchor's matches is a regex over every entity in the project, and it used to run on
every ``get_knowledge``: 2026-09-07 on the live installation, eleven copies of that scan ran
concurrently (6.6-87.1 s each), Neo4j went to 89 % of its heap, the gateway's graph breaker opened,
and every knowledge WRITE returned 503 for ~30 s. The scan competed with the background rebind —
the one thing that would have made it unnecessary — so the diagnostic was preventing its own cure.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from graph_service.domain.knowledge.counting import _COUNT_MATCHES_CYPHER
from graph_service.domain.knowledge.linking import resolve_pattern_bindings
from graph_service.domain.pattern_bindings import (
    BOUND,
    COUNT_UNKNOWN,
    INVALID_PATTERN,
    SEVERED,
    TOPIC_WORD,
    UNKNOWN,
)

_FQN = "p::knowledge/note/x"


@pytest.fixture
def repo() -> AsyncMock:
    mock = AsyncMock()
    mock.query = AsyncMock()
    return mock


def _by_pattern(bindings: list) -> dict[str, tuple[int, str]]:
    return {b.pattern: (b.matched, b.verdict) for b in bindings}


def _cyphers_issued(repo: AsyncMock) -> list[str]:
    return [str(call.args[0]) for call in repo.query.await_args_list if call.args]


@pytest.mark.asyncio
class TestResolve:
    async def test_edges_decide_bound_and_the_stored_count_explains_breadth(
        self, repo: AsyncMock,
    ) -> None:
        repo.query.side_effect = [[{"pattern": "Kept", "bound": 4}]]
        out = await resolve_pattern_bindings(
            repo, "proj", _FQN, ["Kept"],
            stored='[{"pattern": "Kept", "matched": 7, "verdict": "linked"}]',
        )
        assert _by_pattern(out) == {"Kept": (7, BOUND)}
        assert repo.query.await_count == 1, "a bound pattern must not pay for a count"

    async def test_stored_refusal_is_reported_without_recounting(
        self, repo: AsyncMock,
    ) -> None:
        repo.query.side_effect = [[]]
        out = await resolve_pattern_bindings(
            repo, "proj", _FQN, [".*chat.*"],
            stored='[{"pattern": ".*chat.*", "matched": 568, "verdict": "topic_word"}]',
        )
        assert _by_pattern(out) == {".*chat.*": (568, TOPIC_WORD)}
        assert repo.query.await_count == 1

    async def test_bound_decision_with_no_edges_reads_as_severed_not_no_match(
        self, repo: AsyncMock,
    ) -> None:
        # The repair differs: "re-link", not "fix your pattern". Collapsing this into
        # no_match sends the author to correct text that was never wrong.
        repo.query.side_effect = [[]]
        out = await resolve_pattern_bindings(
            repo, "proj", _FQN, ["Good"],
            stored='[{"pattern": "Good", "matched": 5, "verdict": "linked"}]',
        )
        assert _by_pattern(out) == {"Good": (5, SEVERED)}

    async def test_unreadable_edges_do_not_turn_good_patterns_into_defects(
        self, repo: AsyncMock,
    ) -> None:
        # The control case. With the edge read broken, a pattern whose stored verdict says
        # it bound must not be reported as severed on the strength of a failed query.
        repo.query.side_effect = [Exception("neo4j down")]
        out = await resolve_pattern_bindings(
            repo, "proj", _FQN, ["Good"],
            stored='[{"pattern": "Good", "matched": 5, "verdict": "linked"}]',
        )
        # It reads as SEVERED, which is honest — "the linker bound it, no edge answers now" —
        # and never as no_match, which would blame the pattern.
        assert _by_pattern(out) == {"Good": (5, SEVERED)}

    async def test_no_patterns_asks_the_graph_nothing(self, repo: AsyncMock) -> None:
        assert await resolve_pattern_bindings(repo, "proj", _FQN, []) == []
        assert repo.query.await_count == 0

    async def test_legacy_unnormalisable_pattern_is_not_reported_as_no_match(
        self, repo: AsyncMock,
    ) -> None:
        # An unusable string is decided from its own text, so it stays a real verdict rather
        # than joining the unmeasured: 0 would read as "the code moved", and this pattern
        # never was a pattern. The two send an author to different places.
        broken = "C# mis-routes to `cli` → 0 findings).\n2. Step 2.8 `get_enabled(project_id"
        repo.query.side_effect = [[]]
        out = await resolve_pattern_bindings(repo, "proj", _FQN, [broken], stored=None)
        assert _by_pattern(out) == {broken: (0, INVALID_PATTERN)}
        assert repo.query.await_count == 1, "an unusable pattern needs no count at all"


@pytest.mark.asyncio
class TestAReadNeverScansTheGraph:
    """The gate. Reading an entry may not cost work proportional to the project's size.

    Derived from the producer rather than from a list of expected calls: the subject is
    ``_COUNT_MATCHES_CYPHER`` itself, so a re-introduction under any other name — a helper,
    a wrapper, a second copy of the query — still fails as long as it runs that Cypher.

    Seen red against the previous implementation, which answered exactly these inputs by
    scanning: both cases reported a measured verdict and issued the count query.
    """

    async def test_an_anchor_nothing_has_evaluated_reads_unknown_and_costs_one_query(
        self, repo: AsyncMock,
    ) -> None:
        repo.query.side_effect = [[]]
        out = await resolve_pattern_bindings(
            repo, "proj", _FQN, ["Legacy", "AlsoLegacy"], stored=None,
        )
        assert _by_pattern(out) == {
            "Legacy": (COUNT_UNKNOWN, UNKNOWN),
            "AlsoLegacy": (COUNT_UNKNOWN, UNKNOWN),
        }
        assert repo.query.await_count == 1, "only the edge read may run"
        assert _COUNT_MATCHES_CYPHER not in _cyphers_issued(repo)

    async def test_the_explained_anchors_are_still_answered_beside_an_unknown_one(
        self, repo: AsyncMock,
    ) -> None:
        # The mixed entry, which is what the panel actually renders: one anchor holding
        # edges, one carrying a stored refusal, one nobody has looked at. The third must not
        # drag the other two into a scan, and must not borrow their certainty either.
        repo.query.side_effect = [[{"pattern": "Kept", "bound": 2}]]
        out = await resolve_pattern_bindings(
            repo, "proj", _FQN, ["Kept", "Broad", "Legacy"],
            stored='[{"pattern": "Kept", "matched": 2, "verdict": "linked"},'
                   ' {"pattern": "Broad", "matched": 900, "verdict": "topic_word"}]',
        )
        assert _by_pattern(out) == {
            "Kept": (2, BOUND),
            "Broad": (900, TOPIC_WORD),
            "Legacy": (COUNT_UNKNOWN, UNKNOWN),
        }
        assert repo.query.await_count == 1
        assert _COUNT_MATCHES_CYPHER not in _cyphers_issued(repo)
