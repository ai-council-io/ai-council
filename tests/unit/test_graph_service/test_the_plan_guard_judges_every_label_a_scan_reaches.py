"""The plan guard reads every label a scan reaches, and `:Entity` is every label (AF-240).

Two plans that passed BOTH halves of the guard, measured on the live planner (Neo4j 5.26,
2026-09-14) before this file existed:

    MATCH (n:Class|KnowledgeEntry) RETURN n.content
        UnionNodeByLabelsScan   n:Class|KnowledgeEntry
        the reader took `:(\\w+)` and saw only `Class`

    MATCH (n:Entity {fqn: $fqn}) RETURN n.content
        NodeIndexSeek   RANGE INDEX n:Entity(fqn) WHERE fqn = $fqn
        `:Entity` is not a governed label — and every governed node carries it

And the shapes the fix must keep passing, from the same planner:

    the per-file reanalysis lookup, rewritten to name :Entity and to say what it skips
        Union of two  NodeIndexSeek n:Entity(project_id), each under
        Filter  cache[n.file_path] = $path AND NOT n:KnowledgeEntry AND NOT n:Convention
    an expand that ENDS on :Entity
        NodeIndexSeek a:Class(fqn) · Expand(All) (a)-[anon_0:DEPENDS_ON]->(d) · Filter d:Entity

Every plan below is one of those measured shapes rather than a guess: the database decides what a
plan looks like, and a fixture invented here would prove the guard against a shape it never
produces. What these doubles cannot show is that the planner STILL produces these shapes — that is
`tests/integration/test_every_query_rpc_site_plans_past_the_guard_neo4j.py`, against a real one.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest
from ai_council_shared.graph_labels import (
    ENTITY_MARKER,
    GOVERNED_LABELS,
    MARKER_LABELS,
    UNIVERSAL_MARKERS,
    governed_exclusion,
)
from graph_service.query_guard import (
    _PLAN_VERDICTS,
    _refuse_by_plan,
    _refuse_governed_cypher,
    _top_level_conjuncts,
)
from grpclib import GRPCError

from tests.unit.test_graph_service.test_query_refuses_governed_labels import (  # noqa: PLC2701
    _plan,
    _PlannedAs,
)


def _subtracted(scan: str) -> str:
    """``n:Entity&!A&!B…`` — a scan that subtracts EVERY governed label, as the planner prints one.

    Rendered from the registry, as a caller's exclusion is (`governed_exclusion`): a plan the guard
    must pass is the plan of a query that states the whole set, and a set typed here would fail the
    day a label joins it — or, worse, keep passing a plan that no longer states the whole set.
    """
    return scan + "".join(f"&!{label}" for label in sorted(GOVERNED_LABELS))


def _op(operator: str, details: str, *children: dict[str, object]) -> dict[str, object]:
    """One operator in the shape the driver returns: `@neo4j` suffix, label in `Details`."""
    return {
        "operatorType": f"{operator}@neo4j",
        "args": {"Details": details},
        "children": list(children),
    }


@pytest.fixture(autouse=True)
def _no_verdict_survives_a_test() -> Iterator[None]:
    """Verdicts are cached by query TEXT module-wide; two tests must not share one."""
    _PLAN_VERDICTS.clear()
    yield
    _PLAN_VERDICTS.clear()


@pytest.mark.asyncio
class TestALabelDisjunctionIsReadWhole:
    async def test_a_governed_label_after_the_bar_is_refused(self) -> None:
        repo = _PlannedAs(_plan("UnionNodeByLabelsScan@neo4j", "n:Class|KnowledgeEntry"))

        with pytest.raises(GRPCError) as caught:
            await _refuse_by_plan(repo, "MATCH (n:Class|KnowledgeEntry) RETURN n.content", {})

        assert "KnowledgeEntry" in str(caught.value.message)

    async def test_a_disjunction_of_code_labels_still_passes(self) -> None:
        """The control: `_cleanup_file_nodes` plans exactly this and must keep running."""
        repo = _PlannedAs(_plan("UnionNodeByLabelsScan@neo4j", "n:Class|Function|Endpoint"))

        await _refuse_by_plan(
            repo,
            "MATCH (n {project_id: $pid, file_path: $path}) "
            "WHERE n:Class OR n:Function OR n:Endpoint DETACH DELETE n",
            {},
        )


@pytest.mark.asyncio
class TestAScanOfEntityIsAScanOfEveryNode:
    async def test_an_entity_seek_that_states_nothing_is_refused(self) -> None:
        repo = _PlannedAs(
            _plan("NodeIndexSeek@neo4j", "RANGE INDEX n:Entity(fqn) WHERE fqn = $fqn"),
        )

        with pytest.raises(GRPCError) as caught:
            await _refuse_by_plan(repo, "MATCH (n:Entity {fqn: $fqn}) RETURN n.content", {})

        message = str(caught.value.message)
        assert f":{ENTITY_MARKER}" in message, message
        for label in sorted(GOVERNED_LABELS):
            assert label in message, message

    async def test_the_same_seek_that_says_what_it_skips_passes(self) -> None:
        plan = _op(
            "ProduceResults", "`n.content`",
            _op(
                "Filter", f"n.project_id = $pid AND {governed_exclusion('n')}",
                _op("NodeIndexSeek", "RANGE INDEX n:Entity(fqn) WHERE fqn = $fqn"),
            ),
        )

        await _refuse_by_plan(
            _PlannedAs(plan),
            "MATCH (n:Entity {fqn: $fqn, project_id: $pid}) "
            f"WHERE {governed_exclusion('n')} RETURN n.content",
            {},
        )

    async def test_an_exclusion_stated_for_another_variable_covers_nothing(self) -> None:
        """An exclusion belongs to a variable. Read without one, a clause about `d` would
        license a scan of every node bound to `n` — the half-exclusion trap one level over."""
        plan = _op(
            "ProduceResults", "`n.content`",
            _op(
                "Filter", "NOT d:KnowledgeEntry AND NOT d:Convention",
                _op(
                    "Expand(All)", "(n)-[anon_0:DEPENDS_ON]->(d)",
                    _op("NodeIndexSeek", "RANGE INDEX n:Entity(fqn) WHERE fqn = $fqn"),
                ),
            ),
        )

        with pytest.raises(GRPCError):
            await _refuse_by_plan(
                _PlannedAs(plan),
                "MATCH (n:Entity {fqn: $fqn})-[:DEPENDS_ON]->(d) "
                "WHERE NOT d:KnowledgeEntry AND NOT d:Convention RETURN n.content",
                {},
            )

    async def test_the_reanalysis_lookup_passes_in_the_shape_the_planner_gives_it(
        self,
    ) -> None:
        def seek() -> dict[str, object]:
            return _op(
                "NodeIndexSeek", "RANGE INDEX n:Entity(project_id) WHERE project_id = $pid",
            )

        plan = _op(
            "ProduceResults", "fqn",
            _op(
                "Projection", "n.fqn AS fqn",
                _op(
                    "Filter",
                    "(cache[n.file_path] = $path OR n:File|CodeModule) AND "
                    "(n:File OR cache[n.path] = $path OR cache[n.file_path] = $path) AND "
                    "(n:CodeModule OR cache[n.path] = $path OR cache[n.file_path] = $path)",
                    _op(
                        "Distinct", "n",
                        _op(
                            "Union", "",
                            _op(
                                "Filter",
                                f"cache[n.file_path] = $path AND {governed_exclusion('n')}",
                                seek(),
                            ),
                            _op(
                                "Filter",
                                f"cache[n.path] = $path AND {governed_exclusion('n')}",
                                seek(),
                            ),
                        ),
                    ),
                ),
            ),
        )

        await _refuse_by_plan(_PlannedAs(plan), "the reanalysis lookup", {})

    async def test_an_expand_that_ends_on_entity_is_not_a_scan(self) -> None:
        """`Filter d:Entity` over an Expand reads nodes an edge reached, not every node."""
        plan = _op(
            "ProduceResults", "`d.fqn`",
            _op(
                "Projection", "d.fqn AS `d.fqn`",
                _op(
                    "Filter", "d:Entity",
                    _op(
                        "Expand(All)", "(a)-[anon_0:DEPENDS_ON]->(d)",
                        _op("NodeIndexSeek", "RANGE INDEX a:Class(fqn) WHERE fqn = $fqn"),
                    ),
                ),
            ),
        )

        await _refuse_by_plan(
            _PlannedAs(plan),
            "MATCH (a:Class {fqn: $fqn})-[:DEPENDS_ON]->(d:Entity) RETURN d.fqn",
            {},
        )

    async def test_a_partitioned_scan_of_every_node_is_read_by_its_name(self) -> None:
        """`PartitionedAllNodesScan` — the one plan here NOT measured on this planner, and it says
        so: the parallel runtime that prints it is enterprise-only, so the name comes from Neo4j's
        operator catalogue rather than from a run. Which is the reason the guard reads the END of
        the operator's name: a prefix test files this as an operator naming no label, and a scan
        of every node then passes because of how it happens to be spelled."""
        plan = _op("ProduceResults", "`n.fqn`", _op("PartitionedAllNodesScan", "n"))

        with pytest.raises(GRPCError) as caught:
            await _refuse_by_plan(_PlannedAs(plan), "a partitioned scan of every node", {})

        assert "AllNodesScan" in str(caught.value.message)

    async def test_a_positive_code_label_beside_entity_is_not_an_exclusion(self) -> None:
        """`n:Entity:Class` plans as an Entity seek under `Filter n:Class` (measured).

        Labels are a SET: nothing in the store stops one node carrying `:Class` and
        `:KnowledgeEntry` at once, so naming a code label says what the query wants, not what
        it will not touch. The guard does not guess the difference; the caller names only the
        code label, or states the exclusion."""
        plan = _op(
            "ProduceResults", "`n.fqn`",
            _op(
                "Filter", "n:Class",
                _op(
                    "NodeIndexSeek",
                    "RANGE INDEX n:Entity(project_id) WHERE project_id = $pid",
                ),
            ),
        )

        with pytest.raises(GRPCError):
            await _refuse_by_plan(
                _PlannedAs(plan), "MATCH (n:Entity:Class {project_id: $pid}) RETURN n.fqn", {},
            )


@pytest.mark.asyncio
class TestAScanOfAnyUniversalMarkerIsAScanOfEveryNode:
    """`:BaseEntity` is on every base-graph node, governed ones included — measured 2026-09-30 on
    the stand: `MATCH (k:KnowledgeEntry) RETURN k:BaseEntity, count(*)` → TRUE 5 685, and 1 781 of
    1 781 `:Convention`. ADR-185 added the label and the guard kept reading only `:Entity` as
    "every node", so the first two plans below — EXPLAIN on the same stand, the same day — passed
    with every governed node under them, while the `:Entity` control beside them was refused.
    """

    @staticmethod
    def _measured(leaf: str, details: str, returned: str = "n.content AS c") -> dict[str, object]:
        return _op(
            "ProduceResults", returned.rsplit(" AS ", 1)[-1],
            _op("Projection", returned, _op("Filter", "n.project_id = $pid", _op(leaf, details))),
        )

    async def test_a_label_scan_of_the_base_marker_is_refused(self) -> None:
        plan = self._measured("NodeByLabelScan", "n:BaseEntity")

        with pytest.raises(GRPCError) as caught:
            await _refuse_by_plan(
                _PlannedAs(plan), "MATCH (n:BaseEntity {project_id: $pid}) RETURN n.content AS c", {},
            )

        message = str(caught.value.message)
        assert ":BaseEntity" in message, message
        for label in sorted(GOVERNED_LABELS):
            assert label in message, message

    async def test_a_text_seek_on_the_base_marker_is_refused(self) -> None:
        plan = self._measured(
            "NodeIndexContainsScan", "TEXT INDEX n:BaseEntity(fqn) WHERE fqn CONTAINS $q",
        )

        with pytest.raises(GRPCError):
            await _refuse_by_plan(
                _PlannedAs(plan),
                "MATCH (n:BaseEntity) USING TEXT INDEX n:BaseEntity(fqn) "
                "WHERE n.fqn CONTAINS $q AND n.project_id = $pid RETURN n.content AS c",
                {},
            )

    async def test_the_base_marker_saying_what_it_skips_passes(self) -> None:
        plan = self._measured(
            "SubtractionNodeByLabelsScan", _subtracted("n:BaseEntity"), returned="n.fqn AS f",
        )

        await _refuse_by_plan(
            _PlannedAs(plan),
            f"MATCH (n:BaseEntity {{project_id: $pid}}) WHERE {governed_exclusion('n')} "
            "RETURN n.fqn AS f",
            {},
        )

    @pytest.mark.parametrize("marker", UNIVERSAL_MARKERS)
    async def test_every_universal_marker_is_judged_without_a_list_in_the_guard(
        self, marker: str,
    ) -> None:
        """Derived from the registry: a marker that joins UNIVERSAL_MARKERS is a scan of every
        node here the day it joins, with nobody editing the guard."""
        with pytest.raises(GRPCError):
            await _refuse_by_plan(
                _PlannedAs(_plan("NodeByLabelScan@neo4j", f"n:{marker}")),
                f"MATCH (n:{marker}) RETURN n.content", {},
            )

    async def test_a_type_narrowed_by_a_universal_marker_is_not_every_node(self) -> None:
        """The control the other way: `MATCH (n:BaseEntity:Class)` walks classes. Measured the
        same day, the planner scans `n:Class` and filters on the marker."""
        plan = _op(
            "ProduceResults", "`n.fqn`",
            _op(
                "Projection", "n.fqn AS `n.fqn`",
                _op("Filter", "n:BaseEntity", _op("NodeByLabelScan", "n:Class")),
            ),
        )

        await _refuse_by_plan(_PlannedAs(plan), "MATCH (n:BaseEntity:Class) RETURN n.fqn", {})


class TestBothHalvesAcceptTheClauseOneOfThemAsksFor:
    """The plan half tells a broad scan to write `WHERE NOT n:KnowledgeEntry AND …`; the text half,
    which `query` runs FIRST, refused any `n:KnowledgeEntry` in the text — the exclusion included.
    So the advice was unusable through the RPC, and no test ran the two halves on one query."""

    @pytest.mark.asyncio
    async def test_the_advice_in_the_refusal_passes_the_text_half(self) -> None:
        repo = _PlannedAs(
            _plan("NodeIndexSeek@neo4j", "RANGE INDEX n:Entity(fqn) WHERE fqn = $fqn"),
        )
        with pytest.raises(GRPCError) as caught:
            await _refuse_by_plan(repo, "MATCH (n:Entity {fqn: $fqn}) RETURN n.fqn /* advice */", {})
        advice = re.search(r"`WHERE ([^`]+)`", str(caught.value.message))
        assert advice is not None, caught.value.message

        _refuse_governed_cypher(
            f"MATCH (n:Entity {{fqn: $fqn}}) WHERE {advice.group(1)} RETURN n.fqn",
        )

    def test_the_rendered_exclusion_passes_the_text_half(self) -> None:
        _refuse_governed_cypher(
            f"MATCH (n:Entity {{project_id: $pid}}) WHERE {governed_exclusion('n')} RETURN n.fqn",
        )

    def test_a_positive_mention_beside_an_exclusion_is_still_refused(self) -> None:
        """The control: reading `NOT n:Label` as an exclusion must not blind the text half to
        the reference standing next to it."""
        with pytest.raises(GRPCError) as caught:
            _refuse_governed_cypher(
                "MATCH (n) WHERE NOT n:Convention AND n:KnowledgeEntry RETURN n.content",
            )

        assert "KnowledgeEntry" in str(caught.value.message)


class TestTheExclusionIsRenderedFromTheRegistry:
    def test_it_names_every_governed_label(self) -> None:
        clause = governed_exclusion("n")

        for label in sorted(GOVERNED_LABELS):
            assert f"NOT n:{label}" in clause

    @pytest.mark.asyncio
    async def test_the_guard_accepts_exactly_what_it_renders(self) -> None:
        """One registry read by both sides: a label joining GOVERNED_LABELS joins the helper's
        clause and the guard's demand together, so neither can fall behind the other."""
        plan = _op(
            "ProduceResults", "`x.fqn`",
            _op(
                "Filter", governed_exclusion("x"),
                _op("NodeIndexSeek", "RANGE INDEX x:Entity(fqn) WHERE fqn = $fqn"),
            ),
        )

        await _refuse_by_plan(_PlannedAs(plan), "rendered exclusion", {})

    def test_it_refuses_a_variable_that_is_not_one(self) -> None:
        """The alias is spliced into Cypher text, so it must be a bare variable name."""
        with pytest.raises(ValueError, match="not a Cypher variable"):
            governed_exclusion("n) DETACH DELETE (m")

    def test_the_every_node_marker_is_the_one_the_registry_names(self) -> None:
        assert ENTITY_MARKER in MARKER_LABELS


