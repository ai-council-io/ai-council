"""A `Query` reply is decoded inside the error handling of the call that produced it (ADR-218).

Found 2026-10-24, moving the readers onto `query_rows`: decoding the reply can fail — a graph-service
older than the reply's document, a document that is not rows (`QueryRowsUnreadableError`) — where
iterating `reply.records` never could. Six readers caught a failed `query()` and turned it into a
declared degradation, then decoded the reply AFTER the `try`, so an unreadable reply escaped as an
exception: `SimilarityHandler.find` failed whole instead of reporting `pattern_enrichment` degraded,
and the review page's reads raised instead of answering "could not be read".

The population: every function under `services/*/src` that assigns `x = await <stub>.query(...)` inside
the body of a `try` with handlers and decodes `x` with `query_rows`. Each decode must sit in that
same body.

What it does not see: a reply passed to another function before it is decoded, a call wrapped in
`asyncio.wait_for` or a helper, and a reply decoded in a different function.
"""

from __future__ import annotations

import ast

from tests.unit.test_architecture.test_query_rpc_write_access import _ROOT  # noqa: PLC2701

_DECODERS = frozenset({"query_rows"})


def _query_results(statements: list[ast.stmt]) -> set[str]:
    """Names assigned from an awaited `.query(...)` anywhere in *statements*."""
    names: set[str] = set()
    for statement in statements:
        for node in ast.walk(statement):
            if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Await)):
                continue
            call = node.value.value
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "query":
                names |= {target.id for target in node.targets if isinstance(target, ast.Name)}
    return names


def _decoded_outside(source: str, path: str) -> tuple[list[str], int]:
    """Each decode outside its call's `try`, and how many decodes were judged."""
    found: list[str] = []
    judged = 0
    for function in ast.walk(ast.parse(source)):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        decodes = [
            (node, node.args[0].id) for node in ast.walk(function)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _DECODERS
            and node.args and isinstance(node.args[0], ast.Name)
        ]
        judged += len(decodes)
        for handled in (n for n in ast.walk(function) if isinstance(n, ast.Try) and n.handlers):
            produced = _query_results(handled.body)
            inside = {id(n) for statement in handled.body for n in ast.walk(statement)}
            found += [
                f"{path}:{decode.lineno} {function.name} decodes {name} (an id assigned "
                f"in the try at line {handled.lineno}) outside that try"
                for decode, name in decodes
                if name in produced and id(decode) not in inside
            ]
    return found, judged


def test_every_reply_is_decoded_where_its_call_can_fail() -> None:
    found: list[str] = []
    judged = 0
    for path in sorted((_ROOT / "services").glob("*/src/**/*.py")):
        source = path.read_text()
        if "query_rows(" not in source:
            continue
        outside, count = _decoded_outside(source, str(path.relative_to(_ROOT)))
        found += outside
        judged += count
    assert judged >= 30, f"only {judged} decodes were found — the walk is broken, not the code"
    assert not found, (
        "a reply that cannot be read escapes the handling written for a failed call:\n  "
        + "\n  ".join(found)
    )


_BROKEN = '''
async def read(graph, request):
    try:
        resp = await graph.query(request)
    except Exception:
        return None
    return [row for row in query_rows(resp)]
'''

_REPAIRED = '''
async def read(graph, request):
    try:
        rows = query_rows(await graph.query(request))
    except Exception:
        return None
    return rows
'''

_DECODED_IN_THE_TRY = '''
async def read(graph, request):
    try:
        resp = await graph.query(request)
        rows = query_rows(resp)
    except Exception:
        return None
    return rows
'''


def test_the_shape_that_failed_find_is_named() -> None:
    """Known answer: the shape `_enrich_with_patterns` had, and its two repairs."""
    found, judged = _decoded_outside(_BROKEN, "x.py")

    assert judged == 1
    assert found == ["x.py:7 read decodes resp (an id assigned in the try at line 3) outside that try"]
    assert _decoded_outside(_REPAIRED, "x.py") == ([], 0)
    assert _decoded_outside(_DECODED_IN_THE_TRY, "x.py") == ([], 1)


def test_a_reply_with_no_handling_around_its_call_is_not_judged() -> None:
    """A read that lets a failed call raise lets an unreadable reply raise too: the two agree."""
    source = "async def read(graph, request):\n    resp = await graph.query(request)\n    return query_rows(resp)\n"

    assert _decoded_outside(source, "x.py") == ([], 1)
