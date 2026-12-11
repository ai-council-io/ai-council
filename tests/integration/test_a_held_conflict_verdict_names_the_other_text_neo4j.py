"""A verdict on two texts of one entry that nothing applied names the OTHER text by that text's own title on the
branch panel's list (`claim_journal.list_proposals`; ADR-233 BR-D5; BR-4.7c).

A revision conflict's pair task names its rival by the TEXT's address — a revision's ``<entry>@<n>``, the head's
``<entry>@head`` (`claim_revision_conflicts`). The list of verdicts not applied looked the rival up as an entry, found
none, and handed the panel an empty title: a person read «Superseded by «<id>@2»». The roads under test are the
product's own: two branches edit one entry through ``knowledge.entries.update_knowledge`` and are merged through a real
git history swept by the sweep's own passes, the review pass raises the conflict task, a run leases and answers it, the
applier holds it (its second opinion did not confirm it), and the panel's list is read through ``list_proposals``.
Edits are revisions.

Each case is on an input where the old code answers differently: the rival's title differs from every other text of
the entry, and the old read named it ``''``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from ai_council_shared.knowledge_review import REPLACED_BY
from graph_service.domain.claim_application import APPLICATION_HELD, apply_answered_reviews
from graph_service.domain.claim_journal import list_proposals

from tests.integration import test_a_reader_gets_the_revision_of_its_nearest_line_neo4j as reader_world
from tests.integration.test_a_head_rival_is_read_by_its_own_address_neo4j import _the_head_is_the_rival
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import PID, _main_with_an_entry
from tests.integration.test_a_verdict_on_two_texts_of_one_entry_reaches_its_reader_neo4j import _answered
from tests.integration.test_two_branches_edits_of_one_entry_go_to_review_neo4j import _two_branches_edit_and_merge

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph


async def _held_row(graph: Neo4jRepository) -> tuple[dict[str, Any], dict[str, Any]]:
    """The conflict task, answered and held by the applier, and its row on the panel's list for its line."""
    task = await _answered(graph, REPLACED_BY, held=True)
    report = await apply_answered_reviews(graph, project_id=PID)
    assert report.states[task["fqn"]][0] == APPLICATION_HELD, "the input: the run held it"
    page = await list_proposals(graph, project_id=PID, line_fqn=task["line_fqn"])
    [row] = [row for row in page.rows if row["request_fqn"] == task["fqn"]]
    return task, row


async def _titles(graph: Neo4jRepository, entry: str) -> set[str]:
    rows = await graph.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) OPTIONAL MATCH (r:KnowledgeRevision)-[:REVISION_OF]->(k) "
        "RETURN k.title AS head, collect(r.title) AS revisions",
        fqn=entry,
    )
    return {str(rows[0]["head"]), *(str(t) for t in rows[0]["revisions"])}


class TestTheOtherTextIsNamed:
    async def test_a_rival_revision_is_named_by_its_own_title(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """y and z edit the entry; z is merged last and wins on main: the rival is y's revision, titled by y."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _two_branches_edit_and_merge(world, entry)

        task, row = await _held_row(graph)

        assert task["other"].startswith(f"{entry}@") and not task["other"].endswith("@head"), task
        assert row["other_entry_fqn"] == task["other"], row
        assert row["other_entry_title"] == "the entry as y names it", row
        assert row["entry_title"] != row["other_entry_title"], "the input: the two texts are named apart"

    async def test_a_rival_head_is_named_by_the_head_s_title(self, graph: Neo4jRepository, tmp_path: Path) -> None:
        """main edits its own text after y was cut; y is merged: main reads y's text, the head is the rival."""
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _the_head_is_the_rival(world, entry)

        task, row = await _held_row(graph)

        assert task["other"] == f"{entry}@head", task
        assert row["other_entry_title"] == "the entry as main names it", row
        assert row["entry_title"] == "the entry as y names it", "the row's entry is named as its line reads it"

    async def test_control_every_title_named_is_one_of_the_entry_s_texts(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        world, entry = await _main_with_an_entry(tmp_path, graph)
        await _two_branches_edit_and_merge(world, entry)

        _task, row = await _held_row(graph)

        assert {row["entry_title"], row["other_entry_title"]} <= await _titles(graph, entry), row
