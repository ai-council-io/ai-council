"""On a real Neo4j: every reader that names where an entity lies names the file its declaration is in.

`find_usages`, `explore_entity` (the entity, its dependencies and dependents), `resolve_entity_files`
and the search list each answer "which file" for a node. They read it through `(:File)-[:DEFINES]->`,
then through the class that HAS the method, and only search fell back to the node's own `file_path`.
That loses or mislays three shapes the analysis writes, all measured on the stand 2026-11-18
(1 095 632 classes and functions of 47 projects):

- a free function defined by its LANGUAGE's file node (`:RustFile`, `:KotlinFile`), not by `:File`:
  4 166 of tokio's 8 375 had no path at all — `find_usages(oneshot::channel)` listed `main` with no file;
- a method declared in another file than its class (a Rust `impl` elsewhere, a C++ out-of-line
  definition, a C# partial class): 1 851 got the CLASS's file, with a `start_line` counted in the other;
- a folded twin that several `:File`s define (ADR-197): 161, listed once per file, each a guess;
- a module node of any language (`RustFile`, `PythonModule`, …) carries no `file_path`: an importing
  module was listed with no file.

The node's own `file_path` is the file its `start_line` counts in; a module's file is the `:File` it is
MAPPED_TO. Each node below is one shape, so a reader that keeps any of the old roads answers
differently from the fixed one.
"""
from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain import entity, search
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

PID = "11111111-1111-1111-1111-111111111111"
TARGET = f"{PID}::rust_function/app.sync.channel"
FREE = f"{PID}::rust_function/examples.demo.main"
ELSEWHERE = f"{PID}::rust_function/app.pool.Pool.spawn"
DIRECT = f"{PID}::python_function/app.tool.run"
TWIN = f"{PID}::cpp_function/helper"
MODULE = f"{PID}::rust_file/app/examples/demo.rs"
PACKAGE = f"{PID}::rust_module/app.sync"


@pytest_asyncio.fixture
async def graph_repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _node(repo: Neo4jRepository, label: str, fqn: str, **props: str) -> None:
    await repo.upsert_node(label, fqn, {"project_id": PID, **props})


async def _file(repo: Neo4jRepository, path: str) -> str:
    fqn = f"{PID}::file/{path}"
    await _node(repo, "File", fqn, path=path)
    return fqn


async def _edge(repo: Neo4jRepository, source: str, target: str, kind: str) -> None:
    await repo.query(
        f"MATCH (a:Entity {{fqn: $a}}), (b:Entity {{fqn: $b}}) MERGE (a)-[:{kind}]->(b)", a=source, b=target,
    )


async def _function(repo: Neo4jRepository, fqn: str, name: str, path: str | None, line: str) -> None:
    props = {"name": name, "start_line": line}
    await _node(repo, "Function", fqn, **(props | ({"file_path": path} if path else {})))


async def _world(repo: Neo4jRepository) -> None:
    await _function(repo, TARGET, "channel", "app/src/sync.rs", "5")
    # A Rust free function: its RustFile defines it, no :File does.
    demo = await _file(repo, "app/examples/demo.rs")
    await _node(repo, "RustFile", MODULE, path="app/examples/demo.rs")
    await _edge(repo, MODULE, demo, "MAPPED_TO")
    await _function(repo, FREE, "main", "app/examples/demo.rs", "3")
    await _edge(repo, MODULE, FREE, "DEFINES")
    # A module node carries no file_path of any language: its file is the :File it is MAPPED_TO.
    await _node(repo, "RustModule", PACKAGE, name="sync")
    await _edge(repo, MODULE, PACKAGE, "IMPORTS")
    # A method in an `impl` of another file than its struct.
    await _node(repo, "Class", f"{PID}::rust_class/app.pool.Pool", name="Pool", file_path="app/src/pool.rs")
    await _edge(repo, await _file(repo, "app/src/pool.rs"), f"{PID}::rust_class/app.pool.Pool", "DEFINES")
    await _function(repo, ELSEWHERE, "spawn", "app/src/pool/spawn.rs", "20")
    await _edge(repo, f"{PID}::rust_class/app.pool.Pool", ELSEWHERE, "HAS_METHOD")
    # The Python shape: :File defines the function, and its own file_path agrees.
    await _function(repo, DIRECT, "run", "app/tool.py", "9")
    await _edge(repo, await _file(repo, "app/tool.py"), DIRECT, "DEFINES")
    # A folded twin: two copies of one header define one node.
    await _function(repo, TWIN, "helper", "app/a/array.h", "7")
    await _edge(repo, await _file(repo, "app/a/array.h"), TWIN, "DEFINES")
    await _edge(repo, await _file(repo, "app/b/array.h"), TWIN, "DEFINES")
    for caller in (FREE, ELSEWHERE, DIRECT, TWIN):
        await _edge(repo, caller, TARGET, "CALLS")
    await _edge(repo, FREE, ELSEWHERE, "CALLS")


