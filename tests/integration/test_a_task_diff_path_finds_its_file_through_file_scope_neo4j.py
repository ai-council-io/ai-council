"""The diff-enrichment path road on a real Neo4j, and at ten times the largest diff measured.

Two questions, one planting:

1. **A path from the repository root finds a file the project stores with its repository segment.**
   The measured failure of 2026-10-16 (`knowledge/note/bb491d8b23ec44d8966d571a0f038d57`): keycloak
   holds `keycloak/services/…/GzipResourceEncodingProvider.java`, a task's machine sends
   `services/…/GzipResourceEncodingProvider.java`, and `MapPathsToFqn` compared the two literally.
   Every changed file came back "not in the graph", so the panel showed no rule, no problem and no
   reach for a file with a must-rule bound to its class.
   Controls, both of which must keep answering nothing: a path no file carries, and a path two
   repositories of the project both carry (a tie resolves to NOTHING and names the candidates).

2. **The volume.** What grows with the project here is the number of changed files one diff carries
   and how much each file speaks for, so both come from `tests/scale_profile.py` times `HEADROOM`:
   `BIG_CRM.review_files` (270, the files one branch of the largest project changed from its fork
   point) and `FILE_CONTENTS_MEAN` (10.41 entities per file, with one file at
   `FILE_CONTENTS_LARGEST`). The property is that the road costs a FIXED number of queries — two
   resolution reads and one contents walk for the whole batch — rather than one per path, which is
   how the branch sweep of ADR-168 died. Red on a per-path loop whatever its Cypher.

The timing prints with `-s` and is not asserted: a deadline on a shared machine measures the
machine.
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain import file_scope
from graph_service.domain.search import map_paths_to_fqn
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.scale_profile import BIG_CRM, FILE_CONTENTS_LARGEST, FILE_CONTENTS_MEAN, HEADROOM

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "cccccccc-1111-2222-3333-444444444444"
#: The repository the project stores its files under — the segment the machine's path lacks.
ROOT = "keycloak"
#: A second repository in the same project, for the tie control.
OTHER_ROOT = "keycloak-operator"

#: The file the live task changed, in both spellings.
ASKED = "services/src/main/java/org/keycloak/encoding/GzipResourceEncodingProvider.java"
STORED = f"{ROOT}/{ASKED}"

#: Ten times the files one branch of the largest project changed.
PATHS = HEADROOM * BIG_CRM.review_files
#: What each of them speaks for, at the measured mean; one file carries the measured largest.
PER_FILE = round(FILE_CONTENTS_MEAN)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _asked(i: int) -> str:
    """What the machine sends: from the repository root, with no root segment."""
    return f"services/src/main/java/org/example/Changed{i:05d}.java"


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            await repo._ensure_indexes()  # noqa: SLF001 — the indexes the product creates at start
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


class _Counting:
    """The repository, with every query it was asked recorded.

    The road's cost is the NUMBER of reads, and that is the thing a per-path loop gets wrong while
    answering correctly — so it is counted rather than timed.
    """

    def __init__(self, repo: Neo4jRepository) -> None:
        self._repo = repo
        self.asked: list[str] = []

    async def query(self, cypher: str, **params: object) -> list[dict[str, object]]:
        self.asked.append(cypher)
        return await self._repo.query(cypher, **params)  # type: ignore[arg-type]


async def _plant_one_file(graph: Neo4jRepository) -> None:
    """The live task's file as keycloak holds it: a :File, its module, its class and a method."""
    await graph._ensure_label_index("File")  # noqa: SLF001
    await graph.query(
        "CREATE (f:File:Entity {project_id: $pid, path: $stored, fqn: 'java_file/' + $stored}) "
        "CREATE (m:CodeModule:Entity {project_id: $pid, fqn: 'java_module/' + $stored}) "
        "CREATE (c:Class:Entity {project_id: $pid, "
        "  fqn: 'java_class/org.keycloak.encoding.GzipResourceEncodingProvider'}) "
        "CREATE (fn:Function:Entity {project_id: $pid, "
        "  fqn: 'java_function/org.keycloak.encoding.GzipResourceEncodingProvider.getEncodedStream'}) "
        "CREATE (m)-[:MAPPED_TO]->(f) "
        "CREATE (f)-[:DEFINES]->(c) "
        "CREATE (c)-[:HAS_METHOD]->(fn)",
        pid=PID, stored=STORED,
    )


async def test_a_path_from_the_repository_root_finds_the_file_the_project_stores(
    graph: Neo4jRepository,
) -> None:
    """Everything asserted here was empty on the code before 2026-10-16."""
    await _plant_one_file(graph)

    result = await map_paths_to_fqn(graph, PID, [ASKED], repo_roots=(ROOT,))

    entry = result["entries"][0]
    assert entry["path"] == ASKED
    assert entry["stored_path"] == STORED
    assert set(entry["fqns"]) == {
        f"java_module/{STORED}",
        f"java_file/{STORED}",
        "java_class/org.keycloak.encoding.GzipResourceEncodingProvider",
        "java_function/org.keycloak.encoding.GzipResourceEncodingProvider.getEncodedStream",
    }
    assert entry["ambiguous"] == []


