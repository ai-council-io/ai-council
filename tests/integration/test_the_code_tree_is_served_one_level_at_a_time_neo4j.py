"""The Code screen's tree is read one level at a time, in the order the server decides (ADR-161).

WHAT THIS DOES NOT DO, first. It checks the answers on a store the product's own writer filled
(`upsert_node` / `create_edge`), so it says nothing about a graph some other writer shaped. And it
asks the level and path reads directly; that the gateway and the browser keep what they return is
held by `tests/unit/api_gateway/test_the_code_tree_survives_the_gateway.py` and the UI tests.

Why these reads exist: the whole tree used to leave graph-service as one nested document, and
Keycloak's was 20 639 703 bytes, built and sent so that the browser could draw the few dozen rows a
first render shows (measured 2026-09-23, `knowledge/note/873fe9d4fcd24ecf831cb6abc4491496`, item 7).

The fixture is built so that every rule has a case where the wrong version answers differently:
a directory whose name sorts AFTER a file's (containers first), an upper-case name that code-point
order would put first (case-insensitive), a class with more methods than a page (paging), a class
that a logical package also CONTAINS from a SHORTER route (the allowlist), two edges between one
pair (one child), a class no file defines (a second root), a table no tree edge reaches (outside
the tree), and a neighbour project with the same shape (no leak across `project_id`).
"""

from __future__ import annotations

import pytest
from graph_service.domain import tree
from graph_service.repository import Neo4jRepository

from tests.integration.test_every_query_rpc_site_plans_past_the_guard_neo4j import (  # noqa: PLC2701
    graph_repo,  # noqa: F401 — the fixture, imported so this module can request it
)

_P = "proj-tree"
_Q = "proj-neighbour"

ROOT = f"{_P}::directory/."
REPO = f"{_P}::directory/repo"
SRC = f"{_P}::directory/repo/src"
B_DIR = f"{_P}::directory/repo/src/b_dir"
X_PY = f"{_P}::file/repo/src/b_dir/x.py"
APP = f"{_P}::file/repo/src/app.py"
ZETA = f"{_P}::file/repo/src/Zeta.py"
README = f"{_P}::file/repo/README.md"
SERVICE = f"{_P}::python_class/src.app.Service"
MAIN = f"{_P}::python_function/src.app.main"
METHODS = [f"{_P}::python_function/src.app.Service.m{i}" for i in range(7)]
PACKAGE = f"{_P}::python_package/src"
LEGACY = f"{_P}::python_class/orphan.Legacy"
LEGACY_RUN = f"{_P}::python_function/orphan.Legacy.run"
TABLE = f"{_P}::table/users"
CONTEXT = f"{_P}::bounded_context/core"


async def _node(repo: Neo4jRepository, label: str, fqn: str, name: str, pid: str = _P, **extra: object) -> None:
    await repo.upsert_node(label, fqn, {"project_id": pid, "name": name, **extra})


