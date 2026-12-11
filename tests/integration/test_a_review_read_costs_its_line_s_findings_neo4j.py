"""A review read of a line costs that line's findings, never the store's (2026-10-24).

WHAT THIS DOES NOT DO, first. It counts database accesses on a seeded store, so it proves that a
query's cost does not move with volume that is not the line's — not what the query costs on the
stand, whose statistics differ. It does not run the ten-times volume of what a line's read must NOT
walk: 368 441 findings and a 61 999-node overlay, times ten, is more than a test container holds.
The property stands in for that volume: a read whose accesses do not change when four thousand
nodes of each foreign kind are added does not change when four million are. And it judges only the
review queries that touch `:Finding` (derived below); the review-state and unit-result reads walk
labels that hold a few thousand nodes on the whole install, the boundary the scan gates declare.

## The defect

Every review-service query that reads a line's model findings matched
`(f:Finding {project_id: $overlay_scope, source_kind: 'model'})`. `Finding` has no `project_id`
index — a label's only index is the `fqn` one its writer creates — so the match read every finding
of every project to find one line's. The queue (`LIST_REVIEWED_LINES`) did it once per reviewed
line. Measured on the stand, 2026-10-24, the ai_council project, four lines, 368 441 findings::

    PROFILE LIST_REVIEWED_LINES     2 951 039 db hits   22.2 s
    GET /review-queue (gateway log) 200 (60 125.6 ms)    — the review page did not open

The gateway's log shows it growing with the store, not with the project: 0.3 s a week earlier,
8 s on 2026-10-22, 20-60 s on 2026-10-24.

## The property, read off the database's own count

Each query is profiled on a world W, then on W plus volume that is not the line's: another
project's line holding the SAME fingerprints, the project's base findings, and the code nodes of
the line's own overlay. Its accesses must not grow. That third kind is why the project index
`Entity(project_id)` is not enough: on the stand it read the 58 907 overlay nodes of four lines to
find their 42 findings (138 201 db hits, 0.3 s); the match by the findings' address prefix through
`Entity(project_id, fqn)` read 566 (6 ms), the same rows.

And on both worlds the findings must be reached by a SEEK of that index. A plain `USING INDEX` is
satisfied by a scan of the whole index as well; on this container's small world the planner chose
one for three of the reads, and the plan cache carried it to the big world.

Every query runs inside a transaction that is rolled back, so a write is profiled without landing.
"""

from __future__ import annotations

import importlib
import pkgutil
import re
import time
from collections.abc import AsyncGenerator
from typing import Any, LiteralString, cast
from unittest.mock import patch

import pytest_asyncio
import review_service
from ai_council_shared.overlays import branch_overlay_id
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncDriver, AsyncGraphDatabase
from review_service.domain.second_pass import UNCONFIRMED_STAMPS
from review_service.graph_reader import GraphReviewStateReader
from testcontainers.community.neo4j import Neo4jContainer

from tests.neo4j_work import db_hits, plan_operators
from tests.scale_profile import HEADROOM, LARGEST_REVIEW_FINDINGS_OF_ONE_LINE

PID = "33333333-3333-3333-3333-333333333333"
FOREIGN = "44444444-4444-4444-4444-444444444444"
LINE = branch_overlay_id(PID, "repo-1", "feat/x")
FOREIGN_LINE = branch_overlay_id(FOREIGN, "repo-9", "feat/x")

#: The line's own findings in the small world.
_FINDINGS = 30
#: Nodes added of each foreign kind. Any number shows the growth; this one keeps the seed quick.
_FOREIGN_EACH = 4_000
#: Accesses a query may gain between the two worlds: an index seek's cost is not perfectly flat as
#: the tree under it grows. A query that walks foreign nodes gains thousands.
_SLACK = 10
#: The ten-times line, and the bound its queue answers within through the real `Query` handler.
WIDEST = HEADROOM * LARGEST_REVIEW_FINDINGS_OF_ONE_LINE
QUEUE_BOUND_S = 5.0

#: Every parameter a review query of a line names, with a value of the type graph-service hands it.
_PARAMETERS: dict[str, Any] = {
    "pid": PID,
    "project_id": PID,
    "overlay_scope": LINE,
    "overlay_prefix": f"{PID}::overlay/",
    "repo_id": "repo-1",
    "branch": "feat/x",
    "incarnation": "1",
    "fingerprint": "fp-1",
    "stamps": sorted(UNCONFIRMED_STAMPS),
    "keep": [f"{LINE}::finding/model/c-fp-2"],
    "rejudged": ["src/a.py"],
    "change": ["src/a.py"],
    "whole_change": "true",
    "user_id": "u-7",
    "user_name": "dev@example.com",
}


