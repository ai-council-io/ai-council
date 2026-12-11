"""The hunk reader, against a REAL repository rather than a fixture.

The output shape belongs to git, not to me. `changed_files` and `list_branches`
are tested the same way in this module and for the same reason: a fixture of what
I believe git prints tests my belief, and this parser exists precisely because
that belief has a version, a locale and a config behind it.

Every case below is an input where a plausible wrong parser answers differently:
a deleted file (no new side), a rename (the path must follow the NEW name), a
path with a space (git C-quotes it unless told not to), and a second file after
the first (a parser that stops at one hunk looks correct on a one-file diff).
"""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from types import FunctionType

from ai_council_shared.git_branches.changes import diff_hunks


def _run(repo: Path, *argv: str) -> str:
    return subprocess.run(  # noqa: S603 - a temp repository built by this test
        ["git", *argv], cwd=repo, check=True, capture_output=True, text=True,
    ).stdout


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "r"
    repo.mkdir()
    _run(repo, "init", "-q", "-b", "main")
    _run(repo, "config", "user.email", "t@example.com")
    _run(repo, "config", "user.name", "t")
    return repo


def _commit(repo: Path, message: str) -> str:
    _run(repo, "add", "-A")
    _run(repo, "commit", "-q", "-m", message)
    return _run(repo, "rev-parse", "HEAD").strip()


def _hunks(repo: Path, base: str, head: str):
    return asyncio.run(diff_hunks(repo, base=base, head=head))


# --- the ordinary case, and both sides of it ---------------------------------


def test_a_modified_file_carries_its_new_start_and_raw_lines(tmp_path: Path) -> None:
    """`new_start` is the line number in the NEW file, and the lines keep their
    markers — `anchoring` reads the new side to place a finding and the removed
    side to say a finding is right with nowhere to point."""
    repo = _repo(tmp_path)
    (repo / "a.py").write_text("one\ntwo\nthree\nfour\nfive\n")
    base = _commit(repo, "base")
    (repo / "a.py").write_text("one\ntwo\nCHANGED\nfour\nfive\n")
    head = _commit(repo, "head")

    read = _hunks(repo, base, head)

    assert read.unreadable_reason == ""
    assert len(read.hunks) == 1
    hunk = read.hunks[0]
    assert hunk.file_path == "a.py"
    assert hunk.new_start == 1
    assert "-three" in hunk.lines
    assert "+CHANGED" in hunk.lines
    assert " one" in hunk.lines, "context lines are carried, not stripped"


def test_the_new_start_is_the_new_files_numbering(tmp_path: Path) -> None:
    """The discriminating input for a parser that read the OLD start: a change far
    enough down the file that the two sides' numbering differs."""
    repo = _repo(tmp_path)
    (repo / "a.py").write_text("".join(f"line{i}\n" for i in range(1, 31)))
    base = _commit(repo, "base")
    lines = [f"line{i}\n" for i in range(1, 31)]
    lines.insert(0, "inserted at the top\n")
    lines[25] = "CHANGED\n"
    (repo / "a.py").write_text("".join(lines))
    head = _commit(repo, "head")

    read = _hunks(repo, base, head)

    changed = [h for h in read.hunks if any(ln == "+CHANGED" for ln in h.lines)]
    assert len(changed) == 1
    # The insertion at the top shifts the new side by one; an old-start parser
    # would be one lower here.
    assert changed[0].new_start == 23


# --- the cases a naive parser gets wrong -------------------------------------


def test_a_deleted_file_keeps_its_hunks_under_its_own_name(tmp_path: Path) -> None:
    """`+++` is `/dev/null` for a deletion. Dropping those hunks would hide every
    finding about a removed file — and `Unplaceable.ONLY_REMOVED` exists exactly
    to report a finding that is probably RIGHT with no new-side line to sit on."""
    repo = _repo(tmp_path)
    (repo / "gone.py").write_text("first\nsecond\n")
    (repo / "kept.py").write_text("kept\n")
    base = _commit(repo, "base")
    (repo / "gone.py").unlink()
    head = _commit(repo, "head")

    read = _hunks(repo, base, head)

    by_path = read.by_path()
    assert "gone.py" in by_path, f"the deleted file's hunks were lost: {by_path}"
    assert any("-first" in h.lines for h in by_path["gone.py"])


