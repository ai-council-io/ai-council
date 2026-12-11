"""What the Read/Edit road tells a reader about each knowledge entry, on a real Neo4j (ADR-195 §7,
KC-2.8, KC-2.19).

The positions are written by the producer the applier uses (`claims.apply_claim_delta`) and read by
the producer the hook's server uses (`context.get_context_for_path`), so the payload asserted here is
the one the renderer receives — not a shape typed in the test.

WHAT TURNS THESE RED:
- an entry delivered without its marks, or a mark without its label (R-KR-28, R-KR-29); a mark that
  restates the entry, or an entry hidden behind its mark (R-KR-48);
- an archived position delivered or counted (R-KR-26);
- a reader on a branch whose code changed told «checked on this code» (R-KR-30);
- a decision labelled «outdated», or a description on newer code labelled only «diverges» (R-KR-13, 14);
- a measurement given anything but its date (R-KR-15);
- a replaced entry not pointing at what replaced it, a dispute without its wording (R-KR-25, 31);
- code whose every entry was replaced not said to implement the replaced approach (R-KR-32), on the
  hook's road or on the brief's (`GetKnowledgeForBriefing`);
- an entry review never reached told «not yet verified» (KC-2.19: no mark is said of it at all);
- a label set on an earlier text of the entry read as about this one;
- the reachability walk run on a delivery none of whose entries holds a position.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import ProjectEntityRequest
from ai_council_shared.overlays import branch_overlay_key, overlay_project_id
from graph_service.domain import claim_delivery, context, visibility
from graph_service.domain.branches import set_branch_parent, upsert_branch
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claim_reviews import STATE_CYPHER, review_state_fqn
from graph_service.domain.claims import (
    ClaimContent,
    ClaimOp,
    CodeCheck,
    Dispute,
    Provenance,
    Supersession,
    apply_claim_delta,
    claims_for_reader,
)
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "66666666-6666-6666-6666-666666666666"
REPO_ID = "77777777-7777-7777-7777-777777777777"
REPO = "ai-council"
PATH = "services/api/routes.py"
STORED = f"{REPO}/{PATH}"
FEAT_OVERLAY = overlay_project_id(PID, branch_overlay_key(REPO_ID, "feat"))
MODULE = f"python_module/{REPO}.services.api.routes"
METHOD = f"python_function/{REPO}.services.api.routes.Router.get"
WRITTEN = "2026-09-29T00:00:00+00:00"
NEWER_CODE = "2026-09-30T00:00:00+00:00"
OLDER_CODE = "2026-09-20T00:00:00+00:00"
MAIN = f"{PID}::branch/{REPO_ID}/main"

pytestmark = [
    pytest.mark.integration, pytest.mark.asyncio,
    pytest.mark.requirement("R-KR-13", "R-KR-14", "R-KR-15", "R-KR-28", "R-KR-29", "R-KR-30", "R-KR-31", "R-KR-32"),
]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    """``main`` ← ``feat``; one file whose method ``feat`` changed; nothing reviewed yet."""
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            await upsert_branch(repo, project_id=PID, repo_id=REPO_ID, name="main", is_default=True, is_base=True)
            await upsert_branch(repo, project_id=PID, repo_id=REPO_ID, name="feat")
            await set_branch_parent(repo, project_id=PID, repo_id=REPO_ID, child="feat", parent="main")
            for layer, fingerprint in ((PID, "fp-main"), (FEAT_OVERLAY, "fp-feat")):
                await _node(repo, layer, "File", f"file/{STORED}", path=STORED, name="routes.py")
                await _node(repo, layer, "Function", METHOD, name="get", file_path=STORED,
                            ast_fingerprint=fingerprint)
            await _node(repo, PID, "CodeModule:PythonModule", MODULE, path=STORED)
            await repo.query(
                "MATCH (m:Entity {fqn: $m}), (f:Entity {fqn: $f}), (g:Entity {fqn: $g}) "
                "MERGE (m)-[:MAPPED_TO]->(f) MERGE (f)-[:DEFINES]->(g)",
                m=f"{PID}::{MODULE}", f=f"{PID}::file/{STORED}", g=f"{PID}::{METHOD}",
            )
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _node(repo: Neo4jRepository, layer: str, labels: str, identity: str, **props: str) -> None:
    await repo.query(
        f"MERGE (n:Entity:{labels} {{fqn: $fqn}}) SET n.project_id = $layer, n += $props",
        fqn=f"{layer}::{identity}", layer=layer, props=props,
    )


async def _entry(repo: Neo4jRepository, name: str) -> str:
    fqn = f"{PID}::knowledge/note/{name}"
    await repo.query(
        "MERGE (k:Entity:KnowledgeEntry {fqn: $k}) "
        "SET k.project_id = $pid, k.title = $name, k.type = 'note', k.content = 'body of ' + $name, "
        "    k.format = 'markdown', k.content_hash = 'h1', k.updated_at = $written, k.created_at = $written "
        "WITH k MATCH (g:Entity {fqn: $g}) MERGE (k)-[r:DOCUMENTS]->(g) SET r.patterns = ['Router.get'] "
        # Anchored on main, as every entry is since ADR-061: a branch-scoped read sees it from main
        # and from every line that reads main.
        "WITH k MATCH (b:Branch {fqn: $main}) "
        "MERGE (k)-[:ANCHORED_IN {anchor_state: 'anchored', incarnation: '1'}]->(b)",
        k=fqn, pid=PID, name=name, written=WRITTEN, g=f"{PID}::{METHOD}", main=MAIN,
    )
    return fqn


def _op(entry: str, *, kind: str = "code_description", **content: Any) -> ClaimOp:  # noqa: ANN401
    fields: dict[str, Any] = {
        "kind": kind, "written_at": WRITTEN,
        "check": CodeCheck(commit="c-main", fingerprints={METHOD: "fp-main"}),
    }
    fields.update(content)
    supersedes = fields.pop("supersedes", ())
    disputes = fields.pop("disputes", ())
    return ClaimOp(
        op="add", entry_fqn=entry, entry_hash_read="h1", content=ClaimContent(**fields),
        provenance=Provenance(review_run="run-1", model="claude-sonnet-5"),
        supersedes=supersedes, disputes=disputes,
    )


async def _apply(repo: Neo4jRepository, *ops: ClaimOp) -> None:
    outcome = await apply_claim_delta(repo, line=ReviewLine(PID, REPO_ID, "main"), ops=list(ops))
    assert not outcome.refused, outcome.refused


async def _context(repo: Neo4jRepository, branch: str = "main", *, scoped: bool = True) -> dict[str, Any]:
    """The road as the servicer drives it — `apply_branch_scope` is `settings.branch_scoped_reads`."""
    return await context.get_context_for_path(
        repo, PID, STORED, line=visibility.ReaderLine(branch=branch, repo_id=REPO_ID), apply_branch_scope=scoped,
    )


def _by_title(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(k["title"]): k for k in result["knowledge"]}


class TestEachEntryCarriesItsPosition:
    async def test_every_reviewed_entry_arrives_with_its_position_and_label(self, graph: Neo4jRepository) -> None:
        checked = await _entry(graph, "checked")
        outdated = await _entry(graph, "outdated")
        older = await _entry(graph, "older-code")
        decision = await _entry(graph, "decision")
        measured = await _entry(graph, "measured")
        await _entry(graph, "unreviewed")
        diverges = {"diverges_since": "c-main", "divergence": "get keeps blank lines"}
        await _apply(
            graph,
            _op(checked),
            _op(outdated, code_committed_at=NEWER_CODE, **diverges),
            _op(older, code_committed_at=OLDER_CODE, **diverges),
            _op(decision, kind="decision", code_committed_at=NEWER_CODE, **diverges),
            _op(measured, kind="measurement", measured_at=WRITTEN,
                check=CodeCheck(commit="c-main")),
        )

        delivered = _by_title(await _context(graph))

        labels = {title: (k.get("claim") or {}).get("label", {}).get("kind") for title, k in delivered.items()}
        assert labels == {
            "checked": "verified_on_code", "outdated": "outdated", "older-code": "code_diverges",
            "decision": "code_diverges", "measured": "measured", "unreviewed": None,
        }
        assert "text" not in delivered["checked"]["claim"], "a mark restates nothing of the entry"
        assert delivered["outdated"]["content"] == "body of outdated", (
            "an outdated entry is delivered whole, its mark beside it (R-KR-48)"
        )
        assert delivered["checked"]["claim"]["label"]["commit"] == "c-main"
        assert delivered["outdated"]["claim"]["label"]["divergence"] == "get keeps blank lines"
        assert delivered["older-code"]["claim"]["label"]["code_predates_entry"] is True
        assert delivered["decision"]["claim"]["label"]["code_predates_entry"] is False, (
            "a decision is never outdated, whatever the order of code and entry (R-KR-14)"
        )
        assert delivered["measured"]["claim"]["label"]["measured_at"] == WRITTEN
        assert "claim" not in delivered["unreviewed"]

    async def test_a_reader_on_changed_code_is_told_it_was_checked_on_other_code(
        self, graph: Neo4jRepository,
    ) -> None:
        checked = await _entry(graph, "checked")
        await _apply(graph, _op(checked))

        on_main = _by_title(await _context(graph))["checked"]["claim"]["label"]
        on_feat = _by_title(await _context(graph, branch="feat"))["checked"]["claim"]["label"]

        unscoped = _by_title(await _context(graph, branch="feat", scoped=False))["checked"]["claim"]["label"]

        assert on_main["kind"] == "verified_on_code"
        assert (on_feat["kind"], on_feat["differs"]) == ("verified_on_other_code", [METHOD])
        assert unscoped["kind"] == "verified_on_code", (
            "with branch-scoped reads off every reader reads the base, its positions included"
        )

    @pytest.mark.requirement("R-KR-26")
    async def test_an_archived_position_is_neither_delivered_nor_counted(self, graph: Neo4jRepository) -> None:
        false = await _entry(graph, "false-since-written")
        kept = await _entry(graph, "kept")
        await _apply(graph, _op(false), _op(kept))
        state = (await claims_for_reader(graph, project_id=PID, repo_id=REPO_ID, branch="main",
                                         entry_fqns=[false]))[false].claim
        assert state is not None
        await apply_claim_delta(graph, line=ReviewLine(PID, REPO_ID, "main"), ops=[ClaimOp(
            op="retire", entry_fqn=false, entry_hash_read="h1", claim_hash_read=state.state_hash,
            reason="false since written", provenance=Provenance(review_run="run-2", model="claude-sonnet-5"),
        )])

        result = await _context(graph)

        assert list(_by_title(result)) == ["kept"]
        assert result["knowledge_candidates"] == 1


class TestRelations:
    async def test_a_replaced_entry_points_at_what_replaced_it_and_a_dispute_carries_its_wording(
        self, graph: Neo4jRepository,
    ) -> None:
        old = await _entry(graph, "old")
        new = await _entry(graph, "new")
        rival = await _entry(graph, "rival")
        await _apply(graph, _op(old))
        old_claim = (await claims_for_reader(graph, project_id=PID, repo_id=REPO_ID, branch="main",
                                             entry_fqns=[old]))[old].claim
        assert old_claim is not None
        await _apply(
            graph,
            _op(new, supersedes=(Supersession(old_claim.fqn, "c-main"),)),
        )
        new_claim = (await claims_for_reader(graph, project_id=PID, repo_id=REPO_ID, branch="main",
                                             entry_fqns=[new]))[new].claim
        assert new_claim is not None
        await _apply(graph, _op(rival,
                                disputes=(Dispute(new_claim.fqn, "blank lines only, or every line?"),)))

        delivered = _by_title(await _context(graph))

        assert delivered["old"]["claim"]["standing"] == "superseded"
        assert [(r["fqn"], r["title"]) for r in delivered["old"]["claim"]["replaced_by"]] == [(new, "new")]
        assert [(r["fqn"], r["title"]) for r in delivered["new"]["claim"]["replaces"]] == [(old, "old")]
        assert [(r["title"], r["wording"]) for r in delivered["new"]["claim"]["disputes"]] == [
            ("rival", "blank lines only, or every line?"),
        ]

    async def test_code_whose_every_entry_was_replaced_implements_the_replaced_approach(
        self, graph: Neo4jRepository,
    ) -> None:
        new = await _the_only_entry_replaced_by_one_about_other_code(graph)

        replaced = await _context(graph)
        await _entry(graph, "still-standing")
        mixed = await _context(graph)

        assert [(r["fqn"], r["title"]) for r in replaced["replaced_approach"]] == [(new, "new")]
        assert mixed["replaced_approach"] == [], "an entry nobody replaced still describes this code"

    async def test_the_brief_says_so_too(self, graph: Neo4jRepository) -> None:
        """R-KR-32 on the brief's road: `GetKnowledgeForBriefing` answers with the same judgement the
        hook's road carries — the stand's agent was led by the old approach through a brief."""
        new = await _the_only_entry_replaced_by_one_about_other_code(graph)
        servicer = GraphServiceImpl(repository=graph)

        replaced = await _briefing(servicer)
        await _entry(graph, "still-standing")
        mixed = await _briefing(servicer)

        assert [e["title"] for e in replaced["entries"]] == ["old"]
        assert replaced["entries"][0]["claim"]["standing"] == "superseded"
        assert [(r["fqn"], r["title"]) for r in replaced["replaced_approach"]] == [(new, "new")]
        assert mixed["replaced_approach"] == [], "an entry nobody replaced still describes this code"


async def _the_only_entry_replaced_by_one_about_other_code(graph: Neo4jRepository) -> str:
    """The file's one entry, ``old``, replaced by ``new`` — which speaks for other code."""
    old = await _entry(graph, "old")
    await _apply(graph, _op(old))
    old_claim = (await claims_for_reader(graph, project_id=PID, repo_id=REPO_ID, branch="main",
                                         entry_fqns=[old]))[old].claim
    assert old_claim is not None
    new = f"{PID}::knowledge/note/new"
    await graph.query(
        "MERGE (k:Entity:KnowledgeEntry {fqn: $k}) SET k.project_id = $pid, k.title = 'new', "
        "k.type = 'note', k.content = 'b', k.content_hash = 'h1', k.updated_at = $w, k.created_at = $w",
        k=new, pid=PID, w=WRITTEN,
    )
    await _apply(graph, _op(new, check=CodeCheck(commit="c-main"),
                            supersedes=(Supersession(old_claim.fqn, "c-main"),)))
    return new