async def _seed(repo: Neo4jRepository) -> None:
    await _node(repo, "Directory", ROOT, ".")
    await _node(repo, "Directory", REPO, "repo", is_repository=True)
    await _node(repo, "Directory", SRC, "src")
    await _node(repo, "Directory", B_DIR, "b_dir")
    for fqn, name in ((X_PY, "x.py"), (APP, "app.py"), (ZETA, "Zeta.py"), (README, "README.md")):
        await _node(repo, "File", fqn, name)
    await _node(repo, "Class", SERVICE, "Service")
    await _node(repo, "Function", MAIN, "main")
    for i, fqn in enumerate(METHODS):
        await _node(repo, "Function", fqn, f"m{i}")
    await _node(repo, "PythonPackage", PACKAGE, "src")
    await _node(repo, "Class", LEGACY, "Legacy")
    await _node(repo, "Function", LEGACY_RUN, "run")
    await _node(repo, "Table", TABLE, "users")
    await _node(repo, "BoundedContext", CONTEXT, "core")

    for parent, child in ((ROOT, REPO), (REPO, SRC), (REPO, README), (SRC, B_DIR), (B_DIR, X_PY),
                          (SRC, APP), (SRC, ZETA)):
        await repo.create_edge(parent, child, "CONTAINS")
    await repo.create_edge(APP, SERVICE, "DEFINES")
    # A second edge between the same pair: the class is still one child, counted once.
    await repo.create_edge(APP, SERVICE, "CONTAINS")
    await repo.create_edge(APP, MAIN, "DEFINES")
    for fqn in METHODS:
        await repo.create_edge(SERVICE, fqn, "HAS_METHOD")
    # A logical parent of the same class: the tree must neither root at it nor walk through it.
    # It hangs under the repository, so walking through it would be the SHORTER way to the class.
    await repo.create_edge(PACKAGE, SERVICE, "CONTAINS")
    await repo.create_edge(REPO, PACKAGE, "CONTAINS")
    # A logical container with children and no parent: exactly the root the tree once leaked.
    await repo.create_edge(CONTEXT, PACKAGE, "CONTAINS")
    # A class no file defines: it has tree children and no tree parent, so it is a root of its own.
    await repo.create_edge(LEGACY, LEGACY_RUN, "HAS_METHOD")

    # The neighbour: same shape, other project. Nothing of it may appear in the answers for _P.
    await _node(repo, "Directory", f"{_Q}::directory/.", ".", pid=_Q)
    await _node(repo, "File", f"{_Q}::file/a.py", "a.py", pid=_Q)
    await repo.create_edge(f"{_Q}::directory/.", f"{_Q}::file/a.py", "CONTAINS")


def _rows(level: dict) -> list[tuple[str, str, str, int]]:
    return [(n["fqn"], n["name"], n["node_type"], n["child_count"]) for n in level["nodes"]]


async def test_the_roots_are_the_tree_parents_nothing_in_the_tree_contains(
    graph_repo: Neo4jRepository,  # noqa: F811 — the imported fixture, requested by name
) -> None:
    await _seed(graph_repo)

    level = await tree.get_tree_level(graph_repo, _P)

    assert _rows(level) == [
        (ROOT, "/", "Directory", 1),
        (LEGACY, "orphan.Legacy", "Class", 1),
    ], "the directory first, then the class no file defines; the bounded context is not a root"
    assert (level["parent_fqn"], level["total"], level["offset"], level["next_offset"]) == ("", 2, 0, None)


async def test_a_level_puts_containers_first_and_ignores_case(
    graph_repo: Neo4jRepository,  # noqa: F811
) -> None:
    await _seed(graph_repo)

    level = await tree.get_tree_level(graph_repo, _P, parent_fqn=SRC)

    assert _rows(level) == [
        (B_DIR, "b_dir", "Directory", 1),
        (APP, "app.py", "File", 2),
        (ZETA, "Zeta.py", "File", 0),
    ], "b_dir sorts after app.py by name but is a directory; Zeta.py sorts first by code point"
    assert (level["total"], level["next_offset"]) == (3, None)
    repo_level = await tree.get_tree_level(graph_repo, _P, parent_fqn=ROOT)
    assert _rows(repo_level) == [(REPO, "repo", "Repository", 3)], "a repository root keeps its type"
    # A child with a label the tree does not descend through is drawn as a leaf, never opened.
    assert _rows(await tree.get_tree_level(graph_repo, _P, parent_fqn=REPO)) == [
        (SRC, "src", "Directory", 3), (README, "README.md", "File", 0), (PACKAGE, "src", "PythonPackage", 0),
    ]


