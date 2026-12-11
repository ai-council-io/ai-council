"""The disk layout is read by one parser, and a task's HOME is not a stand (ADR-084).

Production, 2026-09-14: three listings in `dispatcher.py` each cut the `task-` prefix themselves,
so `task-<uuid>.claude` — the per-task agent home, a SIBLING of the stand — was read as a stand
whose id is `<uuid>.claude`. The sweep asked Council about that, state-service refused the
malformed UUID, the handler raised, and the whole answer failed; since an unanswered question
reclaims nothing, no orphan stand on that VM had been reclaimed for three days.

Every directory here is created by the SAME functions production composes paths with, so a test
cannot agree with a listing about a layout neither of them has.
"""

from __future__ import annotations

from pathlib import Path

from council_agent.task_id_validation import validate_task_id
from council_agent.work_dir_layout import (
    stand_path,
    stand_task_ids,
    task_home_path,
    task_id_of,
    tasks_on_disk,
)

_TASK = "04163f9c-4e72-4265-8fee-d976f6528001"


def _live_task(work_dir: Path, task_id: str = _TASK) -> tuple[Path, Path]:
    """A task as the agent leaves it on disk: a stand and, beside it, its home."""
    stand = stand_path(work_dir, task_id)
    home = task_home_path(work_dir, task_id)
    stand.mkdir(parents=True)
    home.mkdir(parents=True)
    return stand, home


class TestOneParserReadsBothShapes:
    def test_a_stand_name_carries_its_id(self) -> None:
        assert task_id_of(stand_path(Path("/w"), _TASK).name) == _TASK

    def test_a_home_name_carries_the_same_id_as_its_stand(self) -> None:
        """Not `<id>.claude` — the string production sent Council and nothing could answer."""
        assert task_id_of(task_home_path(Path("/w"), _TASK).name) == _TASK

    def test_a_name_that_is_not_a_task_carries_nothing(self) -> None:
        for name in ("task-", "taskfoo", ".condemned", "mcp.json", "task-.claude"):
            assert task_id_of(name) is None, name

    def test_a_name_whose_id_would_not_validate_carries_nothing(self) -> None:
        """The parser applies the whitelist every handler applies, so a path-traversal id is
        refused here rather than interpolated into a path by a caller who trusted the listing."""
        assert task_id_of("task-../../etc") is None
        assert task_id_of("task-a b") is None


class TestWhatTheDiskReports:
    def test_a_stand_and_its_home_are_one_task(self, tmp_path: Path) -> None:
        stand, home = _live_task(tmp_path)

        found = tasks_on_disk(tmp_path)

        assert [task.task_id for task in found] == [_TASK]
        assert found[0].stand == stand
        assert found[0].home == home

    def test_a_stand_is_a_stand(self, tmp_path: Path) -> None:
        _live_task(tmp_path)

        assert stand_task_ids(tmp_path) == [_TASK]

    def test_a_home_left_without_its_stand_is_still_reported(self, tmp_path: Path) -> None:
        """`DeleteTask` removed only the worktree until 2026-09-14, so a deleted task's plans and
        todos stayed on disk with nothing left to name them. A sweep listing stands alone can
        never reclaim those, which is why the home is reported on its own."""
        task_home_path(tmp_path, _TASK).mkdir(parents=True)

        found = tasks_on_disk(tmp_path)

        assert [(task.task_id, task.stand, task.home is not None) for task in found] == [
            (_TASK, None, True),
        ]
        assert stand_task_ids(tmp_path) == []

    def test_debris_beside_the_stands_is_not_a_task(self, tmp_path: Path) -> None:
        _live_task(tmp_path)
        (tmp_path / ".condemned").mkdir()
        (tmp_path / "task-").mkdir()
        (tmp_path / "mcp.json").write_text("{}")

        assert [task.task_id for task in tasks_on_disk(tmp_path)] == [_TASK]

    def test_a_file_named_like_a_stand_is_not_one(self, tmp_path: Path) -> None:
        stand_path(tmp_path, _TASK).write_text("not a directory")

        assert tasks_on_disk(tmp_path) == []

    def test_a_missing_work_dir_reports_nothing(self, tmp_path: Path) -> None:
        assert tasks_on_disk(tmp_path / "never-created") == []

    def test_every_id_the_disk_reports_is_one_a_handler_would_accept(
        self, tmp_path: Path,
    ) -> None:
        """Derived rather than enumerated: whatever a listing reports gets interpolated into
        paths and sent to Council, so the guarantee is about EVERY id it can ever report, not
        about the names this test happened to create."""
        _live_task(tmp_path)
        for name in ("task-..", "task-with space", "task-x.claude.bak", "task-.claude"):
            (tmp_path / name).mkdir()

        for task in tasks_on_disk(tmp_path):
            assert validate_task_id(task.task_id) is None, task.task_id


class TestAgeIsReadFromTheNewerHalf:
    def test_a_touched_home_keeps_an_old_stand_young(self, tmp_path: Path) -> None:
        """The age test keeps a sweep off a task that is still being set up. A stand whose home
        was written a moment ago is such a task, so the conservative half of the answer wins."""
        stand, home = _live_task(tmp_path)
        import os  # noqa: PLC0415 — one call, kept beside the assertion it serves

        os.utime(stand, (1_000_000, 1_000_000))

        task = tasks_on_disk(tmp_path)[0]

        assert task.newest_mtime() == home.stat().st_mtime
        assert task.newest_mtime() > 1_000_000
