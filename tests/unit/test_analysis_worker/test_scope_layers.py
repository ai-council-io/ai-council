"""The affected scope is computed across the reader's LAYERS (ADR-061, B4.4.b).

Recomputing a branch overlay means asking "what else is affected by these
files". Asked of the base graph alone, an importer that exists only in the
branch is missed — and the file that actually breaks is the one not
re-analysed.
"""
from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from analysis_worker.scope import compute_affected_scope

from tests.graph_query_doubles import query_reply

PID = "11111111-1111-1111-1111-111111111111"
OVERLAY = f"{PID}::overlay/branch/r1/feat-x"


class _Record:
    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values


class _Stub:
    """Records the project scopes every scope query was given."""

    def __init__(self) -> None:
        self.pids_seen: list[list[str]] = []

    async def query(self, request: Any) -> Any:
        params = dict(request.parameters or {})
        if "pids" in params:
            self.pids_seen.append(json.loads(params["pids"]))
        return query_reply()


def _patched(stub: _Stub) -> Any:
    return patch(
        "analysis_worker.scope.create_stub", return_value=(stub, AsyncMock()),
    ), patch(
        "analysis_worker.scope.close_channel_safely", AsyncMock(),
    )


@pytest.mark.asyncio
class TestScopeAcrossLayers:
    async def test_by_default_only_the_base_project_is_asked(self) -> None:
        """Every existing caller passes no layers and must keep behaving as it
        always has — the phase invariant, at this level."""
        stub = _Stub()
        p1, p2 = _patched(stub)

        with p1, p2:
            await compute_affected_scope(PID, ["api/x.py"])

        assert stub.pids_seen
        assert all(pids == [PID] for pids in stub.pids_seen)

    async def test_an_overlay_recompute_asks_every_layer(self) -> None:
        """The importer may exist only in the branch."""
        stub = _Stub()
        p1, p2 = _patched(stub)

        with p1, p2:
            await compute_affected_scope(PID, ["api/x.py"], [PID, OVERLAY])

        assert stub.pids_seen
        assert all(pids == [PID, OVERLAY] for pids in stub.pids_seen)

    async def test_the_layer_order_is_preserved(self) -> None:
        """The set is ordered base-first (``visibility.read_layers``), and the
        order is what decides which layer's version of a node wins."""
        stub = _Stub()
        p1, p2 = _patched(stub)

        with p1, p2:
            await compute_affected_scope(PID, ["api/x.py"], [PID, OVERLAY])

        assert stub.pids_seen[0] == [PID, OVERLAY]

    async def test_no_changed_files_asks_nothing_about_them(self) -> None:
        stub = _Stub()
        p1, p2 = _patched(stub)

        with p1, p2:
            scope = await compute_affected_scope(PID, [], [PID, OVERLAY])

        assert scope.changed_file_paths == frozenset()
