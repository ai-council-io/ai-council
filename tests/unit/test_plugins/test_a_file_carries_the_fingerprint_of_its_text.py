"""Every text file carries the fingerprint of its text as the line has it (R-KR-55, KC-2.22).

An entry written from a working tree may describe work not committed then. Its mark — "describes
uncommitted work on top of commit X" — is lifted when the work reaches the entry's line, and the line's
graph says so only by its files: the file a writer had uncommitted is ON the line once the line's copy
of it changed since the entry was written. So every file of the line, parsed or not, carries
``file_fingerprint``: the symbol's rule (`span_fingerprint` — trailing spaces and empty lines do not
count) over the whole text.

It is not `content_fingerprint` (R-KR-56): that one is the review's measure of a file no parser
reads, and a parsed file must not carry it (a file-wide fingerprint would ask about one function's
entry on every edit of its neighbours). The two agree on a file no parser reads, by construction.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.ast_fingerprint_stamp import span_fingerprint
from ai_council_plugins.l1_structure.filesystem import scan_file, scan_filesystem

PID = "p"

pytestmark = pytest.mark.requirement("R-KR-55")


def _tree(root: Path) -> None:
    (root / "install.sh").write_text("#!/bin/bash\nset -e\n")
    (root / "m.py").write_text("def f():\n    return 1\n")
    (root / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00")
    (root / "empty.txt").write_text("")


def _props(root: Path) -> dict[str, dict[str, object]]:
    return {
        str(n.properties["path"]): n.properties
        for n in scan_filesystem(PID, root).nodes if n.label == "File"
    }


def test_every_text_file_parsed_or_not_carries_its_text_s_fingerprint(tmp_path: Path) -> None:
    _tree(tmp_path)
    props = _props(tmp_path)

    lines = (tmp_path / "m.py").read_bytes().splitlines()
    assert props["m.py"]["file_fingerprint"] == span_fingerprint(lines, 1, len(lines))
    assert props["m.py"]["content_fingerprint"] is None, "a parsed file is still measured per symbol for review"
    assert props["install.sh"]["file_fingerprint"] == props["install.sh"]["content_fingerprint"]


def test_a_binary_or_empty_file_carries_none(tmp_path: Path) -> None:
    _tree(tmp_path)
    props = _props(tmp_path)

    assert props["logo.png"]["file_fingerprint"] is None
    assert props["empty.txt"]["file_fingerprint"] is None


def test_an_edit_moves_it_and_whitespace_does_not(tmp_path: Path) -> None:
    _tree(tmp_path)
    before = _props(tmp_path)["m.py"]["file_fingerprint"]
    (tmp_path / "m.py").write_text("def f():   \n\n    return 1\n\n")
    assert _props(tmp_path)["m.py"]["file_fingerprint"] == before
    (tmp_path / "m.py").write_text("def f():\n    return 2\n")
    assert _props(tmp_path)["m.py"]["file_fingerprint"] != before


def test_the_per_file_scan_writes_what_the_full_scan_writes(tmp_path: Path) -> None:
    _tree(tmp_path)
    full = _props(tmp_path)
    for path in ("m.py", "install.sh", "logo.png"):
        (node,) = [n for n in scan_file(PID, tmp_path, path).nodes if n.label == "File"]
        assert node.properties.get("file_fingerprint") == full[path]["file_fingerprint"], path
