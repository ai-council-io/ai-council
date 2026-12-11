"""On a real Neo4j: a developer standing on a branch gets its rules by path, and orders its overlay.

Two defects of the path roads a developer reads through — the Read/Edit hook and
``check_conventions_before_editing``, both `GetContextForPath` — measured 2026-09-30:

* they did not read the reader's branch layers at all (``_delivery_reader`` served only the review's
  roads), and the live evaluation of a branch file asked about the file and its modules, never what
  they define — so a rule bound live to a class only the branch has reached no road;
* a read of a branch whose overlay lags ordered nothing: ADR-075 made the READ the evidence of
  demand, and only ``architecture_as_of`` wrote it. On the stand 62 active overlays predated every
  recipe and 25 were behind their tip, none demanded — and a line outside the activity window is
  built only on demand, so those were never rebuilt at all.

Everything below runs through the real servicer on the real graph: the layers come from the real
``visibility.read_layers`` over real ``:Branch`` nodes, the demand is written by the real
``order_overlay``, and it is judged by its READER — the branch-overlay pass's own
`branches.stale_overlays`, which must move the branch from dormant to first. Only the repository
roots (a state-service RPC) are stood in for.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import ConventionsForPathRequest
from ai_council_shared.overlay_recipe import OVERLAY_RECIPE
from ai_council_shared.overlays import branch_overlay_key, overlay_project_id
from graph_service.domain import branches
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

PID = "11111111-1111-1111-1111-111111111111"
REPO_ID = "r1"
REPO = "ai-council"
JAVA = "services/auth/src/main/java/org/acme/Gzip.java"
LAGGING = "feat/x"
FRESH = "feat/fresh"
BUSY = "feat/busy"
RULE = f"{PID}::convention/streams-close-what-they-open"


def _overlay(branch: str) -> str:
    return overlay_project_id(PID, branch_overlay_key(REPO_ID, branch))


@pytest_asyncio.fixture
async def graph_repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            await _seed(repo)
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _java_file(repo: Neo4jRepository, scope: str, classes: list[str]) -> None:
    """A Java file as L0 + L1 write it: the ``:File``, its ``java_file`` module, the classes both define."""
    file_fqn = f"{scope}::file/{REPO}/{JAVA}"
    module_fqn = f"{scope}::java_file/{REPO}/{JAVA}"
    await repo.query(
        "MERGE (f:Entity:File {fqn: $file}) SET f.project_id = $scope, f.path = $path, f.name = 'Gzip.java' "
        "MERGE (m:Entity:CodeModule {fqn: $module}) SET m.project_id = $scope, m.name = 'Gzip' "
        "MERGE (m)-[:MAPPED_TO]->(f) "
        "WITH f, m UNWIND $classes AS name "
        "MERGE (c:Entity:Class {fqn: $scope + '::java_class/org.acme.' + name}) "
        "SET c.project_id = $scope, c.name = name "
        "MERGE (f)-[:DEFINES]->(c) MERGE (m)-[:DEFINES]->(c)",
        file=file_fqn, module=module_fqn, scope=scope, path=f"{REPO}/{JAVA}", classes=classes,
    )


async def _branch(repo: Neo4jRepository, name: str, **props: str) -> None:
    await repo.query(
        "MERGE (b:Branch {project_id: $pid, repo_id: $repo, name: $name}) "
        "SET b.fqn = $pid + '::branch/' + $repo + '/' + $name, b += $props",
        pid=PID, repo=REPO_ID, name=name, props=props,
    )


async def _seed(repo: Neo4jRepository) -> None:
    await _java_file(repo, PID, ["Gzip"])
    # The branch changed the file and added a class the base does not have.
    await _java_file(repo, _overlay(LAGGING), ["Gzip", "GzipStream"])
    await _java_file(repo, _overlay(FRESH), ["Gzip", "GzipStream"])
    await repo.query(
        "CREATE (:Convention {fqn: $fqn, project_id: $pid, name: 'streams-close-what-they-open', "
        "  enabled: 'true', scope: 'entity', severity: 'must', category: 'architecture', "
        "  description: 'A stream closes what it opens.', content_hash: 'h-streams', "
        "  audience: 'authoring', is_draft: 'false', binding_conditions: $bc})",
        fqn=RULE, pid=PID,
        bc=json.dumps({"operator": "OR", "conditions": [
            {"type": "fqn_match", "pattern": ".*java_class/org\\.acme\\.GzipStream"},
        ]}),
    )
    base = {"overlay_base_sha": "b1", "overlay_base_branch": "main", "overlay_recipe": OVERLAY_RECIPE,
            "status": "active", "observed": "true", "is_base": "false"}
    await _branch(repo, "main", is_base="true", status="active", observed="true", tip_sha="b1")
    # Behind its tip, and its last commit is outside the 30-day window: no pass builds it unasked.
    await _branch(repo, LAGGING, **base, tip_sha="t2", overlay_sha="t1",
                  tip_committed_at="2026-01-05T00:00:00Z")
    await _branch(repo, FRESH, **base, tip_sha="t9", overlay_sha="t9",
                  tip_committed_at="2026-01-05T00:00:00Z")
    # A lagging line somebody committed to today, which recency alone would put first.
    await _branch(repo, BUSY, **base, tip_sha="t4", overlay_sha="t3",
                  tip_committed_at="2026-09-30T08:00:00Z")


async def _context(servicer: GraphServiceImpl, branch: str) -> dict[str, Any]:
    async def _roots(*_a: Any, **_k: Any) -> tuple[str, ...]:  # noqa: ANN401
        return (REPO,)

    with patch("graph_service.domain.repo_roots.repo_roots", _roots):
        response = await servicer.get_context_for_path(ConventionsForPathRequest(
            project_id=PID, file_path=JAVA, branch=branch,
        ))
    return json.loads(response.json_payload)


async def _settle() -> None:
    others = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
    if others:
        _, pending = await asyncio.wait(others, timeout=15)
        assert not pending, f"background work did not finish: {pending}"


async def _demanded_at(repo: Neo4jRepository, name: str) -> str | None:
    rows = await repo.query(
        "MATCH (b:Branch {project_id: $pid, repo_id: $repo, name: $name}) "
        "RETURN b.overlay_demanded_at AS at",
        pid=PID, repo=REPO_ID, name=name,
    )
    return rows[0]["at"] if rows else None


async def _pass_order(repo: Neo4jRepository) -> tuple[list[str], int]:
    """What the branch-overlay pass would build with room for ONE overlay, and what it left dormant."""
    report = await branches.stale_overlays(
        repo, PID, repo_id=REPO_ID, active_days=30, budget=1, now="2026-09-30T12:00:00Z",
    )
    return [entry["name"] for entry in report.entries], report.dormant


def _rule_names(payload: dict[str, Any]) -> list[str]:
    return [str(c.get("fqn")) for c in payload.get("conventions", [])]


async def test_a_rule_bound_live_to_a_branch_class_reaches_the_file(graph_repo: Neo4jRepository) -> None:
    servicer = GraphServiceImpl(repository=graph_repo)

    on_branch = await _context(servicer, LAGGING)
    on_base = await _context(servicer, "")
    await _settle()

    assert RULE in _rule_names(on_branch), on_branch.get("conventions")
    assert RULE not in _rule_names(on_base), "the control: the base has no GzipStream to bind"


async def test_a_read_of_a_lagging_branch_puts_it_first_in_the_next_pass(
    graph_repo: Neo4jRepository,
) -> None:
    before, dormant_before = await _pass_order(graph_repo)
    assert before == [BUSY] and dormant_before == 1, (
        "the control: unasked, the line outside the window is dormant and recency leads"
    )

    await _context(GraphServiceImpl(repository=graph_repo), LAGGING)
    await _settle()

    assert await _demanded_at(graph_repo, LAGGING), "the read ordered nothing"
    after, dormant_after = await _pass_order(graph_repo)
    assert after == [LAGGING] and dormant_after == 0


async def test_reads_within_the_window_leave_the_first_demand_alone(
    graph_repo: Neo4jRepository,
) -> None:
    servicer = GraphServiceImpl(repository=graph_repo)
    await _context(servicer, LAGGING)
    await _settle()
    first = await _demanded_at(graph_repo, LAGGING)

    await _context(servicer, LAGGING)
    await _settle()

    assert first and await _demanded_at(graph_repo, LAGGING) == first


async def test_a_read_of_a_fresh_branch_orders_nothing(graph_repo: Neo4jRepository) -> None:
    payload = await _context(GraphServiceImpl(repository=graph_repo), FRESH)
    await _settle()

    assert RULE in _rule_names(payload), "the fresh branch was read — its overlay answered"
    assert await _demanded_at(graph_repo, FRESH) is None
