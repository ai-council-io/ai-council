"""The prefilter must reach the INDEX, and only a plan assertion can say whether it did.

Neo4j's ``=~`` can use no index, so every pattern scans all entities. The fix narrows with
``CONTAINS <mandatory literal>`` — served by ``NodeIndexContainsScan`` against a TEXT index —
and still confirms with ``=~``. Measured on this project's graph, production query against its
own predecessor: **4.0x**, with identical counts, extrapolating a 29.5-minute rebind to 7.4.

The reason this file exists, rather than a counts-only test:

    AND (lit = '' OR n.fqn CONTAINS lit) AND n.fqn =~ rx      ← 1.0x, plan collapses
    AND n.fqn CONTAINS lit AND n.fqn =~ rx                    ← 4.0x, index scan

**Both forms return exactly the same rows.** A disjunction stops the planner turning CONTAINS
into an index scan, so it silently falls back to a full scan. Measured here as "1.0x speedup"
and by session f2 as 0.14 s against 27.11 s — 194x apart — with zero count mismatches in every
run. Every correctness test passes on the slow form. Every one.

That is the same failure this whole investigation is about: the mechanism does not break, it
goes quiet. A rebind killed at 8 % logged nothing; a guard with no verdict refused nothing; a
prefilter outside the index costs everything and reports success. So the gate has to assert the
PLAN — the one thing that differs.

Requirement stated by session 0d, and it is the difference between fixing 2026's symptom and
leaving the mechanism that regrows it.

## 2026-09-23: the plan is pinned, because the estimate moved (ADR-137)

The count this file was written for stopped reaching the index — on production AND on the local
stand — with the text unchanged: ``CONTAINS`` on a parameter gets a default selectivity, and once a
database holds enough projects the ``project_id`` seek looks cheaper. 325 ms per pattern against
3.6 ms on big-crm. So every pattern query now names its index: ``TEXT_INDEX_HINT`` for a
pattern with a literal, ``PROJECT_INDEX_HINT`` for one without (``CONTAINS ''`` through the text
index reads every indexed entity of every project). Which makes the plans below properties of the
query text — asserted for the link and overlay queries too, which a container could not be made to
plan correctly unpinned.

What this file cannot see: the DRIFT itself. This fixture does not reproduce production's estimates
— with the hint removed from the link query it still plans the text index here (seen 2026-09-23),
so a container cannot tell a pinned query from a lucky one. That the hint is IN the text is pinned
by ``tests/unit/test_graph_service/test_a_pattern_count_pins_its_plan_and_its_time.py``; what this
file adds is that each pinned text, on a real Neo4j, gets the plan its hint names — including the
one plan that must never happen, ``CONTAINS ''`` through the text index.
"""
from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.pattern_matching import (
    mandatory_literal,
    normalize_pattern_for_match,
)
from graph_service.domain.knowledge import counting as knowledge_counting
from graph_service.domain.knowledge import linking as knowledge_linking
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

PID = "11111111-1111-1111-1111-111111111111"

#: Indexes come from the PRODUCTION path, never from a copy here.
#:
#: A test that creates its own index proves the plan against an index the product may not have.
#: This one nearly did: an earlier draft created ``entity_fqn_text`` while production creates
#: ``idx_fqn_text_entity``, so the two agreed only by luck of both being a TEXT index on the
#: same property. Calling ``_ensure_indexes`` means a rename, a removal, or a change of index
#: type in ``repository.py`` shows up here as a failing plan assertion.