def _finding_reads() -> dict[str, str]:
    """Every review query that touches `:Finding`, by `module.NAME`, read off the imported modules.

    A review query opens with its `// review:<name>` line; the population is every module-level
    string of the package that carries one and names the label — so a review query written
    tomorrow is judged without anyone adding it here.
    """
    found: dict[str, str] = {}
    for module_info in pkgutil.walk_packages(review_service.__path__, "review_service."):
        module = importlib.import_module(module_info.name)
        for name, value in vars(module).items():
            if (
                name.isupper() and isinstance(value, str)
                and "// review:" in value and re.search(r"\w:Finding\b", value)
            ):
                found[f"{module_info.name}.{name}"] = value
    return found


@pytest_asyncio.fixture
async def driver(neo4j_container: Neo4jContainer) -> AsyncGenerator[AsyncDriver, None]:
    neo4j = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    await neo4j.execute_query("MATCH (n) DETACH DELETE n")
    try:
        yield neo4j
    finally:
        await neo4j.execute_query("MATCH (n) DETACH DELETE n")
        await neo4j.close()


async def _line(driver: AsyncDriver, findings: int) -> None:
    """A reviewed line as the writer leaves it: its state, its findings, a mark, two unit verdicts."""
    await driver.execute_query(
        "CREATE (:Branch:Entity {project_id: $pid, repo_id: 'repo-1', name: 'feat/x', incarnation: '1', "
        "fqn: $pid + '::branch/feat/x'}) "
        "CREATE (:ReviewState:Entity {project_id: $scope, repo_id: 'repo-1', branch: 'feat/x', "
        "incarnation: '1', selected: '2', reused: '0', checked: '2', failed: '0', waived: '0', "
        "verdict: 'covered', updated_at: datetime(), fqn: $scope + '::review/state/1'}) "
        "CREATE (:ReviewDismissal:Entity {project_id: $pid, line_scope: $scope, fingerprint: 'fp-0', "
        "fqn: $pid + '::review/dismissal/0'}) "
        "WITH 1 AS one UNWIND ['src/a.py', 'src/b.py'] AS path "
        "CREATE (:ReviewUnitResult:Entity {project_id: $scope, incarnation: '1', path: path, "
        "fingerprint: 'u-' + path, fqn: $scope + '::review/unit/1-' + path})",
        pid=PID, scope=LINE,
    )
    await _model_findings(driver, LINE, findings)


async def _model_findings(driver: AsyncDriver, scope: str, count: int) -> None:
    """Model findings under the address the writer gives them (`domain.authored`)."""
    for start in range(0, count, 5_000):
        await driver.execute_query(
            "UNWIND range($start, $stop - 1) AS i "
            "CREATE (:Finding:Entity {project_id: $scope, fqn: $scope + '::finding/model/c-fp-' + i, "
            "source_kind: 'model', fingerprint: 'fp-' + i, rule: 'correctness', "
            "severity: ['high', 'medium', 'low'][i % 3], file_path: 'src/a.py', line: toString(i % 90 + 1), "
            "second_pass: CASE WHEN i % 4 = 0 THEN 'not_performed' ELSE 'performed' END, "
            "review_units: 'src/a.py', review_verdicts: 'u-src/a.py'})",
            scope=scope, start=start, stop=min(start + 5_000, count),
        )


async def _foreign_volume(driver: AsyncDriver) -> None:
    """What a line's read must not walk, one batch of each kind the stand holds."""
    await _model_findings(driver, FOREIGN_LINE, _FOREIGN_EACH)  # the SAME fingerprints, another project
    await driver.execute_query(
        "UNWIND range(0, $n - 1) AS i "
        "CREATE (:Finding:Entity {project_id: $pid, fqn: $pid + '::finding/sonarqube/k-' + i, "
        "source: 'sonarqube', rule_id: 'python:S1', severity: 'low', file_path: 'src/a.py'})",
        pid=PID, n=_FOREIGN_EACH,
    )
    await driver.execute_query(
        "UNWIND range(0, $n - 1) AS i "
        "CREATE (:Function:Entity {project_id: $scope, fqn: $scope + '::python_function/m.f' + i, "
        "name: 'f' + i, file_path: 'src/a.py'})",
        scope=LINE, n=_FOREIGN_EACH,
    )


