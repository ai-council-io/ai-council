"""A standing pair goes through the close-out the way a pair must: by both its entries (KR-26).

The close-out reads a request's properties once, into a map (`CLOSE_OUT_OF_SCOPE_CYPHER`). A key that map
does not hold reads as null with no error, and for two of the five nothing noticed: with ``task`` gone every
pair read as a code task, so a pair about a decision was closed as a question the code cannot answer; with
``other_entry_fqn`` gone a pair whose other entry was set aside on the line simply stood. Both are pairs, and
the tests of the close-out's other causes hold only code tasks. The pairs here are written by the raise's own
writer (`_request_props`), not spelled by hand.

What it does not see: whether the head reads each property once — the plan gate does
(`test_a_sweep_statement_seeks_whatever_the_statistics_say_neo4j.py`).
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_PAIR
from graph_service.domain.branches import branch_fqn, upsert_branch
from graph_service.domain.claim_reviews import (
    CAUSE_DISMISSED,
    CAUSE_KIND_NOT_CODE_CHECKED,
    REASON_CODE_CHANGED,
    REASON_SIMILAR_ENTRY,
    RequestSpec,
    _request_props,
    request_fqn,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.integration.test_a_moved_state_raises_one_review_neo4j import (
    PID,
    REPO,
    _entry,
    _function,
    _position,
    _requests,
    _sweep,
)

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-49", "R-KR-58")]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    """The base line ``main``, whose ``m.py`` holds ``f``."""
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            await upsert_branch(repo, project_id=PID, repo_id=REPO, name="main", is_default=True, is_base=True)
            await repo.upsert_node("File", f"{PID}::file/ai-council/m.py", {
                "project_id": PID, "path": "ai-council/m.py", "name": "m.py",
            })
            await _function(repo, PID, "fp-base")
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _standing(repo: Neo4jRepository, spec: RequestSpec) -> str:
    """A pending request of ``spec``, written as a raise writes one."""
    stamp = datetime.now(UTC).isoformat()
    fqn = request_fqn(PID, spec)
    await repo.query(
        "CREATE (r:ClaimReviewRequest:Entity:BaseEntity) SET r = $props, r.fqn = $fqn, "
        "r.status = 'pending', r.raised_at = $now",
        props=_request_props(PID, spec, stamp), fqn=fqn, now=stamp,
    )
    return fqn


def _pair(entry: str, other: str) -> RequestSpec:
    """A pair asked about ``entry``. The tests write ``other`` first: a pair is asked about its newer
    entry, and a sweep turns one asked the other way round (`_reoriented_pairs`) — then the entry set
    aside would be the one asked about, and ``other`` would judge nothing."""
    return RequestSpec(
        entry_fqn=entry, line_fqn=branch_fqn(PID, REPO, "main"), incarnation="1", entry_hash="h1",
        code_signature="", reasons=(REASON_SIMILAR_ENTRY,), not_before="",
        task=KNOWLEDGE_REVIEW_TASK_PAIR, other_entry_fqn=other, other_entry_hash="h1",
    )


def _code_task(entry: str) -> RequestSpec:
    return RequestSpec(
        entry_fqn=entry, line_fqn=branch_fqn(PID, REPO, "main"), incarnation="1", entry_hash="h1",
        code_signature="", reasons=(REASON_CODE_CHANGED,), not_before="",
    )


async def _by_fqn(repo: Neo4jRepository, status: str) -> dict[str, dict[str, Any]]:
    return {str(request["fqn"]): request for request in await _requests(repo, status)}


async def test_a_pair_whose_other_entry_was_set_aside_on_its_line_is_closed(graph: Neo4jRepository) -> None:
    set_aside = await _entry(graph, "set-aside")
    await _position(graph, "main", set_aside, outdated=True)
    alive = await _entry(graph, "alive")
    await _position(graph, "main", alive)
    newer = await _entry(graph, "newer")
    await _position(graph, "main", newer)
    against_the_set_aside = await _standing(graph, _pair(newer, set_aside))
    against_the_alive = await _standing(graph, _pair(newer, alive))

    await _sweep(graph)

    closed = await _by_fqn(graph, "obsolete")
    assert closed[against_the_set_aside]["cause"] == CAUSE_DISMISSED
    assert against_the_alive in await _by_fqn(graph, "pending"), "control: a pair of two live entries waits"


async def test_a_pair_about_a_decision_waits_where_a_code_task_is_closed(graph: Neo4jRepository) -> None:
    other = await _entry(graph, "other")
    await _position(graph, "main", other)
    decision = await _entry(graph, "decision")
    await _position(graph, "main", decision, kind="decision")
    pair = await _standing(graph, _pair(decision, other))
    code_task = await _standing(graph, _code_task(decision))
    # The code task stands because `f` moved under it: over the code checked it is no question at all
    # (KR-14), whatever the kind, and that closure would say nothing about the kind.
    await _function(graph, PID, "fp-f-moved")

    await _sweep(graph)

    closed = await _by_fqn(graph, "obsolete")
    assert closed[code_task]["cause"] == CAUSE_KIND_NOT_CODE_CHECKED, "control: the kind rule still runs"
    assert pair in await _by_fqn(graph, "pending"), (
        f"a pair was closed as a code task: {closed.get(pair, {}).get('cause')}"
    )
