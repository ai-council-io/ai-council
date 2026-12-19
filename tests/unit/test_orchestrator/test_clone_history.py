"""Managed history repair keeps its retry budget across real Git failures."""

from pathlib import Path

import pytest
from ai_council_shared.git_branches.reachability import shallow_boundaries
from ai_council_shared.work_allowance import allowance
from orchestrator_service.activities import clone_history
from orchestrator_service.activities.clone_history import HistoryFetch, deepen_managed_clone

from tests.unit.test_shared.test_infer_parent_incremental import _commit, _git, _repo


@pytest.mark.asyncio
async def test_history_fetch_reaches_the_source_again_after_persisted_backoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _repo(tmp_path)
    _git(source, "branch", "feature")
    _commit(source, "main")
    clone = tmp_path / "shallow"
    _git(source, "clone", "--depth=1", "--no-single-branch", source.as_uri(), str(clone))
    missing = (tmp_path / "missing").as_uri()
    _git(clone, "remote", "set-url", "origin", missing)
    request = HistoryFetch(["main", "feature"], "", "")
    before = await shallow_boundaries(clone)
    clock = 1_000.0
    monkeypatch.setattr(clone_history, "time", lambda: clock)

    for _ in range(3):
        assert "could not deepen clone history" in await deepen_managed_clone(clone, request)
    assert await shallow_boundaries(clone) == before

    _git(clone, "remote", "set-url", "origin", source.as_uri())
    assert not await deepen_managed_clone(clone, request)
    assert await shallow_boundaries(clone) == before
    clock += 24 * 3600 + 1
    assert not await deepen_managed_clone(clone, request)
    assert _git(clone, "merge-base", "origin/main", "origin/feature") == _git(source, "rev-parse", "feature")


@pytest.mark.asyncio
async def test_history_fetch_leaves_a_users_symlink_and_an_expiring_attempt_alone(tmp_path: Path) -> None:
    source = _repo(tmp_path)
    _commit(source, "main")
    clone = tmp_path / "shallow"
    _git(source, "clone", "--depth=1", source.as_uri(), str(clone))
    link = tmp_path / "users-tree"
    link.symlink_to(clone, target_is_directory=True)
    request = HistoryFetch(["main"], "", "")
    before = await shallow_boundaries(clone)

    assert not await deepen_managed_clone(link, request)
    with allowance(1):
        assert not await deepen_managed_clone(clone, request)
    assert await shallow_boundaries(clone) == before
