"""Integration tests for orphan purge against a real Neo4j container.

Complements the unit tests in ``tests/unit/test_graph_service/test_purge_orphans.py``
which run against an in-memory fake that dispatches on sentinel comments in
the Cypher strings.  The fake can hide real-world failures: a misspelled
Cypher keyword, a mislabelled property, an unsupported ``EXISTS { ... }``
subquery form, or a missing ``project_id`` guard that the fake never
enforces.

These tests execute the exact production Cypher through the real
``Neo4jRepository`` against a fresh container on the image the stack pins
(``neo4j_container`` in ``tests/integration/conftest.py``) and assert the
invariant "graph mirrors disk".
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from analysis_worker.serialization import stringify_properties
from graph_service.domain import purge
from graph_service.domain.purge import purge_orphaned_nodes
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

#: Every statement the purge sends, by its sentinel — derived from the module, not listed.
_PURGE_STATEMENTS = {
    name: value for name, value in vars(purge).items() if name.endswith("_CYPHER") and isinstance(value, str)
}
#: Operators that read a label (or the store) across every project rather than one project's nodes.
_STORE_SCANS = frozenset({
    "AllNodesScan", "NodeByLabelScan", "UnionNodeByLabelsScan", "IntersectionNodeByLabelsScan",
    "SubtractionNodeByLabelsScan",
})


def _operators(plan: dict[str, object]) -> list[str]:
    """Every operator of a plan tree, without the runtime suffix (`NodeIndexSeek@neo4j`)."""
    found = [str(plan.get("operatorType", "")).split("@", 1)[0]]
    for child in plan.get("children") or []:  # type: ignore[union-attr]
        found.extend(_operators(child))  # type: ignore[arg-type]
    return found


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def graph_repo(
    neo4j_container: Neo4jContainer,
    event_loop: asyncio.AbstractEventLoop,
) -> Generator[Neo4jRepository, None, None]:
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        yield repo
    event_loop.run_until_complete(repo.close())


@pytest.fixture(autouse=True)
def _clean_neo4j(
    graph_repo: Neo4jRepository,
    event_loop: asyncio.AbstractEventLoop,
) -> Generator[None, None, None]:
    yield
    event_loop.run_until_complete(
        graph_repo.query("MATCH (n) DETACH DELETE n"),
    )


@pytest.mark.integration
class TestPurgeOrphansNeo4j:
    """Run the three-pass orphan purge against a live Neo4j instance."""

    def test_removes_file_backed_orphans_and_keeps_live_nodes(
        self,
        graph_repo: Neo4jRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        # Seed: kept file + gone file; gone has a Class and a CodeSmell attached
        # via file_path. Also a PythonModule mirror for the gone path, and an
        # unrelated project to make sure scoping works.
        async def _seed() -> None:
            await graph_repo.upsert_node(
                label="File",
                fqn="proj1::file/kept.py",
                properties={
                    "project_id": "proj1",
                    "path": "kept.py",
                    "name": "kept.py",
                },
            )
            await graph_repo.upsert_node(
                label="File",
                fqn="proj1::file/gone.py",
                properties={
                    "project_id": "proj1",
                    "path": "gone.py",
                    "name": "gone.py",
                },
            )
            await graph_repo.upsert_node(
                label="PythonModule",
                fqn="proj1::module/gone",
                properties={
                    "project_id": "proj1",
                    "path": "gone.py",
                    "name": "gone",
                },
            )
            await graph_repo.upsert_node(
                label="Class",
                fqn="proj1::class/Gone",
                properties={
                    "project_id": "proj1",
                    "file_path": "gone.py",
                    "name": "Gone",
                },
            )
            await graph_repo.upsert_node(
                label="CodeSmell",
                fqn="proj1::smell/gone-long",
                properties={
                    "project_id": "proj1",
                    "file_path": "gone.py",
                    "type": "long_method",
                    "severity": "medium",
                },
            )
            # Live node in a different project — must stay untouched.
            await graph_repo.upsert_node(
                label="File",
                fqn="proj2::file/gone.py",
                properties={
                    "project_id": "proj2",
                    "path": "gone.py",
                    "name": "gone.py",
                },
            )

        event_loop.run_until_complete(_seed())

        stats = event_loop.run_until_complete(
            purge_orphaned_nodes(
                graph_repo,
                project_id="proj1",
                existing_file_paths=["kept.py"],
            ),
        )

        assert stats.files_deleted == 1
        assert stats.modules_deleted == 1
        assert stats.classes_deleted == 1
        assert stats.smells_deleted == 1
        assert stats.total() == 4
        assert set(stats.deleted_fqns) == {
            "proj1::file/gone.py",
            "proj1::module/gone",
            "proj1::class/Gone",
            "proj1::smell/gone-long",
        }
        # Parallel arrays must match in length.
        assert len(stats.deleted_fqns) == len(stats.deleted_labels)

        # Kept file still there.
        kept = event_loop.run_until_complete(
            graph_repo.query(
                "MATCH (n:File {project_id: $pid, path: 'kept.py'}) RETURN n",
                pid="proj1",
            ),
        )
        assert len(kept) == 1

        # proj2 data untouched — cross-project isolation.
        other = event_loop.run_until_complete(
            graph_repo.query(
                "MATCH (n:File {project_id: 'proj2'}) RETURN count(n) AS cnt",
            ),
        )
        assert other[0]["cnt"] == 1

    def test_empty_authoritative_set_is_refused(
        self,
        graph_repo: Neo4jRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def _seed() -> None:
            await graph_repo.upsert_node(
                "File",
                "proj1::file/a.py",
                {"project_id": "proj1", "path": "a.py", "name": "a.py"},
            )
            await graph_repo.upsert_node(
                "File",
                "proj1::file/b.py",
                {"project_id": "proj1", "path": "b.py", "name": "b.py"},
            )

        event_loop.run_until_complete(_seed())

        stats = event_loop.run_until_complete(
            purge_orphaned_nodes(
                graph_repo, project_id="proj1", existing_file_paths=[],
            ),
        )
        # ADR-046 wipe guard: an empty walk against a populated graph is
        # refused — a missing/unmounted root must never purge the project.
        assert stats.files_deleted == 0
        assert "refusing full-graph wipe" in stats.skipped_reason

        remaining = event_loop.run_until_complete(
            graph_repo.query("MATCH (n:File {project_id: 'proj1'}) RETURN count(n) AS cnt"),
        )
        assert remaining[0]["cnt"] == 2

    def test_package_fixpoint_removes_nested_empty_packages(
        self,
        graph_repo: Neo4jRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        # Three nested PythonPackage nodes: root -> mid -> leaf. The leaf
        # contains a File that points at a deleted path. After purge:
        #   - the File is gone (pass 1)
        #   - the leaf Package has no CONTAINS children → pass 2 iter 1
        #   - the mid Package is now empty → pass 2 iter 2
        #   - the root Package too → pass 2 iter 3
        # Pre-existing empty ArchGroup also removed in pass 3.
        async def _seed() -> None:
            await graph_repo.upsert_node(
                "PythonPackage",
                "proj1::pkg/root",
                {"project_id": "proj1", "name": "root"},
            )
            await graph_repo.upsert_node(
                "PythonPackage",
                "proj1::pkg/root.mid",
                {"project_id": "proj1", "name": "root.mid"},
            )
            await graph_repo.upsert_node(
                "PythonPackage",
                "proj1::pkg/root.mid.leaf",
                {"project_id": "proj1", "name": "root.mid.leaf"},
            )
            await graph_repo.upsert_node(
                "File",
                "proj1::file/root/mid/leaf/gone.py",
                {"project_id": "proj1", "path": "root/mid/leaf/gone.py", "name": "gone.py"},
            )
            await graph_repo.create_edge(
                "proj1::pkg/root", "proj1::pkg/root.mid", "CONTAINS",
            )
            await graph_repo.create_edge(
                "proj1::pkg/root.mid", "proj1::pkg/root.mid.leaf", "CONTAINS",
            )
            await graph_repo.create_edge(
                "proj1::pkg/root.mid.leaf",
                "proj1::file/root/mid/leaf/gone.py",
                "CONTAINS",
            )
            await graph_repo.upsert_node(
                "ArchGroup",
                "proj1::arch/empty",
                {"project_id": "proj1", "name": "empty"},
            )
            # Keeper file so the authoritative walk is non-empty (the
            # ADR-046 wipe guard refuses empty sets on populated graphs).
            await graph_repo.upsert_node(
                "File",
                "proj1::file/keep.py",
                {"project_id": "proj1", "path": "keep.py", "name": "keep.py"},
            )

        event_loop.run_until_complete(_seed())

        stats = event_loop.run_until_complete(
            purge_orphaned_nodes(
                graph_repo, project_id="proj1", existing_file_paths=["keep.py"],
            ),
        )

        assert stats.files_deleted == 1
        assert stats.packages_deleted == 3, (
            "All three nested packages must be removed at fixpoint "
            f"(got {stats.packages_deleted})"
        )
        assert stats.arch_groups_deleted == 1

        # Only the keeper file survives for proj1.
        remaining = event_loop.run_until_complete(
            graph_repo.query(
                "MATCH (n {project_id: 'proj1'}) RETURN count(n) AS cnt",
            ),
        )
        assert remaining[0]["cnt"] == 1

    def test_node_without_path_property_is_ignored(
        self,
        graph_repo: Neo4jRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        # A Class without ``file_path`` (unusual but possible) must not be
        # purged even though its FQN is not on disk — the invariant only
        # applies to nodes that *claim* a path.
        async def _seed() -> None:
            await graph_repo.upsert_node(
                "Class",
                "proj1::class/PathlessClass",
                {"project_id": "proj1", "name": "PathlessClass"},
            )

        event_loop.run_until_complete(_seed())

        stats = event_loop.run_until_complete(
            purge_orphaned_nodes(
                graph_repo, project_id="proj1", existing_file_paths=[],
            ),
        )
        assert stats.classes_deleted == 0

        still_there = event_loop.run_until_complete(
            graph_repo.query(
                "MATCH (n:Class {project_id: 'proj1'}) RETURN count(n) AS cnt",
            ),
        )
        assert still_there[0]["cnt"] == 1

    def test_a_walk_from_inside_one_of_several_repositories_is_refused(
        self,
        graph_repo: Neo4jRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        # ADR-046 guard 2, on the store as the analysis writes it. The flag reaches Neo4j as the
        # STRING "true" (`stringify_properties`, the graph proto's map<string, string>): measured
        # 2026-10-23, 64 of 64 repository directories on the stand. The guard compared it with the
        # boolean `true`, found no repository at all, and let the walk below delete both repos.
        async def _seed() -> None:
            for repo_dir in ("repo_a", "repo_b"):
                await graph_repo.upsert_node(
                    "Directory", f"proj1::directory/{repo_dir}",
                    stringify_properties({
                        "project_id": "proj1", "path": repo_dir, "name": repo_dir, "is_repository": True,
                    }),
                )
                await graph_repo.upsert_node(
                    "File", f"proj1::file/{repo_dir}/src/main.py",
                    {"project_id": "proj1", "path": f"{repo_dir}/src/main.py", "name": "main.py"},
                )

        event_loop.run_until_complete(_seed())

        # Walked from inside repo_a: the paths carry no repository segment.
        stats = event_loop.run_until_complete(
            purge_orphaned_nodes(graph_repo, project_id="proj1", existing_file_paths=["src/main.py"]),
        )
        assert stats.total() == 0
        assert "covers none of the project's 2 known repositories" in stats.skipped_reason
        files = event_loop.run_until_complete(
            graph_repo.query("MATCH (n:File {project_id: 'proj1'}) RETURN count(n) AS cnt"),
        )
        assert files[0]["cnt"] == 2

    def test_every_pass_finds_the_project_through_its_index(
        self,
        graph_repo: Neo4jRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        # The passes used to read `MATCH (n {project_id: $pid}) WHERE n:File OR …`, which the
        # planner answers with one scan per label over every project of the store: measured
        # 2026-10-23 on the stand (6.3 M nodes), 63 s for keycloak-bench and 64 s for a project of
        # six files, whatever the project held — so an analysis' purge outran its caller's 120 s
        # deadline. Through `Entity(project_id)` the same count took 0.66 s and 1 ms.
        plans = {
            name: event_loop.run_until_complete(graph_repo.explain(cypher, {}))
            for name, cypher in _PURGE_STATEMENTS.items()
        }
        for name, plan in plans.items():
            operators = _operators(plan)
            assert "NodeIndexSeek" in operators, (name, operators)
            scans = sorted(op for op in operators if op in _STORE_SCANS)
            assert not scans, f"{name} scans {scans}"