@pytest_asyncio.fixture
async def graph_repo(
    neo4j_container: Neo4jContainer,
) -> AsyncGenerator[Neo4jRepository, None]:
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        # Enough nodes that the planner's cost model behaves as it does in production.
        #
        # The size is load-bearing, not decoration: at 401 nodes the planner picked
        # ``NodeIndexScan`` for the link query — reading the whole index instead of seeking
        # into it — because with a store that small the difference does not pay. The live
        # graph holds 55 610 entities and plans a ``NodeIndexContainsScan``. A fixture too
        # small to reproduce the production plan makes this whole file a green light for a
        # query shape nobody has actually checked.
        # Several projects, not one: with a single project_id the planner treats that RANGE
        # index as near-unique and seeks on it instead of using the fqn TEXT index, which is
        # not how it behaves on an install holding 28 projects.
        await repo.query(
            "UNWIND range(0, 20000) AS i "
            "CREATE (n:Entity:File {fqn: $pid + '::file/repo/pkg/mod' + toString(i) + '.py', "
            "project_id: $pid})",
            pid=PID,
        )
        await repo.query(
            "UNWIND range(0, 20000) AS i "
            "CREATE (n:Entity:File {fqn: 'other-' + toString(i % 27) + "
            "'::file/repo/pkg/mod' + toString(i) + '.py', "
            "project_id: 'other-' + toString(i % 27)})",
        )
        await repo.query(
            "CREATE (n:Entity:File {fqn: $pid + '::file/repo/pkg/servicer_target.py', "
            "project_id: $pid})",
            pid=PID,
        )
        # The link query begins ``MATCH (k:KnowledgeEntry {fqn: $k_fqn})``. Without this node
        # that match finds nothing, and a planner reasoning about zero rows downstream is not
        # planning the query the product runs.
        await repo.query(
            "CREATE (k:Entity:KnowledgeEntry {fqn: $fqn, project_id: $pid})",
            fqn=f"{PID}::knowledge/note/x", pid=PID,
        )
        # The product's startup AFTER the data, as on a stand that already holds a graph: it
        # creates the indexes and marks the base nodes :BaseEntity (ADR-185), which the pattern
        # count reads. Run before the data, the raw CREATEs above would stay unmarked and every
        # base count here would be zero.
        await repo._ensure_indexes()  # noqa: SLF001 — the product's own index set, not a copy
        await repo.query("CALL db.awaitIndexes(60000)")
        # The planner reads index statistics that are sampled asynchronously, so without this
        # the same fixture plans differently between runs — the plan assertion below passed and
        # failed on identical data. A flaky plan test is worse than none: it gets muted.
        await repo.query("CALL db.prepareForReplanning()")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _plan_operators(repo: Neo4jRepository, cypher: str, **params: object) -> set[str]:
    """Operator names in the query's plan, read from EXPLAIN rather than from timings.

    Goes to the driver rather than through ``repo.query`` because the plan lives on the result
    SUMMARY, which the repository helper does not surface — it returns rows, and an EXPLAIN
    has none.
    """
    driver = repo._driver  # noqa: SLF001
    assert driver is not None, "the fixture builds the repository with a live driver"

    async with driver.session(database="neo4j") as session:
        result = await session.run(f"EXPLAIN {cypher}", **params)  # type: ignore[arg-type]
        summary = await result.consume()

    names: set[str] = set()

    def walk(plan: object) -> None:
        if not isinstance(plan, dict):
            return
        op = plan.get("operatorType")
        if isinstance(op, str):
            names.add(op)
        for child in plan.get("children") or []:
            walk(child)

    walk(summary.plan)
    return names


def _args(pattern: str) -> tuple[list[str], list[str]]:
    regex = normalize_pattern_for_match(pattern)
    assert regex is not None
    return [regex], [mandatory_literal(regex) or ""]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_the_count_query_reaches_the_text_index(
    graph_repo: Neo4jRepository,
) -> None:
    """The half that is ~91 % of a rebind's cost must be served by the index."""
    regexes, lits = _args("servicer_target")
    assert lits[0], "the fixture pattern must yield a literal, or this test proves nothing"

    ops = await _plan_operators(
        graph_repo, knowledge_counting._COUNT_MATCHES_CYPHER, pid=PID, regexes=regexes, lits=lits,
    )

    assert any("IndexContainsScan" in op for op in ops), (
        f"the prefilter did not reach the index; plan used {sorted(ops)}. "
        "A disjunction around CONTAINS is the usual cause — it costs 194x and changes no result."
    )


def test_the_link_query_carries_the_same_predicate_as_the_count() -> None:
    """The two queries must narrow identically, checked structurally as well as by plan.

    If the two ever diverge, one of them silently returns to a full scan, and no correctness test
    anywhere would notice. The plan tests below settle the index; this settles the predicate.
    """
    predicate = "AND n.fqn CONTAINS lit AND n.fqn =~ rx "

    for query in (
        knowledge_counting._COUNT_MATCHES_CYPHER, knowledge_counting._COUNT_MATCHES_NO_LITERAL_CYPHER,
        knowledge_linking.LINK_DOCUMENTS_CYPHER, knowledge_linking.LINK_DOCUMENTS_NO_LITERAL_CYPHER,
    ):
        assert predicate in query
        # And the parameter that feeds it travels with the same index, or the lists desync.
        assert "$lits[i] AS lit" in query