@pytest.mark.asyncio
class TestAnExclusionCountsOnlyWhereItHolds:
    """Five plans measured on Neo4j 5.26 (2026-09-14), each carrying the exclusion VERBATIM while
    saying nothing about the rows its broad scan returns — and the licence as first written passed
    all five, because it searched the plan's joined filter text for the clause.

    Worth naming the mistake behind each, because none is exotic: the first two are a missing pair
    of brackets (the planner distributes the OR, and `enforcement._RESOLVE_TARGET_CYPHER` is one
    bracket away from being exactly this); the next two are the clause written on the wrong side of
    an `OPTIONAL MATCH` or a `UNION`; the last is a write that ran before the filter.
    """

    async def test_an_exclusion_inside_an_or_licenses_the_seeks_under_it(self) -> None:
        """`WHERE n.fqn = $t OR n.path = $t AND NOT n:KnowledgeEntry AND NOT n:Convention`.

        Precedence makes that `a OR (b AND …)`, so an entry whose `fqn` matches comes back."""
        distributed = (
            "(NOT n:KnowledgeEntry OR cache[n.fqn] = $t) AND "
            "(NOT n:Convention OR cache[n.fqn] = $t)"
        )
        plan = _op(
            "ProduceResults", "`n.fqn`",
            _op(
                "Projection", "cache[n.fqn] AS `n.fqn`",
                _op(
                    "Filter", distributed,
                    _op(
                        "Distinct", "n",
                        _op(
                            "Union", "",
                            _op(
                                "Filter", "n.path = $t",
                                _op(
                                    "NodeIndexSeek",
                                    "RANGE INDEX n:Entity(project_id) WHERE project_id = $pid, "
                                    "cache[n.project_id]",
                                ),
                            ),
                            _op(
                                "Filter", "cache[n.project_id] = $pid",
                                _op(
                                    "NodeIndexSeek",
                                    "RANGE INDEX n:Entity(fqn) WHERE fqn = $t, cache[n.fqn]",
                                ),
                            ),
                        ),
                    ),
                ),
            ),
        )

        with pytest.raises(GRPCError) as caught:
            await _refuse_by_plan(_PlannedAs(plan), "the same clause, one bracket short", {})

        assert "KnowledgeEntry" in str(caught.value.message)

    async def test_the_same_exclusion_inside_an_or_licenses_an_allnodesscan(self) -> None:
        distributed = (
            "(NOT n:KnowledgeEntry OR cache[n.fqn] = $t) AND "
            "(NOT n:Convention OR cache[n.fqn] = $t)"
        )
        plan = _op(
            "ProduceResults", "`n.fqn`",
            _op(
                "Projection", "cache[n.fqn] AS `n.fqn`",
                _op("Filter", distributed, _op("AllNodesScan", "n")),
            ),
        )

        with pytest.raises(GRPCError) as caught:
            await _refuse_by_plan(_PlannedAs(plan), "label-less, one bracket short", {})

        assert "AllNodesScan" in str(caught.value.message)

    async def test_an_exclusion_in_an_optional_branch_covers_no_scan(self) -> None:
        """`MATCH (n:Entity {project_id: $pid}) OPTIONAL MATCH (n)-[:DEPENDS_ON]->(d) WHERE …`.

        The planner puts the clause in the RHS of an `Apply`, over an `Argument`. The scan is the
        LHS, so its rows never pass through that Filter: a row the Filter rejects still comes out
        of `Optional`, with `d` null."""
        plan = _op(
            "ProduceResults", "`n.fqn`",
            _op(
                "Projection", "cache[n.fqn] AS `n.fqn`",
                _op(
                    "Apply", "",
                    _op(
                        "NodeIndexSeek",
                        "RANGE INDEX n:Entity(project_id) WHERE project_id = $pid",
                    ),
                    _op(
                        "Optional", "n",
                        _op(
                            "CacheProperties", "cache[n.fqn]",
                            _op(
                                "Expand(All)", "(n)-[anon_0:DEPENDS_ON]->(d)",
                                _op(
                                    "Filter", "NOT n:KnowledgeEntry AND NOT n:Convention",
                                    _op("Argument", "n"),
                                ),
                            ),
                        ),
                    ),
                ),
            ),
        )

        with pytest.raises(GRPCError) as caught:
            await _refuse_by_plan(_PlannedAs(plan), "the clause on the optional side", {})

        assert "KnowledgeEntry" in str(caught.value.message)

    async def test_an_exclusion_in_the_other_union_branch_covers_no_scan(self) -> None:
        """One branch states it, the other scans everything — and they share the variable name."""
        def branch(leaf: dict[str, object]) -> dict[str, object]:
            return _op(
                "Projection", "`n.fqn`",
                _op("Projection", "n.fqn AS `n.fqn`", leaf),
            )

        plan = _op(
            "ProduceResults", "`n.fqn`",
            _op(
                "Distinct", "`n.fqn`",
                _op(
                    "Union", "",
                    branch(_op(
                        "SubtractionNodeByLabelsScan", "n:Entity&!KnowledgeEntry&!Convention",
                    )),
                    branch(_op("AllNodesScan", "n")),
                ),
            ),
        )

        with pytest.raises(GRPCError) as caught:
            await _refuse_by_plan(_PlannedAs(plan), "one branch of two", {})

        assert "AllNodesScan" in str(caught.value.message)

    async def test_a_write_under_the_filter_is_not_guarded_by_it(self) -> None:
        """`SET n.touched = 1 WITH n WHERE NOT n:KnowledgeEntry AND NOT n:Convention`.

        The property has landed on every governed node the scan reached; the Filter above only
        decides what comes BACK. A row-passing operator carries the promise down to the scan —
        a write does not, which is why the walk stops at one."""
        plan = _op(
            "ProduceResults", "`n.fqn`",
            _op(
                "Projection", "n.fqn AS `n.fqn`",
                _op(
                    "Filter", "NOT n:KnowledgeEntry AND NOT n:Convention",
                    _op(
                        "SetProperty", "n.touched = $autoint_0",
                        _op(
                            "NodeIndexSeek",
                            "RANGE INDEX n:Entity(project_id) WHERE project_id = $pid",
                        ),
                    ),
                ),
            ),
        )

        with pytest.raises(GRPCError) as caught:
            await _refuse_by_plan(_PlannedAs(plan), "filtered after writing", {})

        assert "KnowledgeEntry" in str(caught.value.message)

    async def test_the_bracketed_clause_still_passes(self) -> None:
        """The control for the first two: `enforcement._RESOLVE_TARGET_CYPHER` as it is written,
        whose five OR-ed property tests sit inside brackets. A guard that refused this would be
        refusing the query the licence exists for."""
        first, *rest = sorted(GOVERNED_LABELS)
        stated = (
            f"NOT n:{first} AND (cache[n.fqn] ENDS WITH $target OR cache[n.fqn] ENDS WITH "
            "$target_dotted OR cache[n.fqn] CONTAINS $target_dotted OR cache[n.name] = $target "
            "OR cache[n.fqn] = $target) AND " + " AND ".join(f"NOT n:{label}" for label in rest)
        )
        plan = _op(
            "ProduceResults", "fqn, name, labels, file_path, start_line",
            _op(
                "Projection", "cache[n.fqn] AS fqn, cache[n.name] AS name",
                _op(
                    "Filter", stated,
                    _op(
                        "NodeIndexSeek",
                        "RANGE INDEX n:Entity(project_id) WHERE project_id = $pid",
                    ),
                ),
            ),
        )

        await _refuse_by_plan(_PlannedAs(plan), "the resolve-target lookup", {})

    async def test_the_clause_reaches_the_scan_across_a_row_passing_operator(self) -> None:
        """The control for the last one, and the reason the reading is a WALK: in
        `enforcement._PATTERNS_FOR_ENTITIES_CYPHER` the planner puts an `Apply` between the Filter
        and the seek (measured), so "the Filter must be the scan's parent" would refuse a query
        that states its exclusion correctly."""
        plan = _op(
            "ProduceResults", "fqn, type",
            _op(
                "Distinct", "fqn, dp.type AS type",
                _op(
                    "Filter", "dp.project_id = $pid AND dp:DetectedPattern",
                    _op(
                        "Expand(All)", "(n)-[anon_0:IMPLEMENTS_PATTERN]->(dp)",
                        _op(
                            "Filter",
                            f"n.project_id = $pid AND {governed_exclusion('n')}",
                            _op(
                                "Apply", "",
                                _op("Unwind", "$fqns AS fqn"),
                                _op(
                                    "NodeIndexSeek",
                                    "RANGE INDEX n:Entity(fqn) WHERE fqn = fqn",
                                ),
                            ),
                        ),
                    ),
                ),
            ),
        )

        await _refuse_by_plan(_PlannedAs(plan), "the patterns lookup", {})


