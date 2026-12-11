"""A write to the branch graph drops the reachability sets it made stale (ADR-116).

The branch sets a reader draws knowledge from are cached, and until 2026-09-21 only the
sweep's servicer dropped them. A branch recorded by a WRITE — an entry stored or moved onto a
branch nobody has pushed, which ``anchor_entry(create_missing=True)`` records as unobserved —
left the cache alone. The reader on that branch had asked a moment earlier (the hooks ask on
every file), when the branch did not exist yet, and the cache went on serving that answer:
"no such branch", so the default view, so not the entry just written. For up to a TTL the
knowledge base hid what it had just been told — the one thing the cache's own design says it
must never do.

What these tests cannot see: a write of the branch graph that does not go through
:mod:`graph_service.domain.branches` at all. The derived check below catches Cypher elsewhere
that CREATES branch nodes or their edges; it does not catch a ``SET`` of a branch's status or a
``DELETE`` outside that module, because neither has a shape a pattern can tell from a read.
The effect on a real graph is pinned in
``tests/integration/test_moving_knowledge_between_branches.py::TestTheReaderOnTheTarget``.
"""
from __future__ import annotations

import ast
import contextlib
import re
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from graph_service.domain import branches, reachability_cache, visibility
from graph_service.domain.branches import _writing_branch_graph, branch_fqn, upsert_branch

PID = "11111111-1111-1111-1111-111111111111"
OTHER_PID = "99999999-9999-9999-9999-999999999999"
REPO = "22222222-2222-2222-2222-222222222222"
UNPUSHED = "PROJ-10831"

_GRAPH_SERVICE_SRC = Path(branches.__file__).resolve().parents[1]


class _BranchGraph:
    """Answers the reachability question from the branches it holds, and records upserts.

    Reachability here is deliberately trivial — a branch sees itself — because what is under
    test is not the traversal (that is proven on real Neo4j) but whether a cached answer
    outlives the write that made it wrong.
    """

    def __init__(self) -> None:
        self.branches: set[str] = set()
        self.reachability_queries = 0
        self.during_read: list[Any] = []

    @contextlib.asynccontextmanager
    async def write_transaction(self, *_labels: str) -> AsyncIterator[_BranchGraph]:
        yield self

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        if "branches:visible" in cypher:
            self.reachability_queries += 1
            fqn = branch_fqn(params["project_id"], params["repo_id"], params["name"])
            answer = [{"fqn": fqn}] if fqn in self.branches else []
            for act in self.during_read:
                act()
            return answer
        if "branches:upsert" in cypher:
            self.branches.update(str(row["fqn"]) for row in params["rows"])
            return [{"written": len(params["rows"])}]
        raise AssertionError(f"unexpected query: {cypher[:60]}")


@pytest.fixture(autouse=True)
def _clean_cache() -> None:
    reachability_cache.clear()


async def _warm(graph: _BranchGraph, project_id: str) -> reachability_cache.CacheKey:
    await visibility.visible_branches(
        graph, project_id=project_id, repo_id=REPO, branch=UNPUSHED,
    )
    key = (project_id, REPO, UNPUSHED, "")
    assert reachability_cache.get(key) is not None, "precondition: the answer was cached"
    return key


@pytest.mark.asyncio
async def test_a_branch_a_write_records_is_seen_by_the_reader_who_asked_before_it_existed(
) -> None:
    graph = _BranchGraph()
    before = await visibility.visible_branches(
        graph, project_id=PID, repo_id=REPO, branch=UNPUSHED,
    )
    assert before == [], "precondition: the branch is not in the graph yet"

    # What `anchor_entry(create_missing=True)` does for a branch nobody has pushed.
    await upsert_branch(
        graph, project_id=PID, repo_id=REPO, name=UNPUSHED, observed=False,
    )
    after = await visibility.visible_branches(
        graph, project_id=PID, repo_id=REPO, branch=UNPUSHED,
    )

    assert after == [branch_fqn(PID, REPO, UNPUSHED)]
    assert graph.reachability_queries == 2


@pytest.mark.asyncio
async def test_the_drop_comes_after_the_write_and_reaches_only_its_project() -> None:
    """Dropped before the commit, a read landing in between would cache the graph as it was —
    the defect again, arriving by a race. And one project's write says nothing about another's
    branches."""
    graph = _BranchGraph()
    mine = await _warm(graph, PID)
    theirs = await _warm(graph, OTHER_PID)

    async with _writing_branch_graph(graph, PID) as _tx:
        assert reachability_cache.get(mine) is not None, "dropped before the write was over"

    assert reachability_cache.get(mine) is None
    assert reachability_cache.get(theirs) is not None


