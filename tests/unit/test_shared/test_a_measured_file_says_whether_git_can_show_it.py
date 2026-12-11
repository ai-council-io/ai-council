"""Whether a change has MATERIAL a reviewer can read, asked in the same command.

A review waives a unit whose diff is empty rather than sending it to a model: an
empty prompt buys a verdict about nothing and stores it as a review. On the road
where the CALLER supplies hunks that waiver is decided by the hunks themselves —
none arrived, so there is nothing to judge.

On the road where COUNCIL measures, the hunks do not travel at all. The reviewer
computes them in its own checkout, and review-service plans the run knowing only
the file list. So the file list has to carry the one bit the waiver needs, or the
run dispatches a model pass over a file git cannot show.

## Two shapes produce no hunks, and only one of them is obvious

A BINARY change has real content on both sides and git prints
``Binary files a/x and b/x differ`` instead of lines. A change that moved NO
lines — a pure rename, a `chmod +x` — has nothing to print at all. Both come back
from `diff_hunks` as an absence with an empty reason, so both must be waived, and
neither is derivable from the blob shas: a binary file's shas differ exactly like
a text file's.

## Why it is not a second git command

``--numstat`` rides on the same invocation as ``--raw``. Two commands would be
two answers to one question, and the ordering between them is not the parser's to
guess: the raw section is consumed positionally and completely, so whatever
remains is the numstat section by construction rather than by a heuristic on the
field's shape — which matters because a path may contain a tab.
"""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

from ai_council_shared.git_branches.changes import changed_files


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


def _measure(repo: Path, base: str, head: str) -> dict[str, bool]:
    answer = asyncio.run(changed_files(repo, base=base, head=head))
    assert not answer.unreadable_reason, answer.unreadable_reason
    return {f.path: f.has_material for f in answer.files}


class TestWhatGitCanShowAsLines:
    """The four shapes one diff can carry, in one repository and one read."""

    def test_binary_and_line_less_changes_are_marked_and_text_is_not(
        self, tmp_path: Path,
    ) -> None:
        repo = _repo(tmp_path)
        (repo / "text.py").write_text("a\nb\n")
        (repo / "picture.bin").write_bytes(b"\x00\x01\x02\x03")
        (repo / "moved.py").write_text("x\n")
        (repo / "script.sh").write_text("echo\n")
        _run(repo, "add", "-A")
        _run(repo, "commit", "-q", "-m", "base")
        base = _run(repo, "rev-parse", "HEAD")

        (repo / "text.py").write_text("a\nc\n")
        (repo / "picture.bin").write_bytes(b"\x00\x01\x02\xff")
        _run(repo, "mv", "moved.py", "renamed.py")
        (repo / "script.sh").chmod(0o755)
        _run(repo, "add", "-A")
        _run(repo, "commit", "-q", "-m", "head")
        head = _run(repo, "rev-parse", "HEAD")

        material = _measure(repo, base, head)

        assert material["text.py"] is True, (
            "an ordinary edit is the control: without it a reader cannot tell a "
            "working predicate from one that answers False for everything"
        )
        assert material["picture.bin"] is False, (
            "a binary change carries real content and git prints no lines for "
            "it, so a reviewer sent this unit would judge an empty prompt"
        )
        assert material["renamed.py"] is False, (
            "a pure rename moved no lines; the unit is re-identified by its path "
            "and there is nothing to show"
        )
        assert material["script.sh"] is False, (
            "chmod +x moves no bytes — the blob sha is identical on both sides, "
            "which is exactly why the mode is in the fingerprint and why there "
            "is still nothing for a model to read"
        )

    def test_a_deletion_carries_material_although_its_new_side_is_empty(
        self, tmp_path: Path,
    ) -> None:
        """The shape where every OTHER signal on the unit says "nothing here".

        A deletion's blob sha and mode are both empty, so a predicate built on
        the unit's identity would call it empty and waive it. git disagrees, and
        git is right: the REMOVED lines are the material, they are what a
        reviewer reads, and `anchoring` has a verdict (``ONLY_REMOVED``) for a
        finding that quotes one. This is the positive control for the other
        direction — it fails a reader that decides from the new side alone.
        """
        repo = _repo(tmp_path)
        (repo / "gone.py").write_text("a\nb\nc\n")
        (repo / "kept.py").write_text("k\n")
        _run(repo, "add", "-A")
        _run(repo, "commit", "-q", "-m", "base")
        base = _run(repo, "rev-parse", "HEAD")

        (repo / "gone.py").unlink()
        _run(repo, "add", "-A")
        _run(repo, "commit", "-q", "-m", "head")
        head = _run(repo, "rev-parse", "HEAD")

        assert _measure(repo, base, head) == {"gone.py": True}, (
            "a deletion IS material — the removed lines are what a reviewer "
            "reads, and `Unplaceable.ONLY_REMOVED` exists to report a finding "
            "quoting one"
        )

    def test_a_path_holding_a_tab_does_not_shift_the_reading(
        self, tmp_path: Path,
    ) -> None:
        """The reason the numstat section is found positionally, not by shape.

        A numstat record looks like ``<added>\\t<deleted>\\t<path>``, so a parser
        that recognises the section by "this field contains a tab" would take a
        PATH containing one for the start of it — and every file after that point
        would be read under the wrong answer.
        """
        repo = _repo(tmp_path)
        weird = "od\td.py"
        (repo / weird).write_text("a\n")
        (repo / "plain.py").write_text("p\n")
        _run(repo, "add", "-A")
        _run(repo, "commit", "-q", "-m", "base")
        base = _run(repo, "rev-parse", "HEAD")

        (repo / weird).write_text("b\n")
        (repo / "plain.py").write_bytes(b"\x00\x01")
        _run(repo, "add", "-A")
        _run(repo, "commit", "-q", "-m", "head")
        head = _run(repo, "rev-parse", "HEAD")

        assert _measure(repo, base, head) == {weird: True, "plain.py": False}
