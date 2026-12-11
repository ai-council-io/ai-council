"""A patch made by someone else's git names non-ASCII files in C-quoted octal.

The mitigation for this stood on the GENERATOR: `diff_hunks` passes
`-c core.quotePath=false`, and its docstring says why — otherwise "the reader
would file the hunk under a mangled name that every later lookup misses in
silence". `review_supplied_diff` (source I4) has no generator to configure: the
patch arrives by mail, from a colleague, from a file, produced by a git whose
`core.quotePath` is the default `true`.

Measured 2026-09-08, one repository, one edit, the two settings side by side:

    SUBJECT  the sender's default
      parse_patch_files -> ['"b/\\321\\204\\320\\260\\320\\271\\320\\273.py"']
    CONTROL  the same commit with core.quotePath=false
      parse_patch_files -> ['файл.py']

Three faults in the subject at once: `b/` is NOT stripped (the line starts with
a quote, so the prefix branch never fires), the name is in C octal, and the
quotes are still on it.

A SPACE does not trigger quoting — that is measured in `diff_hunks`'s own
docstring and `a file.py` below is the control that keeps this file honest about
which characters are actually at stake.

A TAB does, and it collides with the POSIX mtime separator, which is why
`tab<TAB>here.py` is in the corpus and why one test here drives a real
`diff -u -r` patch. Unquoting before the mtime cut turns the escaped `\t` into a
real TAB and the cut then eats the name at it (measured: `tab`); cutting before
unquoting reads both forms, because git escapes a real TAB inside a quoted run
and a raw TAB can therefore only be POSIX's separator. Found by `ai-council-4f`.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from ai_council_shared.git_branches.diff_text import parse_hunks, parse_patch_files


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=True,
    ).stdout


def _body(tag: str) -> str:
    return f"# {tag}\nvalue = {len(tag)}\n"


@pytest.fixture
def foreign(tmp_path: Path) -> Path:
    """A repository whose diff is taken WITHOUT `core.quotePath=false`.

    That absence is the whole fixture: the flag is what this road cannot pass,
    so a corpus that passes it would be measuring the road we already have.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", ".")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    for name in ("файл.py", "plain.py", "a file.py", "старый.py", "tab\there.py"):
        (repo / name).write_text(_body(name))
    # A name that is NOT valid UTF-8. Linux filenames are bytes, so this file is
    # ordinary on disk and git quotes it the same way — but decoding its escapes
    # with `replace` yields U+FFFD, a readable-looking name that resolves to
    # nothing. It is the only input on which `surrogateescape` and `replace`
    # answer differently, and without it that choice would be an assertion.
    (repo / Path(os.fsdecode(b"\xff\xfe_bytes.py"))).write_bytes(b"raw\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")

    for name in ("файл.py", "plain.py", "a file.py", "tab\there.py"):
        (repo / name).write_text(_body(name) + "edited = 1\n")
    (repo / Path(os.fsdecode(b"\xff\xfe_bytes.py"))).write_bytes(b"raw\nmore\n")
    _git(repo, "mv", "старый.py", "новый.py")
    (repo / "добавлен.py").write_text(_body("добавлен.py"))
    (repo / "пустой.py").write_text("")
    _git(repo, "add", "-A")
    return repo


def _patch(repo: Path) -> str:
    return _git(repo, "diff", "--no-color", "--no-ext-diff", "-M", "HEAD")


def test_the_corpus_really_carries_c_quoted_paths(foreign: Path) -> None:
    """Without this the tests below pass against a reader that unquotes nothing."""
    patch = _patch(foreign)

    assert '"b/\\321\\204\\320\\260\\320\\271\\320\\273.py"' in patch
    assert "a/a file.py" in patch, (
        "a space must NOT be quoted, or the control below proves nothing about "
        "which characters actually trigger this"
    )
    assert '"a/tab\\there.py"' in patch, (
        "git must write the TAB as the two characters `\\t` inside the quotes; "
        "if it ever emitted a raw one, cutting the mtime before unquoting would "
        "be wrong and this corpus would no longer say so"
    )