@pytest.mark.asyncio
async def test_the_drop_happens_even_when_the_write_raised() -> None:
    """A commit that raised may still have committed; a spurious drop costs one traversal, a
    missed one a TTL of wrong answers."""
    graph = _BranchGraph()
    mine = await _warm(graph, PID)

    with pytest.raises(RuntimeError, match="lost the ack"):
        async with _writing_branch_graph(graph, PID) as _tx:
            raise RuntimeError("the commit lost the ack")

    assert reachability_cache.get(mine) is None


@pytest.mark.asyncio
async def test_a_read_that_a_write_overtook_keeps_nothing() -> None:
    """The traversal awaits Neo4j. A write that lands meanwhile drops the project's sets — and
    the answer read BEFORE it must not be stored after it, or the drop was for nothing."""
    graph = _BranchGraph()
    graph.during_read.append(lambda: reachability_cache.invalidate_project(PID))

    await visibility.visible_branches(graph, project_id=PID, repo_id=REPO, branch=UNPUSHED)

    assert reachability_cache.get((PID, REPO, UNPUSHED, "")) is None


@pytest.mark.asyncio
async def test_a_read_nothing_overtook_is_kept() -> None:
    """The control for the test above: without it, a cache that never keeps anything would
    pass it."""
    graph = _BranchGraph()
    graph.during_read.append(lambda: reachability_cache.invalidate_project(OTHER_PID))

    await visibility.visible_branches(graph, project_id=PID, repo_id=REPO, branch=UNPUSHED)

    assert reachability_cache.get((PID, REPO, UNPUSHED, "")) == ()


def _enclosing_functions(tree: ast.Module, attr: str) -> list[str]:
    """Name of the function around every call of ``<something>.<attr>(...)`` in ``tree``."""
    found: list[str] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        for node in ast.walk(fn):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == attr
            ):
                found.append(fn.name)
    return found


_TOUCHES_THE_BRANCH_GRAPH = re.compile(r":\s*Branch\b|\b(?:BRANCHED_FROM|MERGED_INTO)\b")


def _why_it_is_a_branch_graph_write(block: ast.AsyncWith, names: Mapping[str, Any]) -> list[str]:
    """Why a transaction a function opens itself writes the branch graph. What cannot be read counts as
    writing it: a block that hands ``tx`` on, or runs anything but a constant, says nothing about its graph."""
    reasons: list[str] = []
    for item in block.items:
        call = item.context_expr
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)):
            continue
        if call.func.attr != "write_transaction":
            continue
        labels = [names.get(a.id) if isinstance(a, ast.Name) else getattr(a, "value", None) for a in call.args]
        if not all(isinstance(label, str) for label in labels) or "Branch" in labels:
            reasons.append(f"names {[ast.unparse(a) for a in call.args]}")
        tx = item.optional_vars.id if isinstance(item.optional_vars, ast.Name) else ""
        used = [n for n in ast.walk(block) if isinstance(n, ast.Name) and n.id == tx and isinstance(n.ctx, ast.Load)]
        queries = [
            n for n in ast.walk(block)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "query"
            and isinstance(n.func.value, ast.Name) and n.func.value.id == tx
        ]
        if not tx or len(used) != len(queries):
            reasons.append("hands its transaction on")
        for query in queries:
            statement = query.args[0] if query.args else None
            text = names.get(statement.id) if isinstance(statement, ast.Name) else None
            if not isinstance(text, str):
                reasons.append(f"runs what is not a constant, line {query.lineno}")
            elif _TOUCHES_THE_BRANCH_GRAPH.search(text):
                reasons.append(f"runs {ast.unparse(statement)}" if statement else "runs nothing it names")
    return reasons


def _branch_graph_writes_around_the_helper(tree: ast.Module, names: Mapping[str, Any]) -> dict[str, list[str]]:
    around: dict[str, list[str]] = {}
    for fn in ast.walk(tree):
        if isinstance(fn, ast.AsyncFunctionDef | ast.FunctionDef) and fn.name != "_writing_branch_graph":
            for block in (n for n in ast.walk(fn) if isinstance(n, ast.AsyncWith)):
                reasons = _why_it_is_a_branch_graph_write(block, names)
                if reasons:
                    around.setdefault(fn.name, []).extend(reasons)
    return around


