"""A record the reader gives up on must not leave the caller a shorter file list.

`ChangedFiles` carries a tri-state on purpose: an EMPTY `unreadable_reason` is the
contract's way of saying "git answered". Both parsers of the `--raw --numstat -z`
stream `break` on a record they cannot express — correctly, they promise not to
guess — and until now that `break` returned whatever had been read so far under
that same empty reason. Every file after the bad record was dropped, and the caller
was told git had answered. For review that is the expensive direction: a run over
half a branch reports a clean review of the half nobody looked at.

**The discriminator is residue, and it is exact rather than approximate.** Both
sections are consumed POSITIONALLY over one flat NUL-separated field stream —
`_parse_raw` hands `_parse_numstat` the index it stopped at — so on output git
actually produced, the two together reach the end. Leftover fields therefore mean
one of them stopped early, and nothing else does. Measured 2026-09-08 over the nine
shapes below: residue 0 on every one, and 33 on the truncated control.

**The inputs are git's own bytes.** The healthy corpus is a real diff of a real
repository; the broken one is that same diff with its last field dropped. A
hand-built field list would only prove that my idea of the format matches my idea
of it — and it is the format, not the idea, that the parsers stop on. Truncation
cannot be produced by running git, which is why `_parse_diff` is called directly
here rather than through `changed_files`.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from ai_council_shared.git_branches.changes import _parse_diff, _parse_raw, changed_files


def body(tag: str) -> str:
    """A body long enough for git to score a rename, and UNIQUE per file.

    Identical content across files makes rename detection ambiguous: git pairs
    a deletion with whichever twin it likes, and the corpus below then measures
    a diff nobody wrote. Cost one debugging pass, 2026-09-08.
    """
    return "\n".join(f"{tag} line {n} long enough to be matched" for n in range(40))


def _run(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _raw_bytes(repo: Path, base: str, head: str) -> str:
    """The exact stream `changed_files` reads, so the truncation below is git's."""
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), "diff", "--raw", "--no-abbrev",  # noqa: S607
         "-M", "-z", "--numstat", f"{base}..{head}"],
        check=True, capture_output=True, text=True,
    ).stdout


def _sections(repo: Path, base: str, head: str) -> tuple[list[str], int, int]:
    """The stream, where the raw section ends, and where the renames' numstat is.

    Both boundaries come from the production reader rather than from a field-shape
    test, because no field-shape test can find them: a raw record's PATH carries no
    leading colon, and a numstat record's path may itself contain a TAB — which is
    exactly the trap `_parse_diff` documents, and exactly what this corpus holds.

    The rename's numstat record is the one whose third part is EMPTY; it is the
    only multi-field record in that section, so it is the only place a cut can land
    INSIDE a record rather than between two.
    """
    fields = [f for f in _raw_bytes(repo, base, head).split("\0") if f]
    _, raw_end = _parse_raw(fields)
    rename_numstat = next(
        i for i in range(raw_end, len(fields))
        if fields[i].split("\t", 2)[2:] == [""]
    )
    return fields, raw_end, rename_numstat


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


@pytest.fixture()
def nine_shapes(repo: Path) -> tuple[Path, str, str]:
    """One diff carrying every record shape this reader has to survive.

    Nine, because the refusal below is built on "the stream was consumed to the
    end" and a refusal that fires on a legitimate diff is worse than the defect it
    replaces: it turns a readable branch into an unreviewable one. Each shape is
    here because it produces a record the two parsers treat differently — a rename
    is three fields where a modification is two, a binary change answers `-`/`-`
    where a text change answers digits, a `chmod +x` answers `0`/`0`, and a path
    holding a space or a TAB is exactly what breaks a reader that looks for the
    numstat section by shape rather than by position.
    """
    (repo / "modified.py").write_text(body("modified"))
    (repo / "deleted.py").write_text(body("deleted"))
    (repo / "old.py").write_text(body("renamed"))
    (repo / "moved and edited.py").write_text(body("moved"))
    (repo / "chmod.sh").write_text("#!/bin/sh\necho hi\n")
    (repo / "binary.bin").write_bytes(bytes(range(256)))
    (repo / "with\ttab.py").write_text(body("tabbed"))
    base = _commit(repo, "first")

    (repo / "modified.py").write_text(body("modified") + "\nedited")
    (repo / "deleted.py").unlink()
    (repo / "added.py").write_text("brand new\n")
    (repo / "old.py").rename(repo / "new.py")
    (repo / "moved and edited.py").rename(repo / "moved elsewhere.py")
    (repo / "moved elsewhere.py").write_text(body("moved") + "\nand edited")
    (repo / "chmod.sh").chmod(0o755)
    (repo / "binary.bin").write_bytes(bytes(range(255, -1, -1)))
    (repo / "with\ttab.py").write_text(body("tabbed") + "\ntouched")
    head = _commit(repo, "one of everything")
    return repo, base, head


