"""A branch-mirror pass that leaves the clone behind its forge is COUNTED, by why.

Before this counter, a mirror that could not reach its forge said so in one log line an hour and
nowhere else. Production, the 72 hours to 2026-09-21: big-crm's forge refused the owner's token on
36 passes and cowork-gitlab-connector failed on 38, and nothing on any screen knew. ADR-115 made it
worse in one respect, knowingly: a pass that runs out of time now RETURNS with work deferred
instead of being cancelled by Temporal, so the activity-timeout alert no longer sees it either.

``ai_council_branch_mirror_incomplete_passes_total{clone, reason}`` is what
``BranchMirrorKeepsFallingBehind`` (prometheus-rules/clones.yml) reads. Every test drives the real
``populate_remote_branches`` against a real git with a ``file://`` origin, and reads the counter
from the registry the orchestrator's ``/metrics`` serves.

The second half is the defect the measurement found: ``refresh_branch_refs`` ran the mirror for
LOCAL repositories too. Their tree is the user's own checkout, reached through a symlink into the
read-only ``/projects`` mount, so every hourly pass failed ("Read-only file system") — and a
mirror is pointless there anyway, the branches are local heads already (KB 60ebcd7e). With the
counter in place that defect would have become a permanent false alarm.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from ai_council_shared.git_branches.refs import BranchReport
from orchestrator_service.activities import clone_repo as mod
from orchestrator_service.activities import sync_branches
from orchestrator_service.activities.forge_credentials import ForgeCredentialResult
from orchestrator_service.activities.sync_branches import ReposToSync, RepoToSync
from prometheus_client import REGISTRY

from tests.unit.test_orchestrator.test_the_branch_mirror_keeps_the_progress_it_makes import (
    PID,
    _git,
    _mirror,
    _Upstream,
    clone,  # noqa: F401 — fixture
    upstream,  # noqa: F401 — fixture
)

_METRIC = "ai_council_branch_mirror_incomplete_passes_total"


def _count(clone_label: str, reason: str) -> float | None:
    return REGISTRY.get_sample_value(_METRIC, {"clone": clone_label, "reason": reason})


@pytest.fixture
def label(clone: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:  # noqa: F811
    """The clone's label is its path under ``clones_dir``, made unique per test.

    The counter is one per PROCESS, so a label every test shares would carry series created by
    the tests before it — and "the series exists at zero" would pass on a mutant that never
    creates one (measured: it did, until this fixture moved ``clones_dir`` one level up).
    """
    monkeypatch.setattr(mod.settings, "clones_dir", tmp_path.parent)
    return f"{tmp_path.name}/clones/{PID}/repo"


def _counts(label: str) -> tuple[float, float]:
    return (_count(label, "git_failed") or 0.0, _count(label, "out_of_time") or 0.0)


@pytest.mark.asyncio
class TestAnIncompletePassIsCounted:
    async def test_a_forge_that_cannot_be_read_counts_as_git_failed(
        self, clone: Path, label: str, tmp_path: Path,  # noqa: F811
    ) -> None:
        """The big-crm shape: the forge does not answer the listing at all."""
        _git(clone, "config", "remote.origin.url", f"file://{tmp_path / 'nowhere.git'}")
        failed, late = _counts(label)

        outcome = await _mirror(clone)

        assert outcome.failures, "precondition: the pass must actually fail"
        assert _counts(label) == (failed + 1, late)

    async def test_a_pass_that_runs_out_of_time_counts_as_out_of_time(
        self, upstream: _Upstream, clone: Path, label: str,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """What ADR-115 turned from a Temporal cancellation into a quiet return."""
        for i in range(5):
            upstream.commit(f"feat/b{i}", f"b{i}")
        monkeypatch.setattr(mod, "_MIRROR_BATCH_REFS", 2)
        readings = iter([1_000.0, 0.0])
        monkeypatch.setattr(mod, "remaining", lambda: next(readings, 0.0))
        failed, late = _counts(label)

        outcome = await _mirror(clone)

        assert outcome.deferred and not outcome.failures, "precondition: deferred, not failed"
        assert _counts(label) == (failed, late + 1)

    async def test_a_failure_that_also_defers_is_counted_once_as_git_failed(
        self, upstream: _Upstream, clone: Path, label: str,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A failed batch puts its heads back into ``deferred``; the CAUSE is the failure, and
        one pass is one count — not one per symptom."""
        for i in range(3):
            upstream.commit(f"feat/c{i}", f"c{i}")

        async def _refused(*_a: object, **_k: object) -> tuple[int, str]:
            return 0, "git fetch failed: remote hung up"

        monkeypatch.setattr(mod, "_fetch_heads", _refused)
        failed, late = _counts(label)

        outcome = await _mirror(clone)

        assert outcome.failures and outcome.deferred, "precondition: both at once"
        assert _counts(label) == (failed + 1, late)

    async def test_a_complete_pass_is_measured_as_zero_not_absent(
        self, upstream: _Upstream, clone: Path, label: str,  # noqa: F811
    ) -> None:
        """Both series exist after any pass, so "0" is a measurement — every head arrived — and
        the first bad pass after a restart has a series to grow from."""
        upstream.commit("feat/ok", "ok")
        failed, late = _counts(label)

        outcome = await _mirror(clone)

        assert not outcome.failures and not outcome.deferred
        assert (failed, late) == (0.0, 0.0), "precondition: a label no earlier pass has used"
        assert _count(label, "git_failed") == 0.0, "absent, not zero: nothing was measured"
        assert _count(label, "out_of_time") == 0.0, "absent, not zero: nothing was measured"


