"""Every Cypher this tree sends through the generic `Query` RPC plans past the plan guard.

The guard (graph-service `_refuse_governed_reach`, AF-240) judges what the PLANNER resolves, so only a
planner can say whether a query passes it — no reading of the text can. And the population it
guards had never been put to one: the guard shipped on a one-time measurement ("of 11 live
label-less queries, exactly 2 planned as AllNodesScan, and both were migrated"). The per-file
reanalysis lookup was not among them, and production refused it on every edit a hook reported —
52 of 52 on 2026-09-14 — while every test stayed green, because nothing asked a planner.

## Where the population comes from

The ADR-087 walk (`test_query_rpc_write_access._call_sites`), so the two gates agree on which call
sites exist. Its text drops f-string interpolations — right for spotting a write clause, wrong for
planning — so each site's Cypher is resolved again here:

* a module-level constant is read off the IMPORTED module: the exact runtime string, anything
  rendered into it included (`governed_exclusion(...)`);
* a literal is used as written, and a local string assignment is followed to its value;
* an f-string is planned once per value its interpolations take at run time, produced from the
  registry `_VALUES` names for that module. A site interpolating anything not declared there
  fails BY NAME, so a new one is a decision someone makes rather than a gap production finds.

## Controls, both directions

* `_REFUSED_IN_PRODUCTION`, verbatim, must be refused — the proof that this planner, on this
  seeded store, produces the plan production did rather than a friendlier one;
* the two plans that passed the guard until 2026-09-14 must be refused;
* an ordinary code-label read must pass — a guard refusing everything would satisfy the rest.

## What this cannot see

A caller outside this tree, and Cypher assembled from values no registry names. Those meet the
runtime guard itself, which is the layer nothing can walk around.
"""

from __future__ import annotations

import ast
import importlib
import re
from collections.abc import AsyncGenerator, Callable
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import patch

import pytest_asyncio
from ai_council_shared.graph_labels import GOVERNED_LABELS
from graph_service.query_guard import _PLAN_VERDICTS, _refuse_governed_reach
from graph_service.repository import Neo4jRepository
from grpclib import GRPCError
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

from tests.unit.test_architecture.test_query_rpc_write_access import (  # noqa: PLC2701
    _ROOT,
    _call_sites,
)

PID = "11111111-1111-1111-1111-111111111111"

#: `_get_file_entity_fqns` as production sent it until 2026-09-14, byte for byte.
_REFUSED_IN_PRODUCTION = """
            MATCH (n {project_id: $pid})
            WHERE n.file_path = $path
               OR (n:File AND n.path = $path)
               OR (n:CodeModule AND n.path = $path)
            RETURN n.fqn AS fqn
        """

_EDGE_SWEEP = "services/analysis-worker/src/analysis_worker/edge_sweep.py"


def _storage_edge_specs() -> list[dict[str, str]]:
    """`rel` and `label_match` come in pairs, one per edge spec, composed the way
    `_sweep_layer_edges` composes them; the governed exclusion is the helper's own rendering, and
    the stamp is the shared property every layer store writes on its edges."""
    from ai_council_shared.graph_batch import LAYER_STORE_PROPERTY  # noqa: PLC0415
    from ai_council_shared.graph_labels import governed_exclusion  # noqa: PLC0415
    from analysis_worker.storage import LAYER_EDGE_SPECS  # noqa: PLC0415

    return [
        {"rel": rel, "label_match": " OR ".join(f"a:{label}" for label in sources),
         "governed_exclusion('a')": governed_exclusion("a"),
         "LAYER_STORE_PROPERTY": LAYER_STORE_PROPERTY}
        for specs in LAYER_EDGE_SPECS.values()
        for rel, sources in specs
    ]


#: The run-time values of each interpolated name set, by the module that interpolates it.
_VALUES: dict[tuple[str, frozenset[str]], Callable[[], list[dict[str, str]]]] = {
    (
        _EDGE_SWEEP,
        frozenset({"rel", "label_match", "governed_exclusion('a')", "LAYER_STORE_PROPERTY"}),
    ): _storage_edge_specs,
}


class _UnplannableError(Exception):
    """A site whose Cypher this file cannot reconstruct. Named in the failure, never skipped."""


