"""Every write that reaches an existing knowledge entry carries the writer's line and is judged by it (BR-1.1, 1.2).

graph-service can refuse an edit to an entry the writer cannot see (BR-1.2) only if it knows
which line the writer is on. Until BR-1.1 no write but the move carried it: `update`, `store`
by title, `delete`, `merge`, `supersede`, `restore`, `approve` all reached graph-service
from nowhere, which reads exactly like a writer on the default branch.

The population is DERIVED, never listed:

* **graph-service** — every knowledge write naming an existing entry, as `tests.knowledge_write_roads`
  derives it (shared with the audit-row gate, BR-1.6). Its request message must declare
  ``branch``, ``repo_id`` and ``task_id`` — the line a read already states — and, unless it
  finds its entry by title (BR-1.3) or is exempt, its handler must hand the request to
  ``writer_line.refuse_unseen_write`` (BR-1.2).
* **api-gateway** — every route of the knowledge router that calls such an RPC must fill both
  fields in the request it builds.
* **mcp-server** — every gateway-client method that writes under ``/projects/{id}/knowledge``
  must take the line as a required ``line`` argument and send it.

What it cannot see: a write handler placed in the READ module (held by
`test_the_read_module_writes_no_audit_row`, which sees only writes that audit), a request that
addresses an entry by a field name outside ``ADDRESS_FIELDS``, and whether a caller measured the
line it sends — that is the behaviour tests' job
(`tests/unit/test_mcp_server/test_a_write_goes_out_from_the_writer_s_measured_line.py`,
`tests/unit/api_gateway/routes/test_a_write_carries_the_writer_s_line_to_graph_service.py`).
"""

from __future__ import annotations

import ast
import importlib
import inspect
import re
import textwrap
from pathlib import Path

import pytest
from api_gateway.routes import knowledge as knowledge_routes
from mcp_server.gateway_client import AsyncHTTPClient

from tests.knowledge_write_roads import ADDRESS_FIELDS, READ_MODULE, handler_source, writes_by_an_existing_entry
from tests.knowledge_write_roads import field_types as _field_types

LINE_FIELDS = ("branch", "repo_id", "task_id")

#: Writes by an existing entry that carry no writer's line, each for a reason.
EXEMPT = {
    "move_knowledge": (
        "its anchors ARE the writer's line, measured from the caller's tree (ADR-116); the move "
        "is the repair for an entry misfiled on another branch, so it must reach one"
    ),
    "import_knowledge": (
        "an operator's bundle carries the branches of every entry it brings; nobody is writing "
        "from a line"
    ),
    "record_knowledge_provenance": (
        "the hook's follow-up to the session's own store or update — which carried the line — "
        "naming the files that write rests on; it changes no title, body or tag"
    ),
    "record_knowledge_tree": (
        "the hook's follow-up to the session's own write, stamping the tree it was written over; "
        "the reading it sends already holds that tree's branch and HEAD"
    ),
}


#: Writes that carry the line but are not judged by `refuse_unseen_write`, each for a reason —
#: and the reason is itself held: each of these hands its title search to `title_search` (BR-1.3).
NOT_JUDGED_BY_ADDRESS = {
    "create_knowledge": (
        "finds its entry by title, not by address: `writer_line.title_search` narrows that search "
        "to the writer's line, so a title on another branch makes a new entry instead of a refusal"
    ),
}


POPULATION = writes_by_an_existing_entry()


def test_the_population_is_not_empty_and_holds_the_known_roads() -> None:
    """A floor, from the inventory BR-0.1 took by hand: a derivation that lost them is blind."""
    known = {"update_knowledge", "create_knowledge", "delete_knowledge", "restore_knowledge",
             "merge_knowledge", "declare_supersession", "approve_knowledge", "move_knowledge"}
    assert known <= set(POPULATION), sorted(known - set(POPULATION))


def test_every_exemption_names_a_road_that_exists() -> None:
    """An exemption for a road the derivation no longer finds is a reason nobody can check."""
    assert set(EXEMPT) <= set(POPULATION), sorted(set(EXEMPT) - set(POPULATION))


