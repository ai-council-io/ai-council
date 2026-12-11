"""Lint-style test enforcing the thin-api-gateway convention.

api-gateway is a REST proxy. Domain logic — and in particular any
synchronous filesystem traversal or large blocking I/O — must live in
the appropriate domain service (parser-service, graph-service, …) and
be reached over gRPC.

Why this test exists: on 2026-04-30 a wide ``glob=*`` grep_code call
froze the gateway's event loop because the walker was implemented
inline in a route handler, and the inline ``rglob`` + ``read_text``
calls had no concurrency offload. *Every* other gateway request
queued behind it for the full 60 s client timeout. The function had
no unit tests, and code review didn't catch the convention violation
because the convention wasn't machine-enforced.

This guard scans ``services/api-gateway/src/api_gateway/routes/`` for
forbidden synchronous filesystem APIs. Adding such a call to a route
breaks CI here, before it can ship.
"""

from __future__ import annotations

import pathlib
import re

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
ROUTES_DIR = REPO_ROOT / "services" / "api-gateway" / "src" / "api_gateway" / "routes"

# Synchronous filesystem APIs that have no business in a thin REST
# proxy. ``Path.read_text`` / ``Path.read_bytes`` and ``Path.rglob`` /
# ``Path.glob`` (instance methods, called via ``.``) are the heavy
# hitters; ``os.walk`` / ``os.scandir`` / ``os.listdir`` would do the
# same thing the long way round.
_FORBIDDEN = re.compile(
    r"\.(?:rglob|glob|read_text|read_bytes|iterdir)\("
    r"|\bos\.(?:walk|scandir|listdir)\(",
)


def test_no_blocking_filesystem_calls_in_gateway_routes() -> None:
    if not ROUTES_DIR.exists():
        msg = f"routes dir does not exist: {ROUTES_DIR}"
        raise AssertionError(msg)

    violations: list[str] = []
    for py in sorted(ROUTES_DIR.rglob("*.py")):
        if "__pycache__" in py.parts:
            continue
        text = py.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            stripped = line.lstrip()
            if stripped.startswith("#"):
                continue
            if _FORBIDDEN.search(line):
                rel = py.relative_to(REPO_ROOT)
                violations.append(f"{rel}:{lineno}: {line.strip()}")

    assert not violations, (
        "api-gateway routes must stay a thin REST proxy. Synchronous "
        "filesystem APIs block the gateway's event loop and stall every "
        "concurrent request (see 2026-04-30 incident). Move the work to "
        "the appropriate domain service (parser-service, graph-service, ...) "
        "and call it via gRPC. Offending sites:\n  "
        + "\n  ".join(violations)
    )