async def test_a_path_no_file_carries_stays_unknown(graph: Neo4jRepository) -> None:
    """The control: a brand-new file must still reach the provisional phase (ADR-034)."""
    await _plant_one_file(graph)

    result = await map_paths_to_fqn(
        graph, PID, ["services/src/main/java/org/keycloak/NotWrittenYet.java"],
        repo_roots=(ROOT,),
    )

    entry = result["entries"][0]
    assert entry["fqns"] == []
    assert entry["stored_path"] == ""
    assert entry["ambiguous"] == []


async def test_a_path_two_repositories_both_carry_is_undecided_and_names_them(
    graph: Neo4jRepository,
) -> None:
    """A tie answers nothing — and says which files it could have been.

    The control that keeps test one honest: a resolver that took whichever row came first would
    pass that test and silently attach one repository's rules to the other's file.
    """
    await _plant_one_file(graph)
    other_stored = f"{OTHER_ROOT}/{ASKED}"
    await graph.query(
        "CREATE (f:File:Entity {project_id: $pid, path: $stored, fqn: 'java_file/' + $stored})",
        pid=PID, stored=other_stored,
    )

    result = await map_paths_to_fqn(graph, PID, [ASKED], repo_roots=(ROOT, OTHER_ROOT))

    entry = result["entries"][0]
    assert entry["fqns"] == []
    assert entry["stored_path"] == ""
    assert entry["ambiguous"] == sorted([STORED, other_stored])


async def test_ten_times_the_largest_diff_costs_a_fixed_number_of_reads(
    graph: Neo4jRepository,
) -> None:
    """2 700 changed files, each speaking for ten entities, in a bounded number of queries."""
    await graph._ensure_label_index("File")  # noqa: SLF001
    await graph.query(
        "UNWIND range(0, $n - 1) AS i "
        "WITH i, $root + '/services/src/main/java/org/example/Changed' "
        "       + right('0000' + toString(i), 5) + '.java' AS stored "
        "CREATE (f:File:Entity {project_id: $pid, path: stored, fqn: 'java_file/' + stored}) "
        "CREATE (m:CodeModule:Entity {project_id: $pid, fqn: 'java_module/' + stored}) "
        "CREATE (m)-[:MAPPED_TO]->(f) "
        "WITH f, i, stored "
        "UNWIND range(0, $per - 1) AS j "
        "CREATE (c:Class:Entity {project_id: $pid, "
        "  fqn: 'java_class/org.example.C' + toString(i) + '_' + toString(j)}) "
        "CREATE (f)-[:DEFINES]->(c)",
        n=PATHS, per=PER_FILE, pid=PID, root=ROOT,
    )
    # One file as populous as the largest measured anywhere (huge-crm's standalone PHP, 790).
    await graph.query(
        "MATCH (f:File {project_id: $pid, path: $stored}) "
        "UNWIND range(0, $extra - 1) AS j "
        "CREATE (c:Class:Entity {project_id: $pid, fqn: 'java_class/org.example.Big' + toString(j)}) "
        "CREATE (f)-[:DEFINES]->(c)",
        pid=PID, extra=FILE_CONTENTS_LARGEST - PER_FILE,
        stored=f"{ROOT}/{_asked(0)}",
    )

    counting = _Counting(graph)
    started = time.monotonic()
    result = await map_paths_to_fqn(
        counting,  # type: ignore[arg-type]
        PID, [_asked(i) for i in range(PATHS)], repo_roots=(ROOT,),
    )
    took = time.monotonic() - started

    print(f"\n{PATHS} paths, {PER_FILE} entities each (one with {FILE_CONTENTS_LARGEST}): "
          f"{took:.2f} s, {len(counting.asked)} queries")

    assert len(result["entries"]) == PATHS
    assert len(counting.asked) <= 3, (
        f"the road asked {len(counting.asked)} queries for {PATHS} paths. It must cost a fixed "
        f"number for the whole batch — two resolution reads and one contents walk — never one per "
        f"path: that is the shape the branch sweep died of (ADR-168)."
    )
    assert file_scope.PATH_FILES_CYPHER in counting.asked

    # Each path answers for ITS OWN file, which a batch read can get wrong without costing a
    # single extra query — the reason the count above is not the only assertion.
    first = result["entries"][0]
    assert first["stored_path"] == f"{ROOT}/{_asked(0)}"
    assert len(first["fqns"]) == FILE_CONTENTS_LARGEST + 2, "the big file, its module and itself"
    last = result["entries"][PATHS - 1]
    assert last["stored_path"] == f"{ROOT}/{_asked(PATHS - 1)}"
    assert len(last["fqns"]) == PER_FILE + 2
    assert not set(first["fqns"]) & set(last["fqns"]), "no file speaks for another file's code"
