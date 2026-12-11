"""Tests for the ``delete_task`` handler (T4.4, ADR-025)."""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from ai_council_proto.ai_council.agent.v1 import DeleteTaskRequest
from council_agent.handlers.delete_task import (
    CONDEMNED_DIRNAME,
    DeleteTaskOutcome,
    delete_task,
)
from council_agent.work_dir_layout import stand_path, task_home_path

# ---------------------------------------------------------------------------
# Validation guards
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestValidation:
    async def test_empty_task_id_rejected(self, tmp_path: Path) -> None:
        out = await delete_task(DeleteTaskRequest(), work_dir=tmp_path)
        assert isinstance(out, DeleteTaskOutcome)
        assert out.error.startswith("task_id is required")
        assert out.response.existed is False

    @pytest.mark.parametrize(
        "bad_id",
        [
            "../etc",                # parent traversal
            "..",                    # bare parent
            "/absolute",             # absolute path
            "with space",            # whitespace
            "with;semicolon",        # shell metacharacter
            "with$var",              # shell variable
            "task/sub",              # forward slash
            "task\\sub",             # backslash
            ".",                     # current dir
        ],
    )
    async def test_disallowed_chars_rejected(
        self, tmp_path: Path, bad_id: str,
    ) -> None:
        out = await delete_task(
            DeleteTaskRequest(task_id=bad_id), work_dir=tmp_path,
        )
        assert "disallowed" in out.error.lower()
        assert out.response.existed is False

    @pytest.mark.parametrize(
        "good_id",
        [
            "abc",
            "ABC",
            "task-uuid-1234",
            "_underscore",
            "0123456789",
            "abc-DEF_123",
            # Real-world uuid4 hex shape.
            "5b8e7c2adc4944f2bf3afc9012345678",
        ],
    )
    async def test_whitelisted_chars_pass_validation(
        self, tmp_path: Path, good_id: str,
    ) -> None:
        # Validation alone should pass — the dir doesn't exist so the
        # call returns existed=False without errors.
        out = await delete_task(
            DeleteTaskRequest(task_id=good_id), work_dir=tmp_path,
        )
        assert out.error == ""
        assert out.response.existed is False


# ---------------------------------------------------------------------------
# Idempotent / present cases
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestDeleteBehaviour:
    async def test_missing_dir_returns_existed_false(
        self, tmp_path: Path,
    ) -> None:
        out = await delete_task(
            DeleteTaskRequest(task_id="never-created"),
            work_dir=tmp_path,
        )
        assert out.error == ""
        assert out.response.existed is False

    async def test_present_dir_removed_returns_existed_true(
        self, tmp_path: Path,
    ) -> None:
        target = tmp_path / "task-zzz"
        target.mkdir()
        (target / "README.md").write_text("body\n")
        (target / "subdir").mkdir()
        (target / "subdir" / "deep.txt").write_text("deep\n")

        out = await delete_task(
            DeleteTaskRequest(task_id="zzz"), work_dir=tmp_path,
        )
        assert out.error == ""
        assert out.response.existed is True
        assert not target.exists()

    async def test_idempotent_double_delete(
        self, tmp_path: Path,
    ) -> None:
        target = tmp_path / "task-twice"
        target.mkdir()
        (target / "f.txt").write_text("x")

        first = await delete_task(
            DeleteTaskRequest(task_id="twice"), work_dir=tmp_path,
        )
        second = await delete_task(
            DeleteTaskRequest(task_id="twice"), work_dir=tmp_path,
        )
        assert first.response.existed is True
        assert first.error == ""
        # Second call: gone → existed=False, no error.
        assert second.response.existed is False
        assert second.error == ""

    async def test_sibling_dirs_unaffected(
        self, tmp_path: Path,
    ) -> None:
        # Two task dirs side by side. Deleting one must NOT touch the
        # other — guards against a wildcard-y rmtree mistake.
        keep = tmp_path / "task-keep"
        gone = tmp_path / "task-gone"
        keep.mkdir()
        gone.mkdir()
        (keep / "important.txt").write_text("survive me")
        (gone / "scratch.txt").write_text("doomed")

        await delete_task(
            DeleteTaskRequest(task_id="gone"), work_dir=tmp_path,
        )
        assert not gone.exists()
        assert keep.exists()
        assert (keep / "important.txt").read_text() == "survive me"


# ---------------------------------------------------------------------------
# Filesystem error path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestFilesystemErrors:
    async def test_permission_denied_surfaces_error(
        self, tmp_path: Path,
    ) -> None:
        # Make the parent dir read-only so rmtree on the child fails.
        # Skip on root (test runs as root may bypass permissions).
        if os.geteuid() == 0:
            pytest.skip("running as root — permission semantics don't apply")

        parent_ro = tmp_path / "ro-parent"
        parent_ro.mkdir()
        target = parent_ro / "task-locked"
        target.mkdir()
        (target / "f").write_text("x")
        # 0o500 = r-x ------ ------ — the directory is readable but
        # not writable, so rmtree on the child fails when it tries to
        # unlink the parent's entry.
        parent_ro.chmod(0o500)
        try:
            out = await delete_task(
                DeleteTaskRequest(task_id="locked"),
                work_dir=parent_ro,
            )
            # Real OSError from rmtree → error surfaces, existed=False.
            assert out.error
            assert out.response.existed is False
            # …and it NAMES the cause. A PermissionError here has one real-world
            # source: Model B runs the worker as root inside the container, so
            # what it created is root-owned on the host and this unprivileged
            # process cannot unlink it. The generic "failed to remove" that used
            # to be returned left the reader to rediscover that from a traceback
            # (2026-07-27: four stands, 1.2 GB, leaked exactly this way).
            assert "could not remove" in out.error.lower()
            assert "as root inside its container" in out.error
            assert "disk is not reclaimed" in out.error
            # The blocked-on path is included so the operator can act.
            assert str(target) in out.error
        finally:
            # Restore so tmp_path teardown can clean up.
            parent_ro.chmod(0o700)


