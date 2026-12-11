"""Every read path must say which branch an entry lives on, and honour ``*``.

Two promises, both only provable against real Neo4j: the labelling is a pattern
comprehension inside the RETURN clause, and the visibility predicate is spliced
into the WHERE just before it — a fake store proves neither, and getting the
splice wrong is a syntax error at best and a silently unfiltered read at worst.

**Why the label.** An agent decides from these rows what to trust and what to
merge. It could not see placement anywhere except ``list_knowledge``, and the
omission cost a live leak: an entry private to ``feat/rewind`` and marked SECRET
was merged into a ``master``-anchored one and published to the repository (D21).
graph-service refuses that merge now, but a refusal teaches only after the
attempt, and every other judgement made from unlabelled rows rests on the same
missing fact.

**Why ``*`` has to be asked for.** "No branch named" used to mean two things at
once — an analyst who wants the whole picture, and an agent that did not say
where it stands. Both got the base layer. Widening the silent case would be the
worse repair; naming the wide view is the fix.
"""
from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.branch_vocabulary import BRANCH_ALL
from graph_service.domain import reachability_cache, visibility
from graph_service.domain.anchors import BranchAnchor
from graph_service.domain.branches import BranchSpec, sync_branches
from graph_service.domain.knowledge.entries import create_knowledge
from graph_service.domain.knowledge.listing import list_knowledge
from graph_service.domain.knowledge.reads import get_knowledge_for_briefing, get_knowledge_for_entity
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

PID = "11111111-1111-1111-1111-111111111111"
REPO = "22222222-2222-2222-2222-222222222222"
ENTITY = f"{PID}::file/app/pay.py"


@pytest_asyncio.fixture
async def graph_repo(
    neo4j_container: Neo4jContainer,
) -> AsyncGenerator[Neo4jRepository, None]:
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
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


async def _project(repo: Neo4jRepository) -> None:
    """main plus a feature branch, one documented entity, an entry on each."""
    await sync_branches(
        repo, project_id=PID, repo_id=REPO,
        branches=[
            BranchSpec(name="main", tip_sha="m1", is_default=True, is_base=True),
            BranchSpec(name="feat/rewind", tip_sha="f1", parent="main"),
        ],
        merges=[],
    )
    await repo.upsert_node(
        "Entity", ENTITY, {"fqn": ENTITY, "project_id": PID, "name": "pay.py"},
    )
    for branch, title, sha in (
        ("main", "how payments work", "m1"),
        ("feat/rewind", "the rewind experiment", "f1"),
    ):
        created = await create_knowledge(
            repo, PID, "note", title, "body",
            anchors=[BranchAnchor(repo_id=REPO, branch=branch, commit_sha=sha)],
        )
        await repo.create_edge(created["fqn"], ENTITY, "DOCUMENTS", None)
    reachability_cache.clear()


def _by_title(entries: list[dict]) -> dict[str, list[str]]:
    return {e["title"]: e.get("branches", []) for e in entries}


@pytest.mark.integration
@pytest.mark.asyncio
class TestEveryReadPathNamesTheBranch:
    async def test_the_entity_read_does(self, graph_repo: Neo4jRepository) -> None:
        await _project(graph_repo)

        entries = await get_knowledge_for_entity(
            graph_repo, PID, ENTITY,
            line=visibility.ReaderLine(branch="feat/rewind", repo_id=REPO), apply_branch_scope=True,
        )

        assert _by_title(entries) == {
            "how payments work": ["main"],
            "the rewind experiment": ["feat/rewind"],
        }

    async def test_the_briefing_read_does(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _project(graph_repo)

        entries = await get_knowledge_for_briefing(
            graph_repo, PID, ENTITY,
            line=visibility.ReaderLine(branch="feat/rewind", repo_id=REPO), apply_branch_scope=True,
        )

        assert _by_title(entries) == {
            "how payments work": ["main"],
            "the rewind experiment": ["feat/rewind"],
        }

    async def test_the_listing_does(self, graph_repo: Neo4jRepository) -> None:
        await _project(graph_repo)

        listed = await list_knowledge(
            graph_repo, PID,
            line=visibility.ReaderLine(branch="feat/rewind", repo_id=REPO), apply_branch_scope=True,
        )

        assert _by_title(listed["entries"]) == {
            "how payments work": ["main"],
            "the rewind experiment": ["feat/rewind"],
        }


@pytest.mark.integration
@pytest.mark.asyncio
class TestTheWideView:
    async def test_it_returns_entries_from_every_branch(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """What a reader on ``main`` cannot see, and an analyst asking for the
        whole project should."""
        await _project(graph_repo)

        narrow = await get_knowledge_for_entity(
            graph_repo, PID, ENTITY,
            line=visibility.ReaderLine(branch="main", repo_id=REPO), apply_branch_scope=True,
        )
        wide = await get_knowledge_for_entity(
            graph_repo, PID, ENTITY,
            line=visibility.ReaderLine(branch=BRANCH_ALL, repo_id=REPO), apply_branch_scope=True,
        )

        assert set(_by_title(narrow)) == {"how payments work"}
        assert set(_by_title(wide)) == {
            "how payments work", "the rewind experiment",
        }

    async def test_the_wide_rows_still_carry_their_branch(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The label is what makes the wide view usable rather than confusing —
        it is the whole reason the view can be ungated."""
        await _project(graph_repo)

        wide = await list_knowledge(
            graph_repo, PID,
            line=visibility.ReaderLine(branch=BRANCH_ALL, repo_id=REPO), apply_branch_scope=True,
        )

        assert _by_title(wide["entries"])["the rewind experiment"] == [
            "feat/rewind",
        ]

    async def test_it_is_the_briefing_view_too(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _project(graph_repo)

        wide = await get_knowledge_for_briefing(
            graph_repo, PID, ENTITY,
            line=visibility.ReaderLine(branch=BRANCH_ALL, repo_id=REPO), apply_branch_scope=True,
        )

        assert set(_by_title(wide)) == {
            "how payments work", "the rewind experiment",
        }

    async def test_saying_nothing_is_still_the_base_layer(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The half that must NOT change. An agent that omits its branch is not
        asking for everything, and reading its silence as the wide view would
        hand the whole project to the reader least entitled to it."""
        await _project(graph_repo)

        silent = await get_knowledge_for_entity(
            graph_repo, PID, ENTITY,
            line=visibility.ReaderLine(branch="", repo_id=REPO), apply_branch_scope=True,
        )

        assert set(_by_title(silent)) == {"how payments work"}
