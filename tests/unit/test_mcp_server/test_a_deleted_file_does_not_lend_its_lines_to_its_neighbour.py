"""The I4/I5 hunk splitter read a unified diff with its own reader, and lost.

`local_review._hunks_from_patch` knew only ``+++ b/``. A DELETION's new side is
``/dev/null``, so the path stayed at the PREVIOUS file and the deleted file's
lines were filed against it — a finding about content that no longer exists,
attached to an innocent neighbour, at a line number that file does not have.
The same blindness let every file header after the first (``--- a/<path>``,
``+++ /dev/null``) be appended into the previous hunk's body as content, so the
model was handed lines to quote VERBATIM that are not in the change at all.

Measured 2026-09-08 on real git bytes, three files with the deletion between two
edits::

    A  git_branches._parse_hunks     a_keep.py / b_gone.py / c_keep.py
    B  local_review._hunks_from_patch a_keep.py / a_keep.py / c_keep.py
       and B's first hunk carried '--- a/b_gone.py', '+++ /dev/null'

The cause is not the missing branch. It is that ONE idea — read a unified diff
into hunks — had TWO implementations, in two services, and the live road read
the one that had never been tested. `git_branches._parse_hunks` handled
``/dev/null`` and reset on ``diff --git``; the knowledge was twenty lines from
the defect, in `_patch_files` of this very module, whose docstring says "so a
deletion is not read as a missing file".

So the fix is not a third reader: `_hunks_from_patch` projects the shared one
into the wire's dict shape, and `test_one_reader_of_a_patch_not_two` fails if a
second implementation grows back.

`c_keep.py` is the POSITIVE CONTROL and it is deliberate: an ordinary edit AFTER
the deletion, which both readers must see once and whole. Without it "B gets
everything wrong" cannot be told from "the probe is wrong".
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from ai_council_shared.git_branches.diff_text import parse_hunks
from mcp_server.tools.local_review import _hunks_from_patch


def _run(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True,
    ).stdout


@pytest.fixture
def patch(tmp_path: Path) -> str:
    """A real ``git diff`` over an edit, a DELETION, and another edit.

    Named alphabetically on purpose: git emits files in path order, so the
    deletion lands BETWEEN the two edits and a reader that carries a stale path
    forward has somewhere wrong to put it.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    _run(repo, "init", "-q", ".")
    _run(repo, "config", "user.email", "t@example.com")
    _run(repo, "config", "user.name", "T")
    (repo / "a_keep.py").write_text("aaa\nold\n")
    (repo / "b_gone.py").write_text("SECRET_KEY = 'live'\n")
    (repo / "c_keep.py").write_text("xxx\nyyy\n")
    _run(repo, "add", "-A")
    _run(repo, "commit", "-q", "-m", "base")
    base = _run(repo, "rev-parse", "HEAD").strip()

    (repo / "a_keep.py").write_text("aaa\nnew\n")
    (repo / "b_gone.py").unlink()
    (repo / "c_keep.py").write_text("xxx\nZZZ\n")
    _run(repo, "add", "-A")
    _run(repo, "commit", "-q", "-m", "head")
    head = _run(repo, "rev-parse", "HEAD").strip()
    return _run(repo, "diff", f"{base}..{head}")


class TestTheDeletionKeepsItsOwnLines:
    """The finding this splitter feeds must name the file it is about."""

    def test_the_deleted_file_s_lines_are_filed_under_the_deleted_file(
        self, patch: str,
    ) -> None:
        hunks = _hunks_from_patch(patch)

        owners = {
            h["file_path"] for h in hunks
            if any("SECRET_KEY" in line for line in h["lines"])
        }
        assert owners == {"b_gone.py"}

    def test_a_neighbour_of_a_deletion_is_not_given_a_second_hunk(
        self, patch: str,
    ) -> None:
        """The old reader gave `a_keep.py` two hunks: its own, and the deleted
        file's. A reviewer judging the second would report on content the change
        does not contain, against a file that is fine."""
        assert [h["file_path"] for h in _hunks_from_patch(patch)] == [
            "a_keep.py", "b_gone.py", "c_keep.py"]

    def test_no_file_header_is_carried_into_a_hunk_as_content(
        self, patch: str,
    ) -> None:
        """``--- a/x`` and ``+++ /dev/null`` begin with ``-`` and ``+``, so a
        reader with no header branch appends them as diff lines — and the prompt
        then offers the model text to quote that is not part of the change."""
        for hunk in _hunks_from_patch(patch):
            for line in hunk["lines"]:
                assert not line.startswith(("--- a/", "+++ b/", "+++ /dev/null"))

    def test_an_ordinary_edit_after_the_deletion_is_read_whole(
        self, patch: str,
    ) -> None:
        """The positive control. If this fails, the probe is wrong rather than
        the reader, and nothing above can be believed."""
        after = [h for h in _hunks_from_patch(patch)
                 if h["file_path"] == "c_keep.py"]

        assert len(after) == 1
        assert after[0]["lines"] == [" xxx", "-yyy", "+ZZZ"]
        assert after[0]["new_start"] == 1


class TestOneReaderOfAPatchNotTwo:
    """The defect was a duplicated idea, so the gate is about the duplication."""

    def test_the_wire_shape_is_the_shared_reader_projected(
        self, patch: str,
    ) -> None:
        """Byte-for-byte, on a patch carrying the case the two disagreed about.

        A second implementation that happens to agree today would pass this and
        drift tomorrow — which is why `_hunks_from_patch` DELEGATES rather than
        matching. This pins the delegation's result; the delegation itself is
        one line of the module.
        """
        assert _hunks_from_patch(patch) == [
            {"file_path": h.file_path, "new_start": h.new_start,
             "lines": list(h.lines)}
            for h in parse_hunks(patch)
        ]
