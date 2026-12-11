"""An entry longer than one review reads raises no review — no code task, no pair — and is counted instead (KR-49).

A review reads an entry of at most `ENTRY_MAX_CHARS` whole; a longer one is closed `could_not_review` by the
orchestrator after it was taken, and the take is spent from the project's daily budget. So the sweep does not
raise one: the condition stands in the statements that choose what to raise, on the entry's stored length
(`content_chars`), and the sweep writes how many such entries the project holds on its review state, where the
health read finds it.

WHAT TURNS THESE RED: the condition taken off the code tasks (own positions, the old base) or off the pairs (the
listing, either entry of a pair, the turn of a standing pair); a limit read as ``>=``; the count not written, or
written for history or a deleted entry; a pass over many such entries running more statements than a pass
without them.

What it does not see: the writers of `content_chars` — `tests/unit/test_graph_service/
test_every_body_write_states_its_length.py` holds them — and the orchestrator's own check of size at take,
which stays for an entry that grew after its request was raised.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_PAIR
from ai_council_shared.knowledge_review import ENTRY_MAX_CHARS
from graph_service.domain.claim_pairs import (
    PairAsk,
    entries_to_pair,
    raise_pair_candidates,
)
from graph_service.domain.claim_review_queue import knowledge_review_health
from graph_service.domain.claim_reviews import (
    REASON_CODE_CHANGED,
    REASON_OLD_BASE,
    REASON_SIMILAR_ENTRY,
    Reading,
    RequestSpec,
    _raise,
    review_state_fqn,
    sweep_claim_reviews,
)
from graph_service.domain.provenance import PROVENANCE_SOURCE, SOURCE_DISTILL
from neo4j import AsyncGraphDatabase

from tests.integration.test_the_old_base_is_queued_most_delivered_first_neo4j import (
    MAIN,
    PID,
    QUIET,
    _entry,
    _function,
    _written,
    graph,  # noqa: F401 — the fixture, used by name
)
from tests.neo4j_work import WorkCountingRepository
from tests.scale_profile import HEADROOM, OVERSIZED_ENTRIES_LARGEST

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-07", "R-KR-50")]

#: Longer than one review reads, and exactly as long as it reads — the second is reviewed.
OVER = ENTRY_MAX_CHARS + 1
AT_THE_LIMIT = ENTRY_MAX_CHARS


async def _sized(repo: Neo4jRepository, name: str, chars: int, **props: Any) -> str:  # noqa: ANN401
    """An entry of ``main`` whose text is ``chars`` characters, its length stored as the product's writers store it."""
    fqn = await _entry(repo, name, **props)
    body = f"{name}: `f` adds one ".ljust(chars, "x")
    await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $f}) SET k.content = $body, k.content_chars = $chars",
        f=fqn, body=body, chars=len(body),
    )
    return fqn


async def _pass(repo: Neo4jRepository, *, reading: Reading | None = None) -> Any:  # noqa: ANN401
    return await sweep_claim_reviews(
        repo, project_id=PID, quiet_window=QUIET, code_quiet_window=timedelta(0), reading=reading,
    )


async def _raised(repo: Neo4jRepository) -> dict[str, tuple[str, ...]]:
    """Every request of the project by the short name of its entry (and of the other entry, for a pair)."""
    rows = await repo.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid}) "
        "RETURN r.entry_fqn AS e, coalesce(r.other_entry_fqn, '') AS o, r.reasons AS reasons",
        pid=PID,
    )
    return {
        "+".join(part.rsplit("/", 1)[-1] for part in (str(r["e"]), str(r["o"])) if part): tuple(r["reasons"])
        for r in rows
    }


async def _counted(repo: Neo4jRepository) -> Any:  # noqa: ANN401
    rows = await repo.query(
        "MATCH (s:KnowledgeReviewState {fqn: $f}) RETURN s.oversized_entries AS n, s.oversized_at AS at",
        f=review_state_fqn(PID),
    )
    return (rows[0]["n"], bool(rows[0]["at"])) if rows else None


class TestNoCodeTask:
    async def test_the_old_base_is_not_asked_about_an_entry_longer_than_one_review_reads(
        self, graph: Neo4jRepository,  # noqa: F811
    ) -> None:
        await _sized(graph, "over", OVER)
        await _sized(graph, "at-limit", AT_THE_LIMIT)
        await _entry(graph, "short")

        report = await _pass(graph, reading=Reading({}))

        assert report.found == {REASON_OLD_BASE: 2}
        assert await _raised(graph) == {"at-limit": (REASON_OLD_BASE,), "short": (REASON_OLD_BASE,)}

    async def test_code_moved_under_an_entry_longer_than_one_review_reads_raises_nothing(
        self, graph: Neo4jRepository,  # noqa: F811
    ) -> None:
        """Detection 0 keeps the code each entry names; the move of that code then asks about every entry it
        moved under — but the one no review reads whole."""
        await _sized(graph, "over", OVER, documents=True)
        await _sized(graph, "at-limit", AT_THE_LIMIT, documents=True)
        await _pass(graph)
        await _function(graph, "fp-2")

        await _pass(graph)

        assert await _raised(graph) == {"at-limit": (REASON_CODE_CHANGED,)}


