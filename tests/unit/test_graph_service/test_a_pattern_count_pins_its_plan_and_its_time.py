"""A pattern's count asks for the plan it needs, and ends in time whatever the pattern is.

## What production showed (2026-09-23, big-crm, read-only)

Two defects, either of which alone kept the knowledge rebind from binding anything there:

1. **The planner stopped using the fqn TEXT index.** ``CONTAINS $lit`` gets a default selectivity,
   so once a database holds enough projects the ``project_id`` RANGE seek looks cheaper: estimate
   53 634 rows against the index's 142 000, actual 176 712 against a few hundred. Full corpus,
   1 959 literal-bearing patterns: 325 ms per pattern as deployed (196 paired samples) against
   3.6 ms with the index pinned — ~700 s against 19.6 s, identical counts on every paired sample.
   The local stand had drifted the same way (70 753 entities, 89 ms against 18 ms), so the plan
   the 2026-08-23 fix was verified with was no longer the plan anywhere.
2. **One count never ended, and it stood at the head of every pass.** An entry whose only pattern
   is ``.*`` matches all 176 712 entities, and the container collapse compares every match with
   every matched module: not finished after five minutes. The entry had never been decided, so the
   least-recently-bound order put it FIRST, the activity was killed on it at two minutes, it was
   never stamped — and the next pass started with it again. Zero entries rebound per pass.

So a count pins its plan, and each count is bounded by its own time: one that cannot finish is
recorded ``unknown`` — the entry is still decided and stamped, and the frontier moves on.

What these tests cannot see: the PLAN itself. A fake answers whatever query it is sent, so the
unit level pins what the product ASKS for; that Neo4j honours the hint is asserted against a real
database in ``tests/integration/test_prefilter_uses_the_index_neo4j.py``.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import pathlib
import time
from typing import Any

import pytest
from graph_service import repository
from graph_service.domain import pattern_matching, rebind_budget
from graph_service.domain.knowledge import counting as knowledge_counting
from graph_service.domain.knowledge import linking as knowledge_linking
from graph_service.domain.knowledge import queries as knowledge_queries
from graph_service.domain.pattern_bindings import BOUND, COUNT_UNKNOWN, UNKNOWN

PID = "proj"
WITH_LITERAL = "OrderService"
#: A stem too short to be worth a prefilter (`MIN_PREFILTER_LITERAL`). Until 2026-09-30 this was
#: ``FieldMultiRelate*``, whose ``*`` becomes the class ``[^/]*`` — and the scanner then refused
#: every class; it reads past one now, so that pattern has its literal and the index serves it.
WITHOUT_LITERAL = "K3*"
EVERYTHING = ".*"


def _rx(pattern: str) -> str:
    regex = pattern_matching.normalize_pattern_for_match(pattern)  # noqa: SLF001 — the producer's own normaliser
    assert regex is not None, pattern
    return regex


def test_the_fixture_patterns_are_what_their_names_say() -> None:
    """Every test below is only as good as this split, so it is checked, not assumed."""
    assert pattern_matching.mandatory_literal(_rx(WITH_LITERAL))
    assert not pattern_matching.mandatory_literal(_rx(WITHOUT_LITERAL))
    assert not pattern_matching.mandatory_literal(_rx(EVERYTHING))


class _Graph:
    """Answers the queries a count, a link and a decision send, in the producers' row shapes.

    ``hang`` holds regexes whose count never comes back — the ``.*`` of production. Everything
    sent is recorded, so a test asserts on what the store was ASKED, which a fake cannot invent.
    """

    def __init__(
        self,
        *,
        counts: dict[str, int] | None = None,
        hang: frozenset[str] = frozenset(),
        entries: dict[str, list[str]] | None = None,
    ) -> None:
        self.counts = counts or {}
        self.hang = hang
        self.entries = entries or {}
        self.asked: list[tuple[str, list[str]]] = []
        self.stored: dict[str, list[dict[str, Any]]] = {}
        self.touched: list[str] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        if "RETURN k.fqn AS fqn, k.affected_patterns AS patterns" in cypher:
            return [
                {"fqn": fqn, "patterns": json.dumps(patterns)}
                for fqn, patterns in self.entries.items()
            ]
        regexes = [str(rx) for rx in params.get("regexes") or []]
        if cypher in (knowledge_counting._COUNT_MATCHES_CYPHER, knowledge_counting._COUNT_MATCHES_NO_LITERAL_CYPHER):  # noqa: SLF001
            self.asked.append((cypher, regexes))
            if any(rx in self.hang for rx in regexes):
                await asyncio.Event().wait()
            return [{"idx": i, "cnt": self.counts.get(rx, 1)} for i, rx in enumerate(regexes)]
        if cypher in (knowledge_linking.LINK_DOCUMENTS_CYPHER, knowledge_linking.LINK_DOCUMENTS_NO_LITERAL_CYPHER):
            self.asked.append((cypher, regexes))
            # The entry's links are replaced here (ADR-193): the old ones go inside this statement.
            self.touched.append(str(params["k_fqn"]))
            patterns = [str(p) for p in params.get("patterns") or []]
            return [{
                "per_pattern": [{"pattern": p, "bound": 1, "examples": []} for p in patterns],
                "linked": len(patterns),
            }]
        if cypher == knowledge_queries.RELEASE_DOCUMENTS_CYPHER:
            self.touched.append(str(params["k_fqn"]))
            return [{"linked": 0}]
        if cypher == knowledge_linking._STORE_BINDINGS_CYPHER:  # noqa: SLF001
            self.stored[str(params["fqn"])] = json.loads(str(params["bindings"]))
            return []
        return []


def _verdicts(stored: list[dict[str, Any]]) -> dict[str, tuple[int, str]]:
    return {str(b["pattern"]): (int(b["matched"]), str(b["verdict"])) for b in stored}


# ---------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------


class TestThePlanIsAskedFor:
    @pytest.mark.asyncio
    async def test_a_pattern_with_a_literal_is_counted_through_the_text_index(self) -> None:
        graph = _Graph()

        await knowledge_counting.count_pattern_matches(graph, PID, [WITH_LITERAL])  # type: ignore[arg-type]

        [(cypher, regexes)] = graph.asked
        assert regexes == [_rx(WITH_LITERAL)]
        assert knowledge_counting.BASE_TEXT_INDEX_HINT in cypher, (
            "left to the planner, a CONTAINS on a parameter loses to the project_id seek once the "
            "database holds enough projects — 325 ms per pattern on big-crm against 3.6 ms pinned; "
            "and through the index shared with every overlay it walks the overlays too — 217 157 "
            "entries for 3 487 base ones on the stand, 2026-09-29"
        )

    @pytest.mark.asyncio
    async def test_a_pattern_without_a_literal_is_pinned_to_the_project_seek(self) -> None:
        """Through the text index, ``CONTAINS ''`` walks every indexed entity of EVERY project:
        measured on production at more than 100 s for one pattern, where the project seek takes
        0.3 s. Left unpinned, the planner decides which of the two it gets — so it is pinned too."""
        graph = _Graph()

        await knowledge_counting.count_pattern_matches(graph, PID, [WITHOUT_LITERAL])  # type: ignore[arg-type]

        [(cypher, _regexes)] = graph.asked
        assert knowledge_counting.BASE_TEXT_INDEX_HINT not in cypher
        assert knowledge_counting.TEXT_INDEX_HINT not in cypher
        assert knowledge_counting.PROJECT_INDEX_HINT in cypher

    def test_the_two_plans_of_each_query_differ_only_by_the_hint(self) -> None:
        """Two texts for one question drift unless one is derived from the other."""
        # The base readers go through the base-only index; the overlay reader cannot — its answer
        # IS the overlays — and keeps the shared one.
        pairs = (
            (
                knowledge_counting._COUNT_MATCHES_CYPHER,  # noqa: SLF001
                knowledge_counting._COUNT_MATCHES_NO_LITERAL_CYPHER,  # noqa: SLF001
                knowledge_counting.BASE_TEXT_INDEX_HINT,
            ),
            (
                knowledge_linking.LINK_DOCUMENTS_CYPHER,
                knowledge_linking.LINK_DOCUMENTS_NO_LITERAL_CYPHER,
                knowledge_counting.BASE_TEXT_INDEX_HINT,
            ),
            (
                knowledge_counting._OVERLAY_MATCHES_CYPHER,  # noqa: SLF001
                knowledge_counting._OVERLAY_MATCHES_NO_LITERAL_CYPHER,  # noqa: SLF001
                knowledge_counting.TEXT_INDEX_HINT,
            ),
        )
        for by_text, by_project, hint in pairs:
            assert by_text.count(hint) == 1
            assert knowledge_counting.PROJECT_INDEX_HINT not in by_text
            assert by_text.replace(hint, knowledge_counting.PROJECT_INDEX_HINT) == by_project

    def test_the_base_readers_match_only_base_nodes(self) -> None:
        """A hint names an index on a label the pattern must carry; a base reader that matched
        plain ``n:Entity`` could not be pinned to the base index at all."""
        for cypher in (knowledge_counting._COUNT_MATCHES_CYPHER, knowledge_linking.LINK_DOCUMENTS_CYPHER):  # noqa: SLF001
            assert "(n:Entity:BaseEntity {project_id: $pid})" in cypher

    def test_each_hint_names_an_index_the_repository_creates(self) -> None:
        """A hint on an index nobody creates is an error on every count, not a slow one."""
        source = pathlib.Path(inspect.getsourcefile(repository) or "").read_text(encoding="utf-8")
        assert "CREATE TEXT INDEX idx_fqn_text_entity IF NOT EXISTS " in source
        assert '"FOR (n:Entity) ON (n.fqn)"' in source
        assert knowledge_counting.TEXT_INDEX_HINT.strip() == "USING TEXT INDEX n:Entity(fqn)"
        assert "CREATE TEXT INDEX idx_fqn_text_base IF NOT EXISTS " in source
        assert 'f"FOR (n:{BASE_ENTITY_MARKER}) ON (n.fqn)"' in source
        assert knowledge_counting.BASE_TEXT_INDEX_HINT.strip() == "USING TEXT INDEX n:BaseEntity(fqn)"
        assert '"FOR (n:Entity) ON (n.project_id)"' in source
        assert knowledge_counting.PROJECT_INDEX_HINT.strip() == "USING INDEX n:Entity(project_id)"

    @pytest.mark.asyncio
    async def test_an_entry_whose_kept_patterns_all_carry_a_literal_links_through_the_index(
        self,
    ) -> None:
        graph = _Graph()

        await knowledge_linking._link_and_record(graph, PID, "k1", [WITH_LITERAL, "InvoiceRepository"])  # type: ignore[arg-type]  # noqa: SLF001

        links = [cypher for cypher, _ in graph.asked if "MERGE (k)-[r:DOCUMENTS]" in cypher]
        assert links == [knowledge_linking.LINK_DOCUMENTS_CYPHER]

    @pytest.mark.asyncio
    async def test_one_kept_pattern_without_a_literal_keeps_the_whole_entry_off_the_index(
        self,
    ) -> None:
        """The entry is linked in ONE query so ``linked`` stays a distinct count over the union;
        splitting it would double-count an entity two patterns share."""
        graph = _Graph()

        await knowledge_linking._link_and_record(graph, PID, "k1", [WITH_LITERAL, WITHOUT_LITERAL])  # type: ignore[arg-type]  # noqa: SLF001

        links = [(c, r) for c, r in graph.asked if "MERGE (k)-[r:DOCUMENTS]" in c]
        assert links == [
            (knowledge_linking.LINK_DOCUMENTS_NO_LITERAL_CYPHER, [_rx(WITH_LITERAL), _rx(WITHOUT_LITERAL)]),
        ]


class _Overlays:
    """Answers the overlay lookup: one live branch, and every pattern found on it."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, list[str]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        if cypher == knowledge_counting._BRANCH_OVERLAYS_CYPHER:  # noqa: SLF001
            return [{"repo_id": "r1", "name": "PROJ-1"}]
        overlay_reads = (
            knowledge_counting._OVERLAY_MATCHES_CYPHER,  # noqa: SLF001
            knowledge_counting._OVERLAY_MATCHES_NO_LITERAL_CYPHER,  # noqa: SLF001
        )
        if cypher in overlay_reads:
            regexes = [str(rx) for rx in params["regexes"]]
            self.asked.append((cypher, regexes))
            scopes = list(params["scopes"])
            return [{"idx": i, "hit": scopes} for i in range(len(regexes))]
        return []


