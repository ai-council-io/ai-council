"""The application pass at ten times the largest measured knowledge base, against a real Neo4j
(ADR-195 §6, KC-2.7, R-KR-42).

What grows, from `tests/scale_profile.py`: the answered verdicts a project holds — one per entry and
line at most, so the largest base (keycloak, 3 022 live entries on 2026-10-08) times ten is 30 220
verdicts on one line. Here the run held every one of them — its second opinion disagreed (KC-2.19) — so each hourly
pass judges them again as held (KR-32: nothing applies a held verdict, but a newer verdict applied supersedes it).

The property held is the shape of the work, not a clock:

- one pass judges at most `APPLY_LIMIT` verdicts and says how many it left;
- the passes work through the backlog in turn — not-judged-yet first, then the held verdict judged
  longest ago — so every verdict is reached within ⌈N / APPLY_LIMIT⌉ passes. A pass ordered by
  answer time alone judges the same oldest slice for ever, and the newest verdicts are never judged
  held: red here;
- no statement packs more than ADR-190's bound (`claim_reviews.RAISE_STATEMENT_ROWS`): an
  unchunked write of a whole pass is red here.
"""

from __future__ import annotations

import json
import math
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain import claim_application
from graph_service.domain.branches import upsert_branch
from graph_service.domain.claim_application import APPLY_LIMIT, apply_answered_reviews
from graph_service.domain.claim_reviews import (
    RAISE_STATEMENT_ROWS,
    REASON_CODE_CHANGED,
    RequestSpec,
    _raise,
    request_fqn,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.scale_profile import HEADROOM, KNOWLEDGE_ENTRIES_LARGEST_BASE

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "cccccccc-1111-2222-3333-444444444444"
REPO = "dddddddd-1111-2222-3333-444444444444"
LINE = f"{PID}::branch/{REPO}/main"
VERDICTS = HEADROOM * KNOWLEDGE_ENTRIES_LARGEST_BASE
ANSWER = json.dumps({
    "form": "code", "entry_fqn": "", "other_entry_fqn": "", "task": "1", "outcome": "reviewed",
    "reason": "", "kind": "decision", "still_holds": "no", "divergence": "direct_contradiction",
    "relation": "", "what": "the code departs", "grounds": [], "checked_symbols": [],
})
HELD = ["the second opinion disagreed — claude-sonnet-5: code_diverges; claude-opus-5-5: nothing"]

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-42")]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            # The indexes the product creates at start (`Neo4jRepository.connect`): a volume run
            # without them measures label scans the product never makes.
            await repo._ensure_indexes()  # noqa: SLF001
            # ...and the fqn index each label gets on its first write through the product's writers.
            for label in ("KnowledgeEntry", "ClaimReviewRequest", "Branch"):
                await repo._ensure_label_index(label)  # noqa: SLF001
            await repo.query("CALL db.awaitIndexes(300)")
            await upsert_branch(
                repo, project_id=PID, repo_id=REPO, name="main", is_default=True, is_base=True,
                tip_sha="c1",
            )
            await _answered_world(repo)
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _answered_world(repo: Neo4jRepository) -> None:
    """Entries and their answered requests. The request's shape is the producer's: ONE request is
    raised by the sweep's own writer and answered with the fields the queue's answer statement
    writes (`claim_review_queue.ANSWER_CYPHER`); the rest are copies of its properties with their
    own entry and address — raising them one statement at a time measures the sweep, which its
    own ten-times test does."""
    await repo.query(
        "UNWIND range(0, $n - 1) AS i CREATE (k:KnowledgeEntry:Entity {fqn: $pid + '::knowledge/note/' + i, "
        "project_id: $pid, title: 'entry ' + i, content_hash: 'h', updated_at: '2026-09-29T00:00:00+00:00'})",
        n=VERDICTS, pid=PID,
    )
    spec = RequestSpec(
        entry_fqn=f"{PID}::knowledge/note/0", line_fqn=LINE, incarnation="1", entry_hash="h",
        code_signature="", reasons=(REASON_CODE_CHANGED,), not_before="2026-10-01T00:00:00+00:00",
    )
    await _raise(repo, PID, [spec], "2026-10-01T00:00:00+00:00")
    await repo.query(
        "MATCH (r:ClaimReviewRequest {fqn: $fqn}) "
        "SET r.status = 'answered', r.application = '', r.answer = $answer, r.reviewed_hash = 'h', "
        "r.checked_sha = 'c1', "
        "r.checked_committed_at = '2026-10-01T00:00:00+00:00', r.answered_at = '2026-10-01T01:00:00+00:00', "
        "r.first_answered_by = ['claude-sonnet-5'], r.prompt_identity = 'kr-1', r.passes = 1, "
        "r.run_id = 'run-1', r.checked_fingerprints = '{}', r.checked_unresolved = '[]', "
        "r.held_because = $held, r.other_reviewed_hash = ''",
        fqn=request_fqn(PID, spec), answer=ANSWER, held=HELD,
    )
    for start in range(1, VERDICTS, 2000):
        await repo.query(
            "MATCH (one:ClaimReviewRequest {fqn: $fqn}) "
            "UNWIND range($start, $end - 1) AS i "
            "CREATE (r:ClaimReviewRequest:Entity) SET r = properties(one), "
            "r.fqn = $pid + '::claim-review/' + i, r.entry_fqn = $pid + '::knowledge/note/' + i, "
            "r.answered_at = '2026-10-01T01:00:00+00:00' + toString(i)",
            fqn=request_fqn(PID, spec), start=start, end=min(start + 2000, VERDICTS), pid=PID,
        )


async def _states(repo: Neo4jRepository) -> dict[str, int]:
    rows = await repo.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid}) "
        "RETURN coalesce(r.application, '') AS state, count(r) AS n", pid=PID,
    )
    return {str(row["state"]): int(row["n"]) for row in rows}


async def test_every_held_verdict_is_judged_held_within_its_share_of_passes(
    graph: Neo4jRepository,
) -> None:
    widest: dict[str, int] = {}
    real_query = graph.query

    async def measured(cypher: str, **params: Any) -> Any:  # noqa: ANN401
        for name in ("rows", "entries"):
            if isinstance(params.get(name), list):
                marker = cypher.strip().splitlines()[0]
                widest[marker] = max(widest.get(marker, 0), len(params[name]))
        return await real_query(cypher, **params)

    passes = math.ceil(VERDICTS / APPLY_LIMIT)
    lefts = []
    with patch.object(graph, "query", measured):
        for _ in range(passes):
            report = await apply_answered_reviews(graph, project_id=PID)
            lefts.append(report.left)

    assert await _states(graph) == {claim_application.APPLICATION_HELD: VERDICTS}, (
        f"after {passes} passes some of {VERDICTS} held verdicts were never judged"
    )
    assert lefts[0] == VERDICTS - APPLY_LIMIT, "the first pass did not say how many it left unjudged"
    assert lefts[-1] == 0
    # ADR-190's bound, read from its owner — not from the applier, which a regression could loosen.
    assert max(widest.values()) <= RAISE_STATEMENT_ROWS, (
        f"a statement packed more than {RAISE_STATEMENT_ROWS} rows: {widest}"
    )
