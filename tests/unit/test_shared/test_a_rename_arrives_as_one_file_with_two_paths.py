"""Review needs its own diff call, because the branch road throws renames away.

`changed_paths` passes `--no-renames` deliberately: the overlay wants BOTH sides
of a rename in one flat list, so the old path's nodes leave and the new path's
enter. Correct for the overlay and useless for review — a rename arrives there as
an unrelated delete and add, and a review unit's key cannot be built from it.

So review asks git its own question. The unit of review is a FILE, and a renamed
file is ONE file that moved, which is what makes a pure rename land in "reused"
instead of costing a re-review.

**Tested against a real temporary repository, never a fixture.** The output shape
is git's, not mine; a hand-built fixture would only prove that my idea of
`--name-status -M` matches my idea of it. That is this module's established
practice — `list_branches` is tested the same way and for the same reason.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from ai_council_shared.git_branches.changes import changed_files


def _run(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _run_raw(repo: Path, base: str) -> str:
    """The exact bytes `changed_files` reads, so the truncation below is git's."""
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), "diff", "--raw", "--numstat", "-z",  # noqa: S607
         "-M", base, "HEAD"],
        check=True, capture_output=True, text=True,
    ).stdout


def _commit(repo: Path, message: str) -> str:
    _run(repo, "add", "-A")
    _run(repo, "commit", "-q", "-m", message)
    return _run(repo, "rev-parse", "HEAD")


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    subprocess.run(  # noqa: S603
        ["git", "init", "-q", "-b", "main", str(tmp_path)],  # noqa: S607
        check=True, capture_output=True,
    )
    _run(tmp_path, "config", "user.email", "t@example.com")
    _run(tmp_path, "config", "user.name", "Test")
    return tmp_path


# A body long enough for git's similarity detection to have something to work with.
BODY = "\n".join(f"line {n} of a file that is long enough to be matched" for n in range(40))


@pytest.mark.asyncio
async def test_a_pure_rename_is_one_file_carrying_both_paths(repo: Path) -> None:
    """The whole point. Two entries here would make a rename cost a re-review of a
    file whose content nobody touched — and on a refactor that renames a thousand
    files, a thousand of them."""
    (repo / "old.py").write_text(BODY)
    base = _commit(repo, "first")
    (repo / "old.py").rename(repo / "new.py")
    head = _commit(repo, "rename")

    files = (await changed_files(repo, base=base, head=head)).files

    assert len(files) == 1
    assert files[0].path == "new.py"
    assert files[0].previous_path == "old.py"


@pytest.mark.asyncio
async def test_the_branch_road_still_sees_two_paths(repo: Path) -> None:
    """The control that makes the test above mean something.

    `changed_paths` must keep reporting BOTH sides — the overlay depends on it.
    If this ever agrees with the test above, one of the two callers has silently
    lost what it needs, and nothing else would say so.
    """
    from ai_council_shared.git_branches.changes import changed_paths

    (repo / "old.py").write_text(BODY)
    base = _commit(repo, "first")
    (repo / "old.py").rename(repo / "new.py")
    head = _commit(repo, "rename")

    assert sorted(await changed_paths(repo, base=base, head=head)) == ["new.py", "old.py"]


@pytest.mark.asyncio
async def test_ordinary_operations_carry_no_previous_path(repo: Path) -> None:
    (repo / "kept.py").write_text(BODY)
    (repo / "gone.py").write_text(BODY)
    base = _commit(repo, "first")
    (repo / "kept.py").write_text(BODY + "\nchanged")
    (repo / "gone.py").unlink()
    (repo / "fresh.py").write_text("brand new")
    head = _commit(repo, "second")

    by_path = {f.path: f for f in (await changed_files(repo, base=base, head=head)).files}

    assert by_path["kept.py"].operation == "modified"
    assert by_path["gone.py"].operation == "deleted"
    assert by_path["fresh.py"].operation == "added"
    assert all(not f.previous_path for f in by_path.values())


@pytest.mark.asyncio
async def test_a_rename_with_an_edit_is_still_one_file(repo: Path) -> None:
    """git scores similarity; a moved file with a small edit is still a move, and
    review must not pay for it twice."""
    (repo / "old.py").write_text(BODY)
    base = _commit(repo, "first")
    (repo / "old.py").rename(repo / "new.py")
    (repo / "new.py").write_text(BODY + "\none more line")
    head = _commit(repo, "rename and edit")

    files = (await changed_files(repo, base=base, head=head)).files

    assert len(files) == 1
    assert (files[0].path, files[0].previous_path) == ("new.py", "old.py")


@pytest.mark.asyncio
async def test_a_path_with_a_space_survives(repo: Path) -> None:
    """The discriminating input for the NUL-separated form.

    Without `-z` git quotes such a path and the record becomes ambiguous — the
    separator between fields is the same character the path contains. A parser
    built on tabs and newlines reads this file under a mangled name, and every
    later lookup misses it silently.
    """
    (repo / "a file with spaces.py").write_text(BODY)
    base = _commit(repo, "first")
    (repo / "a file with spaces.py").rename(repo / "renamed file.py")
    head = _commit(repo, "rename")

    files = (await changed_files(repo, base=base, head=head)).files

    assert len(files) == 1
    assert (files[0].path, files[0].previous_path) == (
        "renamed file.py", "a file with spaces.py")