class TestTheLabel:
    def test_a_clone_under_clones_dir_is_named_by_its_path_there(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(mod.settings, "clones_dir", tmp_path)

        assert mod.mirror_label(tmp_path / PID / "api") == f"{PID}/api"

    def test_anything_else_is_named_by_its_full_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(mod.settings, "clones_dir", tmp_path / "clones")

        assert mod.mirror_label(tmp_path / "elsewhere") == str(tmp_path / "elsewhere")


@pytest.mark.asyncio
class TestALocalRepositoryIsNeverMirrored:
    async def test_only_the_forge_repository_is_mirrored(self, tmp_path: Path) -> None:
        """The production layout: a local repository's slot is a symlink into the user's own
        checkout, a forge repository's slot is Council's clone."""
        clones = tmp_path / "clones"
        (clones / PID / "api" / ".git").mkdir(parents=True)
        checkout = tmp_path / "projects" / "connector"
        (checkout / ".git").mkdir(parents=True)
        (clones / PID / "connector").symlink_to(checkout)
        resolved = ReposToSync(
            repos=[
                RepoToSync(name="connector", repo_id="r-local", provider="local"),
                RepoToSync(name="api", repo_id="r-forge", provider="gitlab", provider_repo_id="7"),
            ],
            owner_user_id="owner-1",
        )
        mirror = AsyncMock(return_value=mod.MirrorOutcome())

        with patch.object(
            sync_branches, "_resolve_repos", AsyncMock(return_value=resolved),
        ), patch.object(
            sync_branches, "get_forge_push_credential",
            AsyncMock(return_value=ForgeCredentialResult(username="u", token="t")),
        ), patch.object(
            sync_branches, "list_branches", AsyncMock(return_value=BranchReport(refs=[])),
        ), patch.object(
            sync_branches, "populate_remote_branches", mirror,
        ), patch.object(sync_branches.settings, "clones_dir", str(clones)):
            await sync_branches.refresh_branch_refs(PID, "owner-1")

        mirrored = [call.args[0] for call in mirror.await_args_list]
        assert mirrored == [clones / PID / "api"], (
            f"mirrored {mirrored}: a local repository's tree is the user's own checkout on a "
            "read-only mount — mirroring it fails every pass and writes into a tree Council "
            "does not own"
        )
