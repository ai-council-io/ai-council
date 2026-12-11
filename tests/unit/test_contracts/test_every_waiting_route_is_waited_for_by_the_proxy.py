"""Every gateway route that WAITS on a budget is waited for by nginx longer than the gateway waits.

What this does NOT see, first:

* a route that waits on several budgeted calls IN SEQUENCE (the multi-repository push) is
  held against ONE call's deadline — necessary, not sufficient: its real wait grows with the
  number of repositories and no constant sits above it;
* a route that waits WITHOUT `deadline_for_budget` — on the stub's generic default, or on a
  budget spelled as a literal — is not in the population at all;
* the proxy config is read in the CHECKOUT, not inside the running `ui` container: an image
  built before an edit serves the old file while this stays green;
* a budget reached through a function of ANOTHER module than the route's is not followed.

## The property

A gateway route that passes `timeout=deadline_for_budget(budget)` to a gRPC call holds the
request open for up to that deadline, and the answer it composes names the real cause. nginx
sits in front of it with `proxy_read_timeout 60s` for all of `/api/`, and answers 504 —
rewritten to "API gateway is starting up, please retry in a few seconds" — the moment it gives
up. So every layer must outlive the one inside it, or the outer one answers first with words
that point at a cold start that is not happening.

Measured 2026-09-23 on the local stand: `POST .../branches/sync` waits 60 s for the branch
pass, and the generic 60 s raced it. The page following a running pass got the "starting up"
sentence while the pass went on and finished at 2 min 40 s. The one test that held this
relation named one route (`test_the_base_check_is_waited_for_above_its_deadline.py`); eight
other waiting routes had nothing, and one of them was losing the race.

## How the population is found

From the gateway itself: every `APIRoute` of `create_app()` (walked the way
`response_fidelity._api_routes` walks it — FastAPI 0.141 nests included routers), every
`deadline_for_budget(<expr>)` in its endpoint or in a function of the same module the
endpoint calls by name, the expression evaluated in that module. The proxy side is the
location nginx actually picks for the route's path: the first nested regex `location` inside
`location ^~ /api/` that matches it, else `/api/`'s own timeout.
"""

from __future__ import annotations

import ast
import inspect
import re
import textwrap
from collections.abc import Callable, Iterator
from pathlib import Path
from types import FunctionType, ModuleType
from typing import Any

from ai_council_shared.grpc_client import deadline_for_budget

_CONF = Path(__file__).resolve().parents[3] / "ui" / "nginx-server-common.conf"

_API_BLOCK = re.compile(r"^\s*location\s+\^~\s+/api/\s*\{", re.MULTILINE)
_NESTED = re.compile(r"^\s*location\s+~\s+(\S+)\s*\{", re.MULTILINE)
_READ_TIMEOUT = re.compile(r"^\s*proxy_read_timeout\s+(\d+)s;", re.MULTILINE)
_PARAM = re.compile(r"\{([^}:]+)(:path)?\}")


def _block(text: str, start: int) -> tuple[str, int]:
    """The body of the `{ ... }` opening at or after *start*, and where it ends."""
    depth = 0
    opened = text.index("{", start)
    for index in range(opened, len(text)):
        if text[index] == "{":
            depth += 1
        elif text[index] == "}":
            depth -= 1
            if depth == 0:
                return text[opened + 1:index], index
    msg = "unbalanced braces in the proxy config"
    raise AssertionError(msg)


def _without_nested_blocks(body: str) -> str:
    """The directives of a block that are its OWN, nested `location` bodies removed."""
    out, cursor = [], 0
    for match in _NESTED.finditer(body):
        if match.start() < cursor:
            continue
        out.append(body[cursor:match.start()])
        _, end = _block(body, match.start())
        cursor = end + 1
    out.append(body[cursor:])
    return "".join(out)


def _proxy_read_timeout(path: str) -> float:
    """What nginx gives *path*: the first nested regex location matching it, else `/api/`."""
    text = _CONF.read_text(encoding="utf-8")
    api = _API_BLOCK.search(text)
    assert api is not None, "the proxy config has no `location ^~ /api/` block"
    body, _ = _block(text, api.start())
    own = _READ_TIMEOUT.findall(_without_nested_blocks(body))
    assert own, "`location ^~ /api/` sets no proxy_read_timeout of its own"
    for match in _NESTED.finditer(body):
        if re.search(match.group(1), path):
            nested, _ = _block(body, match.start())
            timeouts = _READ_TIMEOUT.findall(_without_nested_blocks(nested))
            # A nested location without its own timeout inherits the enclosing one.
            return float(timeouts[0] if timeouts else own[0])
    return float(own[0])


def _concrete(template: str) -> str:
    """A path the route serves, in the shape a caller sends it."""
    return _PARAM.sub(lambda m: "seg/ment" if m.group(2) else f"x-{m.group(1)}", template)