@pytest.mark.asyncio
class TestAScanCanStateItsOwnExclusion:
    """`MATCH (n:Entity) WHERE NOT n:KnowledgeEntry AND NOT n:Convention` has no indexable
    property, so the planner states the exclusion in the SCAN rather than in a Filter — measured
    as `SubtractionNodeByLabelsScan n:Entity&!KnowledgeEntry&!Convention`. Read without this, the
    guard refuses the very clause it asks for."""

    async def test_a_scan_that_subtracts_every_governed_label_passes(self) -> None:
        plan = _op(
            "ProduceResults", "`n.fqn`",
            _op(
                "Projection", "n.fqn AS `n.fqn`",
                _op("SubtractionNodeByLabelsScan", _subtracted("n:Entity")),
            ),
        )

        await _refuse_by_plan(_PlannedAs(plan), "the exclusion inside the scan", {})

    async def test_a_scan_that_subtracts_one_of_them_is_refused(self) -> None:
        """`WHERE NOT n:Convention` alone — measured as `n:Entity&!Convention`. Half an exclusion
        is not a smaller promise; the refusal must ask for the half that is missing and not for
        the one already stated."""
        plan = _op(
            "ProduceResults", "`n.fqn`",
            _op(
                "Projection", "n.fqn AS `n.fqn`",
                _op("SubtractionNodeByLabelsScan", "n:Entity&!Convention"),
            ),
        )

        with pytest.raises(GRPCError) as caught:
            await _refuse_by_plan(_PlannedAs(plan), "half the exclusion", {})

        message = str(caught.value.message)
        assert "KnowledgeEntry" in message, message
        assert "NOT n:Convention" not in message, message


