"""A gRPC status no route branch decided must reach the caller through the ONE table.

The rule, in the words a reviewer can check
------------------------------------------
Inside every ``except GRPCError`` handler and every function that takes a ``GRPCError``,
look at the exits a status reaches when NO branch of the route recognised it — the
"tail". The tail may:

* call :func:`api_gateway.grpc_errors.grpc_error_to_http` /
  :func:`~api_gateway.grpc_errors.grpc_error_to_http_text` (the one table, with the
  route's declared ``overrides`` where a status means something route-specific);
* call a local translator that itself obeys this rule;
* re-raise (``raise`` / ``raise exc``) — the app-level handler registered in
  ``main.py`` then answers through the same table;
* answer without an HTTP status at all — degrade to a default, send a WebSocket frame,
  redirect a browser, return a middleware ``Response``.

It may NOT construct ``HTTPException(...)`` with a status it chose for every status it
never looked at. That is the private table: measured 2026-09-21 it existed in 10
translator functions and 80 handlers, and sent ``PERMISSION_DENIED``, ``NOT_FOUND`` and
``ALREADY_EXISTS`` to 500 ("the server is broken, retry") or to 503 ("unavailable,
retry") — the shape the MUST ``a-caller-fault-grpc-status-never-falls-through-to-500``
forbids, surviving because nothing read the handlers' tails.

A branch the route took on purpose — ``if exc.status == GRPCStatus.ALREADY_EXISTS:
raise HTTPException(409, "Email already registered")``, or a decision keyed on the
server's message marker — is the route's call and stays. A NEGATED guard
(``!=``, ``is not``, ``not in``, ``not (...)``) is a tail in disguise and is judged as one.

What this gate does NOT do
--------------------------
It is static. It judges the SHAPE of a tail, not what a branch maps to: a deliberate
branch sending ``NOT_FOUND`` to 500 passes here, which is why the behaviour is pinned
separately in ``routes/test_caller_fault_statuses_survive_the_route.py`` over real
routers. It also cannot see a tail that calls a helper defined in ANOTHER module and
builds a fixed ``HTTPException`` there: helpers are resolved within the same module
only, and a cross-module call reads as "answers without a status" — the gate errs
toward permitting there.

Sibling gate: ``test_no_route_buries_a_grpc_status_in_a_blanket_500.py`` proves an
``except Exception`` cannot swallow a ``GRPCError`` before this handler sees it.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

import pytest

PACKAGE_DIR = (
    Path(__file__).resolve().parents[3]
    / "services"
    / "api-gateway"
    / "src"
    / "api_gateway"
)
# The module that IS the table is not judged by the rule it implements.
TABLE_MODULE = "grpc_errors.py"
SHARED = frozenset({"grpc_error_to_http", "grpc_error_to_http_text"})

# Measured 2026-09-21: 267 handlers. A floor catches a walk that found nothing; the text
# count below catches one that found only part.
MIN_HANDLERS = 250


@dataclass(frozen=True)
class Offence:
    where: str
    what: str


def _is_grpc_error(node: ast.expr | None) -> bool:
    if node is None:
        return False
    if isinstance(node, ast.Tuple):
        return any(_is_grpc_error(e) for e in node.elts)
    if isinstance(node, ast.Name):
        return node.id == "GRPCError"
    if isinstance(node, ast.Attribute):
        return node.attr == "GRPCError"
    return False


def _is_negated(test: ast.expr) -> bool:
    """A guard that selects the statuses the route did NOT name.

    ``exc.status is not None and exc.status == X`` is a presence check followed by a
    positive branch, not a negation: ``is not None`` is ignored.
    """
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return True
    for node in ast.walk(test):
        if not isinstance(node, ast.Compare):
            continue
        for op, right in zip(node.ops, node.comparators, strict=True):
            if isinstance(op, (ast.NotEq, ast.NotIn)):
                return True
            if isinstance(op, ast.IsNot) and not (
                isinstance(right, ast.Constant) and right.value is None
            ):
                return True
    return False


def _tail_exits(stmts: list[ast.stmt]) -> list[ast.Raise | ast.Return]:
    """Exits reachable when no deliberate branch matched.

    An ``if`` body is the route's decision unless its guard is negated; an ``else`` is
    always the tail. A negated guard whose body always leaves inverts the block: what
    follows it is reached only by the statuses the guard named, so it is the decision.
    Loops, ``with`` blocks and nested ``try`` statements are walked through, since an
    exit inside them still leaves the handler.
    """
    out: list[ast.Raise | ast.Return] = []
    for stmt in stmts:
        if isinstance(stmt, ast.If):
            if _is_negated(stmt.test):
                # The body gets the statuses the guard did NOT name; its else, if any,
                # is the decision for the named ones.
                out += _tail_exits(stmt.body)
                if stmt.body and isinstance(stmt.body[-1], (ast.Raise, ast.Return)):
                    break
            else:
                out += _tail_exits(stmt.orelse)
        elif isinstance(stmt, (ast.Raise, ast.Return)):
            out.append(stmt)
        elif isinstance(stmt, (ast.With, ast.AsyncWith, ast.For, ast.AsyncFor, ast.While)):
            out += _tail_exits(stmt.body)
        elif isinstance(stmt, ast.Try):
            out += _tail_exits(stmt.body)
            for handler in stmt.handlers:
                out += _tail_exits(handler.body)
            out += _tail_exits(stmt.orelse) + _tail_exits(stmt.finalbody)
    return out


def _call_name(node: ast.AST | None) -> str:
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Name):
            return func.id
        if isinstance(func, ast.Attribute):
            return func.attr
    return ""


def _verdict(exit_stmt: ast.Raise | ast.Return, translators: dict[str, bool]) -> str:
    """``ok`` or the reason this exit decides a status the route never read."""
    value = exit_stmt.exc if isinstance(exit_stmt, ast.Raise) else exit_stmt.value
    if isinstance(exit_stmt, ast.Raise) and (value is None or isinstance(value, ast.Name)):
        return "ok"  # re-raise: the app-level handler answers through the table
    name = _call_name(value)
    if name in SHARED:
        return "ok"
    if isinstance(value, ast.Call) and name == "HTTPException":
        # A route may word the detail itself while the TABLE picks the status:
        # ``HTTPException(status_code=grpc_error_to_http_text(exc).status_code, detail=...)``.
        status_arg = next(
            (kw.value for kw in value.keywords if kw.arg == "status_code"),
            value.args[0] if value.args else None,
        )
        if status_arg is not None and any(
            _call_name(node) in SHARED or translators.get(_call_name(node), False)
            for node in ast.walk(status_arg)
        ):
            return "ok"
        return "a fixed HTTPException"
    if name in translators:
        return "ok" if translators[name] else f"the private table in {name}()"
    return "ok"  # no HTTP status produced here: a degrade, a frame, a redirect


def _translator_defs(tree: ast.Module) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    return {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(
            _is_grpc_error(arg.annotation)
            for arg in node.args.posonlyargs + node.args.args + node.args.kwonlyargs
        )
    }


def _judge_translators(tree: ast.Module) -> dict[str, bool]:
    """Whether each GRPCError-typed function sends its tail through the table.

    Iterated to a fixed point so a translator delegating to another local one is
    judged by what that one does.
    """
    defs = _translator_defs(tree)
    honest = dict.fromkeys(defs, True)
    for _ in range(len(defs) + 1):
        changed = False
        for name, fn in defs.items():
            ok = all(_verdict(e, honest) == "ok" for e in _tail_exits(fn.body))
            if honest[name] != ok:
                honest[name] = ok
                changed = True
        if not changed:
            break
    return honest


def offences_in(source: str, where: str) -> tuple[list[Offence], int]:
    """(offences, number of GRPCError handlers seen) for one module's source."""
    tree = ast.parse(source)
    translators = _judge_translators(tree)
    found: list[Offence] = []
    for name, fn in _translator_defs(tree).items():
        if not translators[name]:
            bad = [e for e in _tail_exits(fn.body) if _verdict(e, translators) != "ok"]
            found.append(Offence(
                f"{where}:{fn.lineno}",
                f"{name}() keeps a private table — its tail returns "
                f"{_verdict(bad[0], translators)} at line {bad[0].lineno}",
            ))
    handlers = 0
    for node in ast.walk(tree):
        if not (isinstance(node, ast.ExceptHandler) and _is_grpc_error(node.type)):
            continue
        handlers += 1
        for exit_stmt in _tail_exits(node.body):
            reason = _verdict(exit_stmt, translators)
            if reason != "ok":
                found.append(Offence(
                    f"{where}:{exit_stmt.lineno}",
                    f"the handler at line {node.lineno} answers every status it did not "
                    f"branch on with {reason}",
                ))
    return found, handlers


