"""The overlay-close RPC outlives its own budget, and the budget beats the generic default.

Case 4 of the deadline convention: the request carries no time field, so nothing in it says
"this may take a while" — the caller's `start_to_close_timeout` is the budget. Left on the
generic 120 s default, the transport cap fires before a large prune finishes, Temporal retries,
and the prune restarts from the same stale point.

Pinned as a RELATIONSHIP rather than as numbers: raising the allowance stays a one-line change,
and lowering the transport under it cannot pass.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_shared.grpc_client import DEFAULT_GRPC_TIMEOUT_S, deadline_for_budget
from analysis_worker.branch_overlay import FINISH_RECOMPUTE_BUDGET_S, _finish


@pytest.mark.asyncio
async def test_the_transport_deadline_is_derived_from_the_budget() -> None:
    captured: dict[str, object] = {}

    def _create_stub(_cls: object, _host: str, **kwargs: object) -> tuple[object, object]:
        captured.update(kwargs)
        stub = MagicMock()
        stub.finish_overlay_recompute = AsyncMock(
            return_value=MagicMock(pruned_by_path=0, pruned_orphans=0, refused=""),
        )
        return stub, MagicMock()

    with patch("analysis_worker.branch_overlay.create_stub", _create_stub), patch(
        "analysis_worker.branch_overlay.close_channel_safely", AsyncMock(),
    ):
        await _finish(
            project_id="p", repo_id="r", branch="feat/x", overlay_id="o",
            keep=["a.py"], tip_sha="c1", base_sha="b1", base_branch="main",
        )

    # Read off the call, not off a grep for the helper: code that computes a deadline and then
    # passes something else would pass a grep and fail a user.
    deadline = captured["timeout"]
    assert isinstance(deadline, (int, float))
    assert deadline == deadline_for_budget(FINISH_RECOMPUTE_BUDGET_S)
    # The relationship, in both directions: the budget outranks the generic default, and the
    # transport outlives the budget so the SERVER's error is the one the caller sees.
    # `DEFAULT_GRPC_TIMEOUT_S` is `float | None` — an operator can switch the generic liveness
    # guard off entirely, and then there is nothing for the budget to outrank.
    assert DEFAULT_GRPC_TIMEOUT_S is None or DEFAULT_GRPC_TIMEOUT_S < FINISH_RECOMPUTE_BUDGET_S
    assert deadline > FINISH_RECOMPUTE_BUDGET_S
