"""A held entry is released by the same title written from a session whose line is established (HK-D25, HK-7.43 4d).

HK-D25: a held entry is resolved by the system, not a person — "the same entry, written again from a measured
session (by title), lands on that session's line". A held entry is parked where its unmeasured writer's default put
it; that place is not a claim about a line. So the writer's line finds it by title even where it could not see an
entry of another branch (BR-1.3 keeps those), places it on the writer's branch as a new act of placement (ADR-116,
as a revived entry is placed) and lifts the hold and the "not measured" mark.

The parked place here is `feat-a`, a neighbour `feat-b` does not see — the same blindness a branch cut from `main`
before the held entry was written has. Everything runs through the real servicer on a real Neo4j: the search is
Cypher, and a double of the repository would answer whatever its author believed.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Iterator
from typing import Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import CreateKnowledgeRequest, KnowledgeAnchor
from graph_service.domain import reachability_cache
from graph_service.domain.anchors import BranchAnchor
from graph_service.domain.branches import BranchSpec, sync_branches
from graph_service.domain.held import EntryLayer
from graph_service.domain.knowledge.entries import create_knowledge
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

PID = "47474747-4747-4747-4747-474747474747"
REPO = "57575757-5757-5757-5757-575757575757"
AUTHOR = "aaaaaaaa-0000-0000-0000-000000000047"
TITLE = "Ledger flush order"
HELD_BODY = "written from a session whose branch was not measured"
MEASURED_BODY = "written again from a session whose branch was measured"
REASON = "the writer's branch was not measured, the entry is tied to code, and the writer codes elsewhere"
MARK = "no hook of this session has reported a branch"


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
            await sync_branches(
                repo, project_id=PID, repo_id=REPO,
                branches=[
                    BranchSpec(name="main", tip_sha="m1", is_default=True, is_base=True, parent=""),
                    BranchSpec(name="feat-a", tip_sha="a1", is_default=False, is_base=False, parent="main"),
                    BranchSpec(name="feat-b", tip_sha="b1", is_default=False, is_base=False, parent="main"),
                ],
                merges=[],
            )
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            reachability_cache.clear()
            await repo.close()


@pytest.fixture(autouse=True)
def rule_as_shipped() -> Iterator[None]:
    """Branch visibility on, as it ships (`branch_scoped_reads`, BR-1.5)."""
    with patch("graph_service.writer_line.settings") as lever:
        lever.branch_scoped_reads = True
        yield


async def _seed(repo: Neo4jRepository, branch: str, layer: EntryLayer) -> str:
    written = await create_knowledge(
        repo, PID, "note", TITLE, HELD_BODY, author_ids=[AUTHOR], layer=layer,
        anchors=[BranchAnchor(repo_id=REPO, branch=branch, commit_sha="")],
    )
    return str(written["fqn"])


def _held() -> EntryLayer:
    return EntryLayer(held_reason=REASON, line_unmeasured=MARK, held_lines=("feat-a", "feat-b"))


async def _store(servicer: GraphServiceImpl, branch: str, *, mark: str = "") -> dict[str, Any]:
    """What `store_knowledge` sends: upsert by title, from the writer's line — measured when it carries anchors."""
    reply = await servicer.create_knowledge(CreateKnowledgeRequest(
        project_id=PID, type="note", title=TITLE, content=MEASURED_BODY,
        author_ids=json.dumps([AUTHOR]), upsert_by_title=True,
        anchors=[KnowledgeAnchor(repo_id=REPO, branch=branch)] if not mark else [],
        branch=branch if not mark else "", repo_id=REPO if not mark else "",
        line_unmeasured=mark,
    ))
    return json.loads(reply.json_payload)


async def _node(repo: Neo4jRepository, fqn: str) -> dict[str, Any]:
    rows = await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) "
        "RETURN k.held_reason AS held_reason, k.held_at AS held_at, k.held_lines AS held_lines, "
        "k.line_unmeasured AS line_unmeasured, k.content AS content, "
        "[(k)-[:ANCHORED_IN]->(b:Branch) | b.name] AS branches",
        fqn=fqn,
    )
    return dict(rows[0])


async def _titled(repo: Neo4jRepository) -> list[str]:
    rows = await repo.query(
        "MATCH (k:KnowledgeEntry {project_id: $pid, title: $t}) RETURN k.fqn AS f", pid=PID, t=TITLE,
    )
    return [str(r["f"]) for r in rows]


def _servicer(repo: Neo4jRepository) -> GraphServiceImpl:
    return GraphServiceImpl(repository=repo, audit=_RecordingAudit())  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_a_measured_write_by_title_takes_the_held_entry_onto_its_line_and_releases_it(
    graph_repo: Neo4jRepository,
) -> None:
    held = await _seed(graph_repo, "feat-a", _held())
    answer = await _store(_servicer(graph_repo), "feat-b")

    assert answer.get("fqn") == held, f"the held entry itself is written, not a second one beside it: {answer}"
    assert await _titled(graph_repo) == [held]
    assert answer.get("hold_released") is True, answer
    assert answer.get("released_from") == ["feat-a"], answer
    assert answer.get("anchored_branches") == ["feat-b"], answer
    assert "reanchored_from" not in answer, "nothing was revived; the receipt for a revival would say otherwise"
    assert "held_reason" not in answer, "a released entry is not reported held"
    node = await _node(graph_repo, held)
    assert (node["held_reason"], node["held_at"], node["held_lines"]) == (None, None, None), node
    assert node["line_unmeasured"] is None, "the body is now from a writer whose line is established"
    assert node["branches"] == ["feat-b"]
    assert node["content"] == MEASURED_BODY


@pytest.mark.asyncio
async def test_an_unmeasured_write_by_title_leaves_the_hold_where_it_was(graph_repo: Neo4jRepository) -> None:
    held = await _seed(graph_repo, "feat-a", _held())
    answer = await _store(_servicer(graph_repo), "", mark=MARK)

    assert answer.get("fqn") == held, f"a held entry is found by title from any line, not doubled: {answer}"
    assert "hold_released" not in answer, answer
    assert answer.get("held_reason") == REASON, "the writer is told the entry it wrote over is still held"
    node = await _node(graph_repo, held)
    assert node["held_reason"] == REASON, "an unmeasured writer establishes no line, so it releases nothing"
    assert node["branches"] == ["feat-a"]


@pytest.mark.asyncio
async def test_the_writer_s_own_namesake_is_written_before_a_held_one(graph_repo: Neo4jRepository) -> None:
    own = await _seed(graph_repo, "feat-b", EntryLayer())
    # Written second, so it is the more recently updated: only the line's own ordering puts `own` first.
    held = await _seed(graph_repo, "feat-a", _held())
    answer = await _store(_servicer(graph_repo), "feat-b")

    assert answer.get("fqn") == own, answer
    assert "hold_released" not in answer
    assert (await _node(graph_repo, held))["held_reason"] == REASON


@pytest.mark.asyncio
async def test_an_unseen_namesake_that_is_not_held_is_still_left_alone(graph_repo: Neo4jRepository) -> None:
    """The control: BR-1.3 is untouched for an entry that IS on another branch."""
    other = await _seed(graph_repo, "feat-a", EntryLayer())
    answer = await _store(_servicer(graph_repo), "feat-b")

    assert answer.get("fqn") != other, answer
    assert [e["fqn"] for e in answer["upsert_unseen"]["entries"]] == [other]
    assert (await _node(graph_repo, other))["content"] == HELD_BODY
