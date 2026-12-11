"""Lint-style test forbidding a permission stub that ignores its arguments.

Route tests legitimately bypass RBAC to reach a handler's logic, but the bypass
must state what it grants. The forbidden shape is::

    async def _allow(_pool, **_kwargs) -> bool:
        return True
    monkeypatch.setattr(permission_cache, "check", _allow)

It reads as "allow the one permission this module is about" and behaves as
"allow every permission question this module will ever ask". When a route in
that module later grows a gate — or an existing gate's ``feature`` argument is
mistyped — the tests keep passing and nothing signals that authorization went
unexercised. Measured on ``routes/vms.py``: with the blanket stub, mistyping the
gated feature left 40 of 41 tests green; only a purpose-built argument recorder
caught it.

Use ``tests/unit/api_gateway/authz_stubs.py::stub_permissions`` instead: it
short-circuits only the ``(resource_type, feature)`` pairs you name and resolves
everything else through the real lattice, so an unlisted gate denies and the
test fails loudly.

WHAT IS STILL ALLOWED, deliberately:
  * a stub that INSPECTS its arguments — a recorder that appends ``kwargs`` and
    asserts on them, or a branch on ``resource_type`` / ``feature``. It cannot
    hide a wrong feature name.
  * ``AsyncMock(return_value=True)`` — a mock records its calls, so the test can
    (and usually does) assert what was asked.
  * an unconditional DENY. Being stricter than production makes a test fail, not
    pass; that is the safe direction.
"""
from __future__ import annotations

import ast
import pathlib

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]

SCANNED_ROOT = REPO_ROOT / "tests"

# The permission surfaces whose stubs must not be blanket allows. Add a row
# when a new cache-style gate object appears.
GATE_ATTRIBUTES = frozenset({"check"})
GATE_OBJECT_SUFFIXES = ("permission_cache",)


def _is_gate_object(node: ast.expr) -> bool:
    """``permission_cache`` / ``dep.permission_cache`` / ``mod.permission_cache``."""
    if isinstance(node, ast.Name):
        return node.id.endswith(GATE_OBJECT_SUFFIXES)
    if isinstance(node, ast.Attribute):
        return node.attr.endswith(GATE_OBJECT_SUFFIXES)
    return False


def _installs_gate_stub(call: ast.Call) -> ast.expr | None:
    """Return the replacement expression of a ``setattr(gate, "check", X)`` call."""
    func = call.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    if name != "setattr" or len(call.args) != 3:
        return None
    target, attr, replacement = call.args
    if not _is_gate_object(target):
        return None
    if not (isinstance(attr, ast.Constant) and attr.value in GATE_ATTRIBUTES):
        return None
    return replacement


def _returns_true_ignoring_arguments(fn: ast.AsyncFunctionDef | ast.FunctionDef) -> bool:
    """Whether ``fn`` allows everything without ever looking at what was asked."""
    returns_only_true = False
    for node in ast.walk(fn):
        if isinstance(node, ast.Return):
            if isinstance(node.value, ast.Constant) and node.value.value is True:
                returns_only_true = True
            else:
                return False  # returns something conditional — it inspects
    if not returns_only_true:
        return False

    params = fn.args
    names = {a.arg for a in (*params.posonlyargs, *params.args, *params.kwonlyargs)}
    if params.vararg:
        names.add(params.vararg.arg)
    if params.kwarg:
        names.add(params.kwarg.arg)
    # Any mention of a parameter in the body means the stub reasons about the
    # question it was asked.
    body_names = {
        n.id for n in ast.walk(ast.Module(body=fn.body, type_ignores=[]))
        if isinstance(n, ast.Name)
    }
    return not (names & body_names)


def _collect_function_defs(tree: ast.Module) -> dict[str, ast.AST]:
    return {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _violations_in(path: pathlib.Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    defs = _collect_function_defs(tree)
    found: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        replacement = _installs_gate_stub(node)
        if replacement is None or not isinstance(replacement, ast.Name):
            continue
        fn = defs.get(replacement.id)
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
            _returns_true_ignoring_arguments(fn)
        ):
            rel = path.relative_to(REPO_ROOT)
            found.append(f"{rel}:{node.lineno}: {replacement.id} allows everything")
    return found


def test_no_argument_blind_permission_stub() -> None:
    violations: list[str] = []
    for py in SCANNED_ROOT.rglob("test_*.py"):
        if "__pycache__" in py.parts:
            continue
        violations.extend(_violations_in(py))

    assert not violations, (
        "A permission stub must not be more permissive than it claims. Replace "
        "the blanket allow with tests.unit.api_gateway.authz_stubs."
        "stub_permissions(monkeypatch, allow=[(resource_type, feature)]), or "
        "make the stub inspect its arguments. Offending sites:\n  "
        + "\n  ".join(violations)
    )
