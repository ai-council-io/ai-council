"""A diff quotes content with a prefix, so content can look like markup.

`parse_hunks` asked "does this line look like a header?" BEFORE "can a header
appear here at all", and a diff is exactly the format where that order is wrong:
it prefixes `+`/`-`/space onto a line that may itself begin with `+` or `-`. A
deleted SQL comment — `-- create the index` — arrives as `--- create the index`,
which is the shape of a file header.

Measured 2026-09-08 on a real repository, one hunk spanning both the comment and
an edit below it, the two runs differing ONLY in the text of the deleted line:

    SUBJECT  '-- create the index'  ->  1 hunk, 0 content lines
    CONTROL  '## create the index'  ->  1 hunk, 7 content lines

The subject's hunk is not short — it is EMPTY, and it is still emitted under the
real path, so a reviewer receives a hunk that looks whole and contains none of
the change it exists to show.

The fix takes the boundary from where the format declares it: `@@ -a,b +c,d @@`
says how many old-side and new-side lines the hunk has. Inside those counts no
line can be read as markup, and the reader never has to guess.

The two shapes below the counting tests are the reason the obvious fix — "only
treat `--- ` as a header when we are not inside a hunk" — is wrong: a plain
`diff -u` legitimately puts the next file's `--- ` immediately after the previous
file's last hunk, and that is the patch shape `review_supplied_diff` exists for.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from ai_council_shared.git_branches.diff_text import parse_hunks, parse_patch_files


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=True,
    ).stdout


def _repo_deleting(first_line: str, repo: Path) -> str:
    """A patch whose single hunk deletes *first_line* and edits a line below it."""
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", ".")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "schema.sql").write_text(
        f"{first_line}\nSELECT 1;\nSELECT 2;\nSELECT 3;\nSELECT 4;\nSELECT 5;\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    (repo / "schema.sql").write_text(
        "SELECT 1;\nSELECT 2;\nSELECT 30;\nSELECT 4;\nSELECT 5;\n")
    _git(repo, "add", "-A")
    return _git(repo, "diff", "--no-color", "--no-ext-diff", "-M", "HEAD")


def test_a_deleted_line_that_looks_like_a_file_header_stays_in_its_hunk(
    tmp_path: Path,
) -> None:
    """The measured case, with its control in the same assertion.

    The control is the same file, the same edit, and a first line that cannot be
    mistaken for markup. Without it "the reader truncates" would be
    indistinguishable from "the corpus never had the lines".
    """
    subject = parse_hunks(_repo_deleting("-- create the index", tmp_path / "dash"))
    control = parse_hunks(_repo_deleting("## create the index", tmp_path / "hash"))

    assert [len(h.lines) for h in subject] == [len(h.lines) for h in control]
    assert "-- create the index" in "\n".join(subject[0].lines)
    assert "-SELECT 3;" in "\n".join(subject[0].lines)
    assert "+SELECT 30;" in "\n".join(subject[0].lines), (
        "the edit the hunk exists for must survive the comment above it"
    )


def test_an_added_line_that_looks_like_a_new_side_header_does_not_rename_the_file(
    tmp_path: Path,
) -> None:
    """The mirror case: `++ text` added arrives as `+++ text`.

    Latent in this repository today (no source line starts with `++ `), and it is
    the same defect with the sign flipped — so it is pinned rather than left for
    the day somebody writes one.
    """
    repo = tmp_path / "plus"
    repo.mkdir()
    _git(repo, "init", "-q", ".")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "a.txt").write_text("one\ntwo\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    (repo / "a.txt").write_text("one\n++ diff-looking\ntwo\nthree\n")
    _git(repo, "add", "-A")

    hunks = parse_hunks(_git(repo, "diff", "--no-color", "--no-ext-diff", "-M", "HEAD"))

    assert [h.file_path for h in hunks] == ["a.txt"]
    body = "\n".join("\n".join(h.lines) for h in hunks)
    assert "+++ diff-looking" in body
    assert "+three" in body, "the line after the look-alike must not be dropped"


def test_a_hunk_keeps_exactly_the_lines_its_header_declares(tmp_path: Path) -> None:
    """The property the fix rests on, asserted against git's own counts.

    Read off the `@@` headers rather than from a constant, so the test measures
    agreement with git rather than agreement with its author.
    """
    repo = tmp_path / "counts"
    repo.mkdir()
    _git(repo, "init", "-q", ".")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "x.py").write_text("".join(f"line {n}\n" for n in range(1, 41)))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    body = [f"line {n}\n" for n in range(1, 41)]
    body[2] = "line 3 edited\n"
    body[35] = "line 36 edited\n"
    (repo / "x.py").write_text("".join(body))
    _git(repo, "add", "-A")
    patch = _git(repo, "diff", "--no-color", "--no-ext-diff", "-U3", "HEAD")

    def _count(field: str) -> int:
        span = field.lstrip("-+")
        return int(span.split(",")[1]) if "," in span else 1

    declared = [
        (_count(head.split(" ")[1]), _count(head.split(" ")[2]))
        for head in patch.split("\n") if head.startswith("@@ ")
    ]
    hunks = parse_hunks(patch)

    assert len(hunks) == len(declared) == 2
    for hunk, (old_n, new_n) in zip(hunks, declared, strict=True):
        old = sum(1 for line in hunk.lines if not line.startswith("+"))
        new = sum(1 for line in hunk.lines if not line.startswith("-"))
        assert (old, new) == (old_n, new_n)


@pytest.fixture
def plain_patch(tmp_path: Path) -> str:
    """What `diff -u -r` produces — no `diff --git`, a TAB and a date per side."""
    (tmp_path / "old").mkdir()
    (tmp_path / "new").mkdir()
    for name, before, after in (("x.py", "a = 1\n", "a = 2\n"),
                                ("y.py", "b = 1\n", "b = 2\n")):
        (tmp_path / "old" / name).write_text(before)
        (tmp_path / "new" / name).write_text(after)
    return subprocess.run(
        ["diff", "-u", "-r", "old", "new"], cwd=tmp_path,
        capture_output=True, text=True,
    ).stdout


def test_the_corpus_is_the_shape_that_has_no_git_header(plain_patch: str) -> None:
    """Without this the tests below could pass against a git patch by accident."""
    assert "diff --git" not in plain_patch
    assert "\t" in plain_patch, "POSIX diff writes a TAB and an mtime after the path"


def test_a_patch_with_no_git_header_still_names_its_files(plain_patch: str) -> None:
    """`review_supplied_diff` refuses an empty file list by telling the caller to
    send a patch "with its `diff --git` OR `--- / +++` headers intact".

    A refusal that names a format the reader cannot read sends the caller back
    with the same patch. Either the reader accepts it or the refusal stops
    promising it; this road exists for a patch that arrived by mail, so it reads.
    """
    assert [(f.operation, f.path) for f in parse_patch_files(plain_patch)] == [
        ("modified", "new/x.py"), ("modified", "new/y.py"),
    ]


def test_the_mtime_after_the_path_is_not_part_of_the_path(plain_patch: str) -> None:
    """POSIX diff writes `<path>\\tYYYY-MM-DD HH:MM:SS.nnnnnnnnn +ZZZZ`.

    Carried into the path, every unit on this road gets a key containing the
    moment the sender's `diff` ran — matching nothing, for ever, silently.

    The `new/` DOES survive, and that is the other half of the decision: only
    git's own `a/`/`b/` come off, because nothing distinguishes the sender's
    directory name from a repository-relative `src/x.py` that must be kept. The
    reader does not guess a strip level; the caller owns that.
    """
    assert [h.file_path for h in parse_hunks(plain_patch)] == ["new/x.py", "new/y.py"]