_PINNED_BY_TEXT = (
    ("count", knowledge_counting._COUNT_MATCHES_CYPHER, {}),
    ("link", knowledge_linking.LINK_DOCUMENTS_CYPHER, {"k_fqn": f"{PID}::knowledge/note/x", "patterns": ["p"]}),
    ("overlay", knowledge_counting._OVERLAY_MATCHES_CYPHER, {"scopes": [PID]}),
)
_PINNED_BY_PROJECT = (
    ("count", knowledge_counting._COUNT_MATCHES_NO_LITERAL_CYPHER, {}),
    ("link", knowledge_linking.LINK_DOCUMENTS_NO_LITERAL_CYPHER,
     {"k_fqn": f"{PID}::knowledge/note/x", "patterns": ["p"]}),
    ("overlay", knowledge_counting._OVERLAY_MATCHES_NO_LITERAL_CYPHER, {"scopes": [PID]}),
)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "cypher", "extra"), _PINNED_BY_TEXT, ids=[case[0] for case in _PINNED_BY_TEXT],
)
async def test_a_pattern_with_a_literal_is_planned_through_the_text_index(
    graph_repo: Neo4jRepository, name: str, cypher: str, extra: dict[str, object],
) -> None:
    regexes, lits = _args("servicer_target")
    assert lits[0], "the fixture pattern must yield a literal, or this test proves nothing"

    ops = await _plan_operators(
        graph_repo, cypher, pid=PID, regexes=regexes, lits=lits, **extra,
    )

    assert "NodeIndexContainsScan" in {op.split("@")[0] for op in ops}, (
        f"{name}: the pinned query did not reach the text index; plan used {sorted(ops)}"
    )


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "cypher", "extra"), _PINNED_BY_PROJECT,
    ids=[case[0] for case in _PINNED_BY_PROJECT],
)
async def test_a_pattern_without_a_literal_is_planned_through_the_project_index(
    graph_repo: Neo4jRepository, name: str, cypher: str, extra: dict[str, object],
) -> None:
    """``CONTAINS ''`` through the text index would read every indexed entity of every project —
    measured on production at more than 100 s for one pattern. This twin must never get that plan,
    whatever the estimates say on the day."""
    ops = {
        op.split("@")[0] for op in await _plan_operators(
            graph_repo, cypher, pid=PID, regexes=[".*::.*mod1[^/]*.*"], lits=[""], **extra,
        )
    }

    assert "NodeIndexContainsScan" not in ops, f"{name}: the text index scans for '' ; plan {ops}"
    assert "NodeIndexSeek" in ops, f"{name}: the project index was not used; plan {ops}"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_pattern_with_no_literal_still_returns_the_right_rows(
    graph_repo: Neo4jRepository,
) -> None:
    """``CONTAINS ''`` is true of every string, so the fallback must be a no-op, not a filter.

    This is what makes the empty string the right sentinel: it keeps the predicate shape — and
    therefore the plan — while asking nothing. ``NULL`` would need a disjunction to guard it,
    and the disjunction is the whole defect.
    """
    rows = await graph_repo.query(
        knowledge_counting._COUNT_MATCHES_NO_LITERAL_CYPHER, pid=PID, regexes=[".*::.*mod1.*"], lits=[""],
    )

    counts = {int(r["idx"]): int(r["cnt"]) for r in rows}
    # mod1, mod1xx… — every node whose number starts with 1, plus none of the others.
    assert counts[0] > 0, "an empty literal must not filter anything out"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_the_prefilter_never_changes_the_answer(
    graph_repo: Neo4jRepository,
) -> None:
    """Counts with and without the literal must agree, pattern by pattern.

    Necessary and — as the plan tests above exist to say — not sufficient. Kept because the
    other direction of failure is real too: a literal that is not mandatory would drop rows
    here, and this is what would catch it.
    """
    for pattern in ("servicer_target", "mod1", "repo/pkg", "file/repo"):
        regexes, lits = _args(pattern)
        with_lit = await graph_repo.query(
            knowledge_counting._COUNT_MATCHES_CYPHER, pid=PID, regexes=regexes, lits=lits,
        )
        # The other plan, the other index: the pinned text-index count and the project seek over
        # the regex alone must agree pattern by pattern.
        without = await graph_repo.query(
            knowledge_counting._COUNT_MATCHES_NO_LITERAL_CYPHER, pid=PID, regexes=regexes, lits=[""],
        )
        assert int(with_lit[0]["cnt"]) == int(without[0]["cnt"]), (
            f"prefilter changed the answer for {pattern!r} — literal {lits[0]!r} is not mandatory"
        )
