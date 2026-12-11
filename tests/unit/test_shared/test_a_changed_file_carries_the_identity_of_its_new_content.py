"""What a review unit's content IS, asked of git rather than computed.

`changed_files` answers "which files differ". A review needs one more fact about
each of them: whether this file's reviewed side is the same content some earlier
run already judged. That is what lets a repeated review reuse a stored result
instead of paying for a second model pass over bytes nobody touched.

The answer is git's own, not a hash this codebase invents. A blob sha IS the
identity of the content — git is content-addressed, so two files with identical
bytes carry one sha, and a file whose bytes moved carries a different one. A
digest computed here would be a second answer to a question git already answers,
and the two would drift the first time someone changed the encoding.

## Why the MODE travels with it

`chmod +x` on a script changes no bytes, so the blob sha is identical on both
sides — and the change is real, reviewable, and often the security-relevant half
of a diff. An identity built on the sha alone would let that reuse a stored
result and never show the reviewer the one thing that changed.

## What this does NOT establish

That the identity is enough to key a fingerprint on. These tests say what git
answers; whether a run signs its units with it is the run's decision, and the
run does not exist yet.
"""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Sequence
from pathlib import Path

from ai_council_shared.git_branches.changes import changed_files
from ai_council_shared.git_branches.diff_text import ChangedFile

_ZERO_SHA = "0" * 40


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


def _commit(repo: Path, message: str) -> str:
    _run(repo, "add", "-A")
    _run(repo, "commit", "-q", "-m", message)
    return _run(repo, "rev-parse", "HEAD")


def _read(repo: Path, base: str, head: str) -> Sequence[ChangedFile]:
    return asyncio.run(changed_files(repo, base=base, head=head)).files


def _by_path(files: Sequence[ChangedFile]) -> dict[str, ChangedFile]:
    return {f.path: f for f in files}


def test_every_changed_file_carries_the_sha_of_its_new_content(
    tmp_path: Path,
) -> None:
    """And it is git's blob, checkable against git without this module."""
    repo = _repo(tmp_path)
    (repo / "a.txt").write_text("one\n")
    base = _commit(repo, "base")
    (repo / "a.txt").write_text("two\n")
    (repo / "b.txt").write_text("fresh\n")
    head = _commit(repo, "head")

    files = _by_path(_read(repo, base, head))

    assert files["a.txt"].blob_sha == _run(repo, "rev-parse", f"{head}:a.txt")
    assert files["b.txt"].blob_sha == _run(repo, "rev-parse", f"{head}:b.txt")


def test_identical_content_at_two_paths_shares_one_sha(tmp_path: Path) -> None:
    """The control that this is CONTENT identity and not a per-path digest.

    A hash of "path plus bytes" would pass every other test in this file and
    fail this one — and it would also make a moved file look like new content,
    which is the reuse this whole axis exists to buy.
    """
    repo = _repo(tmp_path)
    (repo / "seed.txt").write_text("seed\n")
    base = _commit(repo, "base")
    (repo / "twin-a.txt").write_text("same bytes\n")
    (repo / "twin-b.txt").write_text("same bytes\n")
    head = _commit(repo, "head")

    files = _by_path(_read(repo, base, head))

    assert files["twin-a.txt"].blob_sha == files["twin-b.txt"].blob_sha
    assert files["twin-a.txt"].blob_sha


def test_a_deleted_file_has_no_content_on_the_side_under_review(
    tmp_path: Path,
) -> None:
    """EMPTY, never git's all-zero sha.

    The zero sha is a valid-looking 40-character constant that equals itself
    forever, so a fingerprint signed with it would read as "this exact content,
    reviewed before" across every deletion in the project. An empty string
    cannot be mistaken for content.
    """
    repo = _repo(tmp_path)
    (repo / "gone.txt").write_text("here\n")
    (repo / "kept.txt").write_text("stays\n")
    base = _commit(repo, "base")
    (repo / "gone.txt").unlink()
    head = _commit(repo, "head")

    gone = _by_path(_read(repo, base, head))["gone.txt"]

    assert gone.operation == "deleted"
    assert gone.blob_sha == ""
    assert gone.mode == ""
    assert _ZERO_SHA not in (gone.blob_sha, gone.mode)


def test_a_pure_rename_carries_the_content_it_moved(tmp_path: Path) -> None:
    """One file that moved — so its content identity did not change.

    Paired with the rename tests next door: those say a rename is ONE unit with
    two paths; this says that unit's content is the same content, which is what
    makes the reuse correct rather than merely cheap.
    """
    repo = _repo(tmp_path)
    (repo / "old.txt").write_text("unmoved bytes\n")
    base = _commit(repo, "base")
    before = _run(repo, "rev-parse", f"{base}:old.txt")
    _run(repo, "mv", "old.txt", "new.txt")
    head = _commit(repo, "head")

    files = _read(repo, base, head)

    assert len(files) == 1
    assert files[0].path == "new.txt"
    assert files[0].previous_path == "old.txt"
    assert files[0].blob_sha == before


def test_a_mode_only_change_is_not_the_same_unit(tmp_path: Path) -> None:
    """The discriminating input for carrying the mode at all.

    `chmod +x` moves no bytes, so the blob sha is identical on both sides. An
    identity built on the sha alone cannot tell this from "already reviewed",
    and the file it silently skips is an executable that was not one before.
    """
    repo = _repo(tmp_path)
    script = repo / "run.sh"
    script.write_text("#!/bin/sh\necho hi\n")
    base = _commit(repo, "base")
    # The bit is flipped on DISK, not staged with `update-index --chmod`: the
    # commit helper runs `git add -A`, which would re-read the file from the
    # working tree and undo an index-only change, leaving nothing to commit.
    script.chmod(0o755)
    head = _commit(repo, "head")

    files = _read(repo, base, head)

    assert len(files) == 1, "a chmod is a change git reports; it must reach review"
    assert files[0].blob_sha == _run(repo, "rev-parse", f"{base}:run.sh"), (
        "the bytes did not move, so this test only means something if the sha "
        "really is unchanged — otherwise the mode is carrying nothing"
    )
    assert files[0].mode == "100755"


def test_the_sha_is_full_never_git_s_abbreviation(tmp_path: Path) -> None:
    """An abbreviation's LENGTH is chosen from the repository's object count.

    So an identity built on it changes as the repository grows, and every stored
    result signed with the old width stops matching — a whole project re-reviewed
    because somebody pushed enough commits.
    """
    repo = _repo(tmp_path)
    (repo / "a.txt").write_text("one\n")
    base = _commit(repo, "base")
    (repo / "a.txt").write_text("two\n")
    head = _commit(repo, "head")

    only = _read(repo, base, head)[0]

    assert len(only.blob_sha) == 40
    assert all(c in "0123456789abcdef" for c in only.blob_sha)


def test_an_unreadable_range_carries_no_content_claims(tmp_path: Path) -> None:
    """The reason survives, and no file is invented to go with it."""
    repo = _repo(tmp_path)
    (repo / "a.txt").write_text("one\n")
    _commit(repo, "base")

    read = asyncio.run(changed_files(repo, base="deadbeef", head="HEAD"))

    assert read.files == ()
    assert read.unreadable_reason
