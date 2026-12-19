"""`resolve_fqn` must accept the FQN form the product prints (AM-4.5.b).

Found by live verification, not by reading code: `find_path` was given an FQN copied
straight out of `find_usages` output and answered "no path", while the `INHERITS` edge
between those two nodes was sitting in the graph and `find_usages` had just printed it.

## Why the copied identifier does not resolve

The stored FQN keeps the repository layout; `clean_fqn` deletes `(services|packages).<name>.src.`
from the MIDDLE of the path before printing:

| | value |
|---|---|
| stored | `python_class/ai-council.services.api-gateway.src.api_gateway.config.Settings` |
| printed | `python_class/ai-council.api_gateway.config.Settings` |

Exact match misses. The suffix strategy misses too — and this is the part that is easy to
get wrong when reasoning about it: segments were removed from the middle, so the printed
form is not a SUFFIX of the stored one either. The printed form is unresolvable, and the
caller is told the entity is not connected to anything.

## What must not be traded away to fix it

Two behaviours have to survive:

* **Bare-name resolution is a feature.** `explore_entity("BookRepository")` is documented to
  take a name. Making a loose lookup into an error would break it.
* **Ambiguity must never be resolved by guessing.** The old code was careful in ONE of its
  two fallbacks: the name-based strategy asked for five candidates and accepted the answer
  only when exactly one came back. The suffix strategy did not — `LIMIT 1`, no uniqueness
  check, no segment boundary — so a bare `Settings` resolved to whichever row sorted first,
  including `BaseServiceSettings`, a different class that merely shares the ending.
  Answering about an entity the caller never named is worse than the not-found this fixes,
  because it looks like an answer.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from graph_service.domain.fqn import resolve_fqn

_PID = "proj-1"

#: The real shape: repo segment, then the filesystem noise `clean_fqn` strips, then the
#: importable path.
_STORED = {
    f"{_PID}::python_class/ai-council.services.api-gateway.src.api_gateway.config.Settings",
    f"{_PID}::python_class/ai-council.services.authz-service.src.authz_service.config.Settings",
    f"{_PID}::python_class/ai-council.packages.shared.src.ai_council_shared.config.BaseServiceSettings",
    f"{_PID}::python_class/ai-council.services.api-gateway.src.api_gateway.routes.knowledge.Handler",
}


class _FakeGraph:
    """Answers the resolver's queries against a fixed set of stored FQNs."""

    def __init__(self, stored: frozenset[str] | None = None) -> None:
        self.stored = set(stored) if stored is not None else set(_STORED)
        self.queries: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.queries.append((cypher, params))
        limit = int(m.group(1)) if (m := re.search(r"LIMIT (\d+)", cypher)) else 1000
        rows = [{"fqn": f} for f in sorted(self.stored) if self._matches(cypher, params, f)]
        return rows[:limit]

    def _matches(self, cypher: str, params: dict[str, Any], fqn: str) -> bool:
        if "{fqn: $fqn" in cypher:
            return fqn == params.get("fqn")
        # The boundary suffix is an OR of two spellings — modelled explicitly, because
        # ANDing every parameter (the obvious shortcut) makes the fake demand that an FQN
        # end with BOTH `.suffix` and `/suffix`, which nothing can, and the resulting
        # failures look like defects in the code under test.
        if "ENDS WITH $dotted OR" in cypher:
            dotted, slashed = str(params["dotted"]), str(params["slashed"])
            if not (fqn.endswith(dotted) or fqn.endswith(slashed)):
                return False
        type_hint = params.get("type_hint")
        return not (type_hint and str(type_hint) not in fqn)