@pytest.mark.asyncio
async def test_an_unreadable_range_yields_nothing_rather_than_a_guess(repo: Path) -> None:
    (repo / "x.py").write_text(BODY)
    _commit(repo, "first")
    unreadable = await changed_files(repo, base="deadbeef", head="HEAD")
    assert unreadable.files == ()
    assert unreadable.unreadable_reason, (
        "an unreadable range and an empty diff must not look alike"
    )


@pytest.mark.asyncio
async def test_an_empty_range_is_an_empty_answer(repo: Path) -> None:
    (repo / "x.py").write_text(BODY)
    head = _commit(repo, "first")
    empty = await changed_files(repo, base=head, head=head)
    assert empty.files == ()
    assert empty.unreadable_reason == "", "git answered; nothing differs"


@pytest.mark.asyncio
async def test_a_repository_that_disabled_rename_detection_still_gets_it(repo: Path) -> None:
    """The discriminating input for `-M`, and without it the flag is decoration.

    git detects renames by default, so on an ordinary repository the flag changes
    nothing and its removal passes every other test here. A repository may set
    `diff.renames = false` in its OWN config — and then review silently sees a
    delete plus an add and re-reviews content nobody touched.
    """
    _run(repo, "config", "diff.renames", "false")
    (repo / "old.py").write_text(BODY)
    base = _commit(repo, "first")
    (repo / "old.py").rename(repo / "new.py")
    head = _commit(repo, "rename")

    files = (await changed_files(repo, base=base, head=head)).files

    assert len(files) == 1
    assert (files[0].path, files[0].previous_path) == ("new.py", "old.py")


@pytest.mark.asyncio
async def test_a_file_after_a_rename_is_not_swallowed(repo: Path) -> None:
    """The discriminating input for the record LENGTH.

    A rename record carries three fields, not two. Miscounting it leaves the
    walk starting mid-record, where the next field is a path rather than a
    status — and the parser stops there, losing every file after the rename.
    A diff whose rename is its only entry cannot show that.
    """
    (repo / "old.py").write_text(BODY)
    (repo / "other.py").write_text(BODY)
    base = _commit(repo, "first")
    (repo / "old.py").rename(repo / "new.py")
    (repo / "other.py").write_text(BODY + "\nedited")
    (repo / "third.py").write_text("new file")
    head = _commit(repo, "rename plus two")

    files = (await changed_files(repo, base=base, head=head)).files

    assert {f.path for f in files} == {"new.py", "other.py", "third.py"}


def test_a_rename_record_that_ends_early_stops_the_read_rather_than_guessing(
    repo: Path,
) -> None:
    """The one shape on which the two readers of this format disagreed.

    `_parse_raw` promises, in its own docstring, that "a record git cannot express
    this way stops the read rather than being guessed at", and `_parse_numstat`
    honours that for the identical truncation sixty lines below. The raw reader did
    not: with the bound folded into the branch CONDITION, a rename missing its new
    path failed the test and fell through to the two-field append, which reads the
    OLD path and files the change under a name the head tree may not contain — with
    `previous_path` empty, so the rename that is the whole reason `changed_files`
    exists beside `changed_paths` disappears in silence.

    **The input is git's own record, truncated — never a hand-built field list.**
    A fixture would only prove that my idea of the format matches my idea of it; the
    stream is read whole here, and the last field is dropped from the real thing. It
    cannot be produced by running git (git does not truncate), which is why the
    parser is called directly rather than through `changed_files`.

    Reported by a peer session, 2026-09-08, and confirmed on this input before the
    fix: the truncated record parsed as ``('modified', 'old.py', '')``.
    """
    from ai_council_shared.git_branches.changes import _parse_numstat, _parse_raw

    (repo / "old.py").write_text(BODY)
    base = _commit(repo, "first")
    (repo / "old.py").rename(repo / "new.py")
    _commit(repo, "rename")
    out = _run_raw(repo, base)
    fields = [field for field in out.split("\0") if field]

    # Where the raw section ends: the first field that is a numstat record.
    raw_end = next(i for i, f in enumerate(fields) if not f.startswith(":") and "\t" in f)
    assert fields[raw_end - 3].startswith(":"), (
        "the rename's raw record is not three fields long — this test is truncating "
        "something other than the record it names"
    )
    truncated = fields[: raw_end - 1]

    files, index = _parse_raw(truncated)

    assert files == [], (
        f"a rename record missing its new path was read as {files} — the old path "
        "guessed into the new path's place, and the rename erased"
    )
    assert index == 0, "the read must stop ON the unreadable record, not past it"
    assert _parse_numstat(truncated, index) == ({}, index), (
        "the two readers of one format must answer the same way on the same "
        "truncation; they disagreed here until 2026-09-08 — and neither may move "
        "the index past the record it gave up on, because a stop short of the "
        "stream's end is what `_parse_diff` reads as its refusal"
    )