def _modules() -> list[Path]:
    return sorted(
        p for p in PACKAGE_DIR.rglob("*.py")
        if p.name != TABLE_MODULE and "__pycache__" not in p.parts
    )


_EXCEPT_GRPC_TEXT = re.compile(r"^\s*except\b[^\n:]*\bGRPCError\b", re.MULTILINE)


def test_the_walk_finds_every_grpc_handler_twice() -> None:
    """The population is real: a floor, and a second derivation sharing no code with the AST.

    A floor catches a walk that found nothing; it is blind to one that found half. The
    text count is computed with a regular expression over the same files, so a walk that
    silently lost a shape of ``except`` (a tuple, an attribute) disagrees with it by name.
    """
    by_ast = 0
    by_text = 0
    for module in _modules():
        source = module.read_text(encoding="utf-8")
        by_ast += offences_in(source, str(module))[1]
        by_text += len(_EXCEPT_GRPC_TEXT.findall(source))
    assert by_ast >= MIN_HANDLERS, (
        f"only {by_ast} GRPCError handlers found — the walk is looking in the wrong place"
    )
    assert by_ast == by_text, f"AST saw {by_ast} GRPCError handlers, the text {by_text}"


@pytest.mark.parametrize("module", _modules(), ids=lambda p: str(p.relative_to(PACKAGE_DIR)))
def test_a_status_no_branch_decided_goes_through_the_one_table(module: Path) -> None:
    offences, _ = offences_in(
        module.read_text(encoding="utf-8"), str(module.relative_to(PACKAGE_DIR)),
    )
    assert not offences, (
        "a gRPC status nobody branched on is answered with a status the route chose "
        "blindly:\n  " + "\n  ".join(f"{o.where}: {o.what}" for o in offences)
        + "\nRaise `grpc_error_to_http_text(exc, fallback=..., overrides=...)` (or "
        "re-raise) instead; keep deliberate `if exc.status == ...` branches as they are."
    )


