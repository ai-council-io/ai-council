"""A module path binds to the MODULE, not to everything defined inside it.

Measured on this project's own base 2026-08-23, and the reason this rule exists:

* ``state_service.servicer`` — a module path, and exactly what its author meant — matched
  **350** entities, because substring normalisation also catches every function, endpoint and
  class defined in that module. The graph holds ~349 members per module.
* ``claude_code_runner`` matched **279** the same way and was recorded ``topic_word``: over the
  cap of 30, dropped, the entry delivering nothing at all through that anchor.
* Twenty-one over-broad patterns out of 1 028 carried 60 % of all binding in the project, and
  eight of them were module paths — a granularity mismatch, not careless authoring.

A unit fake cannot gate this. The rule is expressed in Cypher, it depends on the FQN shapes the
real graph stores, and its whole point is which nodes come back — so it is exercised against a
real database, like the layer-delivery queries next door.

The control matters as much as the case: collapsing is **not** a cap. A pattern that is a
generic word still matches broadly and is still refused by the precision guard — measured,
``servicer`` 2353 → 184 and ``task`` 2531 → 649, both still over the cap of 30.
"""
from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.knowledge.linking import _link_to_entities
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

PID = "11111111-1111-1111-1111-111111111111"
ENTRY = f"{PID}::knowledge/note/subject"


@pytest_asyncio.fixture
async def graph_repo(
    neo4j_container: Neo4jContainer,
) -> AsyncGenerator[Neo4jRepository, None]:
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _node(repo: Neo4jRepository, label: str, fqn: str) -> str:
    # Through the product's own writer, not a hand-written MERGE: the count reads the labels the
    # writer sets (`:BaseEntity`, ADR-185), and a fixture that spells its own write drifts from
    # them the day a writer learns a new one — which is how this file went red once.
    full = f"{PID}::{fqn}"
    await repo.upsert_node(label, full, {"project_id": PID})
    return full


async def _entry(repo: Neo4jRepository) -> None:
    await repo.upsert_node("KnowledgeEntry", ENTRY, {"project_id": PID})


async def _bound(repo: Neo4jRepository) -> set[str]:
    rows = await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn})-[:DOCUMENTS]->(n) RETURN n.fqn AS fqn",
        fqn=ENTRY,
    )
    return {str(r["fqn"]) for r in rows}


async def _one_module_with_members(repo: Neo4jRepository) -> dict[str, str]:
    """A module and the members the parsers hang off the same dotted path."""
    await _entry(repo)
    return {
        "module": await _node(repo, "PythonModule", "python_module/svc.mod"),
        "function": await _node(repo, "Function", "function/svc.mod.do_thing"),
        "klass": await _node(repo, "Class", "python_class/svc.mod.Thing"),
        "endpoint": await _node(repo, "Endpoint", "endpoint/svc.mod.Thing.handle"),
    }


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_module_path_binds_to_the_module_and_not_to_its_members(
    graph_repo: Neo4jRepository,
) -> None:
    n = await _one_module_with_members(graph_repo)

    outcome = await _link_to_entities(graph_repo, PID, ENTRY, ["svc.mod"])

    # The author said "this is about svc.mod". One edge, to the module.
    assert await _bound(graph_repo) == {n["module"]}
    assert outcome.linked == 1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_the_count_that_feeds_the_precision_guard_is_collapsed_too(
    graph_repo: Neo4jRepository,
) -> None:
    """The guard must see 1, not 4 — otherwise it rejects the pattern before linking.

    This is the half that made the defect expensive rather than merely noisy: with the cap at
    30, a module path over the cap is not "bound broadly", it is **dropped**, and the entry
    reaches nobody through it.
    """
    await _one_module_with_members(graph_repo)

    outcome = await _link_to_entities(graph_repo, PID, ENTRY, ["svc.mod"])

    verdicts = {b.pattern: (b.matched, b.verdict) for b in outcome.bindings}
    matched, verdict = verdicts["svc.mod"]
    assert matched == 1, "the guard must count the module, not its members"
    assert verdict == "linked"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_members_are_kept_when_no_module_matched(
    graph_repo: Neo4jRepository,
) -> None:
    """Collapsing is conditional on a module being among the matches, not on shape.

    A pattern naming a function must still reach that function — the rule removes members of a
    matched module, and nothing else.
    """
    n = await _one_module_with_members(graph_repo)

    await _link_to_entities(graph_repo, PID, ENTRY, ["do_thing"])

    assert await _bound(graph_repo) == {n["function"]}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_two_modules_both_survive(graph_repo: Neo4jRepository) -> None:
    """Collapsing is not a cap: siblings are peers, and neither swallows the other.

    ``svc.mod`` and ``svc.modutils`` share a prefix as STRINGS. They are not in a
    member relation, and the ``+ '.'`` in the rule is what keeps them apart — without it a
    module would eat every sibling whose name it prefixes.
    """
    await _entry(graph_repo)
    a = await _node(graph_repo, "PythonModule", "python_module/svc.mod")
    b = await _node(graph_repo, "PythonModule", "python_module/svc.modutils")

    await _link_to_entities(graph_repo, PID, ENTRY, ["svc.mod"])

    assert await _bound(graph_repo) == {a, b}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_file_is_never_a_member_of_a_module(
    graph_repo: Neo4jRepository,
) -> None:
    """File bodies carry slashes, so they cannot start with a dotted module path.

    Stated as a test rather than left to reasoning: the rule reads membership off the FQN, and
    the day a :File FQN changes shape this is what says so.
    """
    await _entry(graph_repo)
    module = await _node(graph_repo, "PythonModule", "python_module/svc.mod")
    file_node = await _node(graph_repo, "File", "file/svc/mod.py")

    await _link_to_entities(graph_repo, PID, ENTRY, ["svc"])

    assert await _bound(graph_repo) == {module, file_node}