async def _briefing(servicer: GraphServiceImpl) -> dict[str, Any]:
    """`GetKnowledgeForBriefing` as rag-service calls it for the method: the handler, not the domain."""
    resp = await servicer.get_knowledge_for_briefing(ProjectEntityRequest(project_id=PID, fqn=f"{PID}::{METHOD}"))
    payload = json.loads(resp.json_payload)
    assert isinstance(payload, dict)
    return payload


class TestAnEntryReviewNeverReached:
    async def test_carries_no_mark_whatever_the_project_s_review_state(self, graph: Neo4jRepository) -> None:
        """KC-2.19: «not yet verified» was a claim about review applying on its own; marks are said
        only of what review found, so an entry it never reached is delivered as it always was."""
        await graph.query(STATE_CYPHER, fqn=review_state_fqn(PID), pid=PID, now=WRITTEN, paused=False)
        await _entry(graph, "unreviewed")

        delivered = _by_title(await _context(graph))["unreviewed"]

        assert "claim" not in delivered
        assert delivered["content"] == "body of unreviewed"


class TestAnEarlierText:
    async def test_a_mark_set_on_an_earlier_text_says_so(self, graph: Neo4jRepository) -> None:
        edited, kept = await _entry(graph, "edited"), await _entry(graph, "kept")
        diverges = {"diverges_since": "c-main", "divergence": "get keeps blank lines", "code_committed_at": NEWER_CODE}
        await _apply(graph, _op(edited, **diverges), _op(kept, **diverges))
        await graph.query("MATCH (k:KnowledgeEntry {fqn: $k}) SET k.content_hash = 'h2'", k=edited)

        delivered = _by_title(await _context(graph))

        assert delivered["edited"]["claim"]["label"]["of_earlier_text"] is True
        assert delivered["kept"]["claim"]["label"]["of_earlier_text"] is False


class TestTheHotPath:
    async def test_no_line_is_walked_when_no_entry_holds_a_position(self, graph: Neo4jRepository) -> None:
        await _entry(graph, "unreviewed")

        with patch.object(claim_delivery, "claims_for_reader", side_effect=AssertionError("walked the lines")):
            result = await _context(graph)

        assert [k["title"] for k in result["knowledge"]] == ["unreviewed"]