async def _new(repo: Neo4jRepository, name: str, chars: int | None = None) -> str:
    """An entry written after the project began comparing: news, listed to pair."""
    fqn = await (_sized(repo, name, chars) if chars else _entry(repo, name))
    await _written(repo, fqn, datetime.now(UTC).isoformat())
    return fqn


async def _ask(repo: Neo4jRepository, entry: str, *candidates: tuple[str, float]) -> Any:  # noqa: ANN401
    rows = await repo.query("MATCH (k:KnowledgeEntry {fqn: $e}) RETURN k.content_hash AS h", e=entry)
    return await raise_pair_candidates(
        repo, project_id=PID, quiet_window=timedelta(0),
        asks=[PairAsk(entry_fqn=entry, line_fqn=MAIN, entry_hash=str(rows[0]["h"]), candidates=candidates)],
    )


class TestNoPair:
    async def test_the_listing_to_pair_leaves_out_an_entry_longer_than_one_review_reads(
        self, graph: Neo4jRepository,  # noqa: F811
    ) -> None:
        await _pass(graph)
        await _new(graph, "over-new", OVER)
        await _new(graph, "short-new")

        items, _ = await entries_to_pair(graph, project_id=PID, quiet_window=timedelta(0))

        assert [i.entry_fqn.rsplit("/", 1)[-1] for i in items] == ["short-new"]

    async def test_a_neighbour_longer_than_one_review_reads_is_not_paired(
        self, graph: Neo4jRepository,  # noqa: F811
    ) -> None:
        over_old = await _sized(graph, "over-old", OVER)
        short_old = await _entry(graph, "short-old")
        await _pass(graph)
        short_new = await _new(graph, "short-new")

        outcome = await _ask(graph, short_new, (over_old, 0.99), (short_old, 0.9))

        assert (outcome.raised, await _raised(graph)) == (1, {"short-new+short-old": (REASON_SIMILAR_ENTRY,)})

    async def test_an_entry_longer_than_one_review_reads_asked_about_raises_no_pair(
        self, graph: Neo4jRepository,  # noqa: F811
    ) -> None:
        """Listed while it was short, grown before the pairs were raised: asked about, it raises nothing."""
        short_old = await _entry(graph, "short-old")
        await _pass(graph)
        over_new = await _new(graph, "over-new", OVER)

        outcome = await _ask(graph, over_new, (short_old, 0.9))

        assert (outcome.raised, await _raised(graph)) == (0, {})

    async def test_a_standing_pair_is_not_turned_onto_an_entry_longer_than_one_review_reads(
        self, graph: Neo4jRepository,  # noqa: F811
    ) -> None:
        """A pending pair asked about its older entry is turned onto the newer by the sweep — a raise. Either
        entry too long for one review — the newer one, or the older one it is asked about: the pair stands as it
        was; the control, two short entries, is turned."""
        older = await _entry(graph, "older")
        over_older = await _sized(graph, "over-older", OVER)
        over_newer = await _new(graph, "over-newer", OVER)
        short_newer = await _new(graph, "short-newer")
        short_later = await _new(graph, "short-later")
        stamp = datetime.now(UTC).isoformat()
        await _raise(graph, PID, [
            _pair_about(older, over_newer), _pair_about(over_older, short_later), _pair_about(older, short_newer),
        ], stamp)

        report = await _pass(graph)

        assert report.pairs_reoriented == 1
        assert set(await _raised(graph)) == {
            "older+over-newer", "over-older+short-later", "older+short-newer", "short-newer+older",
        }


def _pair_about(entry: str, other: str) -> RequestSpec:
    return RequestSpec(
        entry_fqn=entry, line_fqn=MAIN, incarnation="1", entry_hash="h1", code_signature="",
        reasons=(REASON_SIMILAR_ENTRY,), not_before="", task=KNOWLEDGE_REVIEW_TASK_PAIR,
        other_entry_fqn=other, other_entry_hash="h1",
    )


