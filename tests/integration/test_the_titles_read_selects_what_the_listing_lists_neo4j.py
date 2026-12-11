"""The narrow read of a project's entries selects what the listing lists, in one statement, whatever the bodies (KR-54).

"Most-read knowledge" and the MCP Live feed turn hashed addresses into titles. They took the titles from
`ListKnowledge(project_id, limit=0)`: for ai_council on 2026-11-17 that was 9 775 667 characters and 14 statements
— 12 of them for review positions nobody on that road reads — and 6–7 s before a panel of eight rows could
answer. `knowledge.listing.list_knowledge_titles` reads the listing's own selection
(`_prepared_listing`, `_listing_head`)
for the same `ListingAsk` and returns four properties of each entry — fqn, title, type and the content hash —
collected into one record. The hash is for the hourly vector reconcile (`KnowledgeIndexer._list_entries`, KR-55),
which keys each vector's freshness on it and read the listing page after page for it: 3 415 394 store accesses a
call for ai_council on 2026-11-18, 24 calls a day.

The known answer is the listing itself, read in the same world: for each ask the two reads name the same
(fqn, title, type) in the same order, and for the reconcile's ask — every branch, as the servicer reads its request
— the same (fqn, title, type, content_hash) as every page of the listing together. The world holds one entry of each
kind the selection decides about, written by the product's writer: a deleted one, a Draft Mode draft, a provisional
draft, ticket history, an entry only on a branch the reader is not on, an archived one, another project's, and one
whose title is empty.

WHAT TURNS THESE RED: a narrow read that drops a condition of the selection (an excluded kind comes back) or adds
one (history, the archived or the untitled entry goes missing); a fourth property that is not the listing's
`content_hash`; a statement per entry or a second one; a read that grows with the bodies or with another project's
entries; a body in the answer.

What it cannot see: the cost of the branch predicate at volume — the ten-times world is a project whose branches
were never swept, so its read is not narrowed by branch; the equality world judges the predicate's answer only.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import ListKnowledgeRequest
from ai_council_shared.branch_vocabulary import BRANCH_ALL
from graph_service.domain import reachability_cache, visibility
from graph_service.domain.anchors import BranchAnchor
from graph_service.domain.branches import BranchSpec, sync_branches
from graph_service.domain.held import EntryLayer
from graph_service.domain.knowledge import archive as knowledge_archive
from graph_service.domain.knowledge import entries as knowledge_entries
from graph_service.domain.knowledge import lifecycle as knowledge_lifecycle
from graph_service.domain.knowledge import listing as knowledge_listing
from graph_service.domain.knowledge.listing import ListingAsk, ListingLayers
from graph_service.domain.provenance import SOURCE_DISTILL
from graph_service.json_payload import json_payload
from graph_service.knowledge_read_rpcs import _listing_ask
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.integration.test_requirement_coverage_neo4j import ten_times_the_largest_base
from tests.neo4j_work import Work, WorkCountingRepository
from tests.scale_profile import HEADROOM, KNOWLEDGE_BODIES_CHARS_LARGEST, KNOWLEDGE_ENTRIES_STORED_LARGEST

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "54545454-1111-2222-3333-444444444444"
OTHER = "45454545-1111-2222-3333-444444444444"
REPO = "54545454-aaaa-bbbb-cccc-dddddddddddd"
ME = "user-me"
#: The ten-times world: every entry the largest project stores, each with the profile's mean body grown from a tenth.
ENTRIES = HEADROOM * KNOWLEDGE_ENTRIES_STORED_LARGEST
BODY_CHARS = KNOWLEDGE_BODIES_CHARS_LARGEST // KNOWLEDGE_ENTRIES_STORED_LARGEST
GROW_PAGE = 2_000

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[WorkCountingRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = WorkCountingRepository(driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        reachability_cache.clear()
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            reachability_cache.clear()
            await repo.close()


async def _write(graph: Neo4jRepository, title: str, *, branch: str = "stable", project: str = PID, **kw: Any) -> str:  # noqa: ANN401
    written = await knowledge_entries.create_knowledge(
        graph, project, "note", title, f"The body of {title}.",
        anchors=[BranchAnchor(repo_id=REPO, branch=branch, commit_sha=f"tip-{branch}")], **kw,
    )
    return str(written["fqn"])


@pytest_asyncio.fixture
async def world(graph: Neo4jRepository) -> Neo4jRepository:
    """One entry of each kind the selection decides about, written as the product writes it."""
    await sync_branches(
        graph, project_id=PID, repo_id=REPO, merges=[],
        branches=[
            BranchSpec(name="stable", tip_sha="tip-stable", is_default=True, is_base=True),
            BranchSpec(name="fix/other", tip_sha="tip-fix/other", parent="stable"),
        ],
    )
    reachability_cache.clear()
    await _write(graph, "kept")
    await _write(graph, "history", provenance_source=SOURCE_DISTILL)
    await _write(graph, "my draft", is_draft=True, draft_owner_id=ME)
    await _write(graph, "machine draft", layer=EntryLayer(provisional=True))
    await _write(graph, "on another branch", branch="fix/other")
    await _write(graph, "another project's", project=OTHER)
    deleted = await _write(graph, "deleted")
    assert not (await knowledge_lifecycle.delete_knowledge(graph, PID, deleted)).get("error")
    archived = await _write(graph, "archived")
    archived_reply = await knowledge_archive.archive_knowledge(graph, PID, archived, reason="kept out of delivery")
    assert not archived_reply.get("error")
    # No writer leaves a title empty; entries written before the title was required do, and the listing names them.
    untitled = await _write(graph, "to be untitled")
    await graph.query("MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.title = ''", fqn=untitled)
    reachability_cache.clear()
    return graph


#: Each ask a listing can be given, by what it changes about the selection.
ASKS: dict[str, ListingAsk] = {
    "the reader of titles": ListingAsk(project_id=PID, apply_branch_scope=True),
    "a caller with drafts": ListingAsk(project_id=PID, apply_branch_scope=True, caller_user_id=ME),
    "with the deleted": ListingAsk(project_id=PID, apply_branch_scope=True, include_deleted=True),
    "with machine drafts": ListingAsk(
        project_id=PID, apply_branch_scope=True, layers=ListingLayers(include_provisional=True),
    ),
    "without ticket history": ListingAsk(
        project_id=PID, apply_branch_scope=True, layers=ListingLayers(exclude_ticket_history=True),
    ),
    "on another branch": ListingAsk(
        project_id=PID, apply_branch_scope=True, line=visibility.ReaderLine(branch="fix/other", repo_id=REPO),
    ),
    "every branch": ListingAsk(project_id=PID, apply_branch_scope=True, line=visibility.ReaderLine(branch="*")),
    "no branch scope": ListingAsk(project_id=PID),
    "a word, a type and a page": ListingAsk(
        project_id=PID, apply_branch_scope=True, entry_type="note", name_match="e", limit=2, offset=1,
        sort_by="title", sort_desc=False,
    ),
}


def _named(entries: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
    return [(str(e["fqn"]), str(e["title"]), str(e["type"])) for e in entries]


@pytest.mark.parametrize("name", list(ASKS))
async def test_the_titles_read_names_what_the_listing_lists(world: Neo4jRepository, name: str) -> None:
    ask = ASKS[name]
    listed = await knowledge_listing.list_knowledge(world, **ask.arguments())
    titled = await knowledge_listing.list_knowledge_titles(world, ask)
    assert _named(titled["entries"]) == _named(listed["entries"]), (
        f"{name}: the narrow read selected {sorted(t for _, t, _ in _named(titled['entries']))} where the listing "
        f"lists {sorted(t for _, t, _ in _named(listed['entries']))}"
    )


async def test_the_reader_of_titles_is_given_what_its_panel_may_show(world: Neo4jRepository) -> None:
    """The known answer the listing must give as well, so a condition lost from both reads is seen too."""
    titled = await knowledge_listing.list_knowledge_titles(world, ASKS["the reader of titles"])
    assert sorted(t for _, t, _ in _named(titled["entries"])) == ["", "archived", "history", "kept"]
    assert {e["type"] for e in titled["entries"]} == {"note"}
    assert set(titled) == {"entries"}, "the narrow read answers with entries alone: no count travels"


def _hashed(entries: list[dict[str, Any]]) -> list[tuple[str, str, str, str]]:
    return sorted((str(e["fqn"]), str(e["title"]), str(e["type"]), str(e["content_hash"])) for e in entries)


async def _paged(graph: Neo4jRepository, ask: ListingAsk, *, page: int) -> list[dict[str, Any]]:
    """Every entry the listing names for ``ask``, page after page — the loop the reconcile ran before KR-55."""
    rows: dict[str, dict[str, Any]] = {}
    offset = 0
    while True:
        listed = await knowledge_listing.list_knowledge(graph, **replace(ask, limit=page, offset=offset).arguments())
        rows.update((str(e["fqn"]), e) for e in listed["entries"])
        if not listed["has_more"]:
            return list(rows.values())
        offset += len(listed["entries"])


async def test_the_reconcile_reads_every_branch_with_the_hash_the_listing_pages_carry(world: Neo4jRepository) -> None:
    """The reconcile's request (`ListKnowledgeRequest(project_id, branch="*")`, as the servicer reads it) answers the
    same (fqn, title, type, content_hash) as every page of the listing for that request — with an entry on two
    branches among them, and each hash the one the writer stored."""
    await knowledge_entries.create_knowledge(
        world, PID, "note", "on both branches", "The body of on both branches.",
        anchors=[
            BranchAnchor(repo_id=REPO, branch="stable", commit_sha="tip-stable"),
            BranchAnchor(repo_id=REPO, branch="fix/other", commit_sha="tip-fix/other"),
        ],
    )
    reachability_cache.clear()
    ask = _listing_ask(ListKnowledgeRequest(project_id=PID, branch=BRANCH_ALL))

    titled = await knowledge_listing.list_knowledge_titles(world, ask)
    paged = await _paged(world, ask, page=2)

    assert _hashed(titled["entries"]) == _hashed(paged), (
        "the narrow read's fourth property is not what the listing's pages carry in `content_hash`"
    )
    assert sorted(t for _, t, _, _ in _hashed(titled["entries"])) == [
        "", "archived", "history", "kept", "on another branch", "on both branches",
    ]
    stored = {
        str(row["fqn"]): str(row["hash"])
        for row in await world.query(
            "MATCH (k:KnowledgeEntry {project_id: $pid}) RETURN k.fqn AS fqn, k.content_hash AS hash", pid=PID,
        )
    }
    assert {fqn: digest for fqn, _, _, digest in _hashed(titled["entries"])} == {
        fqn: stored[fqn] for fqn, _, _, _ in _hashed(titled["entries"])
    }, "the hash travelled is not the one the writer stored"


async def test_a_listing_ask_is_the_listing_s_arguments() -> None:
    """`ListingAsk.arguments()` is unpacked into `list_knowledge` by the servicer: a field the listing does not take
    would fail every listing, and an argument the ask does not carry would never reach the narrow read."""
    import inspect  # noqa: PLC0415

    taken = set(inspect.signature(knowledge_listing.list_knowledge).parameters) - {"repo"}
    assert set(ListingAsk(project_id=PID).arguments()) == taken


async def _counted(graph: WorkCountingRepository, ask: ListingAsk) -> tuple[Work, str]:
    async with graph.counting(PID) as work:
        answer = json_payload(await knowledge_listing.list_knowledge_titles(graph, ask))
    return work, answer


def _entry_statements(work: Work) -> dict[str, int]:
    """The statements of a count that read entries — not the lookups of the reader's place (`branches:`)."""
    return {name: n for name, n in work.by_statement.items() if not name.startswith("branches:")}