def _api_routes() -> list[Any]:
    from api_gateway.main import create_app
    from api_gateway.response_fidelity import _api_routes as walk

    return list(walk(create_app()))


def _budget_calls(function: Callable[..., Any], module: ModuleType) -> Iterator[ast.expr]:
    """Every `deadline_for_budget(<expr>)` in *function* or in same-module functions it calls."""
    seen: set[str] = set()
    todo: list[Callable[..., Any]] = [function]
    while todo:
        current = inspect.unwrap(todo.pop())
        if current.__name__ in seen:
            continue
        seen.add(current.__name__)
        tree = ast.parse(textwrap.dedent(inspect.getsource(current)))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.id if isinstance(node.func, ast.Name) else None
            if name == "deadline_for_budget" and node.args:
                yield node.args[0]
            elif name is not None:
                callee = getattr(module, name, None)
                if isinstance(callee, FunctionType) and callee.__module__ == module.__name__:
                    todo.append(callee)


def _waiting_routes() -> list[tuple[str, str, float]]:
    """(method + template, concrete path, the gateway's own deadline) for every waiting route."""
    found = []
    for route in _api_routes():
        endpoint = inspect.unwrap(route.endpoint)
        module = inspect.getmodule(endpoint)
        assert module is not None
        deadlines = []
        for expression in _budget_calls(endpoint, module):
            source = ast.unparse(expression)
            try:
                budget = eval(source, vars(module))  # noqa: S307 — the gateway's own source
            except Exception as exc:  # noqa: BLE001 — named below, never skipped
                msg = (
                    f"{route.path}: cannot evaluate the budget `{source}` in {module.__name__} "
                    f"({exc!r}) — make it a module-level constant or a call, so its deadline "
                    f"can be held against the proxy"
                )
                raise AssertionError(msg) from exc
            deadline = deadline_for_budget(budget)
            assert deadline is not None
            deadlines.append(deadline)
        if deadlines:
            label = f"{'/'.join(sorted(route.methods))} {route.path}"
            found.append((label, _concrete(route.path), max(deadlines)))
    return found


def test_the_population_is_found() -> None:
    """A walk that finds nothing makes the property below vacuous.

    The floor is two routes this file NAMES, not a count: the base check (the route the older
    gate held) and the branch pass (the one that lost the race). Losing either means the walk
    or the evaluation broke, not that the gateway changed.
    """
    labels = [label for label, _, _ in _waiting_routes()]
    assert any(label.endswith("/repos/{repo_id}/review-bases") for label in labels), labels
    assert any(label.endswith("/{project_id}/branches/sync") for label in labels), labels


def test_every_waiting_route_is_waited_for_longer_than_the_gateway_waits() -> None:
    short = [
        f"{label}: nginx gives it {_proxy_read_timeout(path):.0f} s, the gateway may take "
        f"{deadline:.0f} s"
        for label, path, deadline in _waiting_routes()
        if _proxy_read_timeout(path) <= deadline
    ]
    assert not short, (
        "these routes wait longer than the proxy in front of them does, so a healthy answer "
        "would reach a caller nginx has already answered for with 'API gateway is starting "
        "up'. Give each a scoped `location` inside `location ^~ /api/` in "
        "ui/nginx-server-common.conf with a proxy_read_timeout above its deadline:\n  "
        + "\n  ".join(short)
    )


#: A budget only a HELPER passes — the shape of `_push_multi_repo` beside `push_task`.
_HELPER_ONLY_BUDGET = 45.0


def _a_helper_that_waits() -> float | None:
    return deadline_for_budget(_HELPER_ONLY_BUDGET)


def _an_endpoint_that_calls_it() -> float | None:
    return _a_helper_that_waits()


def test_a_budget_passed_only_by_a_same_module_helper_is_found() -> None:
    """The traversal, checked where no gateway route depends on it today.

    Every waiting route also names its budget in its own body, so the population above
    would look the same without the traversal — and a later route whose only wait lives in
    a helper would drop out of it in silence.
    """
    import sys

    module = sys.modules[__name__]
    found = [ast.unparse(e) for e in _budget_calls(_an_endpoint_that_calls_it, module)]
    assert found == ["_HELPER_ONLY_BUDGET"]


def test_the_proxy_reading_picks_the_location_nginx_picks() -> None:
    """The instrument, checked on answers known in advance.

    The review-bases route has a scoped location (600 s); a plain read such as the branch
    listing has none and gets `/api/`'s 60 s. An instrument that returned one number for every
    path would pass the property above for the wrong reason.
    """
    assert _proxy_read_timeout("/api/v1/projects/p/repos/r/review-bases") == 600
    assert _proxy_read_timeout("/api/v1/projects/p/branches") == 60