@pytest.mark.asyncio
async def test_the_overlay_lookup_routes_each_pattern_by_its_literal() -> None:
    """Two groups, one per plan, and every answer back under the pattern it belongs to — a
    misrouted index would hand one pattern's branches to another."""
    graph = _Overlays()
    unmatched = [(WITHOUT_LITERAL, _rx(WITHOUT_LITERAL)), (WITH_LITERAL, _rx(WITH_LITERAL))]

    found = await knowledge_counting._branches_carrying(graph, PID, unmatched)  # type: ignore[arg-type]  # noqa: SLF001

    assert sorted(graph.asked) == sorted([
        (knowledge_counting._OVERLAY_MATCHES_CYPHER, [_rx(WITH_LITERAL)]),  # noqa: SLF001
        (knowledge_counting._OVERLAY_MATCHES_NO_LITERAL_CYPHER, [_rx(WITHOUT_LITERAL)]),  # noqa: SLF001
    ])
    assert found == {WITH_LITERAL: ("PROJ-1",), WITHOUT_LITERAL: ("PROJ-1",)}


# ---------------------------------------------------------------------------
# The time
# ---------------------------------------------------------------------------


class TestEveryCountEndsInTime:
    @pytest.mark.asyncio
    async def test_a_count_that_cannot_finish_is_unknown_and_its_neighbours_are_not(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        graph = _Graph(counts={_rx(WITH_LITERAL): 3}, hang=frozenset({_rx(EVERYTHING)}))
        monkeypatch.setattr(knowledge_counting, "PATTERN_COUNT_BUDGET_S", 0.05)

        started = time.monotonic()
        counts = await asyncio.wait_for(
            knowledge_counting._count_normalised_matches(  # noqa: SLF001
                graph, PID,  # type: ignore[arg-type]
                [(EVERYTHING, _rx(EVERYTHING)), (WITH_LITERAL, _rx(WITH_LITERAL))],
                context="k1",
            ),
            timeout=5,
        )

        assert counts == [COUNT_UNKNOWN, 3], (
            "one pattern that cannot be counted must not take its neighbours' counts with it"
        )
        assert time.monotonic() - started < 2

    @pytest.mark.asyncio
    async def test_the_entry_is_still_decided_and_stamped(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The stamp is what moves an entry off the head of the next pass. Without it the entry
        that could not be counted is the first one every pass reaches, forever."""
        graph = _Graph(hang=frozenset({_rx(EVERYTHING)}))
        monkeypatch.setattr(knowledge_counting, "PATTERN_COUNT_BUDGET_S", 0.05)

        await asyncio.wait_for(
            knowledge_linking._link_and_record(graph, PID, "k1", [EVERYTHING, WITH_LITERAL]),  # type: ignore[arg-type]  # noqa: SLF001
            timeout=5,
        )

        assert _verdicts(graph.stored["k1"]) == {
            EVERYTHING: (COUNT_UNKNOWN, UNKNOWN),
            WITH_LITERAL: (1, BOUND),
        }
        linked = [r for c, r in graph.asked if "MERGE (k)-[r:DOCUMENTS]" in c]
        assert linked == [[_rx(WITH_LITERAL)]], "the countable pattern is linked as before"

    @pytest.mark.asyncio
    async def test_a_count_that_does_finish_is_not_cut(self) -> None:
        """The control: with the default bound, an ordinary count is untouched."""
        graph = _Graph(counts={_rx(WITH_LITERAL): 4})

        counts = await knowledge_counting._count_normalised_matches(  # noqa: SLF001
            graph, PID, [(WITH_LITERAL, _rx(WITH_LITERAL))], context="k1",  # type: ignore[arg-type]
        )

        assert counts == [4]

    def test_the_bound_leaves_room_under_the_rebind_budget(self) -> None:
        """One uncountable pattern may cost a pass its bound, never the pass."""
        assert knowledge_counting.PATTERN_COUNT_BUDGET_S * 4 <= rebind_budget.REBIND_BUDGET_S

    @pytest.mark.asyncio
    async def test_the_public_counter_leaves_out_what_it_could_not_count(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Absent means "not counted" to its readers; a zero would say "matched nothing", and
        the ticket diagnosis would then tell its reader the code is not in this project."""
        graph = _Graph(counts={_rx(WITH_LITERAL): 2}, hang=frozenset({_rx(EVERYTHING)}))
        monkeypatch.setattr(knowledge_counting, "PATTERN_COUNT_BUDGET_S", 0.05)

        counts = await asyncio.wait_for(
            knowledge_counting.count_pattern_matches(graph, PID, [EVERYTHING, WITH_LITERAL]),  # type: ignore[arg-type]
            timeout=5,
        )

        assert counts == {WITH_LITERAL: 2}
