"""Convention delivery looks for the file across the reader's LAYERS (§9, B5.3).

An FQN carries the project id, and an overlay's nodes are rebased into its
synthetic one. A file that exists only on the reader's branch is therefore not
findable under the base FQN at all — which is why such a file receives none of
its conventions today.

The conventions themselves stay global: only the ENTITY end of the query may sit
in another layer, never the ``:Convention`` node.
"""
from __future__ import annotations

from typing import Any

import pytest
from graph_service.domain import file_scope
from graph_service.domain.conventions import (
    get_conventions_for_entity,
    get_conventions_for_path,
)

PID = "11111111-1111-1111-1111-111111111111"
OVERLAY = f"{PID}::overlay/branch/r1/feat-x"


class _Repo:
    """Records the parameters every delivery query was given."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def query(self, _cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.calls.append(params)
        return []


@pytest.mark.asyncio
class TestHowAPathIsAddressed:
    """How a path is turned into a question about files (`file_scope.anchors_for_paths`, ADR-186).

    Replaces two generations of pins, each of which held a defect as the specification. The first
    asserted ``{layer}::file/{path}`` built by concatenation — a shape no stored node carries,
    because an FQN keeps the repository segment (measured 2026-09-09,
    `knowledge/decision/cae57e8010aa4e9785339126fd9c1e71`). The second asserted a ``.api.x``
    module candidate — the path with dots and ``.py`` stripped, which matches a Python module by
    coincidence and no other language's (measured 2026-09-30,
    `knowledge/note/97182a5390e74b8da772c08e9ca043c4`).
    """

    async def test_a_path_is_asked_by_its_stored_spellings_and_nothing_language_shaped(self) -> None:
        repo = _Repo()

        await file_scope.anchors_for_paths(repo, ["api/x.py"], [PID], ["ai-council"])  # type: ignore[arg-type]

        (wanted,) = repo.calls[0]["wanted"]
        assert wanted["spellings"] == ["api/x.py", "ai-council/api/x.py"]

    async def test_the_fallback_suffix_is_boundary_anchored(self) -> None:
        """Asked only when no stored spelling named a file; ``/`` keeps ``xapi/x.py`` out."""
        repo = _Repo()

        await file_scope.anchors_for_paths(repo, ["api/x.py"], [PID])  # type: ignore[arg-type]

        assert [w["suffix"] for w in repo.calls[1]["wanted"]] == ["/api/x.py"]

    async def test_every_layer_is_asked_in_one_query(self) -> None:
        repo = _Repo()

        await file_scope.anchors_for_paths(repo, ["api/x.py"], [PID, OVERLAY])  # type: ignore[arg-type]

        assert all(call["pids"] == [PID, OVERLAY] for call in repo.calls)
        assert len(repo.calls) == 2  # the spellings, then — nothing named — the suffix fallback

    async def test_an_empty_path_asks_nothing(self) -> None:
        """A suffix of ``/`` matches every file in the index; refusing to ask is
        the only honest answer to a caller that named no file."""
        repo = _Repo()

        assert await file_scope.anchors_for_paths(repo, [""], [PID]) == {}  # type: ignore[arg-type]
        assert repo.calls == []


def _delivery_call(repo: _Repo) -> dict[str, Any]:
    """The rules query itself — the one read carrying an audience — not whatever came first.

    Since ADR-186 the entity road first asks whether the entity IS a file (and what it then
    speaks for); the property held here is about the query that delivers the rules."""
    (call,) = [c for c in repo.calls if "audiences" in c and "fqns" in c]
    return call


@pytest.mark.asyncio
class TestTheEntityQuery:
    async def test_by_default_the_entity_is_pinned_to_the_base(self) -> None:
        repo = _Repo()

        await get_conventions_for_entity(repo, PID, f"{PID}::file/a.py")  # type: ignore[arg-type]

        assert _delivery_call(repo)["pids"] == [PID]

    async def test_with_layers_the_entity_may_sit_in_any_of_them(self) -> None:
        repo = _Repo()

        await get_conventions_for_entity(
            repo, PID, f"{OVERLAY}::file/a.py", "", [PID, OVERLAY],  # type: ignore[arg-type]
        )

        assert _delivery_call(repo)["pids"] == [PID, OVERLAY]

    async def test_the_convention_itself_stays_on_the_real_project(self) -> None:
        """Conventions are global and never live in an overlay (ADR-061 §9).
        Widening the convention end too would let one project's overlay deliver
        rules that belong to nobody."""
        repo = _Repo()

        await get_conventions_for_entity(
            repo, PID, f"{OVERLAY}::file/a.py", "", [PID, OVERLAY],  # type: ignore[arg-type]
        )

        assert _delivery_call(repo)["pid"] == PID


@pytest.mark.asyncio
class TestThePathPath:
    async def test_every_query_gets_the_same_layers(self) -> None:
        repo = _Repo()

        await get_conventions_for_path(repo, PID, "api/x.py", "", [PID, OVERLAY])  # type: ignore[arg-type]

        scoped = [c for c in repo.calls if "pids" in c]
        assert scoped
        assert all(c["pids"] == [PID, OVERLAY] for c in scoped)

    async def test_project_scope_conventions_are_not_narrowed(self) -> None:
        """They carry no binding conditions and reach every file on every
        branch — scoping them by layer would drop them for branch work."""
        repo = _Repo()

        await get_conventions_for_path(repo, PID, "api/x.py", "", [PID, OVERLAY])  # type: ignore[arg-type]

        unscoped = [c for c in repo.calls if "pids" not in c]
        assert unscoped
        assert all(c["pid"] == PID for c in unscoped)

    async def test_without_layers_nothing_changes(self) -> None:
        repo = _Repo()

        await get_conventions_for_path(repo, PID, "api/x.py")  # type: ignore[arg-type]

        assert all(c.get("pids", [PID]) == [PID] for c in repo.calls)