def _module_of(path: Path) -> ModuleType:
    # services/<service>/src/<package>/.../<module>.py
    parts = path.relative_to(_ROOT).parts
    return importlib.import_module(".".join([*parts[3:-1], parts[-1].removesuffix(".py")]))


def _locate(tree: ast.Module, lineno: int) -> tuple[ast.Call, ast.AST | None]:
    """The `QueryRequest(...)` call on ``lineno`` and the innermost function around it."""
    call = next(
        (node for node in ast.walk(tree)
         if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
         and node.func.id == "QueryRequest" and node.lineno == lineno),
        None,
    )
    if call is None:
        raise _UnplannableError(f"no QueryRequest call on line {lineno}")
    scopes = [
        scope for scope in ast.walk(tree)
        if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(node is call for node in ast.walk(scope))
    ]
    return call, max(scopes, key=lambda scope: scope.lineno, default=None)


def _resolve(node: ast.expr, path: Path, module: ModuleType, scope: ast.AST | None) -> list[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.Name):
        assigned = [] if scope is None else [
            statement.value for statement in ast.walk(scope)
            if isinstance(statement, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == node.id for t in statement.targets)
        ]
        if assigned:
            return [text for value in assigned for text in _resolve(value, path, module, scope)]
        value = getattr(module, node.id, None)
        if isinstance(value, str):
            return [value]
        msg = f"`{node.id}` is neither a local string assignment nor a module-level string"
        raise _UnplannableError(msg)
    if isinstance(node, ast.JoinedStr):
        names = frozenset(
            ast.unparse(part.value) for part in node.values
            if isinstance(part, ast.FormattedValue)
        )
        producer = _VALUES.get((path.relative_to(_ROOT).as_posix(), names))
        if producer is None:
            msg = (
                f"interpolates {sorted(names)} — declare the values they take at run time in "
                "_VALUES, keyed by this module"
            )
            raise _UnplannableError(msg)
        return [
            "".join(
                part.value if isinstance(part, ast.Constant) and isinstance(part.value, str)
                else values[ast.unparse(part.value)]  # type: ignore[attr-defined]
                for part in node.values
            )
            for values in producer()
        ]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return [
            left + right
            for left in _resolve(node.left, path, module, scope)
            for right in _resolve(node.right, path, module, scope)
        ]
    msg = f"cannot read a `{type(node).__name__}` as Cypher"
    raise _UnplannableError(msg)


def _texts_of(path: Path, lineno: int) -> list[str]:
    tree = ast.parse(path.read_text())
    call, scope = _locate(tree, lineno)
    cypher = next((kw.value for kw in call.keywords if kw.arg == "cypher"), None)
    if cypher is None:
        raise _UnplannableError("no `cypher=` keyword")
    return _resolve(cypher, path, _module_of(path), scope)


async def _seed(repo: Neo4jRepository, labels: set[str]) -> None:
    """A store shaped like an install's rather than an empty one.

    On an empty store every operator costs nothing and the planner is free to pick an
    AllNodesScan where the live one picks a label or index scan — which would read here as a
    refusal production never sees. So: many nodes of a common label, a few of each label the
    population names, governed nodes carrying `:Entity` as the live ones do, the product's own
    per-label indexes, and fresh statistics.
    """
    await repo.query(
        "UNWIND range(0, 20000) AS i "
        "CREATE (:Entity:File {fqn: 'p' + toString(i % 7) + '::file/f' + toString(i), "
        "project_id: 'p' + toString(i % 7), path: 'f' + toString(i)})",
    )
    for label in sorted(labels | set(GOVERNED_LABELS)):
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", label):
            continue
        await repo.query(
            f"UNWIND range(0, 49) AS i CREATE (:Entity:{label} "
            "{fqn: $pid + '::x/' + toString(i), project_id: $pid, "
            "file_path: 'f' + toString(i), path: 'f' + toString(i)})",
            pid=PID,
        )
        await repo._ensure_label_index(label)  # noqa: SLF001 — what the write path creates
    await repo.query("CALL db.awaitIndexes(60000)")
    await repo.query("CALL db.prepareForReplanning()")


