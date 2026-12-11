"""A blanket ``500`` must not be reachable by a ``GRPCError`` in any gateway route.

Why this gate derives its population instead of naming it
--------------------------------------------------------
The obvious instrument — "a module that calls gRPC and does not contain the literal
``GRPCError``" — is wrong, and wrong in the direction that *looks* like diligence.
Measured 2026-08-31 it returned 21 modules and flagged ``conventions.py`` as UNFIXED.
``conventions.py`` was in fact the one module already repaired: its fix was to
DELEGATE to :func:`api_gateway.grpc_retry.graph_json_write`, and delegation leaves no
literal behind. A list of names and a grep for a literal are two different answers, and
the second errs toward "the work was never done".

So the population here is derived from where a route ACTUALLY ARRIVES: every
``except Exception`` handler that raises a 500. If such a handler exists, a
``GRPCError`` — which is an ``Exception`` — can reach it, and the server's own sentence
is thrown away at the boundary. A module that delegates its error mapping has no such
handler and is therefore not in the population at all, with no exemption list to
maintain.

This is the ``Correctness must not depend on a hand-maintained registry`` MUST applied
to an error path: the guarantee travels with the code that creates the instance.

What this gate does NOT do
--------------------------
It is static, so it reasons about the shape of handlers, not about whether a given
``try`` body truly performs a gRPC call. A route that raises a blanket 500 while calling
no gRPC at all is still required to carry the branch. That over-reports rather than
under-reports: it errs toward demanding a branch nobody needs, never toward permitting a
buried status. The alternative direction would read as a clean bill.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROUTES_DIR = (
    Path(__file__).resolve().parents[3]
    / "services"
    / "api-gateway"
    / "src"
    / "api_gateway"
    / "routes"
)


def _catches_grpc_error(handler: ast.ExceptHandler) -> bool:
    """True when this handler catches ``GRPCError`` by name."""
    node = handler.type
    if node is None:
        return False
    candidates = node.elts if isinstance(node, ast.Tuple) else [node]
    for item in candidates:
        if isinstance(item, ast.Name) and item.id == "GRPCError":
            return True
        if isinstance(item, ast.Attribute) and item.attr == "GRPCError":
            return True
    return False


def _catches_broadly(handler: ast.ExceptHandler) -> bool:
    """True for ``except Exception`` and for a bare ``except:``.

    Both swallow ``GRPCError``, which is what matters here.
    """
    node = handler.type
    if node is None:  # bare `except:`
        return True
    candidates = node.elts if isinstance(node, ast.Tuple) else [node]
    return any(
        (isinstance(item, ast.Name) and item.id in {"Exception", "BaseException"})
        or (
            isinstance(item, ast.Attribute)
            and item.attr in {"Exception", "BaseException"}
        )
        for item in candidates
    )


def _raises_blanket_500(handler: ast.ExceptHandler) -> bool:
    """True when the handler body raises an HTTP 500."""
    for node in ast.walk(handler):
        if not isinstance(node, ast.Raise) or node.exc is None:
            continue
        for inner in ast.walk(node.exc):
            if (
                isinstance(inner, ast.Attribute)
                and inner.attr == "HTTP_500_INTERNAL_SERVER_ERROR"
            ):
                return True
            if isinstance(inner, ast.Constant) and inner.value == 500:
                return True
    return False


def _route_modules() -> list[Path]:
    modules = sorted(p for p in ROUTES_DIR.glob("*.py") if p.name != "__init__.py")
    if not modules:
        pytest.fail(
            f"no route modules found under {ROUTES_DIR} — the gate is looking in the wrong place"
        )
    return modules


def _buried_status_sites(source: str) -> list[int]:
    """Line numbers of blanket-500 handlers not shielded by an earlier GRPCError branch."""
    tree = ast.parse(source)
    offenders: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        seen_grpc_branch = False
        for handler in node.handlers:
            if _catches_grpc_error(handler):
                seen_grpc_branch = True
                continue
            if (
                _catches_broadly(handler)
                and _raises_blanket_500(handler)
                and not seen_grpc_branch
            ):
                offenders.append(handler.lineno)
    return offenders


@pytest.mark.parametrize("module", _route_modules(), ids=lambda p: p.name)
def test_a_grpc_status_cannot_reach_a_blanket_500(module: Path) -> None:
    """No route may let a ``GRPCError`` fall through to ``500 Internal server error``.

    A caller-fixable status (ALREADY_EXISTS, INVALID_ARGUMENT, NOT_FOUND,
    PERMISSION_DENIED, FAILED_PRECONDITION) reaching a 500 tells the caller the server
    is broken and invites a retry that cannot succeed, while discarding the sentence the
    domain already wrote for a human.
    """
    offenders = _buried_status_sites(module.read_text(encoding="utf-8"))
    assert not offenders, (
        f"{module.name}: blanket 500 reachable by a GRPCError at line(s) "
        f"{', '.join(map(str, offenders))}. Add an `except GRPCError as exc: "
        f"raise grpc_error_to_http(exc) from exc` branch BEFORE the `except Exception`, "
        f"or delegate the call through api_gateway.grpc_retry."
    )


def test_the_gate_can_actually_fail() -> None:
    """Positive control — the detector must fire on a planted violation.

    Without this, a clean tree and a broken detector produce the same green run. The
    third case is the one that matters: it plants a violation BEHIND a GRPCError branch
    that belongs to a different ``try``, which is the shape a careless reader would call
    covered.
    """
    planted = (
        "async def r():\n"
        "    try:\n"
        "        await call()\n"
        "    except Exception as exc:\n"
        "        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR) from exc\n"
    )
    assert _buried_status_sites(planted) == [4], "detector is blind to a plain blanket 500"

    shielded = (
        "async def r():\n"
        "    try:\n"
        "        await call()\n"
        "    except GRPCError as exc:\n"
        "        raise grpc_error_to_http(exc) from exc\n"
        "    except Exception as exc:\n"
        "        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR) from exc\n"
    )
    assert _buried_status_sites(shielded) == [], "detector rejects a correctly shielded route"

    # A GRPCError branch on a NEIGHBOURING try must not vouch for this one.
    neighbour = (
        "async def r():\n"
        "    try:\n"
        "        await a()\n"
        "    except GRPCError as exc:\n"
        "        raise grpc_error_to_http(exc) from exc\n"
        "    try:\n"
        "        await b()\n"
        "    except Exception as exc:\n"
        "        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR) from exc\n"
    )
    assert _buried_status_sites(neighbour) == [8], "a sibling try's branch was accepted as cover"
