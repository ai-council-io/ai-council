"""Closing one branch-overlay recompute (ADR-061 B4.4, the wire).

The two halves — prune what no longer differs, then move the watermark — are one
call because the ORDER between them is the whole safety property:

* prune, then watermark: a crash in between leaves the watermark behind the
  overlay, so the next run rescans from an older commit. Wasteful, and it
  corrects itself.
* watermark, then prune: a crash in between leaves the overlay holding nodes for
  files that no longer differ, while the watermark claims it is current. Nothing
  ever revisits it. Silent, and permanent.

So these tests assert the order itself, not just that both happened.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.graph.v1 import FinishOverlayRecomputeRequest
from graph_service.servicer import GraphServiceImpl

PID = "11111111-1111-1111-1111-111111111111"
OVERLAY = f"{PID}::overlay/branch/r1/feat-x"


class _Recorder:
    """Records the sequence of domain calls the servicer makes."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.pruned = {"by_path": 3, "orphans": 2}
        self.keep_seen: list[str] | None = None
        self.sha_seen: str | None = None
        self.watermark_kwargs: dict[str, Any] = {}
        self.watermark_raises = False

    async def prune(self, _store: Any, *, overlay_id: str, keep_paths: list[str]):
        self.calls.append("prune")
        self.keep_seen = list(keep_paths)
        assert overlay_id == OVERLAY
        return dict(self.pruned)

    async def watermark(self, _store: Any, **kwargs: Any) -> None:
        self.calls.append("watermark")
        self.sha_seen = kwargs.get("sha")
        self.watermark_kwargs = dict(kwargs)
        if self.watermark_raises:
            raise RuntimeError("neo4j went away")


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> _Recorder:
    rec = _Recorder()
    monkeypatch.setattr("graph_service.branch_overlay_rpcs.overlay_prune.prune_overlay", rec.prune)
    monkeypatch.setattr(
        "graph_service.branch_overlay_rpcs.branches.set_overlay_watermark", rec.watermark,
    )
    return rec


@pytest.fixture
def servicer() -> GraphServiceImpl:
    repo = MagicMock()
    repo.query = AsyncMock(return_value=[])
    return GraphServiceImpl(repository=repo)


def _req(**over: Any) -> FinishOverlayRecomputeRequest:
    fields: dict[str, Any] = {
        "project_id": PID,
        "repo_id": "r1",
        "branch": "feat/x",
        "overlay_id": OVERLAY,
        "keep_paths": ["api/x.py", "api/y.py"],
        "tip_sha": "abc123",
    }
    fields.update(over)
    return FinishOverlayRecomputeRequest(**fields)


@pytest.mark.asyncio
class TestTheOrder:
    async def test_the_prune_happens_before_the_watermark(
        self, servicer: GraphServiceImpl, recorder: _Recorder,
    ) -> None:
        await servicer.finish_overlay_recompute(_req())

        assert recorder.calls == ["prune", "watermark"]

    async def test_a_failed_watermark_does_not_undo_the_prune(
        self, servicer: GraphServiceImpl, recorder: _Recorder,
    ) -> None:
        """The safe direction: the overlay is clean and the watermark is behind,
        so the next run simply redoes the work."""
        recorder.watermark_raises = True

        with pytest.raises(RuntimeError):
            await servicer.finish_overlay_recompute(_req())

        assert recorder.calls == ["prune", "watermark"]


@pytest.mark.asyncio
class TestWhatIsRefused:
    async def test_no_tip_prunes_nothing(
        self, servicer: GraphServiceImpl, recorder: _Recorder,
    ) -> None:
        """Without a commit to record, pruning would leave an overlay that was
        just trimmed and a watermark that cannot say from what — every later run
        would trim it again from the same stale base."""
        resp = await servicer.finish_overlay_recompute(_req(tip_sha=""))

        assert recorder.calls == []
        assert resp.refused
        assert (resp.pruned_by_path, resp.pruned_orphans) == (0, 0)

    async def test_no_overlay_id_prunes_nothing(
        self, servicer: GraphServiceImpl, recorder: _Recorder,
    ) -> None:
        """An empty overlay id is not 'the whole project' — it is a bug, and
        acting on it would prune against the base graph."""
        resp = await servicer.finish_overlay_recompute(_req(overlay_id=""))

        assert recorder.calls == []
        assert resp.refused

    async def test_a_missing_project_or_branch_is_refused(
        self, servicer: GraphServiceImpl, recorder: _Recorder,
    ) -> None:
        resp = await servicer.finish_overlay_recompute(_req(branch=""))

        assert recorder.calls == []
        assert resp.refused