def test_no_write_of_the_branch_graph_goes_around_the_helper() -> None:
    """Derived from the module, not listed: a writer added next month that opens its own
    transaction on the branch graph fails here by name, instead of shipping the cache defect again.

    A transaction that writes no part of that graph has nothing to drop, and goes straight to the store
    (KR-29: an order kept aside for a line the graph does not have yet, `_order_judged`). That is judged by
    what its block runs, so an order that one day also touched a line would fail here."""
    tree = ast.parse(Path(branches.__file__).read_text(encoding="utf-8"))

    openers = set(_enclosing_functions(tree, "write_transaction"))

    assert "_writing_branch_graph" in openers, "no helper found — the derivation is looking at nothing"
    assert "_order_judged" in openers, "the known direct opener is gone: the exemption below reads nothing"
    assert _branch_graph_writes_around_the_helper(tree, vars(branches)) == {}


@pytest.mark.parametrize(("body", "named"), [
    ('async with store.write_transaction("Branch") as tx:\n        await tx.query(OTHER)\n', "names"),
    ('async with store.write_transaction("Other") as tx:\n        await tx.query(WRITES_A_LINE)\n', "WRITES_A_LINE"),
    ('async with store.write_transaction("Other") as tx:\n        await tx.query(WRITES_AN_EDGE)\n', "WRITES_AN_EDGE"),
    ('async with store.write_transaction("Other") as tx:\n        await helper(tx)\n', "hands its transaction on"),
    ('async with store.write_transaction("Other") as tx:\n        await tx.query(f"X {y}")\n', "not a constant"),
    ('async with store.write_transaction(label) as tx:\n        await tx.query(OTHER)\n', "names"),
])
def test_a_transaction_that_touches_the_branch_graph_is_named(body: str, named: str) -> None:
    """The known answers: the exemption above is worth nothing unless these stay red."""
    names = {
        "OTHER": "MERGE (d:Other {fqn: $fqn})",
        "WRITES_A_LINE": "MATCH (b:Branch {fqn: $fqn}) SET b.status = 'x'",
        "WRITES_AN_EDGE": "MATCH (a), (b) MERGE (a)-[:MERGED_INTO]->(b)",
    }
    tree = ast.parse(f"async def writer(store, helper, label, y):\n    {body}")

    around = _branch_graph_writes_around_the_helper(tree, names)

    assert named in " ".join(around["writer"])


def test_a_transaction_on_something_else_goes_straight_to_the_store() -> None:
    tree = ast.parse(
        "async def writer(store):\n"
        '    async with store.write_transaction("Other") as tx:\n'
        "        await tx.query(OTHER, fqn=1)\n",
    )
    assert _branch_graph_writes_around_the_helper(tree, {"OTHER": "MERGE (d:Other {fqn: $fqn})"}) == {}


_CREATES_BRANCH_GRAPH = re.compile(
    r"\b(?:MERGE|CREATE)\s*\(\s*\w*\s*:\s*Branch\b"
    r"|\b(?:MERGE|CREATE)\s*\([^()]*\)\s*-\s*\[\s*\w*\s*:\s*(?:BRANCHED_FROM|MERGED_INTO)\b",
)


def test_nothing_outside_the_branch_module_creates_branches_or_their_edges() -> None:
    """A writer outside :mod:`branches` would bypass the helper without opening a transaction
    there, so the check above could not see it. Blind spot, stated in the module docstring: a
    SET of a branch's status or a DELETE elsewhere has no shape this pattern can tell from a
    read."""
    writers: dict[str, list[str]] = {}
    for path in sorted(_GRAPH_SERVICE_SRC.rglob("*.py")):
        hits = _CREATES_BRANCH_GRAPH.findall(path.read_text(encoding="utf-8"))
        if hits:
            writers[str(path.relative_to(_GRAPH_SERVICE_SRC))] = hits

    assert "domain/branches.py" in writers, (
        "the pattern does not even find the branch module's own writes — it is looking at nothing"
    )
    assert set(writers) == {"domain/branches.py"}, (
        f"branch nodes or edges are created outside domain/branches.py: {sorted(writers)}"
    )
