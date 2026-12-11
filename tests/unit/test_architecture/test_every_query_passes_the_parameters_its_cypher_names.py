"""Every `$parameter` a Query RPC site's Cypher names is one the site passes.

Found 2026-10-24: 9442bc4e (branch scopes) changed `_detect_structural_change`'s parameters from
`{"pid": …}` to `{"pids": …}` and left its Cypher reading `$pid`. Neo4j refuses such a query
("Expected parameter(s): pid"), so every incremental analysis failed at the sixth step of
`compute_affected_scope` — unnoticed, because no incremental run reached the stand for weeks and the
plan gate (`test_every_query_rpc_site_plans_past_the_guard_neo4j.py`) EXPLAINs with no parameters.

The population is the ADR-087 walk's (`test_query_rpc_write_access`): every `QueryRequest(...)` under
`services/*/src` whose Cypher reads statically and whose `parameters=` is a dict literal with string keys.

What it does not see: a `$name` inside an f-string interpolation (the walk drops interpolated text, so it
misses a name rather than inventing one), and parameters passed as a variable or built with `**`.
"""

from __future__ import annotations

import ast
import re

from tests.unit.test_architecture.test_query_rpc_write_access import (  # noqa: PLC2701
    _ROOT,
    _resolve,
    _string_bindings,
    _strip_prose,
)

_PARAMETER = re.compile(r"\$([A-Za-z_]\w*)")


def _passed_keys(call: ast.Call) -> set[str] | None:
    """The keys of a `parameters=` dict literal, or None when they cannot be read off the call."""
    value = next((k.value for k in call.keywords if k.arg == "parameters"), None)
    if value is None:
        return set()
    if not isinstance(value, ast.Dict) or any(key is None for key in value.keys):
        return None
    keys = {key.value for key in value.keys if isinstance(key, ast.Constant) and isinstance(key.value, str)}
    return keys if len(keys) == len(value.keys) else None


def _unpassed(source: str, path: str) -> tuple[list[str], int]:
    """Each site naming a parameter it does not pass, and how many sites could be judged."""
    tree = ast.parse(source)
    module_consts = _string_bindings(tree)
    scopes = [tree, *[n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]]
    judged: dict[int, set[str]] = {}
    for scope in scopes:
        local = _string_bindings(scope)
        for call in ast.walk(scope):
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "QueryRequest"):
                continue
            cypher_node = next((k.value for k in call.keywords if k.arg == "cypher"), None)
            cypher = None if cypher_node is None else _resolve(cypher_node, module_consts, local)
            keys = _passed_keys(call)
            if cypher is None or keys is None:
                continue
            judged[call.lineno] = set(_PARAMETER.findall(_strip_prose(cypher))) - keys
    return [f"{path}:{line} names ${', $'.join(sorted(names))} and does not pass it"
            for line, names in sorted(judged.items()) if names], len(judged)


def test_every_query_rpc_site_passes_what_its_cypher_names() -> None:
    found: list[str] = []
    judged = 0
    for path in sorted((_ROOT / "services").glob("*/src/**/*.py")):
        source = path.read_text()
        if "QueryRequest(" not in source:
            continue
        unpassed, count = _unpassed(source, str(path.relative_to(_ROOT)))
        found += unpassed
        judged += count
    assert judged >= 25, f"only {judged} sites could be judged — the walk is broken, not the code"
    assert not found, "Neo4j refuses a query whose parameter is missing:\n  " + "\n  ".join(found)


def test_the_shape_that_broke_compute_affected_scope_is_named() -> None:
    """Known answer: the shape 9442bc4e left behind, and its repair."""
    broken = (
        'QueryRequest(cypher="MATCH (n:LayerMetadata {project_id: $pid}) RETURN n.meta AS meta", '
        'parameters={"pids": "[]"}, project_id=p)'
    )
    repaired = broken.replace('{"pids": "[]"}', '{"pid": p}')

    assert _unpassed(broken, "x.py") == (["x.py:1 names $pid and does not pass it"], 1)
    assert _unpassed(repaired, "x.py") == ([], 1)


def test_a_site_whose_parameters_cannot_be_read_is_not_judged() -> None:
    assert _unpassed('QueryRequest(cypher="RETURN $x", parameters=params, project_id=p)', "x.py") == ([], 0)