@pytest.mark.asyncio
async def test_every_shape_git_emits_is_consumed_to_the_end(
    nine_shapes: tuple[Path, str, str],
) -> None:
    """The positive control, and the reason the refusal can be built on residue.

    Without this, "the stream had leftovers" is a guess about git's format rather
    than a measurement of it, and the first legitimate diff carrying a shape nobody
    thought of would be refused as unreadable.
    """
    repo, base, head = nine_shapes

    answer = await changed_files(repo, base=base, head=head)

    assert answer.unreadable_reason == "", (
        "git answered; a reader that gives up on a shape git legitimately emits "
        "turns a readable branch into an unreviewable one"
    )
    assert {f.path for f in answer.files} == {
        "modified.py", "deleted.py", "added.py", "new.py",
        "moved elsewhere.py", "chmod.sh", "binary.bin", "with\ttab.py",
    }
    by_path = {f.path: f for f in answer.files}
    assert by_path["new.py"].previous_path == "old.py"
    assert by_path["binary.bin"].has_material is False, "git has no lines to offer"
    assert by_path["chmod.sh"].has_material is False, "a mode flip moves no bytes"
    assert by_path["modified.py"].has_material is True


def test_a_record_that_ends_early_refuses_instead_of_shortening_the_list(
    nine_shapes: tuple[Path, str, str],
) -> None:
    """The defect, on the sharpest input available: a truncation in the MIDDLE.

    The eight files above are read in git's order, so dropping the stream's tail
    leaves the reader stopped part-way with several files already in hand. Before
    this change those files came back under an empty `unreadable_reason` — the
    contract's words for "git answered" — and the ones after the cut simply were
    not there. An absence presented as a fact.
    """
    repo, base, head = nine_shapes
    fields, raw_end, _ = _sections(repo, base, head)
    assert raw_end > 8, "the corpus must have several whole raw records before the cut"

    answer = _parse_diff("\0".join(fields[: raw_end - 1]))

    assert answer.unreadable_reason, (
        "the read stopped on a record it could not express, and the caller was "
        "told git had answered"
    )
    assert answer.files == (), (
        "a refusal must not arrive with files beside it: a caller reading the list "
        "first sees a short, confident diff — the same precedent as the rc != 0 path"
    )


def test_a_numstat_record_that_ends_early_refuses_too(
    nine_shapes: tuple[Path, str, str],
) -> None:
    """The other section, cut on its own.

    The raw section is whole here, so every file IS known — which is exactly why
    this half is easy to wave through. It must not be: `has_material` decides
    whether a unit is waived, and a file whose count was never read keeps the
    default `True` while the files after the cut keep it for a different reason.
    One of those is an answer and the other is a gap, and nothing downstream can
    tell them apart.
    """
    repo, base, head = nine_shapes
    fields, _, rename_numstat = _sections(repo, base, head)

    # Inside a rename's three-field record: its counts and old path survive, its
    # new path does not. Cutting between two records would end the stream cleanly
    # and prove nothing.
    answer = _parse_diff("\0".join(fields[: rename_numstat + 2]))

    assert answer.unreadable_reason
    assert answer.files == ()


def test_the_reason_names_where_the_read_stopped(
    nine_shapes: tuple[Path, str, str],
) -> None:
    """Whoever reads this reason is holding a branch that will not review.

    "could not parse" sends them to a log they may not have; the field's own text
    is what lets them see whether git is broken, the range is exotic, or this
    reader is simply behind a git that grew a new record shape.
    """
    repo, base, head = nine_shapes
    fields, raw_end, _ = _sections(repo, base, head)
    truncated = fields[: raw_end - 1]

    reason = _parse_diff("\0".join(truncated)).unreadable_reason

    assert str(len(truncated)) in reason, "how much of the stream was left unread"
    assert truncated[-1][:20] in reason, "the record the reader stopped on"


@pytest.mark.asyncio
async def test_an_empty_diff_is_still_an_answer(repo: Path) -> None:
    """The other direction of the same instrument: nothing to consume is not a
    failure to consume it."""
    (repo / "x.py").write_text(body("x"))
    head = _commit(repo, "first")

    answer = await changed_files(repo, base=head, head=head)

    assert answer.files == ()
    assert answer.unreadable_reason == ""
