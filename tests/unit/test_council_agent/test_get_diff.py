"""Tests for the ``get_diff`` handler (T4.6, ADR-025)."""
from __future__ import annotations

import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from ai_council_proto.ai_council.agent.v1 import GetDiffRequest
from council_agent.git_unpushed import (
    BASIS_BRANCH_ABSENT,
    BASIS_REMOTE_REF,
    BASIS_UNKNOWN,
    BASIS_UPSTREAM,
)
from council_agent.handlers import get_diff as gd
from council_agent.handlers.get_diff import (
    GetDiffOutcome,
    _parse_name_status,
    _parse_numstat,
    get_diff,
)

# ---------------------------------------------------------------------------
# Fixtures — build a real git repo with a known commit history + edits
# ---------------------------------------------------------------------------


def _run_git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.test",
        "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.test",
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
    }
    result = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True,
        check=False, env=env,
    )
    assert result.returncode == 0, (
        f"git {args} failed: stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    return result.stdout.strip()


@pytest.fixture
def task_repo(tmp_path: Path) -> Iterator[tuple[Path, Path, str]]:
    """Build ``<tmp>/work/task-abc`` as a git repo with one commit.

    Returns ``(work_dir, task_dir, base_sha)`` — base_sha is HEAD of
    the single commit, suitable for use as the diff anchor.
    """
    work_dir = tmp_path / "work"
    task_dir = work_dir / "task-abc"
    task_dir.mkdir(parents=True)
    _run_git(task_dir, "init", "--initial-branch=main")
    (task_dir / "README.md").write_text("hello\n")
    (task_dir / "src.py").write_text("def f():\n    return 1\n")
    _run_git(task_dir, "add", "README.md", "src.py")
    _run_git(task_dir, "commit", "-m", "initial")
    base_sha = _run_git(task_dir, "rev-parse", "HEAD")
    yield work_dir, task_dir, base_sha


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestValidation:
    async def test_empty_task_id_rejected(self, tmp_path: Path) -> None:
        out = await get_diff(GetDiffRequest(), work_dir=tmp_path)
        assert isinstance(out, GetDiffOutcome)
        assert "task_id" in out.error

    async def test_disallowed_task_id_rejected(self, tmp_path: Path) -> None:
        out = await get_diff(
            GetDiffRequest(task_id="../etc"), work_dir=tmp_path,
        )
        assert "disallowed" in out.error.lower()

    async def test_missing_task_dir_rejected(self, tmp_path: Path) -> None:
        out = await get_diff(
            GetDiffRequest(task_id="ghost"), work_dir=tmp_path,
        )
        assert "does not exist" in out.error

    async def test_non_git_dir_rejected(self, tmp_path: Path) -> None:
        # Make the dir but no .git inside.
        target = tmp_path / "task-no-git"
        target.mkdir()
        (target / "f.txt").write_text("x")
        out = await get_diff(
            GetDiffRequest(task_id="no-git"), work_dir=tmp_path,
        )
        assert "not a git repo" in out.error


# ---------------------------------------------------------------------------
# Real git diff cases
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestDiffAgainstHead:
    async def test_clean_repo_yields_empty_diff(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        work_dir, _task_dir, _ = task_repo
        out = await get_diff(
            GetDiffRequest(task_id="abc"), work_dir=work_dir,
        )
        assert out.error == ""
        assert out.response.diff == ""
        assert out.response.files_changed == 0
        assert out.response.lines_added == 0
        assert out.response.lines_removed == 0
        # T-WD-005 — identity always populated, even on a clean repo.
        # head_sha = HEAD's SHA-1 hex (40 chars).
        assert len(out.response.head_sha) == 40
        # working_tree_hash = sha256 of porcelain output (64 hex chars).
        assert len(out.response.working_tree_hash) == 64
        assert list(out.response.files) == []

    async def test_modified_file_appears_with_counters(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        work_dir, task_dir, _ = task_repo
        # Modify src.py: change return value + add a line.
        (task_dir / "src.py").write_text(
            "def f():\n    return 42\n    # extra\n",
        )
        out = await get_diff(
            GetDiffRequest(task_id="abc"), work_dir=work_dir,
        )
        assert out.error == ""
        assert "src.py" in out.response.diff
        assert "-    return 1" in out.response.diff
        assert "+    return 42" in out.response.diff
        # 1 file, +2 lines, -1 line.
        assert out.response.files_changed == 1
        assert out.response.lines_added == 2
        assert out.response.lines_removed == 1
        # T-WD-005 — per-file entry mirrors the aggregate counters.
        assert len(out.response.files) == 1
        only = out.response.files[0]
        assert only.path == "src.py"
        assert only.lines_added == 2
        assert only.lines_removed == 1
        assert only.is_untracked is False
        # Working-tree mutation invalidated the porcelain hash compared
        # to a clean repo; only meaningful as «non-empty», but the
        # length invariant still holds.
        assert len(out.response.working_tree_hash) == 64

    async def test_default_anchor_is_head_not_committed_history(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        # Add a commit on top of base; with empty base_commit (anchor=HEAD)
        # the diff should be EMPTY because HEAD just moved with the new commit.
        work_dir, task_dir, _ = task_repo
        (task_dir / "added.txt").write_text("new\n")
        _run_git(task_dir, "add", "added.txt")
        _run_git(task_dir, "commit", "-m", "second")

        out = await get_diff(
            GetDiffRequest(task_id="abc"), work_dir=work_dir,
        )
        assert out.error == ""
        # No working-tree changes since the new HEAD.
        assert out.response.diff == ""
        assert out.response.files_changed == 0


@pytest.mark.asyncio
class TestDiffAgainstBaseCommit:
    async def test_anchor_to_clone_sha_captures_committed_changes(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        # Add a commit on top of base — diffing against base_sha should
        # show that committed change.
        work_dir, task_dir, base_sha = task_repo
        (task_dir / "added.txt").write_text("alpha\nbeta\n")
        _run_git(task_dir, "add", "added.txt")
        _run_git(task_dir, "commit", "-m", "second")

        out = await get_diff(
            GetDiffRequest(task_id="abc", base_commit=base_sha),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert "added.txt" in out.response.diff
        assert out.response.files_changed == 1
        assert out.response.lines_added == 2

    async def test_bad_base_commit_surfaces_clean_error(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        work_dir, _task_dir, _ = task_repo
        out = await get_diff(
            GetDiffRequest(
                task_id="abc",
                base_commit="0123456789abcdef0123456789abcdef01234567",
            ),
            work_dir=work_dir,
        )
        # git emits a "bad revision" or "unknown revision" error to stderr.
        assert "git diff failed" in out.error
        assert out.response.diff == ""


# ---------------------------------------------------------------------------
# Untracked-file appending
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestIncludeUntracked:
    async def test_untracked_appended_when_flag_set(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        work_dir, task_dir, _ = task_repo
        (task_dir / "scratch.txt").write_text("draft\nwip\n")

        out = await get_diff(
            GetDiffRequest(task_id="abc", include_untracked=True),
            work_dir=work_dir,
        )
        assert out.error == ""
        # Synthetic new-file diff for the untracked path.
        assert "diff --git a/scratch.txt b/scratch.txt" in out.response.diff
        assert "new file mode 100644" in out.response.diff
        assert "+draft" in out.response.diff
        assert "+wip" in out.response.diff
        assert out.response.files_changed == 1
        assert out.response.lines_added == 2
        # T-WD-005 — untracked file surfaces as a DiffFileEntry with
        # the flag set so Council can distinguish «new file» from
        # «edited tracked file» without inspecting the diff body.
        assert len(out.response.files) == 1
        only = out.response.files[0]
        assert only.path == "scratch.txt"
        assert only.lines_added == 2
        assert only.lines_removed == 0
        assert only.is_untracked is True

    async def test_untracked_omitted_when_flag_unset(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        work_dir, task_dir, _ = task_repo
        (task_dir / "scratch.txt").write_text("draft\n")

        out = await get_diff(
            GetDiffRequest(task_id="abc"),  # include_untracked defaults False
            work_dir=work_dir,
        )
        assert out.error == ""
        assert "scratch.txt" not in out.response.diff
        assert out.response.files_changed == 0

    async def test_untracked_binary_emits_placeholder_not_content(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        work_dir, task_dir, _ = task_repo
        (task_dir / "blob.bin").write_bytes(b"\x00\x01\x02hello\xff")

        out = await get_diff(
            GetDiffRequest(task_id="abc", include_untracked=True),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert "blob.bin" in out.response.diff
        assert "Binary files" in out.response.diff
        # Binary files contribute 1 to file count, 0 to lines_added.
        assert out.response.files_changed == 1
        assert out.response.lines_added == 0

    async def test_empty_untracked_file_emits_header_only(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        work_dir, task_dir, _ = task_repo
        (task_dir / "empty.txt").touch()

        out = await get_diff(
            GetDiffRequest(task_id="abc", include_untracked=True),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert "diff --git a/empty.txt b/empty.txt" in out.response.diff
        # No @@ hunk for a 0-byte file.
        assert "@@" not in out.response.diff.split("empty.txt")[-1]
        assert out.response.files_changed == 1
        assert out.response.lines_added == 0

    async def test_no_trailing_newline_marker_emitted(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        work_dir, task_dir, _ = task_repo
        (task_dir / "noeol.txt").write_text("line1\nline2")  # no trailing \n

        out = await get_diff(
            GetDiffRequest(task_id="abc", include_untracked=True),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert r"\ No newline at end of file" in out.response.diff


# ---------------------------------------------------------------------------
# Staged-only mode (`git diff --cached`)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestStagedOnly:
    """SuggestCommitMessage flow: diff must reflect ONLY the index —
    what ``git commit`` would actually include — not the broader
    working tree.  Without this, the LLM drafts bullets describing
    files the operator deliberately excluded from the commit.
    """

    async def test_staged_only_excludes_unstaged_edits(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        import subprocess

        work_dir, task_dir, _ = task_repo
        # Modify two files; stage only one.
        seed = task_dir / "seed.txt"
        seed.write_text("staged change\n")
        subprocess.run(  # noqa: S603, S607 — test fixture
            ["git", "add", "seed.txt"], cwd=task_dir, check=True,
        )
        other = task_dir / "other.txt"
        other.write_text("unstaged change\n")
        subprocess.run(  # noqa: S603, S607
            ["git", "add", "other.txt"], cwd=task_dir, check=True,
        )
        subprocess.run(  # noqa: S603, S607
            ["git", "commit", "-m", "baseline", "-q"],
            cwd=task_dir, check=True,
        )
        # Now both files exist in index/HEAD. Edit both; stage only seed.
        seed.write_text("seed v2\n")
        other.write_text("other v2\n")
        subprocess.run(  # noqa: S603, S607
            ["git", "add", "seed.txt"], cwd=task_dir, check=True,
        )

        # Working-tree diff: BOTH appear.
        out_wt = await get_diff(
            GetDiffRequest(task_id="abc"),
            work_dir=work_dir,
        )
        assert "seed.txt" in out_wt.response.diff
        assert "other.txt" in out_wt.response.diff

        # Staged-only diff: only seed.
        out_staged = await get_diff(
            GetDiffRequest(task_id="abc", staged_only=True),
            work_dir=work_dir,
        )
        assert out_staged.error == ""
        assert "seed.txt" in out_staged.response.diff
        assert "other.txt" not in out_staged.response.diff
        assert out_staged.response.files_changed == 1

    async def test_paths_filter_limits_diff_to_selection(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        """UI-side per-file selection: when ``paths`` is non-empty,
        diff covers ONLY those files (``git diff [HEAD] -- <paths>``).
        Tests the fix for the 2026-05-28 Generate Message regression
        where the staged-only-diff was empty because UI checkboxes
        don't actually ``git add`` — they're client-side intent that
        the backend must honour via path filter.
        """
        work_dir, task_dir, _ = task_repo
        (task_dir / "kept.txt").write_text("keep me\n")
        (task_dir / "skipped.txt").write_text("skip me\n")

        out = await get_diff(
            GetDiffRequest(
                task_id="abc", include_untracked=True, paths=["kept.txt"],
            ),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert "kept.txt" in out.response.diff
        assert "skipped.txt" not in out.response.diff
        assert out.response.files_changed == 1

    async def test_paths_with_traversal_rejected(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        work_dir, _, _ = task_repo
        for bad in ("../etc/passwd", "/etc/passwd", "ok/../escape.txt"):
            out = await get_diff(
                GetDiffRequest(task_id="abc", paths=[bad]),
                work_dir=work_dir,
            )
            assert out.error != "", f"path {bad!r} must be rejected"
            assert "invalid path filter" in out.error

    async def test_staged_only_drops_untracked_even_if_requested(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        """``include_untracked=True`` is ignored under staged_only —
        untracked == not-in-index by definition."""
        work_dir, task_dir, _ = task_repo
        (task_dir / "new_untracked.txt").write_text("draft\n")

        out = await get_diff(
            GetDiffRequest(
                task_id="abc",
                staged_only=True,
                include_untracked=True,
            ),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert "new_untracked.txt" not in out.response.diff
        assert out.response.files_changed == 0


# ---------------------------------------------------------------------------
# Numstat parsing
# ---------------------------------------------------------------------------


class TestParseNumstat:
    """``--numstat -z``.

    Every fixture here is the NUL format because that is what the handler now
    asks git for. The text format was dropped, not merely swapped: it prints a
    rename as ``old.txt => new.txt`` and collapses a shared prefix further to
    ``src/{old.py => new.py}``, neither of which can be told apart from a
    filename containing " => ". The old fixtures could not express a rename at
    all, which is exactly why the defect they were guarding lived so long.
    """

    def test_simple_pair(self) -> None:
        text = "5\t2\tfoo.py\x003\t0\tbar.py\x00"
        files, added, removed, entries = _parse_numstat(text)
        assert files == 2
        assert added == 8
        assert removed == 2
        assert [(e.path, e.lines_added, e.lines_removed) for e in entries] == [
            ("foo.py", 5, 2),
            ("bar.py", 3, 0),
        ]
        assert all(not e.is_untracked for e in entries)

    def test_binary_dashes_count_as_file_only(self) -> None:
        files, added, removed, entries = _parse_numstat("-\t-\timg.png\x00")
        assert (files, added, removed) == (1, 0, 0)
        assert len(entries) == 1
        assert entries[0].path == "img.png"

    def test_empty_text_yields_zeros(self) -> None:
        files, added, removed, entries = _parse_numstat("")
        assert (files, added, removed) == (0, 0, 0)
        assert entries == []

    def test_blank_fields_skipped(self) -> None:
        text = "\x00\x002\t1\tx.py\x00"
        files, added, removed, entries = _parse_numstat(text)
        assert (files, added, removed) == (1, 2, 1)
        assert [e.path for e in entries] == ["x.py"]

    def test_malformed_records_skipped(self) -> None:
        text = "garbage\x003\t1\tok.py\x00"
        files, added, removed, entries = _parse_numstat(text)
        assert (files, added, removed) == (1, 3, 1)
        assert [e.path for e in entries] == ["ok.py"]

    def test_rename_yields_the_new_path_and_remembers_the_old(self) -> None:
        """The case the text format could not express — and the live defect.

        In text mode this record reads ``0\t0\told.txt => new.txt``, so the
        entry reached the workspace with ``path="old.txt => new.txt"``: a row
        the operator could tick, and a path ``git add --`` names no file for.
        In ``-z`` the two paths are separate NUL fields, so the new one is the
        entry's path and the old one is preserved rather than glued on.
        """
        text = "0\t0\t\x00old.txt\x00new.txt\x00"
        files, _added, _removed, entries = _parse_numstat(text)
        assert files == 1
        assert entries[0].path == "new.txt"
        assert entries[0].old_path == "old.txt"
        assert " => " not in entries[0].path

    def test_rename_with_shared_prefix_is_not_the_compact_brace_form(self) -> None:
        """The second unparseable text shape: ``src/pkg/{old.py => new.py}``."""
        text = "3\t1\t\x00src/pkg/old.py\x00src/pkg/new.py\x00"
        _f, _a, _r, entries = _parse_numstat(text)
        assert entries[0].path == "src/pkg/new.py"
        assert entries[0].old_path == "src/pkg/old.py"
        assert "{" not in entries[0].path

    def test_path_with_spaces_survives(self) -> None:
        """Text mode C-quotes such a path; ``-z`` emits it raw."""
        _f, _a, _r, entries = _parse_numstat("1\t0\tdir with space/a b.txt\x00")
        assert entries[0].path == "dir with space/a b.txt"


# ---------------------------------------------------------------------------
# `git diff --name-status -z` parser + numstat merge — derives ADDED/MODIFIED/
# DELETED/RENAMED/COPIED that numstat alone cannot.  Drives the workspace UI's
# split-vs-unified decision (forceUnified for new files).
# ---------------------------------------------------------------------------


class TestParseNameStatusAndMerge:
    def test_added_file_gets_change_type_added(self) -> None:
        name_status = _parse_name_status("A\x00foo.txt\x00")
        _f, _a, _r, entries = _parse_numstat("1\t0\tfoo.txt\x00", name_status)
        assert entries[0].change_type == "ADDED"
        assert entries[0].is_untracked is False

    def test_modified_file_gets_change_type_modified(self) -> None:
        name_status = _parse_name_status("M\x00baz.txt\x00")
        _f, _a, _r, entries = _parse_numstat("2\t1\tbaz.txt\x00", name_status)
        assert entries[0].change_type == "MODIFIED"

    def test_deleted_file_gets_change_type_deleted(self) -> None:
        name_status = _parse_name_status("D\x00bar.txt\x00")
        _f, _a, _r, entries = _parse_numstat("0\t3\tbar.txt\x00", name_status)
        assert entries[0].change_type == "DELETED"

    def test_renamed_file_keys_on_the_new_path(self) -> None:
        name_status = _parse_name_status("R85\x00old_name.py\x00new_name.py\x00")
        assert name_status == {"new_name.py": ("RENAMED", "old_name.py")}
        _f, _a, _r, entries = _parse_numstat(
            "5\t3\t\x00old_name.py\x00new_name.py\x00", name_status,
        )
        assert entries[0].path == "new_name.py"
        assert entries[0].old_path == "old_name.py"
        assert entries[0].change_type == "RENAMED"

    def test_copied_file_uses_new_path(self) -> None:
        name_status = _parse_name_status("C72\x00src.py\x00copy.py\x00")
        assert name_status == {"copy.py": ("COPIED", "src.py")}
        _f, _a, _r, entries = _parse_numstat("10\t0\tcopy.py\x00", name_status)
        assert entries[0].change_type == "COPIED"

    def test_binary_modify_keeps_zero_counters_with_modified_type(self) -> None:
        name_status = _parse_name_status("M\x00logo.png\x00")
        _f, _a, _r, entries = _parse_numstat("-\t-\tlogo.png\x00", name_status)
        assert entries[0].lines_added == 0
        assert entries[0].lines_removed == 0
        assert entries[0].change_type == "MODIFIED"

    def test_missing_name_status_entry_yields_empty_string_for_back_compat(
        self,
    ) -> None:
        _f, _a, _r, entries = _parse_numstat("1\t0\tlone.txt\x00", {})
        assert entries[0].change_type == ""

    def test_parse_numstat_without_name_status_defaults_to_empty(self) -> None:
        _f, _a, _r, entries = _parse_numstat("1\t0\tfoo.txt\x00")
        assert entries[0].change_type == ""

    def test_parse_name_status_skips_blank_and_malformed_records(self) -> None:
        text = "\x00\x00A\x00one.txt\x00M\x00two.txt\x00"
        assert _parse_name_status(text) == {
            "one.txt": ("ADDED", ""),
            "two.txt": ("MODIFIED", ""),
        }

    def test_type_change_reads_as_modified(self) -> None:
        """``T`` is a symlink <-> regular-file swap; the UI treats it as content."""
        assert _parse_name_status("T\x00link.txt\x00") == {
            "link.txt": ("MODIFIED", ""),
        }


@pytest.mark.asyncio
class TestChangeTypeAgainstBaseCommit:
    """End-to-end: a brand-new file COMMITTED on the task branch (so it's
    tracked at HEAD) but absent at the task's ``base_commit`` MUST surface
    as ``change_type="ADDED"``.  This is the regression reported on the
    workspace's Files & Commit tab — every "new file" added in the task
    showed split-view because change_type was hard-coded to "MODIFIED".
    """

    async def test_committed_new_file_on_task_branch_is_added(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        work_dir, task_dir, base_sha = task_repo
        (task_dir / "brand_new.py").write_text("def g():\n    return 7\n")
        _run_git(task_dir, "add", "brand_new.py")
        _run_git(task_dir, "commit", "-m", "add new file")

        out = await get_diff(
            GetDiffRequest(task_id="abc", base_commit=base_sha),
            work_dir=work_dir,
        )
        assert out.error == ""
        new_entry = next(
            f for f in out.response.files if f.path == "brand_new.py"
        )
        assert new_entry.change_type == "ADDED"
        # It's tracked at HEAD, so is_untracked stays False — the change_type
        # alone is what tells the UI to render unified.
        assert new_entry.is_untracked is False

    async def test_committed_modified_file_keeps_change_type_modified(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        work_dir, task_dir, base_sha = task_repo
        (task_dir / "src.py").write_text("def f():\n    return 99\n")
        _run_git(task_dir, "add", "src.py")
        _run_git(task_dir, "commit", "-m", "tweak src")

        out = await get_diff(
            GetDiffRequest(task_id="abc", base_commit=base_sha),
            work_dir=work_dir,
        )
        assert out.error == ""
        entry = next(f for f in out.response.files if f.path == "src.py")
        assert entry.change_type == "MODIFIED"

    async def test_synthetic_untracked_entry_carries_added(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        # The synthetic-untracked path (`_build_untracked_blob`) must also
        # populate change_type so the servicer never has to use its
        # back-compat fallback.
        work_dir, task_dir, _ = task_repo
        (task_dir / "fresh.txt").write_text("hi\n")

        out = await get_diff(
            GetDiffRequest(task_id="abc", include_untracked=True),
            work_dir=work_dir,
        )
        assert out.error == ""
        entry = out.response.files[0]
        assert entry.path == "fresh.txt"
        assert entry.is_untracked is True
        assert entry.change_type == "ADDED"


# ---------------------------------------------------------------------------
# commits_ahead — unpushed local commits surfaced for the workspace badge
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestCommitsAhead:
    async def test_no_upstream_yields_minus_one(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        # Fresh init has no upstream — git rev-list @{upstream}..HEAD
        # exits non-zero, handler returns -1 (UI shows "?").
        work_dir, _task_dir, _ = task_repo
        out = await get_diff(
            GetDiffRequest(task_id="abc"), work_dir=work_dir,
        )
        assert out.error == ""
        assert out.response.commits_ahead == -1

    async def test_synced_with_upstream_yields_zero(
        self, task_repo: tuple[Path, Path, str], tmp_path: Path,
    ) -> None:
        # Set up a bare upstream the task branch tracks. Push once so
        # local HEAD == remote HEAD → 0 commits ahead.
        work_dir, task_dir, _ = task_repo
        bare = tmp_path / "upstream.git"
        _run_git(task_dir, "init", "--bare", str(bare))
        _run_git(task_dir, "remote", "add", "origin", str(bare))
        _run_git(task_dir, "push", "-u", "origin", "main")
        out = await get_diff(
            GetDiffRequest(task_id="abc"), work_dir=work_dir,
        )
        assert out.error == ""
        assert out.response.commits_ahead == 0

    async def test_two_unpushed_commits_yields_two(
        self, task_repo: tuple[Path, Path, str], tmp_path: Path,
    ) -> None:
        work_dir, task_dir, _ = task_repo
        bare = tmp_path / "upstream.git"
        _run_git(task_dir, "init", "--bare", str(bare))
        _run_git(task_dir, "remote", "add", "origin", str(bare))
        _run_git(task_dir, "push", "-u", "origin", "main")
        # Two more local commits, NOT pushed.
        (task_dir / "a.txt").write_text("a\n")
        _run_git(task_dir, "add", "a.txt")
        _run_git(task_dir, "commit", "-m", "a")
        (task_dir / "b.txt").write_text("b\n")
        _run_git(task_dir, "add", "b.txt")
        _run_git(task_dir, "commit", "-m", "b")
        out = await get_diff(
            GetDiffRequest(task_id="abc"), work_dir=work_dir,
        )
        assert out.error == ""
        assert out.response.commits_ahead == 2


@pytest.mark.asyncio
class TestUnpushedBasis:
    """WHICH reference answered, on real repos — the count alone is unreadable.

    Every test asserts the basis as well as the number. The two failure modes
    point in opposite directions and only one of them looks broken: a wrong
    basis carrying a right number reads as a working feature, while the
    operator acts on "3 ahead of origin/x" very differently from "3 commits
    the remote has never seen".
    """

    @staticmethod
    def _origin(task_dir: Path, tmp_path: Path) -> Path:
        bare = tmp_path / "upstream.git"
        _run_git(task_dir, "init", "--bare", str(bare))
        _run_git(task_dir, "remote", "add", "origin", str(bare))
        return bare

    @staticmethod
    def _has_upstream_config(task_dir: Path) -> bool:
        """True when ``branch.main.merge`` is set.

        ``git config --get`` exits 1 when the key is unset, so ``_run_git``
        (which asserts a zero status) cannot ask this question.
        """
        result = subprocess.run(
            ["git", "config", "--get", "branch.main.merge"],
            cwd=str(task_dir), capture_output=True, text=True, check=False,
            env={
                **os.environ,
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_CONFIG_SYSTEM": "/dev/null",
            },
        )
        return result.returncode == 0

    async def test_a_push_without_u_answers_from_the_remote_ref(
        self, task_repo: tuple[Path, Path, str], tmp_path: Path,
    ) -> None:
        """`git push` without `-u` moves the remote ref and sets NO upstream.

        This is the state the fix exists for: `clone_repo` opens a task branch
        with `checkout -b` and `handlers/push` pushes without `-u`, so
        `@{upstream}` never resolves however many times the operator pushes.
        """
        work_dir, task_dir, base_sha = task_repo
        self._origin(task_dir, tmp_path)
        _run_git(task_dir, "push", "origin", "main")

        # Stated, not assumed: were this true, the test would be exercising the
        # `upstream` branch and proving nothing about the one it is named for.
        assert not self._has_upstream_config(task_dir)

        out = await get_diff(
            GetDiffRequest(task_id="abc", base_commit=base_sha),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert out.response.commits_ahead_basis == BASIS_REMOTE_REF
        assert out.response.commits_ahead == 0

    async def test_a_commit_after_that_push_makes_remote_ref_say_one(
        self, task_repo: tuple[Path, Path, str], tmp_path: Path,
    ) -> None:
        """The only input here where `remote_ref` is OBLIGED to return non-zero.

        Without it every `remote_ref` assertion in the class is `== 0`, and an
        assertion that can only fail toward a larger number cannot catch an
        implementation stuck at the floor. The `@{upstream}`-only version this
        replaced answers `-1` and dies on the basis; a future one that resolves
        the ref and then miscounts would survive every other test in the file.
        """
        work_dir, task_dir, base_sha = task_repo
        self._origin(task_dir, tmp_path)
        _run_git(task_dir, "push", "origin", "main")
        (task_dir / "after.txt").write_text("after the push\n")
        _run_git(task_dir, "add", "after.txt")
        _run_git(task_dir, "commit", "-m", "after the push")

        out = await get_diff(
            GetDiffRequest(task_id="abc", base_commit=base_sha),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert out.response.commits_ahead_basis == BASIS_REMOTE_REF
        assert out.response.commits_ahead == 1
        # The timeline is cut at the same floor, so the pushed commit must NOT
        # be in it — a count of 1 beside a list of 2 is the interesting failure.
        assert [c.subject for c in out.response.commits] == ["after the push"]

    async def test_upstream_outranks_the_remote_ref(
        self, task_repo: tuple[Path, Path, str], tmp_path: Path,
    ) -> None:
        """Positive control: the instrument still reports `upstream` where it exists.

        Without a row whose answer is known in advance, the class cannot tell
        "the resolver picks the right basis" from "the resolver says
        `remote_ref` to everything".
        """
        work_dir, task_dir, base_sha = task_repo
        self._origin(task_dir, tmp_path)
        _run_git(task_dir, "push", "-u", "origin", "main")
        assert self._has_upstream_config(task_dir)

        out = await get_diff(
            GetDiffRequest(task_id="abc", base_commit=base_sha),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert out.response.commits_ahead_basis == BASIS_UPSTREAM
        assert out.response.commits_ahead == 0

    async def test_no_remote_at_all_counts_from_the_task_anchor(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        """`branch_absent`, with an EXACT count.

        `>= 1` would pass on any wrong positive — including a resolver that
        walked the whole of history because it picked an empty floor.
        """
        work_dir, task_dir, base_sha = task_repo
        (task_dir / "one.txt").write_text("one\n")
        _run_git(task_dir, "add", "one.txt")
        _run_git(task_dir, "commit", "-m", "one")
        (task_dir / "two.txt").write_text("two\n")
        _run_git(task_dir, "add", "two.txt")
        _run_git(task_dir, "commit", "-m", "two")

        out = await get_diff(
            GetDiffRequest(task_id="abc", base_commit=base_sha),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert out.response.commits_ahead_basis == BASIS_BRANCH_ABSENT
        assert out.response.commits_ahead == 2

    async def test_detached_head_refuses_rather_than_reporting_zero(
        self, task_repo: tuple[Path, Path, str], tmp_path: Path,
    ) -> None:
        """A branch-less HEAD has no question to answer, so it declines to.

        Reporting `0` here would be the metric asserting "everything is
        pushed" about a state it cannot measure.
        """
        work_dir, task_dir, base_sha = task_repo
        self._origin(task_dir, tmp_path)
        _run_git(task_dir, "push", "origin", "main")
        _run_git(task_dir, "checkout", "--detach", "HEAD")

        out = await get_diff(
            GetDiffRequest(task_id="abc", base_commit=base_sha),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert out.response.commits_ahead == -1
        assert out.response.commits_ahead_basis == BASIS_UNKNOWN


# ---------------------------------------------------------------------------
# Untracked expansion is BOUNDED
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestUntrackedBudget:
    """A working tree is not a diff.

    ``_build_untracked_blob`` used to ``read_bytes()`` every path
    ``git ls-files --others`` returned, with no cap on count, per-file size or
    total. Measured 2026-07-29 on a real task: a worker ran pnpm with its store
    inside the worktree, leaving 24 055 untracked paths / 386 MB. The agent read
    all of it, the response never fitted the 30 s dispatch budget, and the UI —
    which cannot tell a failed request from an empty one — rendered "clean
    working tree, nothing to diff" over a tree with five real edits in it.

    The cap is not about pnpm. Any unbounded read of a working tree is a latent
    denial of service on the one screen that shows the user what changed.
    """

    async def test_expansion_stops_at_the_file_budget(
        self, task_repo: tuple[Path, Path, str], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        work_dir, task_dir, _ = task_repo
        monkeypatch.setattr(gd, "_MAX_UNTRACKED_FILES", 3)
        for i in range(10):
            (task_dir / f"junk{i}.txt").write_text(f"line {i}\n")

        out = await get_diff(
            GetDiffRequest(task_id="abc", include_untracked=True),
            work_dir=work_dir,
        )
        assert out.error == ""
        # Bodies only for what fitted…
        assert out.response.diff.count("new file mode") == 3
        # …and the omission is REPORTED, not silently swallowed.
        assert out.response.untracked_omitted == 7

    async def test_a_huge_file_is_listed_without_its_body(
        self, task_repo: tuple[Path, Path, str], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Reading a 400 MB artifact into memory to decide it is uninteresting
        is the bug, not the rendering."""
        work_dir, task_dir, _ = task_repo
        monkeypatch.setattr(gd, "_MAX_UNTRACKED_FILE_BYTES", 64)
        (task_dir / "big.bin").write_text("x" * 4096)

        out = await get_diff(
            GetDiffRequest(task_id="abc", include_untracked=True),
            work_dir=work_dir,
        )
        assert out.error == ""
        # The file still surfaces — the user must know it is there.
        assert "diff --git a/big.bin b/big.bin" in out.response.diff
        assert any(f.path == "big.bin" for f in out.response.files)
        # …but its 4 KB body did not come along.
        assert "xxxx" not in out.response.diff

    async def test_total_byte_budget_stops_expansion(
        self, task_repo: tuple[Path, Path, str], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        work_dir, task_dir, _ = task_repo
        monkeypatch.setattr(gd, "_MAX_UNTRACKED_TOTAL_BYTES", 100)
        for i in range(6):
            (task_dir / f"chunk{i}.txt").write_text("y" * 80 + "\n")

        out = await get_diff(
            GetDiffRequest(task_id="abc", include_untracked=True),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert out.response.untracked_omitted > 0
        # Whatever was skipped, the aggregate never claims more than it showed.
        assert out.response.diff.count("new file mode") + out.response.untracked_omitted == 6

    async def test_an_ordinary_change_set_is_untouched(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        """The budget must be invisible in the normal case — the regression
        guard for "a cap that quietly truncates real work"."""
        work_dir, task_dir, _ = task_repo
        (task_dir / "a.py").write_text("print(1)\n")
        (task_dir / "b.py").write_text("print(2)\n")

        out = await get_diff(
            GetDiffRequest(task_id="abc", include_untracked=True),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert out.response.untracked_omitted == 0
        assert "+print(1)" in out.response.diff
        assert "+print(2)" in out.response.diff


class TestUntrackedDirectoryCollapse:
    """A budget spent in alphabetical order is a lottery, and the user loses it.

    Measured 2026-07-29, the run after the cap above landed: the worker ran
    ``pnpm install``, which left ``.pnpm-store/`` in the worktree. Because
    ``ls-files --others`` enumerates every file and sorts them, the dot-prefixed
    store came FIRST, consumed the entire 500-file budget, and the four files the
    user actually asked for were what ``omitted`` counted. The cap held — and the
    diff was still worthless.

    The fix is to stop expanding what git itself does not expand. ``git status``
    reports an untracked directory containing no tracked files as ONE line, and
    that is the semantics the diff adopts: a bulk directory costs one entry, not
    the whole budget. A SMALL untracked directory is still expanded, because "the
    agent created a new folder with three source files in it" is exactly what the
    reader came to see.
    """

    async def test_a_bulk_directory_does_not_starve_real_changes(
        self, task_repo: tuple[Path, Path, str], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The regression that motivated this: real edits must survive.

        ``.pnpm-store`` sorts before ``ui`` — under a flat budget the store won
        every slot. Here it costs exactly one.
        """
        work_dir, task_dir, _ = task_repo
        monkeypatch.setattr(gd, "_MAX_UNTRACKED_FILES", 10)
        store = task_dir / ".pnpm-store" / "v3" / "files"
        store.mkdir(parents=True)
        for i in range(200):
            (store / f"blob{i}").write_text(f"cached {i}\n")
        (task_dir / "real_change.py").write_text("print('the user asked for this')\n")

        out = await get_diff(
            GetDiffRequest(task_id="abc", include_untracked=True),
            work_dir=work_dir,
        )
        assert out.error == ""
        # The change the user came to see is present, with its body.
        assert "+print('the user asked for this')" in out.response.diff
        assert any(f.path == "real_change.py" for f in out.response.files)
        # The store is ONE entry, not 200 — and no blob body rode along.
        assert "cached 0" not in out.response.diff
        assert sum(1 for f in out.response.files if f.path == ".pnpm-store") == 1
        assert not any(f.path.startswith(".pnpm-store/") for f in out.response.files)

    async def test_the_collapsed_directory_reports_what_it_holds(
        self, task_repo: tuple[Path, Path, str], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Collapsing is not hiding — the reader is told the count."""
        work_dir, task_dir, _ = task_repo
        monkeypatch.setattr(gd, "_MAX_UNTRACKED_DIR_FILES", 5)
        heavy = task_dir / "node_modules"
        heavy.mkdir()
        for i in range(40):
            (heavy / f"pkg{i}.js").write_text("module.exports = {}\n")

        out = await get_diff(
            GetDiffRequest(task_id="abc", include_untracked=True),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert "node_modules" in out.response.diff
        assert "40 files" in out.response.diff
        # The aggregate never claims to have shown them.
        assert out.response.untracked_omitted == 40

    async def test_a_small_new_directory_is_still_expanded(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        """A new source folder is a change set, not an artifact."""
        work_dir, task_dir, _ = task_repo
        feature = task_dir / "new_feature"
        feature.mkdir()
        (feature / "handler.py").write_text("def handle(): ...\n")
        (feature / "schema.py").write_text("SCHEMA = {}\n")

        out = await get_diff(
            GetDiffRequest(task_id="abc", include_untracked=True),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert out.response.untracked_omitted == 0
        assert "+def handle(): ..." in out.response.diff
        assert "+SCHEMA = {}" in out.response.diff
        paths = {f.path for f in out.response.files}
        assert paths == {"new_feature/handler.py", "new_feature/schema.py"}

    async def test_a_directory_next_to_tracked_files_never_collapses(
        self, task_repo: tuple[Path, Path, str], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Git only collapses a directory with nothing tracked inside it, and so
        does this. A new file dropped beside tracked source is the common case and
        must always list individually, however big its neighbourhood is."""
        work_dir, task_dir, _ = task_repo
        monkeypatch.setattr(gd, "_MAX_UNTRACKED_DIR_FILES", 2)
        pkg = task_dir / "pkg"
        pkg.mkdir()
        (pkg / "tracked.py").write_text("# already in git\n")
        subprocess.run(["git", "add", "pkg/tracked.py"], cwd=task_dir, check=True)
        subprocess.run(
            ["git", "commit", "-m", "add pkg"], cwd=task_dir, check=True,
            capture_output=True,
        )
        for i in range(5):
            (pkg / f"added{i}.py").write_text(f"VALUE = {i}\n")

        out = await get_diff(
            GetDiffRequest(task_id="abc", include_untracked=True),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert not any(f.path == "pkg" for f in out.response.files)
        assert {f.path for f in out.response.files} == {
            f"pkg/added{i}.py" for i in range(5)
        }


# ---------------------------------------------------------------------------
# working_tree_only — the HEAD-anchored view
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestWorkingTreeOnly:
    """`git diff HEAD` — what the NEXT commit would contain.

    Every case here runs on a repo where the file was COMMITTED and then
    DIRTIED AGAIN, because that is the only state where the two anchors
    disagree. On a file that was only ever dirtied, `base..worktree` and
    `HEAD..worktree` are byte-identical and a broken implementation passes.
    """

    @staticmethod
    def _commit_then_redirty(task_dir: Path) -> None:
        """Commit a change to `src.py`, then edit it again.

        Leaves the two anchors disagreeing about `src.py`: `base..worktree`
        carries BOTH edits, `HEAD..worktree` carries only the second.
        """
        (task_dir / "src.py").write_text("def f():\n    return 2\n")
        _run_git(task_dir, "add", "src.py")
        _run_git(task_dir, "commit", "-m", "round one")
        (task_dir / "src.py").write_text("def f():\n    return 3\n")

    async def test_body_carries_only_the_uncommitted_edit(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        work_dir, task_dir, base_sha = task_repo
        self._commit_then_redirty(task_dir)

        wt = await get_diff(
            GetDiffRequest(
                task_id="abc", base_commit=base_sha, working_tree_only=True,
            ),
            work_dir=work_dir,
        )
        assert wt.error == ""

        # The discriminating property is WHICH LINE EACH RANGE REMOVES — the
        # "before" state each one is measured from. Both ranges add `return 3`,
        # so asserting on the added line proves nothing.
        #
        #   base..worktree   -    return 1     (the state at the task's base)
        #   HEAD..worktree   -    return 2     (the state at the last commit)
        assert "-    return 2" in wt.response.diff
        assert "return 1" not in wt.response.diff

        # Control: the task-anchored view of the SAME repo removes the OTHER
        # line. Without it, "the flag narrowed the range" is indistinguishable
        # from "the commit never happened".
        cumulative = await get_diff(
            GetDiffRequest(task_id="abc", base_commit=base_sha),
            work_dir=work_dir,
        )
        assert "-    return 1" in cumulative.response.diff
        assert "return 2" not in cumulative.response.diff

    async def test_line_counts_are_measured_against_head(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        work_dir, task_dir, base_sha = task_repo
        self._commit_then_redirty(task_dir)

        wt = await get_diff(
            GetDiffRequest(
                task_id="abc", base_commit=base_sha, working_tree_only=True,
            ),
            work_dir=work_dir,
        )
        entry = next(f for f in wt.response.files if f.path == "src.py")
        # One line replaced, once — not the two rounds the cumulative view sees.
        assert (entry.lines_added, entry.lines_removed) == (1, 1)
        assert entry.in_working_tree is True

    async def test_a_committed_and_untouched_file_is_absent(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        work_dir, task_dir, base_sha = task_repo
        # Commit a NEW file and never touch it again: it belongs to the task's
        # cumulative range and to no working-tree range.
        (task_dir / "landed.py").write_text("x = 1\n")
        _run_git(task_dir, "add", "landed.py")
        _run_git(task_dir, "commit", "-m", "landed")
        (task_dir / "dirty.py").write_text("y = 2\n")

        wt = await get_diff(
            GetDiffRequest(
                task_id="abc", base_commit=base_sha, working_tree_only=True,
                include_untracked=True,
            ),
            work_dir=work_dir,
        )
        paths = {f.path for f in wt.response.files}
        assert "landed.py" not in paths
        assert "dirty.py" in paths

        # Control: the cumulative view DOES carry it, so "absent" above is the
        # flag working rather than the commit having failed.
        cumulative = await get_diff(
            GetDiffRequest(
                task_id="abc", base_commit=base_sha, include_untracked=True,
            ),
            work_dir=work_dir,
        )
        assert "landed.py" in {f.path for f in cumulative.response.files}

    async def test_untracked_files_are_working_tree_changes(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        work_dir, task_dir, base_sha = task_repo
        (task_dir / "brand_new.py").write_text("z = 3\n")

        wt = await get_diff(
            GetDiffRequest(
                task_id="abc", base_commit=base_sha, working_tree_only=True,
                include_untracked=True,
            ),
            work_dir=work_dir,
        )
        entry = next(f for f in wt.response.files if f.path == "brand_new.py")
        assert entry.is_untracked is True
        assert entry.in_working_tree is True

    async def test_the_count_refuses_rather_than_reporting_a_confident_zero(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        """The reason this is a flag and not `base_commit = <head_sha>`.

        `resolve_unpushed` falls back to the ANCHOR as its floor when the
        remote has no such branch. Anchored on HEAD that floor is `HEAD..HEAD`,
        so the count would be a confident `0` — indistinguishable from
        "everything is pushed" — on exactly the flow where it matters.
        """
        work_dir, task_dir, base_sha = task_repo
        self._commit_then_redirty(task_dir)

        wt = await get_diff(
            GetDiffRequest(
                task_id="abc", base_commit=base_sha, working_tree_only=True,
            ),
            work_dir=work_dir,
        )
        assert wt.response.commits_ahead == -1
        assert wt.response.commits_ahead_basis == BASIS_UNKNOWN
        assert list(wt.response.commits) == []

        # Control: the task-anchored view of the SAME repo DOES measure it, and
        # measures something non-zero — so "-1" above is a refusal, not an
        # inability, and the branch really does have an unpushed commit.
        cumulative = await get_diff(
            GetDiffRequest(task_id="abc", base_commit=base_sha),
            work_dir=work_dir,
        )
        # EXACT, not `>= 1`: `_commit_then_redirty` makes exactly one commit,
        # and `>= 1` passes on any wrong positive — including a resolver that
        # counted from an empty floor and walked the whole of history.
        assert cumulative.response.commits_ahead == 1
        assert cumulative.response.commits_ahead_basis == BASIS_BRANCH_ABSENT
        assert len(cumulative.response.commits) == 1

    async def test_commit_sha_wins_over_the_flag(
        self, task_repo: tuple[Path, Path, str],
    ) -> None:
        """Both suppress the timeline; asking for both must review the commit.

        `commit_sha` names a specific object the operator clicked; a working-
        tree flag left set from the previous view must not silently redirect
        that to something else.
        """
        work_dir, task_dir, base_sha = task_repo
        self._commit_then_redirty(task_dir)
        head = _run_git(task_dir, "rev-parse", "HEAD")

        out = await get_diff(
            GetDiffRequest(
                task_id="abc", base_commit=base_sha,
                commit_sha=head, working_tree_only=True,
            ),
            work_dir=work_dir,
        )
        assert out.error == ""
        # `git show <head>` is the FIRST edit; the uncommitted one is not in it.
        assert "return 2" in out.response.diff
        assert "return 3" not in out.response.diff
