"""A unified diff already says whether each file was added, deleted or moved.

Two readers of the same patch text lived in this project and NEITHER answered that
question: `parse_hunks` reads lines, `local_review._patch_files` reads a set of
paths. So the only road that has a patch and no repository — the supplied roads,
I4 and I5 — sent every file to review as `{"operation": "modified"}`, hardcoded,
and `review_service.domain.run._absent_from_the_base` could not return True on any
input it was ever given.

The corpus is a REAL repository, because the shapes under test belong to git and
not to a fixture the same author would write to match the same belief. Every file
carries its own body: identical bodies make git's rename detection ambiguous, and
a corpus that measures a diff nobody wrote proves nothing about the one that
arrives.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from ai_council_shared.git_branches.diff_text import parse_patch_files


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=True,
    ).stdout


def body(tag: str) -> str:
    """A body unique to *tag*.

    Not a shared constant: with identical content git pairs a deletion with
    whichever twin it likes, and the corpus then describes a diff nobody wrote.
    """
    return f"# {tag}\nvalue = {len(tag)}\nname = {tag!r}\n"


@pytest.fixture
def nine_shapes(tmp_path: Path) -> str:
    """One patch carrying every shape a working tree can hand the review tool."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", ".")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")

    for name in ("mod.py", "gone.py", "pure_rename.py", "moved_and_edited.py",
                 "chmod.sh", "with space.py"):
        (repo / name).write_text(body(name))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")

    (repo / "mod.py").write_text(body("mod.py") + "touched = True\n")
    (repo / "gone.py").unlink()
    (repo / "pure_rename.py").rename(repo / "renamed.py")
    (repo / "moved_and_edited.py").rename(repo / "moved.py")
    (repo / "moved.py").write_text(body("moved_and_edited.py") + "extra = 1\n")
    # On disk, not via `update-index --chmod`: the `git add -A` below would undo
    # an index-only mode change and the corpus would silently lose the shape.
    (repo / "chmod.sh").chmod(0o755)
    (repo / "with space.py").write_text(body("with space.py") + "edited = 1\n")
    (repo / "added.py").write_text(body("added.py"))
    (repo / "empty_new.py").write_text("")
    (repo / "bin.dat").write_bytes(b"\x00\x01\x02\xffbinary")
    _git(repo, "add", "-A")

    return _git(repo, "diff", "--no-color", "--no-ext-diff", "-M", "HEAD")


def test_every_shape_a_working_tree_produces_is_named_correctly(
    nine_shapes: str,
) -> None:
    """The whole point: an addition reads as an addition, not as a modification.

    Nine shapes at once rather than nine tests, because the failure this pins is
    a reader that answers ONE constant for every input — and a constant is only
    visible against a sample that disagrees with itself.
    """
    got = {f.path: (f.operation, f.previous_path)
           for f in parse_patch_files(nine_shapes)}

    assert got == {
        "added.py": ("added", ""),
        # An EMPTY new file has no content, so git emits `diff --git` and
        # `new file mode` and no `---`/`+++` pair at all.
        "empty_new.py": ("added", ""),
        # A binary addition has no lines either; the marker line is all there is.
        "bin.dat": ("added", ""),
        "gone.py": ("deleted", ""),
        "mod.py": ("modified", ""),
        "with space.py": ("modified", ""),
        # A `chmod +x` moves no bytes: `old mode` / `new mode` and nothing else.
        "chmod.sh": ("modified", ""),
        # A rename is ONE file that moved. Two entries would give a refactor that
        # renamed a thousand untouched files two thousand units to review.
        "renamed.py": ("modified", "pure_rename.py"),
        "moved.py": ("modified", "moved_and_edited.py"),
    }


def test_a_pure_rename_is_read_though_it_carries_no_content(
    nine_shapes: str,
) -> None:
    """The 100%-similarity case, which has NO `---`/`+++` pair to read.

    Its only unambiguous source is `rename from` / `rename to`. Read from the
    `diff --git a/X b/Y` header instead, the old path is unreachable — that
    header is ambiguous by construction, because a path may contain `" b/"`.
    """
    by_path = {f.path: f for f in parse_patch_files(nine_shapes)}

    assert "similarity index 100%" in nine_shapes, (
        "the corpus no longer contains a pure rename, so this test would pass "
        "against a reader that cannot read one"
    )
    assert by_path["renamed.py"].previous_path == "pure_rename.py"


def test_a_deletion_keeps_the_name_of_the_file_that_was_deleted(
    nine_shapes: str,
) -> None:
    """`+++ /dev/null` names nothing; the `---` side is the file.

    A reader that took the `+++` side verbatim would file the deletion under an
    empty path, and every deletion in a project would share it.
    """
    deleted = [f for f in parse_patch_files(nine_shapes) if f.operation == "deleted"]

    assert [f.path for f in deleted] == ["gone.py"]


def test_a_patch_with_no_file_headers_names_no_files() -> None:
    """An absence, and it must be readable as one by the caller who refuses on it."""
    assert parse_patch_files("just some prose\nand a @@ that means nothing\n") == []