# --- The detector can actually fail: planted shapes, each with its expected verdict. ---

_FIXED_TAIL = """
async def r():
    try:
        await call()
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(404, "gone") from exc
        logger.exception("failed")
        raise HTTPException(status_code=500, detail="Internal server error") from exc
"""

_NEGATED_GUARD = """
async def r():
    try:
        await call()
    except GRPCError as exc:
        if exc.status != GRPCStatus.NOT_FOUND:
            raise HTTPException(status_code=503, detail=str(exc.message)) from exc
        raise HTTPException(404) from exc
"""

_PRIVATE_TRANSLATOR = """
def _map(exc: GRPCError) -> HTTPException:
    if exc.status == GRPCStatus.INVALID_ARGUMENT:
        return HTTPException(400, detail=exc.message)
    return HTTPException(500, detail=exc.message)

async def r():
    try:
        await call()
    except GRPCError as exc:
        raise _map(exc) from exc
"""

_DELEGATING = """
_OVERRIDES = {GRPCStatus.FAILED_PRECONDITION: 412}

def _map(exc: GRPCError) -> HTTPException:
    return grpc_error_to_http_text(exc, fallback="forge-service error", overrides=_OVERRIDES)

async def r():
    try:
        await call()
    except GRPCError as exc:
        if exc.status == GRPCStatus.ALREADY_EXISTS:
            raise HTTPException(409, "Email already registered") from exc
        raise _map(exc) from exc

async def s():
    try:
        await call()
    except (RuntimeError, GRPCError):
        raise

async def t():
    try:
        await call()
    except GRPCError:
        logger.warning("degraded")
        return None

async def u():
    try:
        await call()
    except GRPCError as exc:
        if exc.status is not None and exc.status.value == 9:
            raise HTTPException(503, "agent unavailable") from exc
        raise HTTPException(
            status_code=grpc_error_to_http_text(exc).status_code,
            detail=f"repo x: {exc.message}",
        ) from exc
"""


def test_the_detector_fails_a_fixed_tail() -> None:
    offences, handlers = offences_in(_FIXED_TAIL, "planted")
    assert handlers == 1
    assert [o.where for o in offences] == ["planted:9"], offences


def test_the_detector_reads_a_negated_guard_as_a_tail() -> None:
    offences, _ = offences_in(_NEGATED_GUARD, "planted")
    assert [o.where for o in offences] == ["planted:7"], offences


def test_the_detector_follows_a_handler_into_its_private_translator() -> None:
    offences, _ = offences_in(_PRIVATE_TRANSLATOR, "planted")
    assert sorted(o.where for o in offences) == ["planted:11", "planted:2"], offences


def test_the_detector_accepts_delegation_reraise_and_degrade() -> None:
    """Also: a presence check before a positive branch, and a detail worded by the route
    over a status the table picked, are both the route's own decisions."""
    offences, handlers = offences_in(_DELEGATING, "planted")
    assert handlers == 4
    assert offences == []
