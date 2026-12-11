"""A revision conflict, and what knowledge review found about its two texts, reach the reader on every read that hands
the entry over — the Read hook's delivery, ``brief_me_on``, ``list_knowledge`` and ``get_knowledge`` — not only on the
read by address (ADR-233 BR-D5; BR-4.6c).

The roads under test are the product's own: two branches edit one entry through ``knowledge.entries.update_knowledge``
and are merged through a real git history swept by the sweep's own passes; the conflict task is raised, leased,
answered and applied by the review's own steps (`test_a_verdict_on_two_texts_of_one_entry_reaches_its_reader_neo4j`).
The reads are graph-service's own: the hook's `context.get_context_for_path`, the ``GetKnowledgeForBriefing`` and
``ListKnowledge`` servicers. What they return is pushed through the real hops to the text an agent reads: the hook's
render (`hook_delivery.file_context`), rag-service's wire item and the gateway's mapper and model for the brief, the
gateway's listing model and the MCP listing.

Each case is on an input where the old code answers differently: the old delivery and listing projected no conflict,
and the verdict rode only on the read by address. The entry the code also speaks for, edited on no branch, is the
control: no surface marks it.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from ai_council_proto.ai_council.graph.v1 import ListKnowledgeRequest, ProjectEntityRequest
from ai_council_shared.knowledge_redelivery import delivery_key
from ai_council_shared.knowledge_review import DISPUTES
from api_gateway.routes.enforcement import _knowledge_item as gateway_item  # noqa: PLC2701 — the brief's gateway hop
from api_gateway.schemas.enforcement import BriefMeOnResponse
from api_gateway.schemas.knowledge import KnowledgeListResponse
from graph_service.domain import context, visibility
from graph_service.domain.claim_application import apply_answered_reviews
from graph_service.servicer import GraphServiceImpl
from mcp_server.hook_delivery.file_context import FileContextRequest, render_file_context
from mcp_server.tools.enforcement import _fmt_brief  # noqa: PLC2701 — the renderer an agent reads
from mcp_server.tools.knowledge_tool import _format_knowledge_list  # noqa: PLC2701 — the renderer an agent reads
from rag_service.servicer import _knowledge_item as rag_item  # noqa: PLC2701 — the brief's rag-service hop

from tests.integration import test_a_reader_gets_the_revision_of_its_nearest_line_neo4j as reader_world
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import (
    PID,
    REPO,
    _main_with_an_entry,
    _write,
)
from tests.integration.test_a_verdict_on_two_texts_of_one_entry_reaches_its_reader_neo4j import WORDS, _answered
from tests.integration.test_two_branches_edits_of_one_entry_go_to_review_neo4j import _two_branches_edit_and_merge

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.repository import Neo4jRepository

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The reader's test's fixture: one Neo4j graph, emptied around each case.
graph = reader_world.graph

PATH = "ai-council/services/api/routes.py"
METHOD = "python_function/ai-council.services.api.routes.Router.get"
#: What every surface says of a conflict, and of review's «disputes» on its two texts (`revision_marks`).
SAID = "Two branches edited this entry from the same text"
FOUND = "the two texts contradict each other"


async def _code_the_entries_speak_for(graph: Neo4jRepository, *entries: str) -> None:
    """One file defining one method, which ``entries`` document — what the hook and the brief read the entries by."""
    await graph.query(
        "MERGE (f:Entity:File {fqn: $f}) SET f.project_id = $pid, f.path = $path, f.name = 'routes.py' "
        "MERGE (g:Entity:Function {fqn: $g}) SET g.project_id = $pid, g.name = 'get', g.file_path = $path "
        "MERGE (f)-[:DEFINES]->(g) "
        "WITH g UNWIND $entries AS entry MATCH (k:KnowledgeEntry {fqn: entry}) "
        "MERGE (k)-[r:DOCUMENTS]->(g) SET r.patterns = ['Router.get']",
        f=f"{PID}::file/{PATH}", g=f"{PID}::{METHOD}", pid=PID, path=PATH, entries=list(entries),
    )


async def _conflicted(graph: Neo4jRepository, tmp_path: Path, *, answered: bool = True) -> tuple[str, str, str]:
    """main reads one entry in conflict — review answered «disputes» about its two texts when ``answered`` — and one
    entry nobody edited on a branch; both document the method. Returns (conflicted, control, rival address)."""
    world, entry = await _main_with_an_entry(tmp_path, graph)
    await _two_branches_edit_and_merge(world, entry)
    rival = ""
    if answered:
        rival = str((await _answered(graph, DISPUTES))["other"])
        await apply_answered_reviews(graph, project_id=PID)
    control = await _write(graph, "the control", "a text no branch edited")
    await world.settle()
    await _code_the_entries_speak_for(graph, entry, control)
    return entry, control, rival


async def _hook(graph: Neo4jRepository, held: tuple[str, ...] = ()) -> dict[str, Any]:
    """The hook's read as the servicer drives it for a reader on main."""
    return await context.get_context_for_path(
        graph, PID, PATH, line=visibility.ReaderLine(branch="main", repo_id=REPO), apply_branch_scope=True, held=held,
    )