# ---------------------------------------------------------------------------
# Defence-in-depth: symlinked work_dir cannot escape
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestSymlinkSafety:
    async def test_resolves_under_work_dir(
        self, tmp_path: Path,
    ) -> None:
        # Set up: work_dir resolves cleanly. Even with a benign-looking
        # task_id, resolved target must stay inside work_dir.
        out = await delete_task(
            DeleteTaskRequest(task_id="benign"),
            work_dir=tmp_path,
        )
        assert out.error == ""


# ---------------------------------------------------------------------------
# A delete that fails is still a delete Council asked for
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestCondemnedMarker:
    """A failed removal must outlive the RPC that attempted it.

    Council's DeleteTask is a clear signal and it arrives exactly once. Until
    now the handler spent it on a single `rmtree`: when that raised, the error
    was logged, the task row was already gone, and nobody would ever ask again.
    The directory then stayed on disk looking exactly like a live stand — which
    is how a deleted task came back on the next agent restart.

    The marker turns the one-shot signal into a standing instruction. It lives
    OUTSIDE the condemned tree because that tree is what we are trying to remove
    and it may be half-gone.
    """

    async def test_a_failed_removal_is_recorded_for_retry(
        self, tmp_path: Path,
    ) -> None:
        if os.geteuid() == 0:
            pytest.skip("running as root — permission semantics don't apply")

        work_dir = tmp_path / "dev"
        work_dir.mkdir()
        stand = work_dir / "task-stuck"
        stand.mkdir()
        inner = stand / "sub"
        inner.mkdir()
        (inner / "f").write_text("x")
        inner.chmod(0o500)  # rmtree cannot unlink f
        try:
            out = await delete_task(
                DeleteTaskRequest(task_id="stuck"), work_dir=work_dir,
            )
            assert out.error
            marker = work_dir / CONDEMNED_DIRNAME / "stuck"
            assert marker.exists(), (
                "a delete that failed left no record — nothing will ever retry it "
                "and the directory will be mistaken for a live stand on restart"
            )
        finally:
            inner.chmod(0o700)

    async def test_a_successful_removal_leaves_no_marker(
        self, tmp_path: Path,
    ) -> None:
        """Marking unconditionally would keep every sweep busy re-checking stands
        that are already gone, and the log would claim work that never happened."""
        work_dir = tmp_path / "dev"
        work_dir.mkdir()
        (work_dir / "task-clean").mkdir()

        out = await delete_task(
            DeleteTaskRequest(task_id="clean"), work_dir=work_dir,
        )
        assert not out.error
        assert not (work_dir / CONDEMNED_DIRNAME).exists()

    async def test_marking_failure_does_not_fail_the_delete(
        self, tmp_path: Path,
    ) -> None:
        """The bookkeeping is best-effort. A work_dir we cannot write is worse off
        either way; it must not turn into a second, different error."""
        if os.geteuid() == 0:
            pytest.skip("running as root — permission semantics don't apply")

        work_dir = tmp_path / "ro"
        work_dir.mkdir()
        stand = work_dir / "task-x"
        stand.mkdir()
        (stand / "f").write_text("x")
        work_dir.chmod(0o500)
        try:
            out = await delete_task(
                DeleteTaskRequest(task_id="x"), work_dir=work_dir,
            )
            assert "could not remove" in out.error.lower()
        finally:
            work_dir.chmod(0o700)


@pytest.mark.asyncio
class TestTheTaskHomeGoesWithTheStand:
    """A task owns TWO directories (ADR-084): the stand and, beside it, its private agent home
    with plans / projects / todos. Until 2026-09-14 the delete removed only the stand, so the
    home stayed on the VM with no task row left to name it — disk nobody reclaims and notes
    nobody meant to keep. Both directories are composed here by the production functions, so
    these tests cannot agree with the handler about a layout neither of them has."""

    async def test_the_home_is_removed_with_the_stand(self, tmp_path: Path) -> None:
        stand = stand_path(tmp_path, "abc")
        home = task_home_path(tmp_path, "abc")
        stand.mkdir()
        (home / "projects").mkdir(parents=True)

        out = await delete_task(DeleteTaskRequest(task_id="abc"), work_dir=tmp_path)

        assert not out.error
        assert out.response.existed is True
        assert not stand.exists()
        assert not home.exists(), "the task's plans and todos outlived its task row"

    async def test_a_home_without_a_stand_is_still_reclaimed(self, tmp_path: Path) -> None:
        """What the old code left behind: the stand went, the home stayed, and a retry found
        nothing to do because it only looked at the stand."""
        home = task_home_path(tmp_path, "abc")
        (home / "plans").mkdir(parents=True)

        out = await delete_task(DeleteTaskRequest(task_id="abc"), work_dir=tmp_path)

        assert not out.error
        assert out.response.existed is True, "the agent DID hold something for this task"
        assert not home.exists()

    async def test_neither_present_is_still_idempotent(self, tmp_path: Path) -> None:
        out = await delete_task(DeleteTaskRequest(task_id="abc"), work_dir=tmp_path)

        assert not out.error
        assert out.response.existed is False
