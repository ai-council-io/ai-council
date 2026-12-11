"""Resolving a file path to its entity costs one query, whatever the layer count.

**What this does NOT check.** It counts queries and reads their parameters; it
cannot say whether the resolution FINDS the right node, because the repository is
a fake and a fake returns whatever it was given. The delivery half — a file that
exists only on a branch actually receiving that branch's rules — is pinned
against real Neo4j in
``tests/integration/test_convention_layers_neo4j.py::TestABranchOnlyFileIsReached``.
Both halves are needed: this one alone would pass on code that resolves nothing.

## The defect these pin, measured 2026-09-09 on the live stand

``_collect_from_resolved_fqns`` called ``resolve_fqn`` once per candidate FQN,
and ``_fqn_candidates`` emits two candidates PER LAYER. ``resolve_fqn`` in turn
runs an exact lookup plus up to ``_MAX_SUFFIX_ATTEMPTS`` suffix scans. On
``ai_council`` (5 layers) one ``GetConventionsForPath`` therefore issued 78
queries and took 18.14 s, of which 24 suffix scans were 15.9 s — 88% of the cost.

Two independent causes, and each needs its own assertion because fixing either
one alone leaves the other:

* the exact lookup can never hit, because ``_fqn_candidates`` builds
  ``{layer}::file/{path}`` while the stored FQN carries the repository segment
  (``{layer}::file/ai-council/{path}``) — a SPEED defect;
* ``resolve_fqn`` was passed the BASE ``project_id`` while both of its steps pin
  ``project_id`` in the node pattern, so no candidate addressing an overlay could
  match anything — a LOSS defect, invisible in the answer because the base layer
  answers for every file that also exists on the base.
"""
from __future__ import annotations

from typing import Any

import pytest
from graph_service.domain.conventions import get_conventions_for_path

PID = "11111111-1111-1111-1111-111111111111"
LAYERS = [PID] + [f"{PID}::overlay/branch/r1/b{i}" for i in range(4)]


class _Repo:
    """Records every query with its cypher and parameters."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.calls.append((" ".join(cypher.split()), params))
        return []

    def resolution_calls(self) -> list[tuple[str, dict[str, Any]]]:
        """Queries whose job is to turn a path into an entity FQN."""
        return [
            (c, p) for c, p in self.calls
            if "ENDS WITH" in c or ("(n:Entity {fqn:" in c)
        ]


@pytest.mark.asyncio
class TestResolutionDoesNotScaleWithLayers:
    async def test_one_layer_and_five_layers_cost_the_same_resolution(self) -> None:
        """The count is a property of the PATH, not of how much has been merged
        into the reader's branch."""
        one, many = _Repo(), _Repo()

        await get_conventions_for_path(one, PID, "docs/x.md", scopes=[PID])  # type: ignore[arg-type]
        await get_conventions_for_path(many, PID, "docs/x.md", scopes=LAYERS)  # type: ignore[arg-type]

        assert len(many.resolution_calls()) == len(one.resolution_calls()), (
            f"{len(one.resolution_calls())} resolution queries for one layer but "
            f"{len(many.resolution_calls())} for five — the cost is per layer"
        )

    async def test_the_path_is_resolved_by_a_single_query(self) -> None:
        repo = _Repo()

        await get_conventions_for_path(repo, PID, "docs/x.md", scopes=LAYERS)  # type: ignore[arg-type]

        assert len(repo.resolution_calls()) == 1, (
            "resolving one path must be one round trip; got "
            f"{[c for c, _ in repo.resolution_calls()]}"
        )


@pytest.mark.asyncio
class TestTheResolutionSeesEveryLayer:
    async def test_it_is_scoped_by_all_of_the_readers_layers(self) -> None:
        """The LOSS half. Passing the base project id alone is what made every
        overlay candidate unmatchable by construction."""
        repo = _Repo()

        await get_conventions_for_path(repo, PID, "docs/x.md", scopes=LAYERS)  # type: ignore[arg-type]

        _cypher, params = repo.resolution_calls()[0]
        assert params.get("pids") == LAYERS, (
            f"resolution was scoped to {params.get('pids')!r}, not the reader's layers"
        )

    async def test_without_layers_it_asks_about_the_base_alone(self) -> None:
        """The phase invariant: a caller that knows no branch keeps its behaviour."""
        repo = _Repo()

        await get_conventions_for_path(repo, PID, "docs/x.md")  # type: ignore[arg-type]

        _cypher, params = repo.resolution_calls()[0]
        assert params.get("pids") == [PID]


@pytest.mark.asyncio
class TestTheSuffixCarriesTheWholePath:
    async def test_no_attempt_drops_the_path_down_to_its_extension(self) -> None:
        """``resolve_fqn`` shortens the suffix segment by segment, so its last
        attempt for ``module/docs.x.md`` asks ``ENDS WITH '.md'`` — served by the
        same TEXT index and walking a large slice of it. Measured on ai_council:
        78 nodes end in ``.md``, and that attempt cost 0.169 s against 0.002 s for
        the full-path one, while resolving nothing (never unique)."""
        repo = _Repo()

        await get_conventions_for_path(repo, PID, "docs/x.md", scopes=LAYERS)  # type: ignore[arg-type]

        _cypher, params = repo.resolution_calls()[0]
        # Batched since ADR-169: every path's suffixes travel as rows of `wanted`.
        suffixes = [w["suffix"] for w in params.get("wanted", [])]
        assert suffixes, f"no suffix in {params!r}"
        for suffix in suffixes:
            assert "docs" in suffix, (
                f"suffix {suffix!r} has lost the path — a short suffix scans the "
                "index for nothing"
            )
