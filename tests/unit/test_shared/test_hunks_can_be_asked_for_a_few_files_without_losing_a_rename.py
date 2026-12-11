"""Asking for the material of SOME files, without changing what git sees.

The branch road measures in two calls. The first names every file that differs,
which is what review-service needs to plan a run — to reuse the units it already
has an answer for and to compose groups out of the rest. The second asks for the
hunks of the few groups whose replies actually produced findings, because that is
the only place the material is needed: to place a finding on a line.

Unlimited, the second call would fetch the whole diff to serve a handful of
files, which is the payload this design exists to keep off the wire.

## The trap that makes this its own test

``-M`` detects a rename by looking at BOTH sides. Limit git to the new path and
the old one falls outside what it is allowed to see, so there is nothing to match
against and the file is reported as a fresh ADDITION: every line prefixed ``+``,
including the ones nobody touched.

The consequence is not a formatting difference. A reviewer would be handed a
whole file as new work, findings would be raised against lines that have been in
the repository for years, and every one of them would anchor cleanly — the lines
really are in the new file. So the pathspec is built from the file's two ends,
inside the function, rather than from whatever the caller remembered to pass.
"""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

from ai_council_shared.git_branches.changes import changed_files, diff_hunks
from ai_council_shared.git_branches.diff_text import ChangedFile

#: Long enough that "the whole file came back" and "one line came back" cannot be
#: confused, and that a reader can see which of the two happened at a glance.
_BODY = tuple(f"line {n}\n" for n in range(1, 21))


def _run(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True,
    ).stdout.strip()


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _run(repo, "init", "-q", ".")
    _run(repo, "config", "user.email", "t@example.com")
    _run(repo, "config", "user.name", "T")
    return repo


def _range(tmp_path: Path) -> tuple[Path, str, str, dict[str, ChangedFile]]:
    """A change carrying a renamed-and-edited file beside two ordinary ones."""
    repo = _repo(tmp_path)
    (repo / "moved.py").write_text("".join(_BODY))
    (repo / "other.py").write_text("other 1\n")
    (repo / "third.py").write_text("third 1\n")
    _run(repo, "add", "-A")
    _run(repo, "commit", "-q", "-m", "base")
    base = _run(repo, "rev-parse", "HEAD")

    _run(repo, "mv", "moved.py", "renamed.py")
    (repo / "renamed.py").write_text("".join(_BODY).replace("line 7\n", "line 7 EDITED\n"))
    (repo / "other.py").write_text("other 2\n")
    (repo / "third.py").write_text("third 2\n")
    _run(repo, "add", "-A")
    _run(repo, "commit", "-q", "-m", "head")
    head = _run(repo, "rev-parse", "HEAD")

    answer = asyncio.run(changed_files(repo, base=base, head=head))
    assert not answer.unreadable_reason, answer.unreadable_reason
    return repo, base, head, {f.path: f for f in answer.files}


class TestLimitingTheReadToSomeFiles:
    def test_only_the_named_files_come_back(self, tmp_path: Path) -> None:
        repo, base, head, files = _range(tmp_path)

        answer = asyncio.run(
            diff_hunks(repo, base=base, head=head, files=[files["other.py"]]),
        )

        assert not answer.unreadable_reason, answer.unreadable_reason
        assert set(answer.by_path()) == {"other.py"}, (
            "a limited read that still returns every file has not limited "
            "anything — this is the whole payload the second call exists to avoid"
        )

    def test_the_unlimited_read_still_answers_about_everything(
        self, tmp_path: Path,
    ) -> None:
        """The control. Without it, a function that returns nothing passes above."""
        repo, base, head, _ = _range(tmp_path)

        answer = asyncio.run(diff_hunks(repo, base=base, head=head))

        assert set(answer.by_path()) == {"renamed.py", "other.py", "third.py"}

    def test_a_renamed_file_is_still_read_as_a_rename_when_asked_for_alone(
        self, tmp_path: Path,
    ) -> None:
        """The reason the pathspec is built from the file rather than the path.

        Limited to the new path alone, git has nothing to match the content
        against and reports twenty added lines. Limited to BOTH ends, it reports
        the one line that changed.
        """
        repo, base, head, files = _range(tmp_path)
        renamed = files["renamed.py"]
        assert renamed.previous_path == "moved.py", (
            "the fixture must actually carry a rename, or this test asserts "
            "nothing about rename detection"
        )

        answer = asyncio.run(
            diff_hunks(repo, base=base, head=head, files=[renamed]),
        )

        added = [
            line for hunk in answer.hunks for line in hunk.lines
            if line.startswith("+")
        ]
        assert added == ["+line 7 EDITED"], (
            f"expected the single edited line; got {len(added)} added line(s). "
            f"More than one means -M did not see the old path, so the whole file "
            f"came back as new work and a reviewer would raise findings against "
            f"lines nobody touched: {added[:3]}"
        )

    def test_asking_for_no_files_is_not_the_same_as_asking_for_all(
        self, tmp_path: Path,
    ) -> None:
        """An empty selection must read nothing, not everything.

        The distinction is load-bearing because the caller's list is DERIVED —
        the groups whose replies produced findings — and a run where no group
        found anything produces an empty one. Collapsing that into "no limit"
        would fetch the entire diff at exactly the moment nothing is needed.
        """
        repo, base, head, _ = _range(tmp_path)

        answer = asyncio.run(diff_hunks(repo, base=base, head=head, files=[]))

        assert answer.hunks == ()
        assert not answer.unreadable_reason, (
            "asking about nothing is a legitimate question with the answer "
            "'nothing', not a failed read"
        )


class TestAPathIsAPathAndNotAPattern:
    """A git pathspec is a GLOB by default, and a filename may look like one.

    The two files here are chosen so the mistake cannot be silent in either
    direction: read as a pattern, ``a[1].py`` matches ``a1.py`` and NOT itself,
    so an unguarded read answers about a file nobody asked for while omitting the
    one that was.
    """

    def test_a_bracket_in_a_filename_selects_that_file_and_no_other(
        self, tmp_path: Path,
    ) -> None:
        repo = _repo(tmp_path)
        bracketed, plain = "a[1].py", "a1.py"
        (repo / bracketed).write_text("bracketed 1\n")
        (repo / plain).write_text("plain 1\n")
        _run(repo, "add", "-A")
        _run(repo, "commit", "-q", "-m", "base")
        base = _run(repo, "rev-parse", "HEAD")

        (repo / bracketed).write_text("bracketed 2\n")
        (repo / plain).write_text("plain 2\n")
        _run(repo, "add", "-A")
        _run(repo, "commit", "-q", "-m", "head")
        head = _run(repo, "rev-parse", "HEAD")

        asked = ChangedFile(operation="modified", path=bracketed)
        answer = asyncio.run(diff_hunks(repo, base=base, head=head, files=[asked]))

        assert set(answer.by_path()) == {bracketed}, (
            "the pathspec was read as a pattern: a bracket class matched the "
            "OTHER file and missed the one that was asked for, so a reviewer "
            "would be shown one file's change under another file's name"
        )