@pytest.mark.asyncio
class TestAFilterNamesLabelsToo:
    async def test_a_governed_label_in_a_filter_disjunction_is_refused(self) -> None:
        """`MATCH (a:Class {fqn: $f})-[:DEPENDS_ON]->(d) WHERE d:Class|KnowledgeEntry` keeps its
        label expression in a Filter, and nothing here scans — so reading labels only from scans
        and seeks lets it through. The text half misses it for the same reason the scan
        disjunction was missed: there is no colon in front of `KnowledgeEntry`."""
        plan = _op(
            "ProduceResults", "`d.fqn`",
            _op(
                "Projection", "cache[d.fqn] AS `d.fqn`",
                _op(
                    "Filter", "d:Class|KnowledgeEntry",
                    _op(
                        "CacheProperties", "cache[d.fqn]",
                        _op(
                            "Expand(All)", "(a)-[anon_0:DEPENDS_ON]->(d)",
                            _op("NodeIndexSeek", "RANGE INDEX a:Class(fqn) WHERE fqn = $f"),
                        ),
                    ),
                ),
            ),
        )

        with pytest.raises(GRPCError) as caught:
            await _refuse_by_plan(_PlannedAs(plan), "a governed label in a filter", {})

        assert "KnowledgeEntry" in str(caught.value.message)