@pytest_asyncio.fixture
async def graph_repo(
    neo4j_container: Neo4jContainer,
) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        await repo._ensure_indexes()  # noqa: SLF001 — the product's own index set, not a copy
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _verdict(repo: Neo4jRepository, cypher: str) -> str:
    """The guard's refusal, or "" when it lets the query through. Never a cached answer."""
    _PLAN_VERDICTS.clear()
    try:
        await _refuse_governed_reach(repo, cypher, {})
    except GRPCError as exc:
        return str(exc.message)
    return ""


def _plan_lines(plan: dict[str, Any], depth: int = 0) -> list[str]:
    """The plan as the guard read it — operator and details, indented.

    A refusal that names only the verdict sends its reader off to re-measure the plan by hand,
    and the plan is the whole reason the answer differs between two stores. So the failure
    carries it.
    """
    details = str((plan.get("args") or {}).get("Details", ""))
    lines = [f"{'  ' * depth}{plan.get('operatorType')} :: {' '.join(details.split())[:160]}"]
    for child in plan.get("children") or []:
        lines.extend(_plan_lines(child, depth + 1))
    return lines


async def _refusal_with_plan(repo: Neo4jRepository, cypher: str) -> str:
    """A refusal plus the plan it was read from, or "" when the query passes."""
    verdict = await _verdict(repo, cypher)
    if not verdict:
        return ""
    try:
        plan = "\n        ".join(_plan_lines(await repo.explain(cypher, {})))
    except Exception as exc:  # noqa: BLE001 — a probe reports its own failure
        plan = f"(the plan could not be re-read: {type(exc).__name__}: {exc})"
    return f"{verdict}\n        {plan}"


def _population() -> tuple[dict[str, list[str]], list[str]]:
    texts: dict[str, list[str]] = {}
    unplannable: list[str] = []
    for site in _call_sites():
        try:
            texts[repr(site)] = _texts_of(site.path, site.lineno)
        except _UnplannableError as exc:
            unplannable.append(f"{site!r}: {exc}")
    return texts, unplannable


async def test_the_controls_come_out_as_production_measured_them(
    graph_repo: Neo4jRepository,
) -> None:
    texts, _ = _population()
    labels = {label for group in texts.values() for text in group
              for label in re.findall(r":([A-Z]\w*)", text)}
    await _seed(graph_repo, labels | {"Class", "File", "CodeModule"})

    refused = await _verdict(graph_repo, _REFUSED_IN_PRODUCTION)
    assert "AllNodesScan" in refused, (
        "the query production refused passes this planner — this store does not reproduce the "
        f"plan the live one gave, so nothing below can be trusted: {refused!r}"
    )
    disjunction = await _verdict(graph_repo, "MATCH (n:Class|KnowledgeEntry) RETURN n.content")
    assert "KnowledgeEntry" in disjunction, disjunction
    entity_seek = await _verdict(graph_repo, "MATCH (n:Entity {fqn: $fqn}) RETURN n.content")
    assert ":Entity" in entity_seek, entity_seek
    assert await _verdict(graph_repo, "MATCH (n:Class {project_id: $pid}) RETURN n.fqn") == ""


async def test_every_query_rpc_site_plans_past_the_guard(graph_repo: Neo4jRepository) -> None:
    texts, unplannable = _population()
    labels = {label for group in texts.values() for text in group
              for label in re.findall(r":([A-Z]\w*)", text)}
    await _seed(graph_repo, labels)

    refusals: list[str] = []
    planned = 0
    for site, group in sorted(texts.items()):
        for text in group:
            planned += 1
            verdict = await _refusal_with_plan(graph_repo, text)
            if verdict:
                refusals.append(f"{site}\n    {' '.join(text.split())[:240]}\n    -> {verdict}")

    assert not unplannable, "sites whose Cypher could not be reconstructed:\n" + "\n".join(
        unplannable,
    )
    # A walk that finds nothing passes every assertion below. The floor sits under the site
    # count measured when this file was written (45 sites) with room for the surface to shrink.
    assert planned >= 40, f"only {planned} plans were asked for — the walk is broken, not the code"
    assert not refusals, "the plan guard refuses these call sites:\n\n" + "\n\n".join(refusals)