def test_a_rename_files_its_hunks_under_the_new_path(tmp_path: Path) -> None:
    """A review unit IS a file, keyed by where it is now. Filing the hunks under
    the old name would send every finding to a path that no longer exists.

    **This runs on the DEFAULT config, where git detects renames on its own — so
    it does not exercise `-M` at all.** Kept as the ordinary case; the flag's own
    discriminating input is the test below, and until that existed the only thing
    holding `-M` here was a grep of this module's source, which checks that the
    author knew rather than what the reader is handed.
    """
    repo = _repo(tmp_path)
    (repo / "old.py").write_text("".join(f"line{i}\n" for i in range(20)))
    base = _commit(repo, "base")
    _run(repo, "mv", "old.py", "new.py")
    (repo / "new.py").write_text(
        "".join(f"line{i}\n" for i in range(20)).replace("line5\n", "TOUCHED\n"))
    head = _commit(repo, "head")

    read = _hunks(repo, base, head)

    paths = set(read.by_path())
    assert paths == {"new.py"}, f"the rename was filed as {paths}"


def test_a_rename_survives_a_repository_that_disables_rename_detection(
    tmp_path: Path,
) -> None:
    """The input the flag exists for, and it is not hypothetical.

    A repository may carry `diff.renames = false` in its OWN config, and then
    detection is off for every diff in it. Measured here before writing this:

        default config              1 file   — the flag looks redundant
        diff.renames = false        2 files  — a delete and an add
        diff.renames = false + -M   1 file   — the flag overrides the config

    Without `-M` review sees the rename as an unrelated deletion plus an
    unrelated addition, the unit key changes, and a refactor that renamed a
    thousand untouched files re-reviews all thousand. The sibling `changed_files`
    carries the same input for the same reason — this one inherited the gap.
    """
    repo = _repo(tmp_path)
    _run(repo, "config", "diff.renames", "false")
    (repo / "old.py").write_text("".join(f"line{i}\n" for i in range(20)))
    base = _commit(repo, "base")
    _run(repo, "mv", "old.py", "new.py")
    (repo / "new.py").write_text(
        "".join(f"line{i}\n" for i in range(20)).replace("line5\n", "TOUCHED\n"))
    head = _commit(repo, "head")

    read = _hunks(repo, base, head)

    assert set(read.by_path()) == {"new.py"}, (
        "the repository's own diff.renames=false won: review sees a delete and "
        "an add, and the unit key moves for content nobody touched"
    )


def test_a_non_ascii_path_is_not_c_quoted(tmp_path: Path) -> None:
    """The discriminating input, and my first one was NOT it.

    A space does not trigger quoting, so a test using `a file.py` passes with and
    without `core.quotePath=false` — measured, after the mutation removing the
    flag survived it. git C-quotes NON-ASCII paths as octal escapes, and the hunk
    would then be filed under `"b/\\321\\204..."`, which every later lookup misses
    in silence.
    """
    repo = _repo(tmp_path)
    (repo / "файл.py").write_text("one\n")
    base = _commit(repo, "base")
    (repo / "файл.py").write_text("one\ntwo\n")
    head = _commit(repo, "head")

    read = _hunks(repo, base, head)

    assert set(read.by_path()) == {"файл.py"}


def test_the_headers_trailing_tab_is_not_part_of_the_path(tmp_path: Path) -> None:
    """git pads `+++ b/<path>` with a TAB when the path contains a space. A parser
    taking the rest of the line verbatim files every such path with an invisible
    character on the end — found while measuring the quoting question above."""
    repo = _repo(tmp_path)
    (repo / "a file.py").write_text("one\n")
    base = _commit(repo, "base")
    (repo / "a file.py").write_text("one\ntwo\n")
    head = _commit(repo, "head")

    read = _hunks(repo, base, head)

    assert set(read.by_path()) == {"a file.py"}


def test_a_second_file_after_the_first_is_not_lost(tmp_path: Path) -> None:
    """A parser that stops at the first file, or that never flushes on a new
    header, looks perfectly correct on a one-file diff."""
    repo = _repo(tmp_path)
    (repo / "a.py").write_text("a1\n")
    (repo / "b.py").write_text("b1\n")
    base = _commit(repo, "base")
    (repo / "a.py").write_text("a1\na2\n")
    (repo / "b.py").write_text("b1\nb2\n")
    head = _commit(repo, "head")

    read = _hunks(repo, base, head)

    assert set(read.by_path()) == {"a.py", "b.py"}
    assert all(len(v) == 1 for v in read.by_path().values())