class TestWhatOneFilterPromises:
    """`_top_level_conjuncts` is where "the clause is present" became "the clause holds"."""

    def test_a_conjunction_is_read_as_separate_promises(self) -> None:
        assert _top_level_conjuncts(
            "n.project_id = $pid AND NOT n:KnowledgeEntry AND NOT n:Convention",
        ) == ["n.project_id = $pid", "NOT n:KnowledgeEntry", "NOT n:Convention"]

    def test_a_disjunction_promises_nothing(self) -> None:
        assert _top_level_conjuncts("NOT n:KnowledgeEntry OR cache[n.fqn] = $t") == []

    def test_an_exclusive_disjunction_promises_nothing_either(self) -> None:
        """XOR is a third keyword at the same level, and the planner does print it."""
        assert _top_level_conjuncts("NOT n:KnowledgeEntry XOR cache[n.fqn] = $t") == []

    def test_a_parenthesised_disjunction_is_one_conjunct(self) -> None:
        assert _top_level_conjuncts(
            "(cache[n.fqn] = $t OR cache[n.path] = $t) AND NOT n:Convention",
        ) == ["(cache[n.fqn] = $t OR cache[n.path] = $t)", "NOT n:Convention"]

    def test_a_bracketed_pair_is_two_promises_not_one_opaque_one(self) -> None:
        """The same query, two stores, two renderings — measured 2026-09-14. The dev graph wrote
        the exclusion flat; a freshly seeded store bracketed the pair, and reading the bracketed
        form as one opaque conjunct refused 7 of the 45 live call sites."""
        assert _top_level_conjuncts(
            "cache[n.path] = $path AND (NOT n:Convention AND NOT n:KnowledgeEntry)",
        ) == ["cache[n.path] = $path", "NOT n:Convention", "NOT n:KnowledgeEntry"]

    def test_a_bracketed_disjunction_stays_one_conjunct(self) -> None:
        """The control for the line above: unwrapping must not turn an OR into promises."""
        assert _top_level_conjuncts(
            "(NOT n:Convention OR cache[n.fqn] = $t) AND n.project_id = $pid",
        ) == ["(NOT n:Convention OR cache[n.fqn] = $t)", "n.project_id = $pid"]

    def test_two_bracketed_groups_are_not_one_wrapper(self) -> None:
        """`(a) AND (b)` splits on its own AND; a reader that stripped the outer brackets of the
        whole string would read `a) AND (b` and lose both."""
        assert _top_level_conjuncts("(NOT n:Convention) AND (NOT n:KnowledgeEntry)") == [
            "NOT n:Convention", "NOT n:KnowledgeEntry",
        ]

    def test_a_string_literal_cannot_contribute_a_conjunct(self) -> None:
        """A property compared against text that happens to read like the clause. Nothing the
        planner prints looks like this; a caller's own string literal can."""
        assert _top_level_conjuncts(
            "n.name = 'x AND NOT n:KnowledgeEntry' AND n.project_id = $pid",
        ) == ["n.name = 'x AND NOT n:KnowledgeEntry'", "n.project_id = $pid"]