# ---------------------------------------------------------------------------
# The same rule one level up the hierarchy.
#
# Collapsing only modules leaves a whole class of knowledge undeliverable BY CONSTRUCTION: an
# architectural note about a service has the service directory as its natural anchor, this graph
# holds 57 files under `services/graph-service`, and the cap is 30. No pattern the author could
# have written would fit. Measured on the live graph before this half existed:
#
#     services/graph-service                       62 → 1
#     services/claude-bridge/                      37 → 2
#     ui/src/features/admin                        42 → 1
#     services/analysis-worker/src/analysis_worker 35 → 1
#
# and the controls did not move: `servicer` 184, `task` 604, `Dockerfile` 32 — all still refused.
# ---------------------------------------------------------------------------


async def _service_tree(repo: Neo4jRepository) -> dict[str, str]:
    """A service directory, a directory inside it, and the files the scan hangs under both."""
    await _entry(repo)
    return {
        "dir": await _node(repo, "Directory", "directory/repo/services/svc"),
        "subdir": await _node(repo, "Directory", "directory/repo/services/svc/src"),
        "file": await _node(repo, "File", "file/repo/services/svc/Dockerfile"),
        "deep": await _node(repo, "File", "file/repo/services/svc/src/main.py"),
    }


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_service_directory_binds_to_the_directory_not_its_tree(
    graph_repo: Neo4jRepository,
) -> None:
    """The case that has no expressible pattern without this rule."""
    n = await _service_tree(graph_repo)

    outcome = await _link_to_entities(graph_repo, PID, ENTRY, ["services/svc"])

    assert await _bound(graph_repo) == {n["dir"]}
    assert outcome.linked == 1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_nested_directory_is_a_member_of_the_one_above_it(
    graph_repo: Neo4jRepository,
) -> None:
    """Directories nest, so the collapse has to survive containers containing containers.

    Without this, ``src`` would be kept as a container in its own right and the note would bind
    to two nodes for one place.
    """
    n = await _service_tree(graph_repo)

    await _link_to_entities(graph_repo, PID, ENTRY, ["services/svc"])

    bound = await _bound(graph_repo)
    assert n["subdir"] not in bound, "a directory inside a matched directory is a member"
    assert bound == {n["dir"]}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_sibling_directory_is_not_swallowed_by_a_prefix(
    graph_repo: Neo4jRepository,
) -> None:
    """``svc`` prefixes ``svc-v2`` as a STRING. They are peers — the ``+ '/'`` is what says so.

    The module half of this rule has the same guard against 84 real prefix pairs in this graph;
    stated separately here because the separator differs and a copy-paste would not notice.
    """
    await _entry(graph_repo)
    a = await _node(graph_repo, "Directory", "directory/repo/services/svc")
    b = await _node(graph_repo, "Directory", "directory/repo/services/svc-v2")

    await _link_to_entities(graph_repo, PID, ENTRY, ["services/svc"])

    assert await _bound(graph_repo) == {a, b}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_files_are_kept_when_no_directory_matched(
    graph_repo: Neo4jRepository,
) -> None:
    """``Dockerfile`` matches 26 files in 26 directories, none of which the pattern names.

    Nothing collapses, and the pattern stays as broad as it truly is — the guard, not this rule,
    is what decides whether that is acceptable.
    """
    n = await _service_tree(graph_repo)

    await _link_to_entities(graph_repo, PID, ENTRY, ["Dockerfile"])

    assert await _bound(graph_repo) == {n["file"]}