class TestTheCount:
    async def test_the_sweep_counts_the_entries_no_review_reads_and_the_health_read_names_them(
        self, graph: Neo4jRepository,  # noqa: F811
    ) -> None:
        await _sized(graph, "over-1", OVER)
        await _sized(graph, "over-2", OVER * 3)
        await _sized(graph, "at-limit", AT_THE_LIMIT)
        await _sized(graph, "history", OVER, **{PROVENANCE_SOURCE: SOURCE_DISTILL})
        deleted = await _sized(graph, "deleted", OVER)
        await graph.query("MATCH (k:KnowledgeEntry {fqn: $f}) SET k.deleted_at = '2026-11-01T00:00:00Z'", f=deleted)
        assert [h for h in await knowledge_review_health(graph) if h.project_id == PID] == [], (
            "control: no pass, nothing to read"
        )

        await _pass(graph)

        assert await _counted(graph) == (2, True)
        [health] = [h for h in await knowledge_review_health(graph) if h.project_id == PID]
        assert (health.oversized_entries, bool(health.oversized_at)) == (2, True)

    async def test_a_pass_that_finds_none_writes_zero(self, graph: Neo4jRepository) -> None:  # noqa: F811
        await _sized(graph, "at-limit", AT_THE_LIMIT)

        await _pass(graph)

        assert await _counted(graph) == (0, True)


#: Ten times the largest project's count of entries too long for one review.
OVERSIZED_AT_TEN_TIMES = HEADROOM * OVERSIZED_ENTRIES_LARGEST


async def test_a_pass_over_ten_times_the_largest_count_raises_nothing_and_runs_no_more_statements(
    graph: Neo4jRepository,  # noqa: F811
    neo4j_container: Any,  # noqa: ANN401
) -> None:
    """Every one bound to code that moved and listed to pair, ten times the largest project's count: nothing is
    raised for them, the listing hands out none, and the pass runs the statements a pass without them runs."""
    counting = WorkCountingRepository(
        AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password")),
    )
    try:
        await _entry(graph, "short", documents=True)
        await _pass(graph)
        await _function(graph, "fp-2")
        async with counting.counting(PID) as without:
            await sweep_claim_reviews(counting, project_id=PID, quiet_window=QUIET, code_quiet_window=timedelta(0))
        await graph.query("MATCH (r:ClaimReviewRequest) DETACH DELETE r")
        await _function(graph, "fp-1")
        for i in range(OVERSIZED_AT_TEN_TIMES):
            await _new(graph, f"over-{i:04d}", OVER)
            await graph.query(
                "MATCH (k:KnowledgeEntry {fqn: $k}), (f:Function {fqn: $f}) MERGE (k)-[:DOCUMENTS]->(f)",
                k=f"{PID}::knowledge/note/over-{i:04d}", f=f"{PID}::python_function/m.f",
            )
        await _pass(graph)
        await _function(graph, "fp-2")

        async with counting.counting(PID) as over:
            await sweep_claim_reviews(counting, project_id=PID, quiet_window=QUIET, code_quiet_window=timedelta(0))

        assert await _raised(graph) == {"short": (REASON_CODE_CHANGED,)}
        listed, _ = await entries_to_pair(graph, project_id=PID, quiet_window=timedelta(0))
        assert not [i for i in listed if "/over-" in i.entry_fqn]
        assert await _counted(graph) == (OVERSIZED_AT_TEN_TIMES, True)
        assert over.statements_beyond(without) == {}, f"{over} against {without}"
    finally:
        await counting.close()


async def test_the_start_gives_every_entry_without_a_length_the_length_of_its_body(
    graph: Neo4jRepository,  # noqa: F811
) -> None:
    """Entries written before KR-49 get their length, a body beyond the basic plane counted as `len` counts it; one
    that has a length keeps it; the second start finds none."""
    from graph_service.domain.entry_length import complete_content_chars  # noqa: PLC0415

    old = await _entry(graph, "old")
    await graph.query("MATCH (k:KnowledgeEntry {fqn: $f}) SET k.content = $c REMOVE k.content_chars", f=old, c="ab😀")
    empty = await _entry(graph, "empty")
    await graph.query("MATCH (k:KnowledgeEntry {fqn: $f}) REMOVE k.content, k.content_chars", f=empty)
    kept = await _entry(graph, "kept")
    await graph.query("MATCH (k:KnowledgeEntry {fqn: $f}) SET k.content_chars = 7", f=kept)

    first, second = await complete_content_chars(graph), await complete_content_chars(graph)

    rows = await graph.query("MATCH (k:KnowledgeEntry) RETURN k.fqn AS f, k.content_chars AS n")
    lengths = {str(r["f"]).rsplit("/", 1)[-1]: r["n"] for r in rows}
    assert lengths == {"old": len("ab😀"), "empty": 0, "kept": 7}
    assert (first, second) == (2, 0)
