"""An answer not judged yet is found by its state: the writer leaves "", and a start gives "" to one written before
(KR-45, part B).

What it does not see: the plan each read takes (the plan gate of KR-22 holds the seeks) and what history costs (the
health read's gate of history); an answer whose status a statement of another service writes — none does today.

The applier's pass, its count of what is left and the health read's stock of open answers now find what is not
judged yet by the index on `(project_id, application)`. An index holds no node without the property, so an answer
written without it would be judged by no pass and counted by no panel, while every read answered a smaller number.
The writer of every answer (`claim_review_queue.ANSWER_CYPHER`) leaves "" and keeps a state an answer already has;
`claim_application.complete_unstated_answers` gives "" to an answer an older writer left without one.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.claim_application import (
    NAMED_VERDICTS_CYPHER,
    STATEMENT_ROWS,
    VERDICTS_CYPHER,
    complete_unstated_answers,
    verdicts_params,
)
from graph_service.domain.claim_review_queue import (
    OUTCOME_ANSWERED,
    ReviewOutcome,
    knowledge_review_health,
    record_claim_review_outcomes,
)
from graph_service.domain.claim_reviews import (
    APPLICATION_APPLIED,
    APPLICATION_HELD,
    REQUEST_ANSWERED,
    REQUEST_LABEL,
    REQUEST_LEASED,
    STATE_LABEL,
    review_state_fqn,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.scale_profile import HEADROOM, REVIEW_REQUESTS_ANSWERED_IN_A_WEEK

if TYPE_CHECKING:
    from neo4j import AsyncDriver
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.requirement("R-KR-42")]

PID = "aaaaaaaa-4545-4545-4545-0000000000b1"
NOW = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)
RUN = "run-kr45"
#: Answers an installation records in a week, ten times — what a first start after the change may meet unstated.
UNSTATED_AT_SCALE = HEADROOM * REVIEW_REQUESTS_ANSWERED_IN_A_WEEK


def _fqn(i: int) -> str:
    return f"{PID}::claim-review/{i}"


@pytest_asyncio.fixture
async def repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver: AsyncDriver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repository = Neo4jRepository(driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await _wipe(repository)
        async with repository.write_transaction(REQUEST_LABEL, STATE_LABEL) as tx:
            await tx.query(
                f"CREATE (s:{STATE_LABEL}:Entity:BaseEntity {{fqn: $fqn, project_id: $pid, enabled_at: $at}})",
                fqn=review_state_fqn(PID), pid=PID, at=NOW.isoformat(),
            )
        try:
            yield repository
        finally:
            await _wipe(repository)
            await driver.close()


async def _wipe(repo: Neo4jRepository) -> None:
    await repo.query(f"MATCH (n) WHERE n:{REQUEST_LABEL} OR n:{STATE_LABEL} DETACH DELETE n")


async def _requests(repo: Neo4jRepository, rows: list[dict[str, Any]]) -> None:
    async with repo.write_transaction(REQUEST_LABEL) as tx:
        await tx.query(f"UNWIND $rows AS row CREATE (r:{REQUEST_LABEL}:Entity:BaseEntity) SET r = row", rows=rows)


def _leased(i: int, **props: Any) -> dict[str, Any]:  # noqa: ANN401 — node properties are of any type
    """A request a run holds, as the lease leaves it."""
    return {
        "fqn": _fqn(i), "project_id": PID, "status": REQUEST_LEASED, "lease_run": RUN, "task": "code",
        "entry_fqn": f"{PID}::knowledge/note/{i}", "line_fqn": f"{PID}::branch/main", "incarnation": "1",
        "raised_at": (NOW - timedelta(days=1)).isoformat(), **props,
    }


async def _answered_by_the_run(repo: Neo4jRepository, *fqns: str) -> None:
    report = await record_claim_review_outcomes(repo, project_id=PID, run_id=RUN, now=NOW, outcomes=[
        ReviewOutcome(
            request_fqn=fqn, kind=OUTCOME_ANSWERED,
            answer_json=json.dumps({"form": "code", "still_holds": "yes", "kind": "code_description"}),
            model="claude-x", answered_by=("claude-x",), reviewed_hash="h1", checked_sha="c1", tier="short",
        )
        for fqn in fqns
    ])
    assert report.answered == len(fqns)


async def _states(repo: Neo4jRepository) -> dict[str, str | None]:
    rows = await repo.query(f"MATCH (r:{REQUEST_LABEL}) RETURN r.fqn AS fqn, r.application AS application")
    return {str(row["fqn"]): row["application"] for row in rows}


async def _passed(repo: Neo4jRepository) -> list[str]:
    params = verdicts_params(PID, settled=[APPLICATION_APPLIED], limit=1_000)
    return sorted(str(row["fqn"]) for row in await repo.query(VERDICTS_CYPHER, **params))


async def _awaiting(repo: Neo4jRepository) -> int:
    [health] = [h for h in await knowledge_review_health(repo, now=NOW) if h.project_id == PID]
    return health.awaiting_application


async def test_an_answer_the_run_records_is_not_judged_yet_and_is_found_so(repo: Neo4jRepository) -> None:
    await _requests(repo, [_leased(0), _leased(1)])

    await _answered_by_the_run(repo, _fqn(0), _fqn(1))

    assert await _states(repo) == {_fqn(0): "", _fqn(1): ""}
    assert await _passed(repo) == [_fqn(0), _fqn(1)]
    params = {**verdicts_params(PID, settled=[APPLICATION_APPLIED], limit=1), "fqns": [_fqn(1)]}
    assert [row["fqn"] for row in await repo.query(NAMED_VERDICTS_CYPHER, **params)] == [_fqn(1)]
    assert await _awaiting(repo) == 2


async def test_a_held_verdict_asked_again_stays_held(repo: Neo4jRepository) -> None:
    await _requests(repo, [_leased(0, application=APPLICATION_HELD, application_at=NOW.isoformat())])

    await _answered_by_the_run(repo, _fqn(0))

    assert await _states(repo) == {_fqn(0): APPLICATION_HELD}
    assert await _awaiting(repo) == 0


async def test_a_start_states_the_answers_an_older_writer_left_without_one(repo: Neo4jRepository) -> None:
    """An answer recorded before KR-45 and never judged carries no `application`: no pass finds it until a start
    gives it "". One already judged keeps its state, and a second start finds nothing."""
    older = {"status": REQUEST_ANSWERED, "answered_at": NOW.isoformat()}
    await _requests(repo, [
        {**_leased(0), **older}, {**_leased(1), **older},
        {**_leased(2), **older, "application": APPLICATION_APPLIED, "application_at": NOW.isoformat()},
    ])
    for row in (0, 1, 2):
        await repo.query(f"MATCH (r:{REQUEST_LABEL} {{fqn: $f}}) REMOVE r.lease_run", f=_fqn(row))
    assert await _passed(repo) == [], "an answer without the property is found before the start states it"

    assert await complete_unstated_answers(repo) == 2

    assert await _states(repo) == {_fqn(0): "", _fqn(1): "", _fqn(2): APPLICATION_APPLIED}
    assert await _passed(repo) == [_fqn(0), _fqn(1)]
    assert await complete_unstated_answers(repo) == 0


async def test_a_start_states_ten_times_a_week_of_answers_a_batch_at_a_time(repo: Neo4jRepository) -> None:
    """Ten times the answers an installation records in a week (`tests/scale_profile.py`), every one unstated: all
    are stated, by statements of a batch each — not one a request."""
    for start in range(0, UNSTATED_AT_SCALE, 10_000):
        await _requests(repo, [
            {"fqn": _fqn(i), "project_id": PID, "status": REQUEST_ANSWERED, "answered_at": NOW.isoformat()}
            for i in range(start, min(start + 10_000, UNSTATED_AT_SCALE))
        ])
    statements = 0
    real = repo.query

    async def counted(cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401 — Cypher params
        nonlocal statements
        statements += 1
        return await real(cypher, **params)

    with patch.object(repo, "query", side_effect=counted):
        assert await complete_unstated_answers(repo) == UNSTATED_AT_SCALE

    assert statements == UNSTATED_AT_SCALE // STATEMENT_ROWS + 1
    [left] = await repo.query(f"MATCH (r:{REQUEST_LABEL}) WHERE r.application IS NULL RETURN count(r) AS n")
    assert left["n"] == 0