#: Where each node's declaration lies — what every reader below must say.
DECLARED_IN = {
    TARGET: "app/src/sync.rs",
    FREE: "app/examples/demo.rs",
    ELSEWHERE: "app/src/pool/spawn.rs",
    DIRECT: "app/tool.py",
    TWIN: "app/a/array.h",
    MODULE: "app/examples/demo.rs",
    f"{PID}::file/app/tool.py": "app/tool.py",
}


async def test_find_usages_names_each_caller_s_own_file_once(graph_repo: Neo4jRepository) -> None:
    await _world(graph_repo)

    found = await search.find_usages(graph_repo, PID, TARGET)

    assert [(u["fqn"], u["file_path"], u["start_line"]) for u in found["usages"]] == [
        (TWIN, "app/a/array.h", 7),
        (FREE, "app/examples/demo.rs", 3),
        (ELSEWHERE, "app/src/pool/spawn.rs", 20),
        (DIRECT, "app/tool.py", 9),
    ]


async def test_find_usages_names_the_file_of_a_module_that_imports(graph_repo: Neo4jRepository) -> None:
    await _world(graph_repo)

    found = await search.find_usages(graph_repo, PID, PACKAGE)

    assert [(u["fqn"], u["edge_type"], u["file_path"]) for u in found["usages"]] == [
        (MODULE, "IMPORTS", "app/examples/demo.rs"),
    ]


async def test_explore_entity_names_the_files_of_its_neighbours(graph_repo: Neo4jRepository) -> None:
    await _world(graph_repo)

    target = await entity.get_entity_context(graph_repo, PID, TARGET)
    caller = await entity.get_entity_context(graph_repo, PID, FREE)

    dependents = sorted((d["fqn"], d["file_path"]) for d in target["dependents"])
    assert dependents == sorted((fqn, DECLARED_IN[fqn]) for fqn in (FREE, ELSEWHERE, DIRECT, TWIN))
    assert sorted((d["fqn"], d["file_path"]) for d in caller["dependencies"]) == [
        (ELSEWHERE, "app/src/pool/spawn.rs"),
        (TARGET, "app/src/sync.rs"),
    ]


async def test_explore_entity_names_its_own_file(graph_repo: Neo4jRepository) -> None:
    await _world(graph_repo)

    for fqn in (ELSEWHERE, TWIN, MODULE):
        context = await entity.get_entity_context(graph_repo, PID, fqn)
        assert context["file_path"] == DECLARED_IN[fqn], fqn


async def test_explore_entity_of_a_file_names_its_path_and_its_first_line(graph_repo: Neo4jRepository) -> None:
    """The Code screen reads a file's source from the line its entity starts at.

    A `:File` carries no `start_line`; its path now comes from the projection, and the line it starts
    at was set only when the path had to come from the FQN — so every analysed file arrived with no
    start, and the gateway read no source for it (2026-11-19).
    """
    await _world(graph_repo)

    context = await entity.get_entity_context(graph_repo, PID, f"{PID}::file/app/tool.py")

    assert (context["entity"]["file_path"], context["entity"]["start_line"]) == ("app/tool.py", 1)


async def test_resolve_entity_files_names_each_entity_s_own_file(graph_repo: Neo4jRepository) -> None:
    await _world(graph_repo)

    resolved = await search.resolve_entity_files(graph_repo, PID, list(DECLARED_IN))

    assert resolved["files"] == DECLARED_IN


async def test_search_names_a_method_s_own_file(graph_repo: Neo4jRepository) -> None:
    await _world(graph_repo)

    found = await search.search_entities(graph_repo, PID, "spawn", label="Function")

    assert [(r["fqn"], r["file_path"]) for r in found["results"]] == [(ELSEWHERE, "app/src/pool/spawn.rs")]
