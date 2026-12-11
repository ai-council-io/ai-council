"""A store by title writes over a same-titled entry only when the writer's line sees it (BR-1.3).

`store_knowledge` is idempotent by title: a second store with the same (title, type) updates the
entry instead of making a duplicate. Until BR-1.3 the search for that entry spanned the whole
project, so a session on `feat-b` storing "Cache policy" rewrote the "Cache policy" a session on
`feat-a` had written — an entry `feat-b` could not even read — and the answer said "updated".

The search is now narrowed by the read rule itself (`visibility.writer_scope` → `read_scope` →
`VISIBLE_ANCHOR_PREDICATE`, invariant 2 of program BR). A namesake outside the writer's line is
left exactly as it was; a new entry is written on the writer's branch; the answer names both.
An ancestor's entry is still found and updated — BR-4 turns that into a branch revision.

Everything runs through the real servicer on a real Neo4j, because the narrowing is Cypher and a
double of the repository would answer whatever its author believed.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Iterator
from typing import Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import CreateKnowledgeRequest, KnowledgeAnchor
from graph_service.domain import reachability_cache, visibility
from graph_service.domain.anchors import BranchAnchor
from graph_service.domain.branches import BranchSpec, sync_branches
from graph_service.domain.knowledge.entries import create_knowledge
from graph_service.domain.knowledge.reads import get_knowledge
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from grpclib import GRPCError
from grpclib.const import Status
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

PID = "11111111-1111-1111-1111-111111111111"
UNSWEPT = "33333333-3333-3333-3333-333333333333"
REPO = "22222222-2222-2222-2222-222222222222"
AUTHOR = "aaaaaaaa-0000-0000-0000-000000000001"
TITLE = "Cache policy for the session store"
ORIGINAL = "the body its own branch wrote"
RESTORED = "the body a store by title brought"


class _RecordingAudit:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def emit(self, **row: Any) -> None:  # noqa: ANN401 — the emitter's keyword surface
        self.rows.append(row)


@pytest_asyncio.fixture
async def graph_repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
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


@pytest.fixture
def writes_scoped() -> Iterator[None]:
    """The rule as it ships: `branch_scoped_reads`, the one lever of branch visibility, on (BR-1.5)."""
    with patch("graph_service.writer_line.settings") as lever:
        lever.branch_scoped_reads = True
        yield


async def _sweep(repo: Neo4jRepository) -> None:
    """main ← feat-a ← feat-a-child, and main ← feat-b beside them."""
    await sync_branches(
        repo, project_id=PID, repo_id=REPO,
        branches=[
            BranchSpec(name="main", tip_sha="m1", is_default=True, is_base=True, parent=""),
            BranchSpec(name="feat-a", tip_sha="a1", is_default=False, is_base=False, parent="main"),
            BranchSpec(name="feat-b", tip_sha="b1", is_default=False, is_base=False, parent="main"),
            BranchSpec(name="feat-a-child", tip_sha="c1", is_default=False, is_base=False, parent="feat-a"),
        ],
        merges=[],
    )


async def _seed(
    repo: Neo4jRepository, branch: str, *, project_id: str = PID, task_id: str = "",
) -> str:
    """The namesake, written on its own branch by the domain — no search, just an entry there."""
    written = await create_knowledge(
        repo, project_id, "note", TITLE, ORIGINAL,
        author_ids=[AUTHOR],
        anchors=[BranchAnchor(repo_id=REPO, branch=branch, commit_sha="", task_id=task_id)],
    )
    assert isinstance(written, dict), written
    return str(written["fqn"])


async def _store_by_title(
    servicer: GraphServiceImpl, branch: str, *, project_id: str = PID, task_id: str = "",
) -> dict[str, Any]:
    """What `store_knowledge` sends: upsert by title, anchored and stated from the writer's line."""
    reply = await servicer.create_knowledge(CreateKnowledgeRequest(
        project_id=project_id, type="note", title=TITLE, content=RESTORED,
        author_ids=json.dumps([AUTHOR]), upsert_by_title=True,
        anchors=[KnowledgeAnchor(repo_id=REPO, branch=branch)],
        branch=branch, repo_id=REPO, task_id=task_id,
    ))
    return json.loads(reply.json_payload)


