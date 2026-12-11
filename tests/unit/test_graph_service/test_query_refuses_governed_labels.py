"""The generic `Query` RPC refuses governed labels at runtime (ADR-078).

The static gate protects the repository; this protects the graph. They exist for
different failure modes and neither replaces the other: a gate cannot see a
caller that is not in this repository — another deployment, an operator holding a
channel, a service written after the gate — and a runtime refusal cannot tell
anyone at review time that they wrote the wrong thing.

The refusal has to be USABLE or it becomes something callers route around, so it
names the label it caught and says what to use instead. That is asserted here,
not left to good intentions.

## What this deliberately does not catch

An unlabelled pattern — `MATCH (n {fqn: $fqn}) RETURN n.content` — still reaches
a governed node, because the label the planner will touch is nowhere in the
string. The case is exercised below as a KNOWN hole rather than left as a
pleasant assumption: a test suite that only shows what a guard catches reads as a
guarantee it does not give. The precise version reads labels out of an `EXPLAIN`
plan and is filed as AF-240.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from ai_council_proto.ai_council.graph.v1 import QueryRequest
from ai_council_shared.graph_labels import GOVERNED_LABELS, governed_exclusion
from graph_service.query_guard import (
    _PLAN_VERDICTS,
    _refuse_by_plan,
    _refuse_governed_cypher,
)
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus


@pytest.mark.parametrize("label", sorted(GOVERNED_LABELS))
def test_every_governed_label_is_refused(label: str) -> None:
    """Derived from the registry, so a new governed label is covered on arrival."""
    with pytest.raises(GRPCError) as caught:
        _refuse_governed_cypher(
            f"MATCH (x:{label} {{project_id: $pid}}) RETURN x.fqn",
        )
    assert caught.value.status is GRPCStatus.INVALID_ARGUMENT
    assert label in str(caught.value.message)


@pytest.mark.parametrize("label", sorted(GOVERNED_LABELS))
def test_a_write_is_refused_too(label: str) -> None:
    """Not a read-only rule: a CREATE outside the domain skips it just as far."""
    with pytest.raises(GRPCError):
        _refuse_governed_cypher(f"CREATE (x:{label}) SET x = $props")


def test_the_refusal_says_what_to_use_instead() -> None:
    with pytest.raises(GRPCError) as caught:
        _refuse_governed_cypher("MATCH (k:KnowledgeEntry) RETURN k.content")
    message = str(caught.value.message)
    assert "domain RPC" in message
    assert "ADR-078" in message


@pytest.mark.parametrize(
    "cypher",
    [
        pytest.param(
            "MATCH (n:Class {project_id: $pid}) RETURN n.fqn", id="code-graph",
        ),
        pytest.param(
            "MATCH (n:LayerMetadata {project_id: $pid}) DETACH DELETE n",
            id="analysis-projection",
        ),
        pytest.param(
            "MATCH (t:Ticket {project_id: $pid}) RETURN t.subject", id="ticket",
        ),
        pytest.param(
            "MATCH (a)-[r:DEPENDS_ON]->(b) RETURN type(r)", id="edges-only",
        ),
    ],
)
def test_an_ungoverned_query_still_runs(cypher: str) -> None:
    """The control case.

    Without it the guard could refuse everything and every test above would
    still pass — which would break 42 legitimate call sites the criterion
    deliberately leaves in place.
    """
    _refuse_governed_cypher(cypher)


def test_the_text_check_alone_still_cannot_see_an_unlabelled_pattern() -> None:
    """The text half's limit, kept explicit — it is now the FIRST of two (AF-240).

    This used to be `test_the_known_hole_is_a_hole`: the hole was pinned rather than
    implied, which is why it was findable. It is closed by `_refuse_by_plan`, not here,
    and this test says which half does what — otherwise a later reader could read the
    text check as sufficient and take the second one out.
    """
    _refuse_governed_cypher("MATCH (n {fqn: $fqn}) RETURN n.content")


class _PlannedAs:
    """A repository whose planner says exactly what the test needs it to say."""

    def __init__(self, plan: dict[str, object] | Exception) -> None:
        self._plan = plan

    async def explain(
        self, cypher: str, params: dict[str, object],
    ) -> dict[str, object]:
        del cypher, params
        if isinstance(self._plan, Exception):
            raise self._plan
        return self._plan


def _plan(operator: str, details: str) -> dict[str, object]:
    """One leaf under the shape the driver actually returns.

    Copied from a real `EXPLAIN` against Neo4j 5.26 rather than invented: the operator
    name carries an `@neo4j` suffix and the label lives in `args.Details` as
    `alias:Label`. A fixture guessed at here would prove the guard against a shape the
    database never produces.
    """
    return {
        "operatorType": "ProduceResults@neo4j",
        "args": {"Details": "`n`"},
        "children": [{"operatorType": operator, "args": {"Details": details},
                      "children": []}],
    }


class TestTheGuardReadsThePlanner:
    """The half the text check cannot do: what the query RESOLVES onto."""

    @pytest.fixture(autouse=True)
    def _no_verdict_survives_a_test(self) -> Iterator[None]:
        """The guard caches verdicts by query TEXT, module-wide.

        Sound in production — the same text always plans the same way — and a hazard
        here, where two tests can hand the same text two different plans. Found by it
        happening: the "one label excluded of two" case passed because the case before it
        had already cached a permit for the same string. A test that inherits another's
        verdict passes for a reason its author never wrote.
        """
        _PLAN_VERDICTS.clear()
        yield
        _PLAN_VERDICTS.clear()

    async def test_an_unlabelled_read_of_a_governed_node_is_refused(self) -> None:
        """The hole AF-240 named. `MATCH (n {fqn: $fqn})` plans as an AllNodesScan."""
        repo = _PlannedAs(_plan("AllNodesScan@neo4j", "n"))

        with pytest.raises(GRPCError) as caught:
            await _refuse_by_plan(repo, "MATCH (n {fqn: $fqn}) RETURN n.content", {})

        assert "AllNodesScan" in str(caught.value.message)

    async def test_a_label_the_planner_resolves_from_a_where_clause_is_refused(
        self,
    ) -> None:
        """The text says no label; the plan says KnowledgeEntry. The plan wins."""
        repo = _PlannedAs(_plan("NodeByLabelScan@neo4j", "k:KnowledgeEntry"))

        with pytest.raises(GRPCError) as caught:
            await _refuse_by_plan(repo, "MATCH (k) WHERE k:KnowledgeEntry RETURN k", {})

        assert "KnowledgeEntry" in str(caught.value.message)

    async def test_an_ordinary_labelled_read_still_passes(self) -> None:
        """The control. Without it the guard could refuse everything and look correct.

        Measured on the live database: a `WHERE n:CodePackage` clause plans as
        `NodeByLabelScan n:CodePackage`, so three legitimate callers that name no label
        in their TEXT are recognised here by the planner rather than refused.
        """
        repo = _PlannedAs(_plan("NodeByLabelScan@neo4j", "n:CodePackage"))

        await _refuse_by_plan(repo, "MATCH (n) WHERE n:CodePackage RETURN n.fqn", {})

    async def test_a_broad_scan_that_declares_what_it_skips_passes(self) -> None:
        """A scan of everything is allowed once the caller SAYS what it will not touch.

        Refusing every `AllNodesScan` was measured and rejected: of 11 live label-less
        queries, 2 planned as one, and neither had a clean alternative — dynamic labels
        still plan as a scan, and `:Entity` sits on governed nodes too. What works is an
        exclusion the caller states and the planner keeps verbatim in its filter.
        """
        plan = _plan("AllNodesScan@neo4j", "n")
        plan["children"] = [{
            "operatorType": "Filter@neo4j",
            "args": {"Details": governed_exclusion("n")},
            "children": [{"operatorType": "AllNodesScan@neo4j",
                          "args": {"Details": "n"}, "children": []}],
        }]

        await _refuse_by_plan(_PlannedAs(plan), "MATCH (n) RETURN n.fqn /* declared */", {})

    async def test_excluding_one_governed_label_of_two_is_not_enough(self) -> None:
        """Half an exclusion leaves half the labels reachable, and reads as complete.

        The sharp case: a caller who writes `NOT n:KnowledgeEntry` and forgets
        `:Convention` has stated an intent the guard must not round up. Verified against
        the live planner as well as here.
        """
        plan = _plan("AllNodesScan@neo4j", "n")
        plan["children"] = [{
            "operatorType": "Filter@neo4j",
            "args": {"Details": "NOT n:KnowledgeEntry"},
            "children": [{"operatorType": "AllNodesScan@neo4j",
                          "args": {"Details": "n"}, "children": []}],
        }]

        with pytest.raises(GRPCError) as caught:
            await _refuse_by_plan(_PlannedAs(plan), "MATCH (n) RETURN n.fqn /* half */", {})

        assert "Convention" in str(caught.value.message)
        assert "KnowledgeEntry" not in str(caught.value.message).split("`WHERE")[0]

    async def test_a_plan_that_cannot_be_obtained_refuses(self) -> None:
        """Fails CLOSED. A guard that opens when it cannot see is not a guard."""
        repo = _PlannedAs(RuntimeError("neo4j unreachable"))

        with pytest.raises(GRPCError) as caught:
            await _refuse_by_plan(repo, "MATCH (c:Class) RETURN c", {})

        assert "could not be planned" in str(caught.value.message)

    async def test_the_verdict_is_reached_once_per_query(self) -> None:
        """EXPLAIN is a round-trip; the answer depends on the text and nothing else."""
        calls = 0

        class _Counting(_PlannedAs):
            async def explain(
                self, cypher: str, params: dict[str, object],
            ) -> dict[str, object]:
                nonlocal calls
                calls += 1
                return await super().explain(cypher, params)

        repo = _Counting(_plan("NodeByLabelScan@neo4j", "n:Class"))
        cypher = "MATCH (n:Class) RETURN n /* unique to this test */"
        await _refuse_by_plan(repo, cypher, {})
        await _refuse_by_plan(repo, cypher, {})

        assert calls == 1, f"the plan was fetched {calls} times for one query"


def test_the_request_carries_the_field_the_guard_reads() -> None:
    """Guards the guard against a proto rename silently disarming it."""
    assert QueryRequest(cypher="MATCH (n) RETURN n").cypher
