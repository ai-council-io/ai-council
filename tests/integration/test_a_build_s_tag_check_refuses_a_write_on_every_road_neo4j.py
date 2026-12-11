"""A build's own check of an entry's tags stops the write on every road that sets them (ADR-230, `GraphExtension`).

graph-service asks the build's extension (`graph_service.extension.build_tags_refusal`) right beside the defect
check, on the same roads: a create, a store by title, an update, a merge. Through the real servicer on a real
Neo4j, with a stand-in extension that refuses one tag: what the extension is handed is what the entry will
carry AFTER the write (the stored tags and title when the call sends none), and a refused write leaves nothing
behind — no new node, a found entry unchanged, a merge's sources not retired. The open build (the contract
itself) refuses nothing, which is the control.

Import is not asked, for the reason the defect check's gate gives; it is not pinned here.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Iterator, Sequence
from typing import Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import (
    CreateKnowledgeRequest,
    MergeKnowledgeRequest,
    UpdateKnowledgeRequest,
)
from graph_service import extension
from graph_service.domain import reachability_cache
from graph_service.domain.knowledge.defect_tags import StoredEntry
from graph_service.extension import GraphExtension
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from grpclib import GRPCError
from grpclib.const import Status
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

PID = "33333333-3333-3333-3333-333333333333"
AUTHOR = "aaaaaaaa-0000-0000-0000-000000000003"
REFUSED_TAG = "refused-by-the-build"


class _Refusing(GraphExtension):
    """A build that refuses any entry left carrying ``REFUSED_TAG``, and remembers what it was asked."""

    def __init__(self) -> None:
        self.asked: list[tuple[tuple[str, ...], str | None, StoredEntry | None]] = []

    def tags_refusal(
        self, tags: Sequence[str], *, fqn: str, title: str | None, stored: StoredEntry | None,
    ) -> dict[str, Any] | None:
        self.asked.append((tuple(tags), title, stored))
        if REFUSED_TAG in tags:
            return {"error": f"this build refuses {REFUSED_TAG}", "invalid": "build_tags", "fqn": fqn}
        return None


class _Audit:
    async def emit(self, **row: Any) -> None:  # noqa: ANN401 — the emitter's keyword surface
        """Nothing to keep: this file judges the write, not its row."""


@pytest.fixture
def build() -> Iterator[_Refusing]:
    refusing = _Refusing()
    with patch.object(extension, "build_extension", return_value=refusing):
        yield refusing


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
def servicer(graph_repo: Neo4jRepository) -> GraphServiceImpl:
    return GraphServiceImpl(repository=graph_repo, audit=_Audit())  # type: ignore[arg-type]


async def _create(
    servicer: GraphServiceImpl, title: str, tags: list[str], *, upsert: bool = False,
) -> dict[str, Any]:
    reply = await servicer.create_knowledge(CreateKnowledgeRequest(
        project_id=PID, type="note", title=title, content=f"the body of {title}",
        tags=json.dumps(tags), author_ids=json.dumps([AUTHOR]), upsert_by_title=upsert,
    ))
    return json.loads(reply.json_payload)


async def _titled(repo: Neo4jRepository, title: str) -> list[dict[str, Any]]:
    return await repo.query(
        "MATCH (k:KnowledgeEntry {project_id: $pid, title: $title}) "
        "RETURN k.fqn AS fqn, k.deleted_at AS deleted_at, k.tags AS tags, k.content AS content",
        pid=PID, title=title,
    )


async def _refused(call: Any) -> GRPCError:  # noqa: ANN401 — an awaitable RPC call
    with pytest.raises(GRPCError) as caught:
        await call
    assert caught.value.status is Status.INVALID_ARGUMENT, caught.value
    assert REFUSED_TAG in str(caught.value.message), "the build's own sentence reaches the caller"
    return caught.value


@pytest.mark.integration
@pytest.mark.asyncio
class TestEveryRoad:
    async def test_a_create_is_refused_and_nothing_is_written(
        self, servicer: GraphServiceImpl, graph_repo: Neo4jRepository, build: _Refusing,
    ) -> None:
        await _refused(_create(servicer, "A new entry", ["note", REFUSED_TAG]))

        assert await _titled(graph_repo, "A new entry") == []
        assert build.asked[-1] == (("note", REFUSED_TAG), "A new entry", None), "a new entry has no stored state"

    async def test_a_store_by_title_over_a_found_entry_is_refused_and_leaves_it_as_it_was(
        self, servicer: GraphServiceImpl, graph_repo: Neo4jRepository, build: _Refusing,
    ) -> None:
        await _create(servicer, "Found by title", ["note"])

        await _refused(_create(servicer, "Found by title", ["note", REFUSED_TAG], upsert=True))

        [found] = await _titled(graph_repo, "Found by title")
        assert json.loads(found["tags"]) == ["note"]
        assert found["content"] == "the body of Found by title"
        assert build.asked[-1][2] == StoredEntry("Found by title", ("note",)), "the found entry is handed over"

    async def test_an_update_that_sends_no_tags_is_judged_by_the_stored_ones(
        self, servicer: GraphServiceImpl, graph_repo: Neo4jRepository, build: _Refusing,
    ) -> None:
        with patch.object(extension, "build_extension", return_value=GraphExtension()):
            fqn = (await _create(servicer, "Tagged before the build", ["note", REFUSED_TAG]))["fqn"]

        await _refused(servicer.update_knowledge(UpdateKnowledgeRequest(
            project_id=PID, fqn=fqn, content="an edit that sends no tags", author_ids=json.dumps([AUTHOR]),
        )))

        [kept] = await _titled(graph_repo, "Tagged before the build")
        assert kept["content"] == "the body of Tagged before the build"
        assert build.asked[-1][:2] == (("note", REFUSED_TAG), "Tagged before the build")

    async def test_an_update_that_sends_the_tag_is_refused(
        self, servicer: GraphServiceImpl, graph_repo: Neo4jRepository, build: _Refusing,
    ) -> None:
        fqn = (await _create(servicer, "Edited into a refusal", ["note"]))["fqn"]

        await _refused(servicer.update_knowledge(UpdateKnowledgeRequest(
            project_id=PID, fqn=fqn, tags=json.dumps(["note", REFUSED_TAG]), author_ids=json.dumps([AUTHOR]),
        )))

        assert json.loads((await _titled(graph_repo, "Edited into a refusal"))[0]["tags"]) == ["note"]

    async def test_a_merge_is_refused_and_retires_nothing(
        self, servicer: GraphServiceImpl, graph_repo: Neo4jRepository, build: _Refusing,
    ) -> None:
        target = (await _create(servicer, "Merge target", ["note"]))["fqn"]
        source = (await _create(servicer, "Merge source", ["note"]))["fqn"]

        await _refused(servicer.merge_knowledge(MergeKnowledgeRequest(
            project_id=PID, target_fqn=target, source_fqns=[source], merged_content="both, merged",
            merged_tags=json.dumps(["note", REFUSED_TAG]), author_ids=json.dumps([AUTHOR]),
        )))

        assert (await _titled(graph_repo, "Merge source"))[0]["deleted_at"] is None
        assert build.asked[-1][:2] == (("note", REFUSED_TAG), "Merge target")


@pytest.mark.integration
@pytest.mark.asyncio
async def test_the_open_build_refuses_nothing(servicer: GraphServiceImpl, graph_repo: Neo4jRepository) -> None:
    """The control: the contract's own judgement lets the same write through."""
    with patch.object(extension, "build_extension", return_value=GraphExtension()):
        await _create(servicer, "Written by the open build", ["note", REFUSED_TAG])

    assert len(await _titled(graph_repo, "Written by the open build")) == 1
