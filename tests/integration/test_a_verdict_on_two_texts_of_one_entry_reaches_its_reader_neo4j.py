"""A review's verdict on two texts of ONE entry — a revision conflict — means something for that entry, and its reader
is told it beside the conflict mark (ADR-233 BR-D5; BR-4.6b-2b-2).

The roads under test are the product's own: two branches edit one entry through ``knowledge.entries.update_knowledge``
and are merged through a real git history swept by the sweep's own passes; the review pass raises the conflict task
(`claim_revision_conflicts.raise_revision_conflicts`), a run leases it (`claim_review_queue.lease_claim_reviews`), its
answer is recorded (`record_claim_review_outcomes`) and applied (`claim_application.apply_answered_reviews`); the
reader reads the entry through graph-service's own ``GetKnowledge`` servicer. Edits are revisions.

Each case is on an input where the old code answers differently:

- every relation a reviewer can give the two texts is APPLIED — review rewrites no text (R-KR-48), so nothing is
  written between positions, and the request says what was found (the old applier read the rival text's address as an
  entry and refused every relation but «alongside» with «the entry no longer exists»);
- the reader of the entry on the line gets the verdict beside the conflict mark — relation and the reviewer's words —
  and so does a reader on another branch that reads the same two texts (the old read carried no verdict at all);
- a verdict about two texts the line no longer reads — a third branch's edit arrived last — is not shown (the control
  for the read: it matches the two texts, not the entry);
- a held verdict — its second opinion did not confirm it — is not shown.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from ai_council_proto.ai_council.graph.v1 import ProjectEntityRequest
from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_PAIR
from ai_council_shared.knowledge_review import ALONGSIDE, DISPUTES, REPLACED_BY, REPLACES
from graph_service.domain import claim_revision_conflicts
from graph_service.domain.claim_application import (
    APPLICATION_APPLIED,
    APPLICATION_HELD,
    APPLICATION_STALE,
    apply_answered_reviews,
)
from graph_service.domain.claim_review_queue import (
    OUTCOME_ANSWERED,
    ReviewOutcome,
    lease_claim_reviews,
    record_claim_review_outcomes,
)
from graph_service.servicer import GraphServiceImpl
from mcp_server.tools.knowledge_tool import _format_knowledge_entry  # noqa: PLC2701 — the renderer an agent reads

from tests.integration import test_a_reader_gets_the_revision_of_its_nearest_line_neo4j as reader_world
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import (
    PID,
    REPO,
    _main_with_an_entry,
)
from tests.integration.test_two_branches_edits_of_one_entry_go_to_review_neo4j import (
    _conflict_tasks,
    _edit,
    _pass,
    _two_branches_edit_and_merge,
)

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph


WORDS = "the branch's text names the retry limit the other drops"
#: How the agent's renderer opens what review found, by relation (`mcp_server.tools.revision_marks`).
FOUND = {
    REPLACES: "the text you are reading supersedes the other",
    REPLACED_BY: "the OTHER text supersedes the one you are reading",
    DISPUTES: "the two texts contradict each other",
    ALONGSIDE: "the two texts agree or complement each other",
}


def _answer(relation: str, entry: str, rival: str) -> str:
    """A pair verdict as the run stores it (`knowledge_review.verdict_json`'s shape)."""
    return json.dumps({
        "task": "1", "outcome": "reviewed", "reason": "", "kind": "", "still_holds": "", "divergence": "",
        "relation": relation, "what": WORDS, "checked_symbols": [],
        "grounds": [{"source": "other_entry", "ref": "", "quote": "edited on y"}],
        "form": KNOWLEDGE_REVIEW_TASK_PAIR, "entry_fqn": entry, "other_entry_fqn": rival,
    }, sort_keys=True)


async def _answered(graph: Neo4jRepository, relation: str, *, held: bool = False) -> dict[str, Any]:
    """The conflict task on main, leased and answered with ``relation`` — the request as the pass raised it."""
    await _pass(graph)
    [task] = await _conflict_tasks(graph)
    at = datetime.now(UTC) + timedelta(hours=2)
    lease = await lease_claim_reviews(
        graph, project_id=PID, run_id="run-c", limit=5, lease_for=timedelta(minutes=30), now=at,
    )
    [item] = [item for item in lease.items if item.request_fqn == task["fqn"]]
    await record_claim_review_outcomes(graph, project_id=PID, run_id="run-c", now=at + timedelta(minutes=1), outcomes=[
        ReviewOutcome(
            request_fqn=task["fqn"], kind=OUTCOME_ANSWERED,
            answer_json=_answer(relation, task["entry"], task["other"]), model="sonnet",
            answered_by=("claude-sonnet-5-5",), reviewed_hash=item.current_hash,
            other_reviewed_hash=item.other_entry_hash, checked_sha=lease.checkout_sha, passes=1,
            first_answered_by=("claude-sonnet-5-5",), prompt_identity="kr-1",
            held_because=("the second opinion did not confirm it",) if held else (),
        ),
    ])
    return task


async def _read(graph: Neo4jRepository, entry: str, branch: str = "main") -> dict[str, Any]:
    """The entry as graph-service's ``GetKnowledge`` answers a reader on ``branch``."""
    response = await GraphServiceImpl(repository=graph).get_knowledge(
        ProjectEntityRequest(project_id=PID, fqn=entry, branch=branch, repo_id=REPO),
    )
    return json.loads(response.json_payload)


def _conflict_mark(rendered: str) -> str:
    """The ``<revision_conflict>`` element of a rendered entry — it must be there."""
    return rendered[rendered.index("<revision_conflict"):rendered.index("</revision_conflict>")]


async def _relations_written(graph: Neo4jRepository) -> int:
    rows = await graph.query(
        "MATCH (:KnowledgeClaim {project_id: $pid})-[s:SUPERSEDES|DISPUTES]->() RETURN count(s) AS n", pid=PID,
    )
    return int(rows[0]["n"])


class TestTheVerdictIsApplied:
    @pytest.mark.parametrize("relation", [REPLACES, REPLACED_BY, DISPUTES, ALONGSIDE])
    async def test_every_relation_is_applied_and_writes_no_relation_between_positions(
        self, graph: Neo4jRepository, tmp_path: Path, relation: str,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _two_branches_edit_and_merge(world, entry)
        task = await _answered(graph, relation)

        report = await apply_answered_reviews(graph, project_id=PID)

        state, cause = report.states[task["fqn"]]
        assert state == APPLICATION_APPLIED, (state, cause)
        assert cause == claim_revision_conflicts.conflict_verdict_cause(relation), cause
        assert await _relations_written(graph) == 0, "two texts of one entry are no relation between two positions"
        assert report.deltas == [], "review rewrites no text and marks no position (R-KR-48)"

    async def test_a_verdict_over_a_text_the_line_no_longer_reads_is_stale(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """main edits the entry from both texts after the answer: the verdict is about texts nobody reads now."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _two_branches_edit_and_merge(world, entry)
        task = await _answered(graph, REPLACES)
        await world.main_moves("c-resolve")
        await _edit(graph, entry, "main", "both, reconciled")
        await world.settle()

        report = await apply_answered_reviews(graph, project_id=PID)

        assert report.states[task["fqn"]][0] == APPLICATION_STALE, report.states[task["fqn"]]


class TestTheReaderIsToldIt:
    @pytest.mark.parametrize("relation", [REPLACES, REPLACED_BY, DISPUTES, ALONGSIDE])
    async def test_the_line_s_reader_gets_the_verdict_beside_the_conflict(
        self, graph: Neo4jRepository, tmp_path: Path, relation: str,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _two_branches_edit_and_merge(world, entry)
        task = await _answered(graph, relation)
        await apply_answered_reviews(graph, project_id=PID)

        read = await _read(graph, entry)

        assert read["revision_conflict"] == task["other"], "the input: the reader is in the conflict"
        review = read.get("revision_conflict_review")
        assert review is not None, sorted(read)
        assert (review["relation"], review["what"], review["request"]) == (relation, WORDS, task["fqn"]), review
        assert review["answered_at"], review
        mark = _conflict_mark(_format_knowledge_entry(entry, read))
        assert f"found that {FOUND[relation]}" in mark and WORDS in mark, mark

    async def test_a_reader_on_another_branch_reading_the_same_two_texts_gets_it_too(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """w is cut after both merges: it reads main's two texts, so the verdict about them is its as well."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _two_branches_edit_and_merge(world, entry)
        task = await _answered(graph, DISPUTES)
        await apply_answered_reviews(graph, project_id=PID)
        await world.cut("w")
        await world.settle()

        read = await _read(graph, entry, branch="w")

        assert read["revision_conflict"] == task["other"], "the input: w reads the same conflict"
        assert (read.get("revision_conflict_review") or {}).get("relation") == DISPUTES, read

    async def test_a_verdict_about_texts_the_line_no_longer_reads_is_not_shown(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """w edited the same first text and is merged last: main reads w's text, and the conflict is with z's — the
        verdict was about z's text against y's, not these two."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await world.cut("w")
        await _two_branches_edit_and_merge(world, entry)
        task = await _answered(graph, REPLACES)
        await apply_answered_reviews(graph, project_id=PID)
        await _edit(graph, entry, "w", "edited on w")
        await world.merge("w")
        await world.settle()

        read = await _read(graph, entry)

        assert read["content"] == "edited on w" and read["revision_conflict"] not in ("", task["other"]), read
        assert "revision_conflict_review" not in read, read["revision_conflict_review"]

    async def test_a_held_verdict_is_not_shown(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _two_branches_edit_and_merge(world, entry)
        task = await _answered(graph, REPLACED_BY, held=True)
        report = await apply_answered_reviews(graph, project_id=PID)
        assert report.states[task["fqn"]][0] == APPLICATION_HELD, "the input: the run held it"

        read = await _read(graph, entry)

        assert read["revision_conflict"] and "revision_conflict_review" not in read, read
        assert "found that" not in _conflict_mark(_format_knowledge_entry(entry, read))

    async def test_control_no_review_no_verdict(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _two_branches_edit_and_merge(world, entry)

        read = await _read(graph, entry)

        assert read["revision_conflict"] and "revision_conflict_review" not in read, read
        assert "found that" not in _conflict_mark(_format_knowledge_entry(entry, read))