@pytest.mark.parametrize("rpc", sorted(set(POPULATION) - set(EXEMPT)))
def test_the_request_declares_the_writer_s_line(rpc: str) -> None:
    fields = _field_types(POPULATION[rpc])
    missing = [f for f in LINE_FIELDS if f not in fields]
    assert not missing, (
        f"{POPULATION[rpc].__name__} (the request of {rpc}) names an existing entry and declares "
        f"no {', '.join(missing)}: graph-service cannot tell which line the writer is on"
    )
    assert all(fields[f] is str or fields[f] == "str" for f in LINE_FIELDS)


def test_the_read_module_writes_no_audit_row() -> None:
    """The derivation trusts the read/write split of the modules; a write that audits would break it."""
    source = Path(inspect.getsourcefile(importlib.import_module(READ_MODULE)) or "").read_text()
    assert "_audit.emit(" not in source


def _route_requests() -> list[tuple[str, str, ast.Call, ast.AsyncFunctionDef]]:
    """(route function, RPC, the request it builds, the route) for every graph call a knowledge route makes."""
    tree = ast.parse(Path(inspect.getsourcefile(knowledge_routes) or "").read_text())
    found: list[tuple[str, str, ast.Call, ast.AsyncFunctionDef]] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.AsyncFunctionDef) or not _router_decorator(fn):
            continue
        for call in ast.walk(fn):
            if (
                isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and isinstance(call.func.value, ast.Attribute) and call.func.value.attr == "graph"
                and call.args and isinstance(call.args[0], ast.Call)
            ):
                found.append((fn.name, call.func.attr, call.args[0], fn))
    return found


def _router_decorator(fn: ast.AsyncFunctionDef) -> ast.Call | None:
    for decorator in fn.decorator_list:
        if (
            isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute)
            and isinstance(decorator.func.value, ast.Name) and decorator.func.value.id == "router"
        ):
            return decorator
    return None


def _name(value: object) -> str:
    return value if isinstance(value, str) else ""


ROUTE_REQUESTS = [r for r in _route_requests() if r[1] in POPULATION and r[1] not in EXEMPT]


def test_the_gateway_routes_of_the_population_are_found() -> None:
    reached = {rpc for _route, rpc, _req, _fn in ROUTE_REQUESTS}
    assert {"update_knowledge", "create_knowledge", "delete_knowledge", "merge_knowledge"} <= reached


@pytest.mark.parametrize(("route", "rpc", "request_call", "fn"), ROUTE_REQUESTS, ids=_name)
def test_the_route_fills_the_writer_s_line(
    route: str, rpc: str, request_call: ast.Call, fn: ast.AsyncFunctionDef,
) -> None:
    """Both fields by name, or spread from `writer_fields(request)` — which the route must declare."""
    keywords = {k.arg for k in request_call.keywords}
    spread = any(
        k.arg is None and isinstance(k.value, ast.Call) and isinstance(k.value.func, ast.Name)
        and k.value.func.id == "writer_fields"
        for k in request_call.keywords
    )
    missing = [f for f in LINE_FIELDS if f not in keywords]
    assert spread or not missing, f"route {route} calls {rpc} without {', '.join(missing)} in its request"
    if spread:
        decorator = _router_decorator(fn)
        declared = {
            name.id for kw in (decorator.keywords if decorator else []) if kw.arg == "dependencies"
            for name in ast.walk(kw.value) if isinstance(name, ast.Name)
        }
        assert "_writer" in declared, f"route {route} spreads writer_fields but never declares `_writer`"


_UNDER_KNOWLEDGE = re.compile(r"\{project_id\}/knowledge\b")


def _client_writes() -> list[tuple[str, inspect.Signature, str]]:
    """(method, signature, source) for every gateway-client method that writes under /knowledge."""
    found: list[tuple[str, inspect.Signature, str]] = []
    for base in AsyncHTTPClient.__mro__:
        if not base.__module__.startswith("mcp_server"):
            continue
        for name, method in vars(base).items():
            if not inspect.iscoroutinefunction(method):
                continue
            source = textwrap.dedent(inspect.getsource(method))
            for call in ast.walk(ast.parse(source)):
                if (
                    isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and call.func.attr == "_request" and len(call.args) >= 2
                    and isinstance(call.args[0], ast.Constant) and call.args[0].value != "GET"
                    and _UNDER_KNOWLEDGE.search(ast.unparse(call.args[1]))
                ):
                    found.append((name, inspect.signature(method), source))
    return found


