"""A chain of directories that each hold one directory is one row of the Code tree (ADR-161, amendment).

WHAT IT DOES NOT DO, first. Only plain directories fold: a repository keeps its own row, a root is
never folded into its child, and a directory whose one child is a file, a repository or a logical
node stays as it is. The fold is the server's, so a page of a level still counts the parent's
children — a folded row stands where its FIRST directory stands.

Why: Keycloak's Java sources sit thirteen levels down (`services/src/main/java/org/keycloak/…`), and
in a 320-pixel panel a name kept five to ten characters after the indentation (measured 2026-09-24).
An IDE shows `src/main/java` as one row; the tree now does the same, and the path read opens the
same rows the level read draws.

The fixture is a separate project, so the level-read fixture of the neighbouring module keeps its
answers.
"""

from __future__ import annotations

from graph_service.domain import tree
from graph_service.repository import Neo4jRepository

from tests.integration.test_every_query_rpc_site_plans_past_the_guard_neo4j import (  # noqa: PLC2701
    graph_repo,  # noqa: F401 — the fixture, imported so this module can request it
)

_P = "proj-fold"
ROOT = f"{_P}::directory/."
KC = f"{_P}::directory/kc"
SERVICES = f"{_P}::directory/kc/services"
SRC = f"{_P}::directory/kc/services/src"
MAIN = f"{_P}::directory/kc/services/src/main"
JAVA = f"{_P}::directory/kc/services/src/main/java"
X_JAVA = f"{_P}::file/kc/services/src/main/java/X.java"
Y_JAVA = f"{_P}::file/kc/services/src/main/java/Y.java"
DOCS = f"{_P}::directory/kc/docs"
README = f"{_P}::file/kc/docs/README.md"
SINGLE = f"{_P}::directory/kc/single"
NESTED_REPO = f"{_P}::directory/kc/single/nested"
NESTED_FILE = f"{_P}::file/kc/single/nested/a.py"
LONELY = f"{_P}::directory/lonely"
LONELY_SRC = f"{_P}::directory/lonely/src"
LONELY_FILE = f"{_P}::file/lonely/src/b.py"


async def _seed(repo: Neo4jRepository) -> None:
    async def node(label: str, fqn: str, name: str, **extra: object) -> None:
        await repo.upsert_node(label, fqn, {"project_id": _P, "name": name, **extra})

    await node("Directory", ROOT, ".")
    await node("Directory", KC, "kc", is_repository=True)
    await node("Directory", LONELY, "lonely", is_repository=True)
    for fqn, name in ((SERVICES, "services"), (SRC, "src"), (MAIN, "main"), (JAVA, "java"),
                      (DOCS, "docs"), (SINGLE, "single"), (LONELY_SRC, "src")):
        await node("Directory", fqn, name)
    await node("Directory", NESTED_REPO, "nested", is_repository=True)
    for fqn, name in ((X_JAVA, "X.java"), (Y_JAVA, "Y.java"), (README, "README.md"),
                      (NESTED_FILE, "a.py"), (LONELY_FILE, "b.py")):
        await node("File", fqn, name)
    for parent, child in ((ROOT, KC), (ROOT, LONELY), (KC, SERVICES), (SERVICES, SRC), (SRC, MAIN),
                          (MAIN, JAVA), (JAVA, X_JAVA), (JAVA, Y_JAVA), (KC, DOCS), (DOCS, README),
                          (KC, SINGLE), (SINGLE, NESTED_REPO), (NESTED_REPO, NESTED_FILE),
                          (LONELY, LONELY_SRC), (LONELY_SRC, LONELY_FILE)):
        await repo.create_edge(parent, child, "CONTAINS")


def _rows(level: dict) -> list[tuple[str, str, list[str], int]]:
    return [(n["fqn"], n["name"], [f["name"] for f in n["folded"]], n["child_count"]) for n in level["nodes"]]


async def test_a_chain_of_single_directories_is_one_row(
    graph_repo: Neo4jRepository,  # noqa: F811 — the imported fixture, requested by name
) -> None:
    await _seed(graph_repo)

    level = await tree.get_tree_level(graph_repo, _P, parent_fqn=KC)

    assert _rows(level) == [
        (DOCS, "docs", [], 1),
        (JAVA, "java", ["services", "src", "main"], 2),
        (SINGLE, "single", [], 1),
    ], "the chain stands where `services` stands; a directory over a file or a repository keeps its row"
    assert [f["fqn"] for f in level["nodes"][1]["folded"]] == [SERVICES, SRC, MAIN]
    assert level["total"] == 3


async def test_the_folded_row_opens_onto_its_last_directory(
    graph_repo: Neo4jRepository,  # noqa: F811
) -> None:
    await _seed(graph_repo)

    level = await tree.get_tree_level(graph_repo, _P, parent_fqn=JAVA)

    assert _rows(level) == [(X_JAVA, "X.java", [], 0), (Y_JAVA, "Y.java", [], 0)]


async def test_repositories_and_roots_keep_their_rows(
    graph_repo: Neo4jRepository,  # noqa: F811
) -> None:
    """`lonely` holds one directory, and a repository is a unit of its own, so it does not fold."""
    await _seed(graph_repo)

    roots = await tree.get_tree_level(graph_repo, _P)
    top = await tree.get_tree_level(graph_repo, _P, parent_fqn=ROOT)

    assert _rows(roots) == [(ROOT, "/", [], 2)]
    assert _rows(top) == [(KC, "kc", [], 3), (LONELY, "lonely", [], 1)]


async def test_the_path_opens_the_rows_the_level_draws(
    graph_repo: Neo4jRepository,  # noqa: F811
) -> None:
    await _seed(graph_repo)

    path = await tree.get_tree_path(graph_repo, _P, X_JAVA)

    assert path["steps"] == [
        {"parent_fqn": "", "fqn": ROOT, "index": 0},
        {"parent_fqn": ROOT, "fqn": KC, "index": 0},
        {"parent_fqn": KC, "fqn": JAVA, "index": 1},
        {"parent_fqn": JAVA, "fqn": X_JAVA, "index": 0},
    ]


async def test_a_directory_inside_a_chain_is_reached_through_its_row(
    graph_repo: Neo4jRepository,  # noqa: F811
) -> None:
    """The path to `src` ends on the row `src` is folded into, not on a row that is never drawn."""
    await _seed(graph_repo)

    for target in (SERVICES, SRC, MAIN, JAVA):
        path = await tree.get_tree_path(graph_repo, _P, target)

        assert path["fqn"] == target
        assert path["steps"][-1] == {"parent_fqn": KC, "fqn": JAVA, "index": 1}, target
        assert len(path["steps"]) == 3, target


async def test_a_path_through_a_repository_keeps_the_repository_s_row(
    graph_repo: Neo4jRepository,  # noqa: F811
) -> None:
    """`lonely` holds only `src`, and the path still opens `lonely` itself: a repository never folds."""
    await _seed(graph_repo)

    path = await tree.get_tree_path(graph_repo, _P, LONELY_FILE)

    assert path["steps"] == [
        {"parent_fqn": "", "fqn": ROOT, "index": 0},
        {"parent_fqn": ROOT, "fqn": LONELY, "index": 1},
        {"parent_fqn": LONELY, "fqn": LONELY_SRC, "index": 0},
        {"parent_fqn": LONELY_SRC, "fqn": LONELY_FILE, "index": 0},
    ]
