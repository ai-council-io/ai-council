"""A write by an existing entry is refused when the writer's line cannot see that entry (BR-1.2).

ADR-061 keeps a branch's knowledge on its branch for READERS. Until BR-1.2 every write that
addresses an existing entry by fqn — update, merge, supersede, delete, restore, approve, archive,
unarchive — reached it from any line at all: a session on `feat-b` could rewrite the body a
session on `feat-a` reads, without ever having been able to read it.

The rule is the read rule, applied by the same function (`visibility.read_scope`, invariant 2 of
program BR): what a reader on the writer's line would see, the writer may change; everything
else is refused with FAILED_PRECONDITION and a sentence naming where the entry lives and how to
reach it. An ancestor's entry stays writable from a descendant — that is the case BR-4 turns into
a branch revision; today it is still an edit in place.

Everything runs through the real servicer on a real Neo4j: the refusal must leave as a status
BEFORE the audit row (`a refusal travels as a status`), and the entry must be unchanged after it.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
from typing import Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import (
    ArchiveKnowledgeRequest,
    DeclareSupersessionRequest,
    DeleteConventionRequest,
    MergeKnowledgeRequest,
    ProjectEntityRequest,
    UpdateKnowledgeRequest,
)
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

#: The phrase every refusal of this rule carries — and no other refusal does.
UNSEEN = "does not see"


class _RecordingAudit:
    """An audit emitter that remembers what it was asked to write."""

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


async def _store(
    repo: Neo4jRepository, title: str, branch: str, *, project_id: str = PID, task_id: str = "",
) -> str:
    written = await create_knowledge(
        repo, project_id, "note", title, f"{title} — the body as written",
        author_ids=[AUTHOR],
        anchors=[BranchAnchor(repo_id=REPO, branch=branch, commit_sha="", task_id=task_id)],
    )
    assert isinstance(written, dict), written
    return str(written["fqn"])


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


def _servicer(repo: Neo4jRepository) -> tuple[GraphServiceImpl, _RecordingAudit]:
    audit = _RecordingAudit()
    return GraphServiceImpl(repository=repo, audit=audit), audit  # type: ignore[arg-type]


async def _edit(
    servicer: GraphServiceImpl, fqn: str, branch: str, *, project_id: str = PID, task_id: str = "",
) -> object:
    return await servicer.update_knowledge(UpdateKnowledgeRequest(
        project_id=project_id, fqn=fqn, content="rewritten from elsewhere",
        author_ids=f'["{AUTHOR}"]', branch=branch, repo_id=REPO, task_id=task_id,
    ))


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.usefixtures("writes_scoped")
class TestAnEditFromALineThatCannotSeeTheEntry:
    async def test_a_neighbour_s_entry_is_refused_unchanged_and_unaudited(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _sweep(graph_repo)
        fqn = await _store(graph_repo, "a finding of feat-a", "feat-a")
        servicer, audit = _servicer(graph_repo)

        with pytest.raises(GRPCError) as refused:
            await _edit(servicer, fqn, "feat-b")

        assert refused.value.status is Status.FAILED_PRECONDITION
        message = str(refused.value.message)
        assert UNSEEN in message and "feat-a" in message and "feat-b" in message, message
        assert "move_to_current_branch" in message, "the sentence must say how to reach the entry"
        assert await _body(graph_repo, fqn) == "a finding of feat-a — the body as written"
        assert audit.rows == []

    async def test_an_entry_on_the_writer_s_own_branch_is_edited(self, graph_repo: Neo4jRepository) -> None:
        await _sweep(graph_repo)
        fqn = await _store(graph_repo, "a finding of feat-a", "feat-a")
        servicer, audit = _servicer(graph_repo)

        await _edit(servicer, fqn, "feat-a")

        assert await _body(graph_repo, fqn) == "rewritten from elsewhere"
        assert [row["action"] for row in audit.rows] == ["update"]

    @pytest.mark.parametrize(("entry_on", "writer_on"), [
        ("main", "feat-b"), ("feat-a", "feat-a-child"), ("main", "feat-a-child"),
    ])
    async def test_an_ancestor_s_entry_is_edited_from_a_descendant(
        self, graph_repo: Neo4jRepository, entry_on: str, writer_on: str,
    ) -> None:
        """Visible, so writable: the edit is the descendant's own text of the entry, and the head keeps main's."""
        await _sweep(graph_repo)
        fqn = await _store(graph_repo, f"a finding of {entry_on}", entry_on)
        servicer, _audit = _servicer(graph_repo)

        await _edit(servicer, fqn, writer_on)

        assert await _body_on(graph_repo, fqn, writer_on) == "rewritten from elsewhere"
        assert await _body(graph_repo, fqn) == f"a finding of {entry_on} — the body as written"

    async def test_a_descendant_s_entry_is_refused_from_its_ancestor(self, graph_repo: Neo4jRepository) -> None:
        await _sweep(graph_repo)
        fqn = await _store(graph_repo, "a finding of feat-a-child", "feat-a-child")
        servicer, _audit = _servicer(graph_repo)

        with pytest.raises(GRPCError) as refused:
            await _edit(servicer, fqn, "feat-a")
        assert refused.value.status is Status.FAILED_PRECONDITION

    async def test_a_writer_with_no_line_writes_as_a_reader_without_one(self, graph_repo: Neo4jRepository) -> None:
        """Empty is the base view — the default branch's line — exactly as for a reader."""
        await _sweep(graph_repo)
        on_main = await _store(graph_repo, "a finding of main", "main")
        on_feat = await _store(graph_repo, "a finding of feat-a", "feat-a")
        servicer, _audit = _servicer(graph_repo)

        await _edit(servicer, on_main, "")
        with pytest.raises(GRPCError) as refused:
            await _edit(servicer, on_feat, "")

        assert await _body(graph_repo, on_main) == "rewritten from elsewhere"
        assert refused.value.status is Status.FAILED_PRECONDITION
        assert "no branch" in str(refused.value.message), refused.value.message

    async def test_a_branch_the_graph_does_not_know_is_read_as_the_default_and_says_so(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _sweep(graph_repo)
        on_main = await _store(graph_repo, "a finding of main", "main")
        on_feat = await _store(graph_repo, "a finding of feat-a", "feat-a")
        servicer, _audit = _servicer(graph_repo)

        await _edit(servicer, on_main, "never-pushed")
        with pytest.raises(GRPCError) as refused:
            await _edit(servicer, on_feat, "never-pushed")

        assert refused.value.status is Status.FAILED_PRECONDITION
        assert "does not know" in str(refused.value.message), refused.value.message

    async def test_every_branch_is_not_a_line_to_write_from(self, graph_repo: Neo4jRepository) -> None:
        await _sweep(graph_repo)
        fqn = await _store(graph_repo, "a finding of feat-a", "feat-a")
        servicer, _audit = _servicer(graph_repo)

        with pytest.raises(GRPCError) as refused:
            await _edit(servicer, fqn, "*")
        assert refused.value.status is Status.INVALID_ARGUMENT

    async def test_a_project_without_a_branch_graph_is_not_narrowed(self, graph_repo: Neo4jRepository) -> None:
        """The read rule's first degradation: nothing swept, nothing to narrow by."""
        fqn = await _store(graph_repo, "a finding nobody placed", "feat-a", project_id=UNSWEPT)
        servicer, _audit = _servicer(graph_repo)

        await _edit(servicer, fqn, "feat-b", project_id=UNSWEPT)

        assert await _body(graph_repo, fqn, UNSWEPT) == "rewritten from elsewhere"


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.usefixtures("writes_scoped")
class TestATaskStandsOwnUncommittedEntry:
    """A pending anchor with a task belongs to that stand alone (ADR-061 §4), for writers too."""

    async def test_the_stand_that_wrote_it_edits_it(self, graph_repo: Neo4jRepository) -> None:
        await _sweep(graph_repo)
        fqn = await _store(graph_repo, "stand work", "feat-a", task_id="task-1")
        servicer, _audit = _servicer(graph_repo)

        await _edit(servicer, fqn, "feat-a", task_id="task-1")

        assert await _body(graph_repo, fqn) == "rewritten from elsewhere"

    @pytest.mark.parametrize("task_id", ["", "task-2"])
    async def test_another_stand_or_none_is_refused(self, graph_repo: Neo4jRepository, task_id: str) -> None:
        await _sweep(graph_repo)
        fqn = await _store(graph_repo, "stand work", "feat-a", task_id="task-1")
        servicer, _audit = _servicer(graph_repo)

        with pytest.raises(GRPCError) as refused:
            await _edit(servicer, fqn, "feat-a", task_id=task_id)
        assert refused.value.status is Status.FAILED_PRECONDITION


Road = Callable[[GraphServiceImpl, str, str, str], Awaitable[object]]


def _roads() -> dict[str, Road]:
    """Every write by fqn the rule governs, each sending (entry, helper entry, writer's branch)."""

    async def update(s: GraphServiceImpl, fqn: str, _other: str, branch: str) -> object:
        return await _edit(s, fqn, branch)

    async def delete(s: GraphServiceImpl, fqn: str, _other: str, branch: str) -> object:
        return await s.delete_knowledge(DeleteConventionRequest(
            project_id=PID, fqn=fqn, caller_user_id=AUTHOR, branch=branch, repo_id=REPO))

    async def restore(s: GraphServiceImpl, fqn: str, _other: str, branch: str) -> object:
        return await s.restore_knowledge(DeleteConventionRequest(
            project_id=PID, fqn=fqn, caller_user_id=AUTHOR, branch=branch, repo_id=REPO))

    async def unarchive(s: GraphServiceImpl, fqn: str, _other: str, branch: str) -> object:
        return await s.unarchive_knowledge(DeleteConventionRequest(
            project_id=PID, fqn=fqn, caller_user_id=AUTHOR, branch=branch, repo_id=REPO))

    async def archive(s: GraphServiceImpl, fqn: str, _other: str, branch: str) -> object:
        return await s.archive_knowledge(ArchiveKnowledgeRequest(
            project_id=PID, fqn=fqn, caller_user_id=AUTHOR, reason="probe", branch=branch, repo_id=REPO))

    async def approve(s: GraphServiceImpl, fqn: str, _other: str, branch: str) -> object:
        return await s.approve_knowledge(ProjectEntityRequest(
            project_id=PID, fqn=fqn, caller_user_id=AUTHOR, branch=branch, repo_id=REPO))

    async def merge_as_target(s: GraphServiceImpl, fqn: str, other: str, branch: str) -> object:
        return await s.merge_knowledge(MergeKnowledgeRequest(
            project_id=PID, target_fqn=fqn, source_fqns=[other], merged_content="merged",
            author_ids=f'["{AUTHOR}"]', branch=branch, repo_id=REPO))

    async def merge_as_source(s: GraphServiceImpl, fqn: str, other: str, branch: str) -> object:
        return await s.merge_knowledge(MergeKnowledgeRequest(
            project_id=PID, target_fqn=other, source_fqns=[fqn], merged_content="merged",
            author_ids=f'["{AUTHOR}"]', branch=branch, repo_id=REPO))

    async def superseded(s: GraphServiceImpl, fqn: str, other: str, branch: str) -> object:
        return await s.declare_supersession(DeclareSupersessionRequest(
            project_id=PID, superseded_fqn=fqn, superseded_by_fqn=other, reason="probe",
            branch=branch, repo_id=REPO))

    async def superseding(s: GraphServiceImpl, fqn: str, other: str, branch: str) -> object:
        return await s.declare_supersession(DeclareSupersessionRequest(
            project_id=PID, superseded_fqn=other, superseded_by_fqn=fqn, reason="probe",
            branch=branch, repo_id=REPO))

    return {f.__name__: f for f in (
        update, delete, restore, unarchive, archive, approve,
        merge_as_target, merge_as_source, superseded, superseding,
    )}


ROADS = _roads()

_STATE = (
    "MATCH (k:KnowledgeEntry) WHERE k.project_id = $pid "
    "RETURN k.fqn AS fqn, k.content_hash AS hash, k.deleted_at AS deleted, "
    "k.archived_at AS archived, k.is_draft AS draft ORDER BY fqn"
)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.usefixtures("writes_scoped")
class TestEveryRoadByAddress:
    @pytest.mark.parametrize("road", sorted(ROADS))
    async def test_the_road_refuses_an_entry_out_of_sight_and_writes_nothing(
        self, graph_repo: Neo4jRepository, road: str,
    ) -> None:
        await _sweep(graph_repo)
        hidden = await _store(graph_repo, "a finding of feat-a", "feat-a")
        mine = await _store(graph_repo, "a finding of feat-b", "feat-b")
        servicer, audit = _servicer(graph_repo)
        before = await graph_repo.query(_STATE, pid=PID)

        with pytest.raises(GRPCError) as refused:
            await ROADS[road](servicer, hidden, mine, "feat-b")

        assert refused.value.status is Status.FAILED_PRECONDITION
        assert UNSEEN in str(refused.value.message), refused.value.message
        assert await graph_repo.query(_STATE, pid=PID) == before
        assert audit.rows == []

    @pytest.mark.parametrize("road", sorted(ROADS))
    async def test_the_same_road_from_the_entry_s_own_line_meets_no_such_refusal(
        self, graph_repo: Neo4jRepository, road: str,
    ) -> None:
        """The control: the road itself may refuse for its own reasons, never for this one."""
        await _sweep(graph_repo)
        entry = await _store(graph_repo, "a finding of feat-a", "feat-a")
        other = await _store(graph_repo, "another finding of feat-a", "feat-a")
        servicer, _audit = _servicer(graph_repo)

        try:
            await ROADS[road](servicer, entry, other, "feat-a")
        except GRPCError as exc:
            assert UNSEEN not in str(exc.message), exc.message


@pytest.mark.integration
@pytest.mark.asyncio
async def test_with_branch_visibility_off_the_product_writes_as_it_did(graph_repo: Neo4jRepository) -> None:
    """A deployment that switches branch visibility off writes as it did before branches (one lever)."""
    await _sweep(graph_repo)
    fqn = await _store(graph_repo, "a finding of feat-a", "feat-a")
    servicer, _audit = _servicer(graph_repo)

    with patch("graph_service.writer_line.settings") as lever:
        lever.branch_scoped_reads = False
        await _edit(servicer, fqn, "feat-b")

    assert await _body(graph_repo, fqn) == "rewritten from elsewhere"