async def test_a_long_level_comes_in_pages_that_say_what_is_left(
    graph_repo: Neo4jRepository,  # noqa: F811
) -> None:
    await _seed(graph_repo)

    pages = []
    offset: int | None = 0
    while offset is not None:
        page = await tree.get_tree_level(graph_repo, _P, parent_fqn=SERVICE, offset=offset, limit=3)
        pages.append(([n["name"] for n in page["nodes"]], page["total"], page["offset"], page["next_offset"]))
        offset = page["next_offset"]

    assert pages == [
        (["m0", "m1", "m2"], 7, 0, 3),
        (["m3", "m4", "m5"], 7, 3, 6),
        (["m6"], 7, 6, None),
    ]


async def test_a_class_is_reached_through_its_file_not_through_its_package(
    graph_repo: Neo4jRepository,  # noqa: F811
) -> None:
    await _seed(graph_repo)

    level = await tree.get_tree_level(graph_repo, _P, parent_fqn=APP)

    assert _rows(level) == [(MAIN, "main", "Function", 0), (SERVICE, "Service", "Class", 7)]
    with pytest.raises(tree.TreeParentNotFoundError):
        await tree.get_tree_level(graph_repo, _P, parent_fqn=PACKAGE)


async def test_a_parent_the_tree_does_not_hold_is_refused_not_answered_empty(
    graph_repo: Neo4jRepository,  # noqa: F811
) -> None:
    await _seed(graph_repo)

    for missing in (f"{_P}::directory/gone", f"{_Q}::directory/."):
        with pytest.raises(tree.TreeParentNotFoundError):
            await tree.get_tree_level(graph_repo, _P, parent_fqn=missing)
    # Control: a real leaf is in the tree and answers an empty level — "no children" is a fact there.
    leaf = await tree.get_tree_level(graph_repo, _P, parent_fqn=ZETA)
    assert (leaf["nodes"], leaf["total"], leaf["next_offset"]) == ([], 0, None)


@pytest.mark.parametrize(("offset", "limit"), [(-1, 10), (0, 0), (0, tree.TREE_PAGE_MAX + 1)])
async def test_a_page_outside_the_bounds_is_refused(
    graph_repo: Neo4jRepository,  # noqa: F811
    offset: int,
    limit: int,
) -> None:
    await _seed(graph_repo)

    with pytest.raises(tree.TreePageRefusedError):
        await tree.get_tree_level(graph_repo, _P, parent_fqn=SRC, offset=offset, limit=limit)


async def test_the_path_names_each_level_and_where_the_next_step_stands_in_it(
    graph_repo: Neo4jRepository,  # noqa: F811
) -> None:
    await _seed(graph_repo)

    path = await tree.get_tree_path(graph_repo, _P, METHODS[5])

    assert [(s["parent_fqn"], s["fqn"], s["index"]) for s in path["steps"]] == [
        ("", ROOT, 0),
        (ROOT, REPO, 0),
        (REPO, SRC, 0),
        (SRC, APP, 1),
        (APP, SERVICE, 1),
        (SERVICE, METHODS[5], 5),
    ], "each index is the position the level read gives the next step, so a page that covers it shows it"
    for step in path["steps"]:
        level = await tree.get_tree_level(
            graph_repo, _P, parent_fqn=step["parent_fqn"], limit=step["index"] + 1,
        )
        assert level["nodes"][step["index"]]["fqn"] == step["fqn"]


async def test_the_path_of_something_outside_the_tree_is_empty(
    graph_repo: Neo4jRepository,  # noqa: F811
) -> None:
    await _seed(graph_repo)

    assert (await tree.get_tree_path(graph_repo, _P, TABLE))["steps"] == []
    assert (await tree.get_tree_path(graph_repo, _P, f"{_Q}::file/a.py"))["steps"] == []
    # Control: a root is in the tree, and its path is the one step that reveals it.
    legacy = await tree.get_tree_path(graph_repo, _P, LEGACY)
    assert [(s["parent_fqn"], s["fqn"], s["index"]) for s in legacy["steps"]] == [("", LEGACY, 1)]
