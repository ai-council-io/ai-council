"""The end-of-turn checklist's problem read, at ten times the volume measured on keycloak.

What grows here, each from `tests/scale_profile.py`:

- the problems of ONE project (keycloak 7 125; here 71 250) — what a project-scoped read has to
  find among everything the installation holds;
- the paths ONE checkpoint carries (the Stop hook's own cap of 20, `head -20` in
  `completion-check.sh`; here 200) — every one resolved through `file_scope`, in the spelling the
  hook actually sends: it names `src/main/java/…` for a file this project stores as
  `keycloak/src/main/java/…`;
- the problems of the INSTALLATION (keycloak's stand: 288 788 over all its projects) — planted at
  its measured size, NOT at ten times it, and that is a decision rather than an oversight. It is
  not a volume that grows with this project: it grows with how many projects the installation
  holds, and what the read must do about it — find its own project's share without walking the
  label — is already expressible here, where three other projects hold three quarters of the
  nodes. Writing 2.9 million would cost minutes of every run to measure the same property.

The two properties, and what each is red on:

1. **The read SEEKS its project.** Measured as Neo4j's own db hits under PROFILE, not as seconds:
   a plan that scans the label touches every problem of the installation, so a bound below the
   project's own share cannot be met by one. Red on the pre-fix text
   `MATCH (s:ArchSmell {project_id: $pid})`, which has no index to use — there is none on
   `ArchSmell.project_id`, only `idx_project_id_entity` on `:Entity(project_id)` (ADR-206).
2. **The answer stays the size of a checklist.** 200 paths holding 20 000 problems between them
   come back as `MAX_SMELLS` rows carrying the project's true totals — the point of the road:
   before it, the checkpoint pulled all 7 125 of keycloak's problems (4.3 MB) across three
   processes to keep 15.

The timing prints with `-s` and is not asserted: a deadline on a shared machine measures the
machine.
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any, LiteralString, cast
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.quality import (
    _SMELL_ROW,
    _WORST_FIRST,
    SMELLS_FOR_PATHS_CYPHER,
    get_smells_for_paths,
)
from graph_service.repository import Neo4jRepository
from mcp_server.reflection_core import MAX_SMELLS
from neo4j import AsyncGraphDatabase

from tests.scale_profile import (
    FILES_IN_ONE_CHECKPOINT,
    HEADROOM,
    PROBLEMS_IN_ONE_INSTALLATION,
    PROBLEMS_IN_ONE_PROJECT,
)

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "aaaaaaaa-1111-2222-3333-444444444444"
#: The repository root the project stores its files under, which the hook's spelling does not carry.
ROOT = "keycloak"
PROBLEMS = HEADROOM * PROBLEMS_IN_ONE_PROJECT
PATHS = HEADROOM * FILES_IN_ONE_CHECKPOINT
#: Problems standing in the files the checkpoint names — 100 on each of the 200, so the page is a
#: page of twenty thousand rather than of fifteen.
PER_ASKED_FILE = 100
ASKED_PROBLEMS = PATHS * PER_ASKED_FILE
#: The project's worst problems, standing in files the checkpoint did NOT name — the control that
#: makes "the page is filtered by path" a question the data can answer wrongly.
WORST_ELSEWHERE = 50
#: The other projects of the installation, so the label holds what one installation's label holds.
OTHERS = [f"bbbbbbbb-{i}111-2222-3333-444444444444" for i in range(3)]
PER_OTHER = (PROBLEMS_IN_ONE_INSTALLATION - PROBLEMS) // len(OTHERS)

#: The text this road replaced (ADR-206): the same question asked of the label that has no index
#: on `project_id`. It is the control — built from the product's own projection so the two plans
#: differ in exactly the anchor, and nothing else.
_BEFORE_THE_INDEX_CYPHER = (
    "MATCH (s:ArchSmell {project_id: $pid}) WHERE s.file_path IN $file_paths "
    + _SMELL_ROW + _WORST_FIRST + " LIMIT $limit"
)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _asked_path(i: int) -> str:
    """What the hook sends: repo-relative, without the root the project stores."""
    return f"src/main/java/org/example/Asked{i:04d}.java"


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            # The indexes the product creates at start — including the one this road is named for.
            await repo._ensure_indexes()  # noqa: SLF001
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _plant(graph: Neo4jRepository) -> None:
    """One installation: this project's files and problems, and three other projects' problems."""
    await graph._ensure_label_index("File")  # noqa: SLF001 — what the write path creates
    await graph._ensure_label_index("ArchSmell")  # noqa: SLF001
    await graph.query(
        "UNWIND range(0, $n - 1) AS i "
        "WITH $root + '/src/main/java/org/example/Asked' + right('000' + toString(i), 4) "
        "       + '.java' AS stored "
        "CREATE (f:File:Entity {project_id: $pid, path: stored, fqn: 'file/' + stored})",
        n=PATHS, pid=PID, root=ROOT,
    )
    # The project's problems: PER_ASKED_FILE on each file the checkpoint names, the rest elsewhere.
    await graph.query(
        "UNWIND range(0, $n - 1) AS i "
        "WITH i, $root + '/src/main/java/org/example/Asked' "
        "       + right('000' + toString(i / $per), 4) + '.java' AS stored "
        "CREATE (s:ArchSmell:Finding:Entity {project_id: $pid, fqn: 'smell/asked/' + toString(i), "
        "  smell_type: 'long_method', severity: 'high', category: 'maintainability', "
        "  description: 'a method that is too long', file_path: stored, start_line: i % 400, "
        "  entity_fqn: 'method/' + toString(i)})",
        n=ASKED_PROBLEMS, pid=PID, root=ROOT, per=PER_ASKED_FILE,
    )
    await graph.query(
        "UNWIND range(0, $n - 1) AS i "
        "CREATE (s:ArchSmell:Finding:Entity {project_id: $pid, fqn: 'smell/rest/' + toString(i), "
        "  smell_type: 'god_class', severity: 'medium', category: 'maintainability', "
        "  description: 'a class that knows too much', "
        "  file_path: $root + '/src/main/java/org/example/Other' + toString(i) + '.java', "
        "  start_line: i % 400, entity_fqn: 'class/' + toString(i)})",
        n=PROBLEMS - ASKED_PROBLEMS - WORST_ELSEWHERE, pid=PID, root=ROOT,
    )
    # The project's WORST problems stand in files nobody asked about. Without them a read that
    # dropped the path predicate would still answer the asked files, because the asked ones would
    # be the worst it holds — a page that looks filtered and is not.
    await graph.query(
        "UNWIND range(0, $n - 1) AS i "
        "CREATE (s:ArchSmell:Finding:Entity {project_id: $pid, fqn: 'smell/worst/' + toString(i), "
        "  smell_type: 'cyclic_dependency', severity: 'critical', category: 'maintainability', "
        "  description: 'a cycle', "
        "  file_path: $root + '/src/main/java/org/example/Unasked' + toString(i) + '.java', "
        "  start_line: 1, entity_fqn: 'class/unasked/' + toString(i)})",
        n=WORST_ELSEWHERE, pid=PID, root=ROOT,
    )
    for other in OTHERS:
        await graph.query(
            "UNWIND range(0, $n - 1) AS i "
            "CREATE (s:ArchSmell:Finding:Entity {project_id: $pid, "
            "  fqn: 'smell/' + $pid + '/' + toString(i), smell_type: 'god_class', "
            "  severity: 'low', category: 'maintainability', description: 'elsewhere', "
            "  file_path: 'other/F' + toString(i) + '.java', start_line: 1, "
            "  entity_fqn: 'class/' + toString(i)})",
            n=PER_OTHER, pid=other,
        )


async def _profile(graph: Neo4jRepository, cypher: str, stored: list[str]) -> dict[str, Any]:
    """What Neo4j says it did for one read: the operators it used and the db hits it spent.

    The summary lives on the result, not on a row, so this goes to the driver rather than through
    `Neo4jRepository.query`.
    """
    driver = graph._driver  # noqa: SLF001
    assert driver is not None
    operators: set[str] = set()
    hits = 0

    def walk(plan: Any) -> None:
        nonlocal hits
        # `NodeIndexSeek@neo4j` on this server: the database it ran in is part of the name.
        operators.add(str(plan["operatorType"]).split("@")[0])
        hits += int(plan.get("dbHits", 0) or 0)
        for child in plan.get("children", ()):
            walk(child)

    async with driver.session(database="neo4j") as session:
        # The text is the product's own constant (no caller input): LiteralString is not lost here.
        result = await session.run(
            cast("LiteralString", f"PROFILE {cypher}"),
            pid=PID, file_paths=stored, limit=MAX_SMELLS,
        )
        rows = [dict(record) async for record in result]
        summary = await result.consume()
    walk(summary.profile)
    return {"operators": operators, "db_hits": hits, "rows": len(rows)}


async def test_a_checkpoint_at_ten_times_the_volume_answers_a_page_and_seeks_its_project(
    graph: Neo4jRepository,
) -> None:
    await _plant(graph)
    installation = (await graph.query("MATCH (s:ArchSmell) RETURN count(*) AS n"))[0]["n"]
    assert installation >= PROBLEMS_IN_ONE_INSTALLATION - len(OTHERS), installation

    asked = [_asked_path(i) for i in range(PATHS)]
    started = time.monotonic()
    answer = await get_smells_for_paths(graph, PID, asked, MAX_SMELLS)
    elapsed = time.monotonic() - started
    print(f"\n{PATHS} paths over {PROBLEMS} problems of {installation} in {elapsed:.2f} s")

    # A page of fifteen, and the totals are the PROJECT's — what the reader is a page OF.
    assert len(answer["smells"]) == MAX_SMELLS, len(answer["smells"])
    assert answer["total"] == PROBLEMS, answer["total"]
    assert answer["paths_resolved"] == PATHS, answer["paths_resolved"]
    assert answer["paths_unresolved"] == 0, answer["paths_unresolved"]
    assert answer["filtered_to_paths"] is True
    # Worst first, and only the files that were asked about: every other problem is `medium`.
    assert {row["severity"] for row in answer["smells"]} == {"high"}
    assert all(row["file_path"].startswith(f"{ROOT}/src/main/java/org/example/Asked")
               for row in answer["smells"]), answer["smells"][0]

    # The read SEEKS, measured against the text it replaced ON THE SAME DATA, in Neo4j's own
    # accounting rather than in seconds. The pre-fix text is the control: it is the only way to
    # say what the seek is worth here, because the seek is not cheap in absolute terms either —
    # it hands back the project's 71 250 problems and filters them by path, which costs hits of
    # its own. What it does not do is walk the other projects.
    stored = [f"{ROOT}/{path}" for path in asked]
    seeks = await _profile(graph, SMELLS_FOR_PATHS_CYPHER, stored)
    scans = await _profile(graph, _BEFORE_THE_INDEX_CYPHER, stored)
    print(f"db hits: {seeks['db_hits']} seeking, {scans['db_hits']} scanning the label")
    assert seeks["rows"] == MAX_SMELLS, seeks
    assert scans["rows"] == MAX_SMELLS, scans  # the control answers the same page, only slower
    assert "NodeIndexSeek" in seeks["operators"], seeks["operators"]
    assert "NodeByLabelScan" in scans["operators"], scans["operators"]
    # Measured 2026-10-16 on this world: 323 101 hits seeking against 808 823 scanning, 2.5x. The
    # bound is 1.5x, which no plan reading both can meet: a text that scans the label spends the
    # control's hits by construction. An index on `ArchSmell.project_id` would make the control
    # seek too — then this road's reason has changed, and this test is to be read again rather
    # than relaxed.
    assert seeks["db_hits"] * 3 < scans["db_hits"] * 2, (seeks["db_hits"], scans["db_hits"])
