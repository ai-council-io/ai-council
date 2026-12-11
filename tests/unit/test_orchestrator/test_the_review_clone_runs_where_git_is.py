"""The producer for `resolvable_shas`, and the one service that can host it.

`accept_material` refuses with `BASE_NOT_RESOLVED` when the hook's named base is
not reachable in Council's own review clone. Until this activity existed that
refusal had no production producer at all, so it reported OUR missing clone as
the developer's bad sha — correct and useless.

**The obvious home does not work, and it was measured before the code was
written** (2026-09-02, live install)::

    orchestrator       git=yes   /clones=rw     <- the only service that can
    mcp-server         git=no    /clones=none   <- where accept_material lives
    api-gateway        git=no    /clones=none
    agent-job-worker   host runtime, no container

Built beside `accept_material` it would have shipped green and failed on its
first real call, for two independent runtime reasons at once.

**What this file does NOT cover.** There is no caller: the road is MCP tool ->
api-gateway -> an orchestrator RPC -> this activity, and only the last hop
exists. The gap is the RPC, not a flag, which is why it is a line here rather
than a silence.
"""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from ai_council_shared.review_material import (
    REVIEW_MATERIAL_TIMEOUT_SECONDS,
    MaterialClone,
)
from ai_council_shared.staging import REVIEW_MATERIAL_AREA, StagingArea
from orchestrator_service.activities import review_material as module
from orchestrator_service.activities.review_material import (
    RESOLVE_REVIEW_BASES_START_TO_CLOSE_SECONDS,
    resolve_review_bases,
)


@pytest.mark.asyncio
class TestWhatItHandsBack:
    async def test_the_three_answers_stay_apart_on_the_wire(
        self, tmp_path: Path,
    ) -> None:
        """A dict crosses the Temporal boundary, and folding any two of these
        loses the distinction the module exists for: "not found however deep we
        dug" and "could not ask" are different facts about the same empty set.
        """
        seen: dict[str, Any] = {}

        async def _fake(area: StagingArea, *segments: str, **kwargs: Any) -> MaterialClone:
            seen["root"] = area.path(*segments)
            seen["wanted"] = kwargs["wanted"]
            return MaterialClone(
                resolvable=frozenset({"b" * 40}),
                unresolved_reason="not reachable within 64 commits: aaa",
                unreadable_reason="",
                deepened=True,
            )

        with patch.object(module, "ensure_material", _fake), \
                patch.object(module.settings, "clones_dir", tmp_path):
            out = await resolve_review_bases("pid", "rid", "file:///x", ["b" * 40])

        assert out["resolvable"] == ["b" * 40]
        assert "64 commits" in out["unresolved_reason"]
        assert out["unreadable_reason"] == ""
        assert out["deepened"] is True

    async def test_a_reason_that_could_not_ask_stays_in_its_own_key(
        self, tmp_path: Path,
    ) -> None:
        """The discriminating input for the two reasons, and the first draft
        lacked it.

        Every other case here returns an EMPTY `unreadable_reason`, so a
        version folding the two into one key answers identically — measured, the
        fold stayed green. Only a run that could not ask separates them, and the
        caller acts differently on each: "dig deeper or check the sha" versus
        "the fetch never happened".
        """
        async def _fake(area: StagingArea, *segments: str, **kwargs: Any) -> MaterialClone:
            return MaterialClone(
                resolvable=frozenset(),
                unresolved_reason="",
                unreadable_reason="could not fetch file:///x: no such repository",
            )

        with patch.object(module, "ensure_material", _fake), \
                patch.object(module.settings, "clones_dir", tmp_path):
            out = await resolve_review_bases("pid", "rid", "file:///x", ["a" * 40])

        assert out["unresolved_reason"] == "", (
            "a fetch that never happened was reported as 'looked and did not "
            "find it', which sends the reader to check a sha that was never asked about"
        )
        assert "could not fetch" in out["unreadable_reason"]

    async def test_the_path_is_composed_inside_the_review_area(
        self, tmp_path: Path,
    ) -> None:
        """The activity's arguments are SEGMENTS, never a directory.

        This is the acceptance criterion "a review run does not touch the
        analysis clone" arriving at the caller: a project id cannot name
        `<clones>/<pid>/<repo>` because it is not used as a path here.
        """
        seen: dict[str, Any] = {}

        async def _fake(area: StagingArea, *segments: str, **kwargs: Any) -> MaterialClone:
            seen["root"] = area.path(*segments)
            return MaterialClone(resolvable=frozenset())

        with patch.object(module, "ensure_material", _fake), \
                patch.object(module.settings, "clones_dir", tmp_path):
            await resolve_review_bases("pid", "rid", "file:///x", ["a" * 40])

        root = seen["root"]
        assert REVIEW_MATERIAL_AREA in root.parts, (
            f"{root} is not inside the review material area — the analysis "
            f"clone lives one level up under the same volume"
        )
        assert root == tmp_path / REVIEW_MATERIAL_AREA / "pid" / "rid"


def test_the_activity_offers_no_way_to_name_a_directory() -> None:
    """Derived from the signature. A `Path` parameter here would let a caller
    hand `repo_tree(clones_dir, project_id, repo_name)` straight in, and the
    `git init` + fetch that follows would land in a live analysis clone."""
    params = inspect.signature(resolve_review_bases).parameters
    assert len(params) >= 3, "the signature read as nearly empty"
    directories = [n for n, p in params.items() if "Path" in str(p.annotation)]
    assert not directories, f"{directories} can name a directory"


def test_the_temporal_cap_is_derived_from_the_fetch_bound_not_restated() -> None:
    """Identity, not arithmetic — and the arithmetic version was decorative.

    The first draft asserted `cap > bound` and `cap - bound == 30`. Both pass
    over `cap = 330.0` written as its own literal, which is precisely the drift
    the rule exists to stop: two numbers that agree today and move apart on the
    first change to either. Measured — that mutation stayed GREEN.

    So the assertion reads the SOURCE and requires the constant to be built from
    the shared bound, the same technique the persona-roster gate uses. The value
    checks below stay as a floor: a derivation that produced something shorter
    than the work it wraps would still be wrong.
    """
    source = Path(module.__file__).read_text()
    assignment = next(
        line for line in source.splitlines()
        if line.startswith("RESOLVE_REVIEW_BASES_START_TO_CLOSE_SECONDS")
    )
    assert "REVIEW_MATERIAL_TIMEOUT_SECONDS" in assignment, (
        f"the Temporal cap is a literal of its own ({assignment.strip()}); two "
        f"numbers that agree today drift on the first change to either"
    )
    assert RESOLVE_REVIEW_BASES_START_TO_CLOSE_SECONDS > REVIEW_MATERIAL_TIMEOUT_SECONDS, (
        "a Temporal cap at or below the fetch bound kills the fetch mid-deepen "
        "and reports a timeout that names the wrong layer"
    )


def test_it_is_registered_with_the_worker() -> None:
    """Wired and not registered is the shape that passed every unit test and
    failed inside a sweep a human had triggered — closed once for the branch
    activities, and the same hole is open for every new one."""
    from orchestrator_service.worker import OPEN_ACTIVITIES

    # The registered OBJECT, not a name in a file: an import of the name alone
    # would pass a text check, and a stale copy of the function would not pass this.
    assert module.resolve_review_bases in OPEN_ACTIVITIES, (
        "resolve_review_bases is wired into a workflow but NOT among the worker's activities, "
        "so a caller fails with 'activity not registered' at runtime"
    )