async def _grow_bodies(graph: Neo4jRepository) -> None:
    """Every body of the project ten times longer, a page per statement."""
    for start in range(0, ENTRIES, GROW_PAGE):
        await graph.query(
            "UNWIND range($start, $end - 1) AS i "
            "MATCH (k:KnowledgeEntry {fqn: $pid + '::knowledge/note/base-' + toString(i)}) "
            "WITH k, reduce(s = '', n IN range(1, 10) | s + k.content) AS grown "
            "SET k.content = grown, k.content_chars = size(grown)",
            start=start, end=min(start + GROW_PAGE, ENTRIES), pid=PID,
        )


async def test_ten_times_the_largest_project_is_one_statement_whatever_lies_beside_it(
    graph: WorkCountingRepository,
) -> None:
    """Ten times every entry the largest project stores, then as many of another project's beside them, then bodies
    ten times longer: the narrow read is one statement, costs the same store accesses each time and answers the same
    characters. The listing on the same world is the control the instrument must tell apart."""
    await graph._ensure_label_index("KnowledgeEntry")  # noqa: SLF001 — what the write path creates
    await ten_times_the_largest_base(graph, PID, body="x" * (BODY_CHARS // HEADROOM), count=ENTRIES)
    ask = ListingAsk(project_id=PID, apply_branch_scope=True)
    await knowledge_listing.list_knowledge_titles(graph, ask)  # the plan, compiled once — production reads warm

    alone, answer = await _counted(graph, ask)
    assert len(json.loads(answer)["entries"]) == ENTRIES
    assert _entry_statements(alone) == {"knowledge:titles": 1}, f"the entries were read by {_entry_statements(alone)}"

    await ten_times_the_largest_base(graph, OTHER, body="y", count=ENTRIES)
    beside, answer_beside = await _counted(graph, ask)
    assert beside.db_hits == alone.db_hits, (
        f"another project's {ENTRIES} entries cost the read {beside.db_hits - alone.db_hits} more store accesses: "
        f"{beside.hits_beyond(alone)}"
    )
    assert answer_beside == answer

    await _grow_bodies(graph)
    grown, answer_grown = await _counted(graph, ask)
    assert grown.db_hits == alone.db_hits, f"bodies ten times longer cost {grown.hits_beyond(alone)} more"
    assert len(answer_grown) == len(answer), (
        f"bodies ten times longer made the answer {len(answer_grown) - len(answer)} characters longer — a body travels"
    )

    async with graph.counting(PID) as listing:
        await knowledge_listing.list_knowledge(graph, **ask.arguments())
    assert sum(_entry_statements(listing).values()) > 1, (
        f"the control: the listing reads the entries in {_entry_statements(listing)} — the instrument must tell the "
        "two roads apart"
    )