async def _body(repo: Neo4jRepository, fqn: str, project_id: str = PID) -> str:
    """What a reader with no line gets — the head's text."""
    entry = await get_knowledge(repo, project_id, fqn, caller_user_id=AUTHOR)
    return str(entry.get("content") or "")


async def _body_on(repo: Neo4jRepository, fqn: str, branch: str, project_id: str = PID) -> str:
    """What a reader on ``branch`` gets: the text of the line it stands on, revision or head."""
    entry = await get_knowledge(
        repo, project_id, fqn, caller_user_id=AUTHOR,
        line=visibility.ReaderLine(branch=branch, repo_id=REPO),
    )
    return str(entry.get("content") or "")


async def _titled(repo: Neo4jRepository, project_id: str = PID) -> list[str]:
    rows = await repo.query(
        "MATCH (k:KnowledgeEntry {project_id: $pid, title: $title}) RETURN k.fqn AS fqn ORDER BY fqn",
        pid=project_id, title=TITLE,
    )
    return [str(r["fqn"]) for r in rows]


def _servicer(repo: Neo4jRepository) -> GraphServiceImpl:
    return GraphServiceImpl(repository=repo, audit=_RecordingAudit())  # type: ignore[arg-type]


def _named(answer: dict[str, Any]) -> dict[str, list[str]]:
    unseen = answer.get("upsert_unseen") or {}
    return {e["fqn"]: e["branches"] for e in unseen.get("entries", [])}


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.usefixtures("writes_scoped")
class TestANamesakeTheWriterCannotSee:
    async def test_a_neighbour_s_namesake_is_untouched_and_a_new_entry_is_written_on_the_writer_s_branch(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _sweep(graph_repo)
        theirs = await _seed(graph_repo, "feat-a")

        answer = await _store_by_title(_servicer(graph_repo), "feat-b")

        assert await _body(graph_repo, theirs) == ORIGINAL, "a line that cannot read the entry rewrote it"
        mine = str(answer["fqn"])
        assert mine != theirs
        assert await _body(graph_repo, mine) == RESTORED
        assert answer["anchored_branches"] == ["feat-b"], answer.get("anchored_branches")
        assert _named(answer) == {theirs: ["feat-a"]}, answer.get("upsert_unseen")
        assert sorted(await _titled(graph_repo)) == sorted([theirs, mine])

    async def test_a_descendant_s_namesake_is_not_reached_from_its_ancestor(self, graph_repo: Neo4jRepository) -> None:
        await _sweep(graph_repo)
        theirs = await _seed(graph_repo, "feat-a-child")

        answer = await _store_by_title(_servicer(graph_repo), "feat-a")

        assert await _body(graph_repo, theirs) == ORIGINAL
        assert str(answer["fqn"]) != theirs
        assert _named(answer) == {theirs: ["feat-a-child"]}

    async def test_a_second_store_from_the_same_line_updates_its_own_entry_and_still_names_the_neighbour(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Idempotency holds inside the line: no third entry, the neighbour still untouched."""
        await _sweep(graph_repo)
        theirs = await _seed(graph_repo, "feat-a")
        servicer = _servicer(graph_repo)
        mine = str((await _store_by_title(servicer, "feat-b"))["fqn"])

        again = await _store_by_title(servicer, "feat-b")

        assert str(again["fqn"]) == mine
        assert await _body(graph_repo, theirs) == ORIGINAL
        assert sorted(await _titled(graph_repo)) == sorted([theirs, mine])

    async def test_another_stand_s_uncommitted_namesake_is_not_reached(self, graph_repo: Neo4jRepository) -> None:
        """A pending entry belongs to its own task (ADR-061 §4): another stand on the same branch does not see it."""
        await _sweep(graph_repo)
        theirs = await _seed(graph_repo, "feat-a", task_id="task-1")
        await graph_repo.query(
            "MATCH (:KnowledgeEntry {fqn: $fqn})-[a:ANCHORED_IN]->() SET a.anchor_state = 'pending'", fqn=theirs,
        )

        answer = await _store_by_title(_servicer(graph_repo), "feat-a", task_id="task-2")

        assert await _body(graph_repo, theirs) == ORIGINAL
        assert str(answer["fqn"]) != theirs


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.usefixtures("writes_scoped")
class TestANamesakeTheWriterSees:
    async def test_an_entry_on_the_writer_s_own_branch_is_updated(self, graph_repo: Neo4jRepository) -> None:
        await _sweep(graph_repo)
        theirs = await _seed(graph_repo, "feat-a")

        answer = await _store_by_title(_servicer(graph_repo), "feat-a")

        assert str(answer["fqn"]) == theirs
        assert await _body(graph_repo, theirs) == RESTORED
        assert "upsert_unseen" not in answer

    @pytest.mark.parametrize(("entry_on", "writer_on"), [
        ("main", "feat-b"), ("feat-a", "feat-a-child"), ("main", "feat-a-child"),
    ])
    async def test_an_ancestor_s_entry_is_updated_from_a_descendant(
        self, graph_repo: Neo4jRepository, entry_on: str, writer_on: str,
    ) -> None:
        """Visible, so found: the store is the descendant's own text of the entry, and the head keeps main's."""
        await _sweep(graph_repo)
        theirs = await _seed(graph_repo, entry_on)

        answer = await _store_by_title(_servicer(graph_repo), writer_on)

        assert str(answer["fqn"]) == theirs
        assert await _body_on(graph_repo, theirs, writer_on) == RESTORED
        assert await _body(graph_repo, theirs) == ORIGINAL

    async def test_the_seen_namesake_is_taken_over_an_unseen_one(self, graph_repo: Neo4jRepository) -> None:
        """Both exist; the unseen one is newer. The search takes the one the line sees, and names the other."""
        await _sweep(graph_repo)
        mine = await _seed(graph_repo, "feat-b")
        theirs = await _seed(graph_repo, "feat-a")

        answer = await _store_by_title(_servicer(graph_repo), "feat-b")

        assert str(answer["fqn"]) == mine
        assert await _body(graph_repo, mine) == RESTORED
        assert await _body(graph_repo, theirs) == ORIGINAL

    async def test_a_store_on_a_branch_the_graph_does_not_know_searches_the_default_line(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The read rule's second degradation: an unknown branch reads as the base."""
        await _sweep(graph_repo)
        on_main = await _seed(graph_repo, "main")

        answer = await _store_by_title(_servicer(graph_repo), "never-pushed")

        assert str(answer["fqn"]) == on_main

    async def test_a_project_without_a_branch_graph_is_not_narrowed(self, graph_repo: Neo4jRepository) -> None:
        """The read rule's first degradation: nothing swept, nothing to narrow by."""
        theirs = await _seed(graph_repo, "feat-a", project_id=UNSWEPT)

        answer = await _store_by_title(_servicer(graph_repo), "feat-b", project_id=UNSWEPT)

        assert str(answer["fqn"]) == theirs

    async def test_every_branch_is_not_a_line_to_store_from(self, graph_repo: Neo4jRepository) -> None:
        await _sweep(graph_repo)
        theirs = await _seed(graph_repo, "feat-a")

        with pytest.raises(GRPCError) as refused:
            await _store_by_title(_servicer(graph_repo), "*")

        assert refused.value.status is Status.INVALID_ARGUMENT
        assert await _body(graph_repo, theirs) == ORIGINAL


@pytest.mark.integration
@pytest.mark.asyncio
async def test_with_branch_visibility_off_the_product_stores_as_it_did(graph_repo: Neo4jRepository) -> None:
    """A deployment that switches branch visibility off writes as it did before branches (one lever)."""
    await _sweep(graph_repo)
    theirs = await _seed(graph_repo, "feat-a")

    with patch("graph_service.writer_line.settings") as lever:
        lever.branch_scoped_reads = False
        answer = await _store_by_title(_servicer(graph_repo), "feat-b")

    assert str(answer["fqn"]) == theirs
    assert await _body(graph_repo, theirs) == RESTORED