def test_a_non_ascii_file_is_named_by_its_name(foreign: Path) -> None:
    """Every shape at once, because a reader that unquotes ONE site looks correct.

    The four sites a path is read from are `--- `, `+++ `, `rename from`/`to`,
    and the `diff --git` header — and the last is reachable only through a file
    that has no `---`/`+++` pair at all, which is why the empty new file is here.
    """
    got = {f.path: (f.operation, f.previous_path)
           for f in parse_patch_files(_patch(foreign))}

    assert got == {
        "файл.py": ("modified", ""),
        "plain.py": ("modified", ""),
        "a file.py": ("modified", ""),
        # A TAB inside the name, escaped by git and cut at by the mtime strip if
        # the two happen in the wrong order.
        "tab\there.py": ("modified", ""),
        "добавлен.py": ("added", ""),
        # An empty new file has no `---`/`+++` pair, so its only name is the one
        # on the `diff --git` line — quoted there with the `b/` INSIDE the quotes.
        "пустой.py": ("added", ""),
        "новый.py": ("modified", "старый.py"),
        # Decoded with `surrogateescape`, so it equals what `os.fsdecode` gives
        # and `test_the_names_are_the_ones_on_disk` can resolve it.
        os.fsdecode(b"\xff\xfe_bytes.py"): ("modified", ""),
    }


def test_the_hunk_reader_names_the_same_files(foreign: Path) -> None:
    """The two readers join on the path STRING, so an unquoted one on either side
    alone would leave a file with no material and nothing saying why."""
    patch = _patch(foreign)

    hunk_paths = {h.file_path for h in parse_hunks(patch)}

    assert hunk_paths == {
        "файл.py", "plain.py", "a file.py", "tab\there.py", "добавлен.py",
        os.fsdecode(b"\xff\xfe_bytes.py"),
    }
    assert hunk_paths <= {f.path for f in parse_patch_files(patch)}, (
        "a hunk must belong to a file the file reader also named; the two are "
        "joined by string, and a prefix that comes off one road and not the "
        "other sends the file to review with no material and no complaint"
    )


def test_the_names_are_the_ones_on_disk(foreign: Path) -> None:
    """The end the reader is for: a name that does not resolve is a silent miss.

    `plain.py` is the control INSIDE the probe — it resolves whatever the
    unquoting does, so a failure here is about escaping and not about the fixture.
    """
    resolved = {
        f.path: (foreign / f.path).exists() for f in parse_patch_files(_patch(foreign))
    }

    assert resolved["plain.py"] is True
    assert all(resolved.values()), f"named a path that is not there: {resolved}"


def test_the_mtime_is_still_cut_off_a_posix_patch(tmp_path: Path) -> None:
    """The control for the ordering above, and it points the other way.

    Cutting the mtime is why the cut exists: POSIX `diff` writes
    `new/x.py<TAB>2026-09-08 21:00:30.172228578 +0300`, and a reader that kept
    that field would file every plain-patch file under a key with a timestamp in
    it. So the reorder that saves `tab<TAB>here.py` could have broken this, and
    a test for the tab alone could not tell the two apart.

    A real `diff -u -r`, not a literal: the mtime's shape belongs to the tool.
    """
    old = tmp_path / "old"
    new = tmp_path / "new"
    old.mkdir()
    new.mkdir()
    (old / "x.py").write_text(_body("x.py"))
    (new / "x.py").write_text(_body("x.py") + "edited = 1\n")
    patch = subprocess.run(
        ["diff", "-u", "-r", str(old), str(new)], capture_output=True, text=True,
    ).stdout

    assert "\t" in patch, "this diff carries no mtime, so it controls nothing"
    assert [h.file_path for h in parse_hunks(patch)] == [str(new / "x.py")]