def test_a_no_newline_marker_is_not_counted_as_a_line(tmp_path: Path) -> None:
    """`\\ No newline at end of file` starts with a backslash, not a diff marker.
    Counting it as content would shift nothing here but would put a non-line into
    the material a model quotes from."""
    repo = _repo(tmp_path)
    (repo / "a.py").write_text("one")
    base = _commit(repo, "base")
    (repo / "a.py").write_text("two")
    head = _commit(repo, "head")

    read = _hunks(repo, base, head)

    assert all(
        ln.startswith(("+", "-", " ")) for h in read.hunks for ln in h.lines
    ), f"a non-content line was carried: {read.hunks}"


# --- failure is a REASON, never an empty diff --------------------------------


def test_an_unreadable_range_says_so_rather_than_reporting_no_changes(
    tmp_path: Path,
) -> None:
    """The load-bearing tri-state, and the reason `ChangedFiles` has the same one.

    An empty tuple alone cannot separate "these commits differ by nothing" from
    "the range could not be read" — and for review the second must never look like
    the first, or a failed diff reports as a clean review of an unread change.
    """
    repo = _repo(tmp_path)
    (repo / "a.py").write_text("one\n")
    base = _commit(repo, "base")

    read = _hunks(repo, base, "does-not-exist")

    assert read.hunks == ()
    assert read.unreadable_reason, "a failed diff was reported as no changes"


def test_an_identical_range_is_an_empty_answer_with_no_reason(
    tmp_path: Path,
) -> None:
    """The control for the test above: without it, a reader that reported a reason
    for EVERY empty result would pass it."""
    repo = _repo(tmp_path)
    (repo / "a.py").write_text("one\n")
    base = _commit(repo, "base")

    read = _hunks(repo, base, base)

    assert read.hunks == ()
    assert read.unreadable_reason == ""


def test_a_range_naming_nothing_is_refused_before_git_runs(tmp_path: Path) -> None:
    read = _hunks(_repo(tmp_path), "", "head")
    assert "no base or no head" in read.unreadable_reason


# --- the two readers are asked DIFFERENT questions ---------------------------


def _flags_handed_to_git(fn: FunctionType) -> list[str]:
    """The literal flags a reader passes ``run_git``, read off the CALL not the prose.

    This control's first shape searched `inspect.getsource` for a substring, and
    it went green by coincidence the day `changed_files` started NAMING the flag
    it had stopped passing: a docstring reading "``--raw`` rather than
    ``--name-status``" satisfies a text search for `--name-status` perfectly. The
    argument list cannot be satisfied by writing about it.
    """
    import ast
    import inspect
    import textwrap

    found: list[str] = []
    for node in ast.walk(ast.parse(textwrap.dedent(inspect.getsource(fn)))):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
            continue
        if node.func.id != "run_git":
            continue
        for arg in node.args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                found.append(arg.value)
            elif isinstance(arg, ast.JoinedStr):
                # `f"-U{context_lines}"` — the literal half is what names it.
                found.extend(
                    part.value for part in arg.values
                    if isinstance(part, ast.Constant) and isinstance(part.value, str)
                )
    return found


def test_the_hunk_reader_and_the_file_reader_stay_separate(tmp_path: Path) -> None:
    """A control against merging them, mirroring the one `changed_files` carries.

    They are asked at different moments — identity before planning, material only
    for the units the plan still owes — so a run that fetched both at once would
    pull the bodies of every unit it was about to reuse.
    """
    from ai_council_shared.git_branches.changes import changed_files

    hunk_flags = _flags_handed_to_git(diff_hunks)
    file_flags = _flags_handed_to_git(changed_files)

    assert hunk_flags and file_flags, "the AST walk found no git call to read"
    assert "--raw" in file_flags and "--raw" not in hunk_flags
    assert any(f.startswith("-U") for f in hunk_flags)
    assert not any(f.startswith("-U") for f in file_flags)
    assert "-M" in hunk_flags, (
        "the hunk reader must detect renames too, or a renamed file's material "
        "arrives split across two paths the unit key does not have"
    )
    assert "--no-abbrev" in file_flags, (
        "the file reader's shas are a content IDENTITY, and git abbreviates a "
        "raw record to whatever width the repository's object count currently "
        "makes unambiguous — an identity that changes as the repository grows"
    )
