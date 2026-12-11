"""A literal route must be declared before the catch-all that would swallow it.

Found live, not by a test: `GET /projects/{id}/knowledge/seed-runs` was appended at the end
of the knowledge routes, after `GET /projects/{id}/knowledge/{knowledge_fqn:path}`. FastAPI
matches in declaration order, so the journal request came back as

    200 {"error": "Knowledge entry not found", "fqn": "seed-runs"}

— a successful response describing a knowledge entry, for a request that asked for a list of
seed runs. Nothing failed; the answer was simply about something else.

The gate is derived from the ROUTER, not from a list of paths kept here: the author who adds
the next literal route in the wrong place is the same author who would forget to add it to a
list. Any route whose remaining segments are all literal must come before any route on the
same method and prefix whose segment is a `:path` parameter.
"""

from __future__ import annotations

import re

import pytest

# Segments like `{knowledge_fqn:path}` — a parameter that eats the rest of the URL.
_CATCH_ALL = re.compile(r"\{[^}]+:path\}")
# Any parameter segment, catch-all or not.
_PARAM = re.compile(r"\{[^}]+\}")


def _routes() -> list[tuple[str, str]]:
    """(method, path) for every route the knowledge router declares, in order."""
    from api_gateway.routes.knowledge import router

    out: list[tuple[str, str]] = []
    for route in router.routes:
        path = getattr(route, "path", "")
        for method in sorted(getattr(route, "methods", set()) or set()):
            if method in {"HEAD", "OPTIONS"}:
                continue
            out.append((method, path))
    return out


def _prefix_before_tail(path: str) -> str:
    """Everything up to the last segment — what two competing routes must share."""
    return path.rsplit("/", 1)[0]


class TestNoLiteralRouteHidesBehindACatchAll:
    def test_the_router_declares_routes(self) -> None:
        """If this ever comes back empty the gate below is vacuously green."""
        assert _routes(), "the knowledge router exposes no routes — the probe broke"

    def test_the_router_has_at_least_one_catch_all(self) -> None:
        """The hazard this guards must exist, or the gate proves nothing."""
        assert any(_CATCH_ALL.search(p) for _m, p in _routes()), (
            "no catch-all route left — remove this gate rather than keeping it vacuous"
        )

    @pytest.mark.parametrize("method", ["GET", "POST", "PUT", "DELETE"])
    def test_every_literal_route_is_declared_first(self, method: str) -> None:
        routes = [(m, p) for m, p in _routes() if m == method]
        seen_catch_alls: list[str] = []
        for _m, path in routes:
            tail = path.rsplit("/", 1)[-1]
            prefix = _prefix_before_tail(path)
            if _CATCH_ALL.search(path):
                seen_catch_alls.append(path)
                continue
            # A literal tail under a prefix an earlier catch-all already covers is
            # unreachable: the catch-all matched first and consumed the segment.
            if not _PARAM.search(tail):
                for earlier in seen_catch_alls:
                    earlier_prefix = _prefix_before_tail(earlier)
                    # The catch-all's own prefix must be literal too, otherwise it does not
                    # actually compete for this URL shape.
                    if earlier_prefix == prefix:
                        pytest.fail(
                            f"{method} {path} is declared after {earlier}, which matches "
                            f"the same URL first — the literal route is unreachable. "
                            f"Move it above the catch-all.",
                        )