def _by_fqn(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(row["fqn"]): row for row in rows}


class TestTheHook:
    async def test_the_delivered_entry_carries_the_conflict_and_the_verdict(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        entry, control, rival = await _conflicted(graph, tmp_path)

        ctx = await _hook(graph)

        delivered = _by_fqn(ctx["knowledge"])
        assert delivered[entry]["revision_conflict"] == rival, delivered[entry]
        assert delivered[entry]["revision_conflict_review"]["relation"] == DISPUTES
        assert "revision_conflict" not in delivered[control], "the control: no conflict, no mark"
        text = render_file_context(ctx, FileContextRequest()).text
        assert text.count(SAID) == 1 and FOUND in text and WORDS in text, text

    async def test_a_held_entry_s_address_line_carries_the_conflict(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The reader holds the text its line reads: the other branch's edit is news its address line must carry."""
        entry, control, rival = await _conflicted(graph, tmp_path)
        shown = _by_fqn((await _hook(graph))["knowledge"])
        held = tuple(delivery_key(fqn, shown[fqn]["content_hash"]) for fqn in (entry, control))

        ctx = await _hook(graph, held)

        rows = _by_fqn(ctx["withheld"])
        assert (rows[entry]["revision_conflict"], rows[entry]["revision_conflict_review"]["relation"]) == (
            rival, DISPUTES,
        ), rows[entry]
        assert "revision_conflict" not in rows[control]
        text = render_file_context(ctx, FileContextRequest()).text
        assert text.count(SAID) == 1 and FOUND in text, text

    async def test_a_conflict_review_never_answered_is_still_said(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        entry, _control, _rival = await _conflicted(graph, tmp_path, answered=False)

        delivered = _by_fqn((await _hook(graph))["knowledge"])[entry]

        assert delivered["revision_conflict"] and "revision_conflict_review" not in delivered, delivered


class TestTheBrief:
    async def test_the_brief_carries_both_through_rag_and_the_gateway_to_the_renderer(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        entry, control, rival = await _conflicted(graph, tmp_path)

        response = await GraphServiceImpl(repository=graph).get_knowledge_for_briefing(
            ProjectEntityRequest(project_id=PID, fqn=f"{PID}::{METHOD}", branch="main", repo_id=REPO),
        )

        entries = _by_fqn(json.loads(response.json_payload)["entries"])
        assert entries[entry]["revision_conflict"] == rival
        assert entries[entry]["revision_conflict_review"]["relation"] == DISPUTES
        assert "revision_conflict" not in entries[control]
        items = [gateway_item(rag_item(entries[fqn])).model_dump() for fqn in (entry, control)]
        assert (items[0]["revision_conflict"], items[1]["revision_conflict"]) == (rival, None), items
        out = _fmt_brief(BriefMeOnResponse.model_validate({
            "target_fqn": f"{PID}::{METHOD}", "target_type": "Function", "knowledge": items,
        }).model_dump())
        assert out.count(SAID) == 1 and FOUND in out and WORDS in out, out


class TestTheListing:
    async def test_the_listing_carries_both_through_the_gateway_model_to_the_renderer(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        entry, control, rival = await _conflicted(graph, tmp_path)

        response = await GraphServiceImpl(repository=graph).list_knowledge(
            ListKnowledgeRequest(project_id=PID, branch="main", repo_id=REPO),
        )

        listed = json.loads(response.json_payload)
        rows = _by_fqn(listed["entries"])
        assert rows[entry]["revision_conflict"] == rival and rows[entry]["revision"], rows[entry]
        assert rows[entry]["revision_conflict_review"]["relation"] == DISPUTES
        assert rows[control]["revision_conflict"] == "" and "revision_conflict_review" not in rows[control]
        out = _format_knowledge_list(KnowledgeListResponse.model_validate(listed).model_dump())
        assert out.count("[REVISION CONFLICT]") == 1 and out.count(SAID) == 1 and FOUND in out, out


class TestGetKnowledge:
    async def test_the_read_by_address_still_carries_the_verdict(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The verdict moved from the servicer's own step to the road every read shares; a read by address keeps it."""
        entry, _control, rival = await _conflicted(graph, tmp_path)

        response = await GraphServiceImpl(repository=graph).get_knowledge(
            ProjectEntityRequest(project_id=PID, fqn=entry, branch="main", repo_id=REPO),
        )

        read = json.loads(response.json_payload)
        assert (read["revision_conflict"], read["revision_conflict_review"]["relation"]) == (rival, DISPUTES), read
