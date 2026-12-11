"""No test mints an expiring token while its module is being imported.

2026-10-24: eight tests of ``tests/unit/test_claude_bridge/test_chat_settings_http.py`` passed
alone and answered 401 in the full suite. The module minted ``_TOKEN`` with a ten-minute
``ttl_seconds`` at import; the suite collects every module before it runs any and runs for half
an hour, so the token had expired before the first of those tests sent it. Nothing in the
tests was wrong except WHEN the token was made, and nothing short of the whole suite shows it.

**What this does not see.** A token assembled by hand with ``jwt.encode`` at import — only the
product's own minters are derived, because a hand-built payload may be expired on purpose. A
minter called from a ``scope="session"`` fixture, which outlives its module the same way. A
minter reached through an alias (``mint = mint_session_token``) or a name it does not carry.

The minters are DERIVED, never listed: every function in the product's sources that calls
``jwt.encode``, and every function that calls one of those. A minter added next month is judged
without anyone editing this file.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SOURCES = sorted([*ROOT.glob("packages/*/src"), *ROOT.glob("services/*/src")])
TESTS = ROOT / "tests"


def _callee(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _encodes_a_jwt(function: ast.AST) -> bool:
    return any(
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "encode"
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id == "jwt"
        for n in ast.walk(function)
    )


def _minters(sources: list[Path]) -> set[str]:
    """Functions that sign a JWT, and the functions that call them — one hop of wrappers."""
    calls: dict[str, set[str]] = {}
    signers: set[str] = set()
    for path in (p for root in sources for p in root.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                called = {_callee(n) for n in ast.walk(node) if isinstance(n, ast.Call)}
                calls.setdefault(node.name, set()).update(called)
                if _encodes_a_jwt(node):
                    signers.add(node.name)
    return signers | {name for name, called in calls.items() if called & signers}


class _ImportTimeCalls(ast.NodeVisitor):
    """Calls that run when the module is imported: module and class bodies, defaults, decorators."""

    def __init__(self, names: set[str]) -> None:
        self.names = names
        self.lines: list[int] = []

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for expr in [*node.decorator_list, *node.args.defaults, *node.args.kw_defaults]:
            if expr is not None:
                self.visit(expr)

    visit_AsyncFunctionDef = visit_FunctionDef  # noqa: N815 — the NodeVisitor protocol

    def visit_Lambda(self, node: ast.Lambda) -> None:
        for expr in [*node.args.defaults, *node.args.kw_defaults]:
            if expr is not None:
                self.visit(expr)

    def visit_Call(self, node: ast.Call) -> None:
        if _callee(node) in self.names:
            self.lines.append(node.lineno)
        self.generic_visit(node)


def _minted_at_import(source: str, minters: set[str]) -> list[int]:
    visitor = _ImportTimeCalls(minters)
    visitor.visit(ast.parse(source))
    return visitor.lines


MINTERS = _minters(SOURCES)


def test_the_minters_are_derived() -> None:
    """Known answers: the signer itself, and a wrapper one hop above it."""
    assert "mint_session_token" in MINTERS, f"the signer was not derived: {sorted(MINTERS)}"
    assert "mint_user_mcp_token" in MINTERS, f"the wrapper hop was not derived: {sorted(MINTERS)}"


def test_the_walk_tells_import_time_from_call_time() -> None:
    """The instrument on inputs whose answer is known: the shape that failed, and its fix."""
    minted = {"mint_session_token"}
    assert _minted_at_import("T = mint_session_token('u', s, ttl_seconds=600)\n", minted) == [1]
    assert _minted_at_import("class C:\n    T = mint_session_token('u', s)\n", minted) == [2]
    assert _minted_at_import("def f(t=mint_session_token('u', s)): ...\n", minted) == [1]
    assert _minted_at_import("def f():\n    return mint_session_token('u', s)\n", minted) == []
    assert _minted_at_import("f = lambda: mint_session_token('u', s)\n", minted) == []


def test_no_test_module_mints_a_token_at_import() -> None:
    offenders = [
        f"{path.relative_to(ROOT)}:{line}"
        for path in sorted(TESTS.rglob("*.py"))
        if "__pycache__" not in path.parts
        for line in _minted_at_import(path.read_text(encoding="utf-8", errors="replace"), MINTERS)
    ]
    assert not offenders, (
        "these lines mint a token while the module is imported. The full suite imports every "
        "module before it runs any, so a token with a TTL can expire before its tests run, and "
        "they fail only in the whole suite. Mint it inside the test, a function or a "
        "function-scoped fixture:\n  " + "\n  ".join(offenders)
    )