async def _profile(driver: AsyncDriver, cypher: str) -> tuple[int, list[str]]:
    names = set(re.findall(r"\$(\w+)", cypher))
    parameters = {name: value for name, value in _PARAMETERS.items() if name in names}
    missing = names - set(parameters)
    assert not missing, f"name a value for {sorted(missing)} in _PARAMETERS"
    async with driver.session(database="neo4j") as session:
        tx = await session.begin_transaction()
        try:
            result = await tx.run(cast("LiteralString", "PROFILE " + cypher), parameters)
            summary = await result.consume()
        finally:
            await tx.rollback()
    plan = summary.profile or {}
    return db_hits(plan), plan_operators(plan)


async def _profiles(driver: AsyncDriver, reads: dict[str, str]) -> dict[str, tuple[int, list[str]]]:
    """Every read profiled on the store as it is now, each planned on THIS store's statistics.

    The plan cache is cleared first: a plan chosen on one store is reused on the next until the
    planner decides to replan, which is how a small world's choice reaches a big one unseen.
    """
    await driver.execute_query("CALL db.clearQueryCaches()")
    return {name: await _profile(driver, cypher) for name, cypher in reads.items()}


def _unseeked(reads: dict[str, str], profiles: dict[str, tuple[int, list[str]]]) -> dict[str, list[str]]:
    """The reads whose findings are not reached by a SEEK of `Entity(project_id, fqn)`.

    A plain `USING INDEX` is satisfied by a scan of the whole index as well: measured on this
    container 2026-10-24, three of the reads planned that way on the small world.
    """
    found: dict[str, list[str]] = {}
    for name, cypher in reads.items():
        operators = profiles[name][1]
        for variable in set(re.findall(r"(\w+):Finding\b", cypher)):
            seek = f"{variable}:Entity(project_id, fqn)"
            if not any(op.split("@")[0] == "NodeIndexSeek" and seek in op for op in operators):
                found[name] = operators
    return found


async def test_no_review_read_of_a_line_grows_with_what_is_not_the_line_s(driver: AsyncDriver) -> None:
    reads = _finding_reads()
    assert len(reads) >= 6, f"the population is derived from the package and came out as {sorted(reads)}"
    await _line(driver, _FINDINGS)
    small = await _profiles(driver, reads)
    await _foreign_volume(driver)
    big = await _profiles(driver, reads)

    for world, profiles in (("small", small), ("with the foreign volume", big)):
        unseeked = _unseeked(reads, profiles)
        assert not unseeked, f"on the {world} world these reach a line's findings by no seek:\n" + "\n".join(
            f"  {name}:\n    " + "\n    ".join(ops) for name, ops in unseeked.items()
        )

    grown = {
        name: (small[name][0], big[name][0]) for name in reads if big[name][0] - small[name][0] > _SLACK
    }
    assert not grown, "these review reads walk what is not their line's — db hits before → after " + str(
        _FOREIGN_EACH,
    ) + " nodes of each foreign kind:\n" + "\n".join(
        f"  {name}: {before} → {after}\n    " + "\n    ".join(big[name][1])
        for name, (before, after) in grown.items()
    )


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    neo4j = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=neo4j)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def test_the_queue_of_ten_times_the_widest_line_answers_within_its_bound(
    graph: Neo4jRepository, driver: AsyncDriver,
) -> None:
    """The queue through graph-service's real `Query` handler — its plan guard included — at ten
    times the most findings one line holds on the stand, beside the foreign volume."""
    await _line(driver, WIDEST)
    await _foreign_volume(driver)
    reader = GraphReviewStateReader(GraphServiceImpl(graph))  # type: ignore[arg-type]

    started = time.monotonic()
    queue = await reader.list_reviewed_lines(PID)
    elapsed = time.monotonic() - started

    assert queue.unavailable_reason == "", queue.unavailable_reason
    (line,) = queue.lines
    assert (line.finding_count + line.dismissed_count, line.dismissed_count) == (WIDEST, 1), (
        "every finding of the line, and only the line's, is counted"
    )
    assert elapsed < QUEUE_BOUND_S, f"the queue of {WIDEST} findings took {elapsed:.1f} s"
