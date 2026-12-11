"""A pair task compares the texts its line reads (ADR-233 BR-D5; BR-4.4d-2b).

With revisions an entry has a text per line, and the pair side of knowledge review takes each line's:

- the listing of entries to compare (`claim_pairs.entries_to_pair`) hands an entry edited on a branch out on that
  branch, at the branch's text and by the time that text was written — news, not the old base — and once compared
  there it is not handed out again; one the branch deleted is not handed out there;
- the first comparing pass marks the old base compared at the text each line reads (`_initialise_pair_scans`);
- a raise (`raise_pair_candidates`) takes the ask's entry and its neighbours at their texts on the ask's line, and
  asks about the newer of the two texts;
- a standing pair is turned round by the times of the texts its line reads (`_reoriented_pairs`);
- the queue weighs a run's material by the texts the lease's line reads (`lease_claim_reviews`).

The texts are written by the product's edit (`update_knowledge` / `delete_knowledge` on the writer's line, with
) over a real git history swept and settled by
the sweep's own passes. Each case is on an input where the head answers differently.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from graph_service.domain import visibility
from graph_service.domain.anchors import complete_anchors_for_repo
from graph_service.domain.claim_pairs import (
    PairAsk,
    entries_to_pair,
    raise_pair_candidates,
)
from graph_service.domain.claim_review_queue import lease_claim_reviews
from graph_service.domain.claim_reviews import (
    PAIR_SCANNED,
    PairSpec,
    _reoriented_pairs,
    raise_pair_reviews,
    sweep_claim_reviews,
)
from graph_service.domain.knowledge.lifecycle import delete_knowledge

from tests.integration import test_a_reader_gets_the_revision_of_its_nearest_line_neo4j as reader_world
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import (
    AUTHOR,
    PID,
    REPO,
    _hash,
    _main_with_an_entry,
    _World,
    _write,
)
from tests.integration.test_the_review_sweep_takes_the_text_of_each_line_neo4j import (
    _edit_on,
    _lines_are_worked_on,
    _seen_hash,
    _sweep,
)

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph


async def _listed(graph: Neo4jRepository) -> dict[tuple[str, str], str]:
    """What the listing hands out: (entry, line name) → the hash it is to be compared at."""
    items, _ = await entries_to_pair(graph, project_id=PID, quiet_window=timedelta(0))
    names = {str(r["fqn"]): str(r["name"]) for r in await graph.query(
        "MATCH (b:Branch {project_id: $pid}) RETURN b.fqn AS fqn, b.name AS name", pid=PID,
    )}
    return {(item.entry_fqn, names[item.line_fqn]): item.entry_hash for item in items}


async def _line(graph: Neo4jRepository, name: str) -> dict[str, Any]:
    rows = await graph.query(
        "MATCH (b:Branch {project_id: $pid, name: $name}) "
        "RETURN b.fqn AS fqn, coalesce(b.incarnation, '1') AS incarnation", pid=PID, name=name,
    )
    return dict(rows[0])


async def _scanned(graph: Neo4jRepository, entry: str, name: str) -> str | None:
    rows = await graph.query(
        f"MATCH (:KnowledgeEntry {{fqn: $fqn}})-[s:{PAIR_SCANNED}]->(:Branch {{project_id: $pid, name: $name}}) "
        "RETURN s.entry_hash AS h", fqn=entry, pid=PID, name=name,
    )
    return str(rows[0]["h"]) if rows else None


async def _pairs(graph: Neo4jRepository, name: str) -> list[tuple[str, str, str]]:
    """The pending pair tasks on line ``name``: (the entry asked about, the hash of its text, the other entry)."""
    rows = await graph.query(
        "MATCH (b:Branch {project_id: $pid, name: $name}) "
        "MATCH (r:ClaimReviewRequest {project_id: $pid}) WHERE r.line_fqn = b.fqn AND r.task = 'pair' "
        "AND r.status = 'pending' "
        "RETURN r.entry_fqn AS e, r.entry_hash AS eh, r.other_entry_fqn AS o",
        pid=PID, name=name,
    )
    return sorted((str(r["e"]), str(r["eh"]), str(r["o"])) for r in rows)


async def _compared_once(tmp_path: Path, graph: Neo4jRepository) -> tuple[_World, str]:
    """``main`` with an entry, a branch ``x`` cut from it, and the first comparing pass behind them — run NOW, so an
    edit made after it is news to it (the other passes run an hour ahead, past every quiet window)."""
    world, entry = await _main_with_an_entry(tmp_path, graph)
    await world.cut("x")
    await complete_anchors_for_repo(graph, project_id=PID, repo_id=REPO)
    await _lines_are_worked_on(graph)
    await sweep_claim_reviews(
        graph, project_id=PID, quiet_window=timedelta(0), code_quiet_window=timedelta(0), now=datetime.now(UTC),
    )
    return world, entry


class TestTheListingHandsOutTheLineSText:
    async def test_an_entry_edited_on_a_branch_is_listed_there_at_the_branch_s_text(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The edit is the branch's news, though the head was written before the project compared anything: by
        the head's time it would be marked compared silently as the old base."""
        world, entry = await _compared_once(tmp_path, graph)
        await _edit_on(graph, world, entry, "x", "what x says about it now")
        await _sweep(graph)

        listed = await _listed(graph)

        assert listed.get((entry, "x")) == await _seen_hash(graph, entry, "x"), listed
        assert (entry, "main") not in listed, "main compared its text already: the edit stays on x"

    async def test_once_compared_on_the_branch_it_is_not_listed_again(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _compared_once(tmp_path, graph)
        await _edit_on(graph, world, entry, "x", "what x says about it now")
        await _sweep(graph)
        x = await _line(graph, "x")
        outcome = await raise_pair_candidates(graph, project_id=PID, quiet_window=timedelta(0), asks=[
            PairAsk(entry_fqn=entry, line_fqn=str(x["fqn"]), entry_hash=await _seen_hash(graph, entry, "x")),
        ])
        assert outcome.compared == 1, outcome

        assert (entry, "x") not in await _listed(graph)

    async def test_an_entry_the_branch_deleted_is_not_listed_there(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _compared_once(tmp_path, graph)
        receipt = await delete_knowledge(
            graph, PID, entry, AUTHOR, writer=visibility.WriterLine(branch="x", repo_id=REPO),
        )
        assert receipt.get("deleted") is True, receipt
        await world.settle()
        await _sweep(graph)

        assert (entry, "x") not in await _listed(graph)


class TestTheFirstPassMarksEachLineSText:
    async def test_a_branch_s_edit_is_marked_compared_at_the_branch_s_text(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("x")
        await _edit_on(graph, world, entry, "x", "what x says about it now")

        await _sweep(graph)

        assert await _scanned(graph, entry, "x") == await _seen_hash(graph, entry, "x")
        assert await _scanned(graph, entry, "main") == await _hash(graph, entry), "the control: main reads the head"


class TestARaiseComparesTheTextsOfItsLine:
    async def test_an_ask_at_the_branch_s_text_is_not_taken_for_a_moved_one(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _compared_once(tmp_path, graph)
        await _edit_on(graph, world, entry, "x", "what x says about it now")
        x = await _line(graph, "x")

        outcome = await raise_pair_candidates(graph, project_id=PID, quiet_window=timedelta(0), asks=[
            PairAsk(entry_fqn=entry, line_fqn=str(x["fqn"]), entry_hash=await _seen_hash(graph, entry, "x")),
        ])

        assert (outcome.moved, outcome.compared) == (0, 1), outcome

    async def test_a_neighbour_edited_on_the_branch_is_the_newer_text_and_asked_about_at_it(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The neighbour's head is older than the new entry; its text on ``x`` is newer, and that is the text the
        task is about (R-KR-50: the newer of the two)."""
        world, entry = await _compared_once(tmp_path, graph)
        new = await _write(graph, "a new entry on x", "something new", "x")
        await world.settle()
        await _edit_on(graph, world, entry, "x", "what x says about it now")
        x = await _line(graph, "x")

        await raise_pair_candidates(graph, project_id=PID, quiet_window=timedelta(0), asks=[
            PairAsk(entry_fqn=new, line_fqn=str(x["fqn"]), entry_hash=await _hash(graph, new),
                    candidates=((entry, 0.9),)),
        ])

        assert await _pairs(graph, "x") == [(entry, await _seen_hash(graph, entry, "x"), new)]


class TestAStandingPairIsTurnedByTheTextsOfItsLine:
    async def test_a_pair_about_the_older_text_on_its_line_is_turned_to_the_newer(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _compared_once(tmp_path, graph)
        new = await _write(graph, "a new entry on x", "something new", "x")
        await world.settle()
        x = await _line(graph, "x")
        written = {str(r["fqn"]): str(r["at"]) for r in await graph.query(
            "MATCH (k:KnowledgeEntry) WHERE k.fqn IN $fqns RETURN k.fqn AS fqn, toString(k.updated_at) AS at",
            fqns=[entry, new],
        )}
        raised, _, _ = await raise_pair_reviews(graph, project_id=PID, line=x, quiet_window=timedelta(0), pairs=[
            PairSpec(entry_fqn=new, entry_hash=await _hash(graph, new), other_entry_fqn=entry,
                     other_entry_hash=await _hash(graph, entry), written_at=written[new],
                     other_written_at=written[entry]),
        ])
        assert raised == 1
        await _edit_on(graph, world, entry, "x", "what x says about it now")

        turned = await _reoriented_pairs(graph, PID, timedelta(0))

        assert [(s.entry_fqn, s.entry_hash, s.other_entry_fqn) for s in turned] == [
            (entry, await _seen_hash(graph, entry, "x"), new),
        ]


class TestTheQueueWeighsTheLineSTexts:
    @pytest.mark.parametrize("asked", [True, False], ids=["the-entry-asked-about", "the-other-entry"])
    async def test_a_run_s_material_is_the_size_of_the_texts_the_lease_s_line_reads(
        self, graph: Neo4jRepository, tmp_path: Path, asked: bool,  # noqa: FBT001 — the parameter
    ) -> None:
        """Two pairs fit the budget by their heads; on ``x`` one entry's text is long, and only one pair fits —
        whichever side of its pair the long text stands on."""
        world, entry = await _compared_once(tmp_path, graph)
        first = await _write(graph, "the first new entry on x", "a", "x")
        second = await _write(graph, "the second new entry on x", "b", "x")
        await world.settle()
        x = await _line(graph, "x")
        heads = {fqn: await _hash(graph, fqn) for fqn in (entry, first, second)}
        await raise_pair_reviews(graph, project_id=PID, line=x, quiet_window=timedelta(0), pairs=[
            PairSpec(entry_fqn=entry, entry_hash=heads[entry], other_entry_fqn=first, other_entry_hash=heads[first])
            if asked else
            PairSpec(entry_fqn=first, entry_hash=heads[first], other_entry_fqn=entry, other_entry_hash=heads[entry]),
            PairSpec(entry_fqn=second, entry_hash=heads[second], other_entry_fqn=first,
                     other_entry_hash=heads[first]),
        ])
        await _edit_on(graph, world, entry, "x", "x" * 5_000)

        lease = await lease_claim_reviews(
            graph, project_id=PID, run_id="run-1", limit=2, lease_for=timedelta(minutes=10),
            now=datetime.now(UTC) + timedelta(hours=1), material_budget_chars=1_000,
        )

        assert lease.branch == "x"
        assert len(lease.items) == 1, [item for item in lease.items]
