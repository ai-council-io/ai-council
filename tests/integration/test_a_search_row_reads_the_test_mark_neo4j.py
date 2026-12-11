"""A search row says whether the entity is test code, read off every spelling the store holds.

ADR-204: tables only test code declares stay in the graph, marked; the owner's decision is that
search marks them and hides nothing. The mark is a string on most nodes (`node_row` writes
``"true"``), but the store holds older spellings too, so the projection decodes by comparison
and keeps absence as absence — convention "A boolean crossing a string-only carrier …".
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from ai_council_plugins.context import AnalysisContext, Language
from ai_council_plugins.data_layer.plugin import DataLayerPlugin
from analysis_worker.storage import node_row
from graph_service.domain.search import search_entities
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "proj-test-mark"
ROAD_PID = "proj-test-mark-road"

#: (name, how the mark is stored) — `None` stores nothing.
_TABLES: tuple[tuple[str, object], ...] = (
    ("Realm", "true"),
    ("UnlistedEntity", "True"),
    ("EXAMPLE_COMPANY", True),
    ("REALM", None),
    ("CLIENT", "false"),
)


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def seeded(
    neo4j_container: Neo4jContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[Neo4jRepository, None, None]:
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        for name, mark in _TABLES:
            fqn = f"{PID}::table/{name}"
            event_loop.run_until_complete(repo.upsert_node(
                label="Table", fqn=fqn, properties={"project_id": PID, "name": name},
            ))
            if mark is not None:
                # Written raw, so a BOOLEAN stays a BOOLEAN — the shape an older writer left.
                event_loop.run_until_complete(repo.query(
                    "MATCH (n:Entity {fqn: $fqn}) SET n.is_test = $mark", fqn=fqn, mark=mark,
                ))
        yield repo
        event_loop.run_until_complete(repo.query("MATCH (n) DETACH DELETE n"))
    event_loop.run_until_complete(repo.close())


def test_every_stored_spelling_reads_as_a_boolean_and_absence_stays_absent(
    seeded: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
) -> None:
    found = event_loop.run_until_complete(
        search_entities(seeded, project_id=PID, query="", label="Table", limit=30),
    )
    marks = {row["name"]: row["is_test"] for row in found["results"]}
    assert marks == {
        "Realm": True,
        "UnlistedEntity": True,
        "EXAMPLE_COMPANY": True,
        "REALM": None,
        "CLIENT": False,
    }


def test_the_plugin_s_mark_reaches_a_search_row_through_the_written_graph(
    neo4j_container: Neo4jContainer, event_loop: asyncio.AbstractEventLoop, tmp_path: Path,
) -> None:
    """The whole road: the data-layer plugin reads a production entity and a test fixture,
    `node_row` turns each node into the row the analysis writes, the row lands in Neo4j, and a
    `label="Table"` search reads the mark back — true for the fixture, absent for production."""
    for relpath, head, cls in (
        ("model/jpa/src/main/java/org/k/RealmEntity.java", '@Table(name="REALM")\n@Entity', "RealmEntity"),
        ("quarkus/tests/integration/src/test-providers/java/com/acme/Realm.java", "@Entity", "Realm"),
    ):
        path = tmp_path / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"package p;\n{head}\npublic class {cls} {{\n    @Id\n    private String id;\n}}\n")
    result = DataLayerPlugin().analyze_data_layer(AnalysisContext(
        project_id=ROAD_PID, project_path=tmp_path, language=Language.JAVA,
        files=sorted(tmp_path.rglob("*.java")), previous_results={},
    ))
    assert result is not None
    rows = [node_row(n, ROAD_PID) for n in result.nodes if n.label == "Table"]

    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        try:
            for row in rows:
                event_loop.run_until_complete(repo.upsert_node(
                    label=row.label, fqn=row.fqn, properties=dict(row.properties),
                ))
            found = event_loop.run_until_complete(
                search_entities(repo, project_id=ROAD_PID, query="", label="Table", limit=30),
            )
        finally:
            event_loop.run_until_complete(repo.query("MATCH (n) DETACH DELETE n"))
            event_loop.run_until_complete(repo.close())
    assert {row["name"]: row["is_test"] for row in found["results"]} == {
        "REALM": None, "Realm": True,
    }