CLIENT_WRITES = [w for w in _client_writes() if w[0] not in EXEMPT]


def test_the_client_writes_are_found() -> None:
    names = {name for name, _sig, _src in CLIENT_WRITES}
    assert {"update_knowledge", "create_knowledge", "delete_knowledge", "merge_knowledge"} <= names


@pytest.mark.parametrize(("method", "signature", "source"), CLIENT_WRITES, ids=_name)
def test_the_client_takes_the_line_and_sends_it(method: str, signature: inspect.Signature, source: str) -> None:
    line = signature.parameters.get("line")
    assert line is not None and line.kind is inspect.Parameter.KEYWORD_ONLY, (
        f"AsyncHTTPClient.{method} writes by an existing entry and takes no keyword-only `line`"
    )
    assert line.default is inspect.Parameter.empty, (
        f"AsyncHTTPClient.{method}: a default line lets a caller write from nowhere without noticing"
    )
    assert "line.params()" in source, f"AsyncHTTPClient.{method} takes the line and does not send it"


JUDGED = sorted(set(POPULATION) - set(EXEMPT) - set(NOT_JUDGED_BY_ADDRESS))


def test_every_not_judged_road_names_a_road_that_exists() -> None:
    assert set(NOT_JUDGED_BY_ADDRESS) <= set(POPULATION) - set(EXEMPT)


def _title_search_term(value: ast.expr) -> ast.expr:
    """The term the domain searches by: `TitleRoad(search=…)` carries it (HK-7.31), else it is the value."""
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == "TitleRoad":
        for kw in value.keywords:
            if kw.arg == "search":
                return kw.value
    return value


@pytest.mark.parametrize("rpc", sorted(NOT_JUDGED_BY_ADDRESS))
def test_a_search_by_title_is_narrowed_to_the_writer_s_line(rpc: str) -> None:
    """BR-1.3: the domain gets `upsert_by_title` only as `title_search` answers it for this request."""
    tree = ast.parse(handler_source(rpc))
    passed = [
        kw.value for c in ast.walk(tree)
        if isinstance(c, ast.Call) and not (isinstance(c.func, ast.Name) and c.func.id == "title_search")
        for kw in c.keywords if kw.arg == "upsert_by_title"
    ]
    assert passed, f"{rpc} hands the domain no upsert_by_title at all — the derivation is blind"
    for value in passed:
        term = _title_search_term(value)
        assert isinstance(term, ast.Call) and isinstance(term.func, ast.Name) and term.func.id == "title_search", (
            f"{rpc} passes upsert_by_title={ast.unparse(value)}: a search by title that skips "
            "`title_search` spans every branch, whatever the writer's line — and a `bool(...)` "
            "around it collapses the line the domain would search by"
        )
        assert ast.unparse(term.args[0]) in {"req", "request"}, f"{rpc} narrows by {ast.unparse(term.args[0])}"


@pytest.mark.parametrize("rpc", JUDGED)
def test_the_handler_judges_the_write_by_the_writer_s_line(rpc: str) -> None:
    """BR-1.2: the request goes to `refuse_unseen_write` with every fqn the request names, before the domain."""
    tree = ast.parse(handler_source(rpc))
    calls = [
        c for c in ast.walk(tree)
        if isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id == "refuse_unseen_write"
    ]
    assert len(calls) == 1, f"{rpc} never hands its request to refuse_unseen_write"
    sent = ast.unparse(calls[0].args[2])
    named = ADDRESS_FIELDS & set(_field_types(POPULATION[rpc]))
    missing = sorted(
        f for f in named if f != "upsert_by_title" and f"req.{f}" not in sent and f"request.{f}" not in sent
    )
    assert not missing, f"{rpc} judges {sent} and leaves out {missing}"
    first_await = next(
        n for n in ast.walk(tree)
        if isinstance(n, ast.Await) and isinstance(n.value, ast.Call)
    )
    assert first_await.value is calls[0], f"{rpc} awaits something else before judging the write"