@pytest.mark.asyncio
class TestWhatIsPassedThrough:
    async def test_the_keep_set_reaches_the_prune_verbatim(
        self, servicer: GraphServiceImpl, recorder: _Recorder,
    ) -> None:
        await servicer.finish_overlay_recompute(_req())

        assert recorder.keep_seen == ["api/x.py", "api/y.py"]

    async def test_an_empty_keep_set_is_honoured_not_treated_as_missing(
        self, servicer: GraphServiceImpl, recorder: _Recorder,
    ) -> None:
        """"The branch no longer differs from its base" is a real answer, and the
        overlay must then be emptied. Reading it as 'no data' would leave a dead
        overlay describing changes that are gone."""
        resp = await servicer.finish_overlay_recompute(_req(keep_paths=[]))

        assert recorder.keep_seen == []
        assert not resp.refused

    async def test_the_counts_come_back(
        self, servicer: GraphServiceImpl, recorder: _Recorder,
    ) -> None:
        resp = await servicer.finish_overlay_recompute(_req())

        assert (resp.pruned_by_path, resp.pruned_orphans) == (3, 2)

    async def test_the_recorded_commit_is_the_branch_tip(
        self, servicer: GraphServiceImpl, recorder: _Recorder,
    ) -> None:
        await servicer.finish_overlay_recompute(_req(tip_sha="deadbeef"))

        assert recorder.sha_seen == "deadbeef"


class TestTheRecipeComesFromTheBuilder:
    """Which VERSION of the analysis built this overlay, recorded from the worker.

    Staleness had two axes and both were about where the commits stand, so a
    change to the building code moved no sha, marked nothing stale and never
    reached the data. The third axis fixes that only if the value is the
    BUILDER's — see `ai_council_shared.overlay_recipe`.
    """

    @pytest.mark.asyncio
    async def test_the_worker_s_recipe_is_what_gets_stored(
        self, servicer: GraphServiceImpl, recorder: _Recorder,
    ) -> None:
        """The discriminating input: a recipe this server would never choose.

        A server stamping its own constant passes any test that sends the
        current one, and fails only here. That substitution is the one direction
        of this axis that fails silently — the server is a separate image from
        the worker, so one release ahead it would vouch for a build it did not
        do, and the overlay would never be recomputed.
        """
        await servicer.finish_overlay_recompute(_req(recipe="built-by-an-older-worker"))

        assert recorder.watermark_kwargs["recipe"] == "built-by-an-older-worker"

    @pytest.mark.asyncio
    async def test_an_absent_recipe_is_passed_through_as_absent(
        self, servicer: GraphServiceImpl, recorder: _Recorder,
    ) -> None:
        """An older worker sends nothing, and nothing is what must be stored.

        Substituting a value here — the current constant, or any default — would
        claim the overlay was built under rules nobody checked. Empty reads as
        "recompute" downstream, which is the safe direction and self-corrects
        once both halves are deployed.
        """
        await servicer.finish_overlay_recompute(_req())

        assert recorder.watermark_kwargs["recipe"] == ""

    @pytest.mark.asyncio
    async def test_the_recipe_travels_on_the_same_call_as_the_prune(
        self, servicer: GraphServiceImpl, recorder: _Recorder,
    ) -> None:
        """The control for the two above: they assert what the watermark RECEIVED,
        which proves nothing if the watermark never ran. Order is this file's
        subject, so the recipe must not have arrived by some other route."""
        await servicer.finish_overlay_recompute(_req(recipe="r9"))

        assert recorder.calls == ["prune", "watermark"]
