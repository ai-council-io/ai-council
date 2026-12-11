"""A pattern that bound several entities tells the author WHICH ones, at the write.

## The gap this closes, and why it is the only lever left

The precision guard (`MAX_PATTERN_MATCHES = 30`) and the dead-anchor report (AF-39) cover
the two ends: a pattern too wide creates no edges at all, and a pattern that reaches
nothing is named to its author. Between them sits the population nothing can judge.

Measured on the live graph 2026-09-09, by two sessions independently:

    fan  1        2892 bindings        fan  6-20      436
    fan  2-5      1235                 fan 21-30       82        fan >30   none

and the miss-bindings that actually cost delivery live at fan 3-13 — under the guard by
construction. The worked example: `branches.py`, fan 13, binds `graph_service/domain/
branches.py`, the orchestrator's `activities/sync_branches.py` AND `workflows/
sync_branches.py`, `api_gateway/routes/test_branches.py` and five tests. Those are not
one subject, and no threshold can say so.

**No statistic separates the two classes**, and that was measured too, on rows whose
answer was known first:

    ".*compose\\.yml.*"   17 entities  17 directories  spread 100 %   CORRECT
    ".*i\\.e.*"           40            5                      12 %   caught prose
    "GitLabAdapter"       29            3                      10 %   correct

The correct pattern has the worst spread and the garbage one scores like a healthy one.
The difference between "every compose.yml" and "one main.py" is the author's INTENT,
which is not recoverable from the graph. So the only mechanism that can work is showing
the author what their pattern caught, at the moment they can still change it.

## What it must not become

`fmt_dead_anchors` prints nothing when every anchor is live, deliberately: a report that
fires on every write is one nobody reads, and that silence is what keeps the dead-anchor
warning legible. This receipt inherits that discipline through the fan-1 rule — a pattern
that caught exactly one entity is as addressed as a pattern can be, and on this base that
is 62 % of all bindings, silent.

## Cost

Zero extra graph work: the examples come off the nodes the linking query has already
matched in order to create the edges. That is not a preference — a read-path rescan of
this kind took Neo4j to 89 % of its heap and made every knowledge write answer 503 for
about thirty seconds (`knowledge/note/8bc7acca0dd840bcb4d4a97f31d2744b`).
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from graph_service.domain.knowledge.linking import LINK_DOCUMENTS_CYPHER, _link_to_entities

_FQN = "p::knowledge/note/x"


@pytest.fixture
def repo() -> AsyncMock:
    mock = AsyncMock()
    mock.query = AsyncMock()
    return mock


def _link_rows(per_pattern: list[dict], linked: int) -> list[dict]:
    """What the link query answers, in the shape the real one returns."""
    return [{"per_pattern": per_pattern, "linked": linked}]


@pytest.mark.asyncio
class TestTheExamplesComeBackWithTheEdges:
    async def test_a_pattern_that_caught_several_names_them(
        self, repo: AsyncMock,
    ) -> None:
        repo.query.side_effect = [
            [{"idx": 0, "cnt": 3}],                # the count that admits it
            _link_rows(
                [{
                    "pattern": "branches.py",
                    "bound": 3,
                    "examples": [
                        "p::file/graph_service/domain/branches.py",
                        "p::file/orchestrator/activities/sync_branches.py",
                        "p::file/api_gateway/routes/test_branches.py",
                    ],
                }],
                linked=3,
            ),
        ]

        outcome = await _link_to_entities(repo, "p", _FQN, ["branches.py"])

        assert outcome.linked == 3
        assert dict(outcome.bound_examples) == {
            "branches.py": (
                "p::file/graph_service/domain/branches.py",
                "p::file/orchestrator/activities/sync_branches.py",
                "p::file/api_gateway/routes/test_branches.py",
            ),
        }

    async def test_the_query_asks_for_them(self) -> None:
        """Derived from the query the store actually runs, not from a fixture.

        A test whose only evidence is the fake's return value proves that the fake
        returns what the author typed into it. What has to be true is that the CYPHER
        asks Neo4j for these fields — that is the side of the seam the fake cannot
        speak for.
        """
        assert "AS per_pattern" in LINK_DOCUMENTS_CYPHER
        assert "AS linked" in LINK_DOCUMENTS_CYPHER, (
            "the total must survive beside the per-pattern rows: two patterns can bind "
            "the same entity, so summing the per-pattern counts double-counts it"
        )

    async def test_a_missing_key_is_absence_not_zero(self, repo: AsyncMock) -> None:
        """An older graph-service, or a query that answered no rows.

        The examples must then be EMPTY rather than invented, and `linked` must keep the
        value it always had — a deployment mid-upgrade may not report examples and its
        edge count is still true.
        """
        repo.query.side_effect = [
            [{"idx": 0, "cnt": 2}],
            [{"linked": 2}],          # no `per_pattern` at all
        ]

        outcome = await _link_to_entities(repo, "p", _FQN, ["x.py"])

        assert outcome.linked == 2
        assert dict(outcome.bound_examples) == {}


@pytest.mark.asyncio
class TestItDoesNotSpeakForPatternsThatBoundNothing:
    async def test_a_pattern_over_the_guard_carries_no_examples(
        self, repo: AsyncMock,
    ) -> None:
        """A topic word creates no edges, so it has nothing to show — and showing the
        entities it WOULD have caught would advertise the very breadth the guard just
        refused."""
        repo.query.side_effect = [
            [{"idx": 0, "cnt": 631}],
            [{"linked": 0}],  # the release: nothing kept
        ]

        outcome = await _link_to_entities(repo, "p", _FQN, ["task"])

        assert outcome.linked == 0
        assert dict(outcome.bound_examples) == {}