@pytest.mark.asyncio
class TestThePrintedFormResolves:
    async def test_the_copied_display_fqn_finds_its_entity(self) -> None:
        """The case that produced a wrong "no path" answer on live data."""
        resolved = await resolve_fqn(
            "python_class/ai-council.api_gateway.config.Settings", _PID, _FakeGraph(),
        )
        assert resolved == (
            f"{_PID}::python_class/ai-council.services.api-gateway.src"
            ".api_gateway.config.Settings"
        )

    async def test_the_other_side_of_that_path_resolves_too(self) -> None:
        resolved = await resolve_fqn(
            "python_class/ai-council.ai_council_shared.config.BaseServiceSettings",
            _PID, _FakeGraph(),
        )
        assert "BaseServiceSettings" in resolved
        assert resolved.startswith(f"{_PID}::")

    async def test_a_deeper_display_path_resolves(self) -> None:
        resolved = await resolve_fqn(
            "python_class/ai-council.api_gateway.routes.knowledge.Handler",
            _PID, _FakeGraph(),
        )
        assert resolved.endswith("api_gateway.routes.knowledge.Handler")

    async def test_an_exact_stored_fqn_still_resolves_to_itself(self) -> None:
        stored = next(iter(sorted(_STORED)))
        assert await resolve_fqn(stored, _PID, _FakeGraph()) == stored

    async def test_a_stored_fqn_without_the_project_prefix_resolves(self) -> None:
        bare = next(iter(sorted(_STORED))).split("::", 1)[1]
        assert await resolve_fqn(bare, _PID, _FakeGraph()) == f"{_PID}::{bare}"


@pytest.mark.asyncio
class TestAmbiguityIsStillRefused:
    async def test_a_name_shared_by_two_services_is_not_guessed(self) -> None:
        """`Settings` exists in both stored services — resolving it would be a coin flip.

        The resolver must hand back something that does not match, so the caller reports
        "not found", rather than answering about whichever row came first.
        """
        resolved = await resolve_fqn("Settings", _PID, _FakeGraph())
        assert resolved not in _STORED

    async def test_a_suffix_must_land_on_a_segment_boundary(self) -> None:
        """`Settings` must not match `BaseServiceSettings`.

        Found by this test file, and it is the more serious half of the defect: the old
        suffix strategy asked for `ENDS WITH 'Settings'` with `LIMIT 1` and no uniqueness
        check, so a bare name resolved to whichever row came first — including a DIFFERENT
        class that merely shares the ending. Same boundary-less substring matching that
        AM-4.2 had to fix in search.
        """
        resolved = await resolve_fqn("Settings", _PID, _FakeGraph())
        assert "BaseServiceSettings" not in resolved

    async def test_a_unique_bare_name_still_resolves(self) -> None:
        """The documented `explore_entity("BookRepository")` behaviour."""
        resolved = await resolve_fqn("BaseServiceSettings", _PID, _FakeGraph())
        assert resolved.endswith("config.BaseServiceSettings")

    async def test_an_unknown_fqn_resolves_to_itself_unchanged(self) -> None:
        """Returning the input is how this function says "no": the caller's query then
        matches nothing, which is the honest outcome."""
        resolved = await resolve_fqn("python_class/nothing.like.This", _PID, _FakeGraph())
        assert resolved == f"{_PID}::python_class/nothing.like.This"

    async def test_a_type_prefix_mismatch_does_not_cross_types(self) -> None:
        resolved = await resolve_fqn(
            "python_function/ai-council.api_gateway.config.Settings", _PID, _FakeGraph(),
        )
        assert "python_class" not in resolved


@pytest.mark.asyncio
class TestTheSearchIsBounded:
    async def test_a_missing_directory_path_does_not_search_for_an_empty_suffix(self) -> None:
        graph = _FakeGraph()
        address = f"{_PID}::directory/"

        assert await resolve_fqn(address, _PID, graph) == address

        assert len(graph.queries) == 1, graph.queries

    async def test_resolution_does_not_issue_an_unbounded_number_of_queries(self) -> None:
        """Dropping leading segments one at a time must not become a query per segment
        for a long path — the resolver runs on every tool call."""
        graph = _FakeGraph()
        await resolve_fqn(
            "python_class/a.b.c.d.e.f.g.h.i.j.k.Nope", _PID, graph,
        )
        assert len(graph.queries) <= 8, f"{len(graph.queries)} queries issued"
