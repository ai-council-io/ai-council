"""A file the analysis does not parse into symbols carries the fingerprint of its content (R-KR-56).

A function's or a class's fingerprint is its own code (`ast_fingerprint`, ADR-195), and the review of
the knowledge about it is raised when that code moves. A script, a compose file, a config, a
document has no symbols, so until KC-2.24 an entry about `setup.sh` could never be asked about,
whatever happened to the script. The inventory now gives such a file `content_fingerprint` — the
same rule as a symbol's (`span_fingerprint`: trailing spaces and empty lines do not count), over the
whole file.

A file of a parsed kind does NOT carry one: its code is measured per symbol, and a file-wide
fingerprint would raise a review of the knowledge about one function on any edit of its neighbours
(the mutation "file instead of node", KC-2.2). Which kinds are parsed is one answer,
`file_discovery.is_parsed_extension`, shared with the per-file reanalysis.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.ast_fingerprint_stamp import span_fingerprint
from ai_council_plugins.l1_structure.filesystem import scan_file, scan_filesystem
from ai_council_shared.file_discovery import is_parsed_extension

PID = "p"

pytestmark = pytest.mark.requirement("R-KR-56")


def _tree(root: Path) -> None:
    (root / "setup.sh").write_text("#!/bin/bash\nset -e\nuv sync --all-packages\n")
    (root / "docker-compose.yml").write_text("services:\n  api:\n    image: api\n")
    (root / "m.py").write_text("def f():\n    return 1\n")
    (root / "main.go").write_text("package main\nfunc main() {}\n")
    (root / "api.h").write_text("int f(void);\n")
    (root / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00")
    (root / "empty.txt").write_text("")


def _fingerprints(root: Path) -> dict[str, object]:
    return {
        str(n.properties["path"]): n.properties.get("content_fingerprint")
        for n in scan_filesystem(PID, root).nodes if n.label == "File"
    }


def test_a_file_no_parser_reads_is_measured_and_a_parsed_one_is_not(tmp_path: Path) -> None:
    _tree(tmp_path)
    prints = _fingerprints(tmp_path)

    assert prints["setup.sh"] and prints["docker-compose.yml"], prints
    assert prints["main.go"], "a language with no parser is a file with no symbols"
    assert prints["m.py"] is None, "a parsed file is measured per symbol, never as a whole"
    assert prints["api.h"] is None, "an extension two parsers share is still parsed"
    assert prints["logo.png"] is None, "a binary is not read"
    assert prints["empty.txt"] is None, "nothing to measure is not the fingerprint of nothing"


def test_the_rule_is_a_symbol_s_rule_over_the_whole_file(tmp_path: Path) -> None:
    _tree(tmp_path)
    lines = (tmp_path / "setup.sh").read_bytes().splitlines()
    assert _fingerprints(tmp_path)["setup.sh"] == span_fingerprint(lines, 1, len(lines))


def test_a_change_of_the_script_moves_it_and_whitespace_does_not(tmp_path: Path) -> None:
    _tree(tmp_path)
    before = _fingerprints(tmp_path)["setup.sh"]

    (tmp_path / "setup.sh").write_text("#!/bin/bash   \n\nset -e\n\n\nuv sync --all-packages  \n")
    assert _fingerprints(tmp_path)["setup.sh"] == before

    (tmp_path / "setup.sh").write_text("#!/bin/bash\nset -e\nuv sync --frozen\n")
    assert _fingerprints(tmp_path)["setup.sh"] != before


def test_the_per_file_scan_writes_what_the_full_scan_writes(tmp_path: Path) -> None:
    _tree(tmp_path)
    full = _fingerprints(tmp_path)
    for path in ("setup.sh", "m.py", "logo.png"):
        (node,) = [n for n in scan_file(PID, tmp_path, path).nodes if n.label == "File"]
        assert node.properties.get("content_fingerprint") == full[path], path


def test_a_parsed_file_clears_a_fingerprint_a_previous_scan_left() -> None:
    """The store merges properties (`SET n += props`): an omitted key would keep a stale value, so a
    parsed file names the key with no value, the way `requirement_refs` does."""
    assert is_parsed_extension(".py") and is_parsed_extension(".PY") and is_parsed_extension(".h")
    assert not is_parsed_extension(".sh") and not is_parsed_extension(".yml")


def test_a_parsed_file_names_the_key_empty(tmp_path: Path) -> None:
    _tree(tmp_path)
    (node,) = [n for n in scan_file(PID, tmp_path, "m.py").nodes if n.label == "File"]
    assert "content_fingerprint" in node.properties and node.properties["content_fingerprint"] is None


def test_the_per_file_reanalysis_parses_exactly_the_kinds_this_answer_names() -> None:
    """Two readers of one question: the inventory decides which files are measured whole, the
    per-file reanalysis which files get a language's plugins. Were they to disagree, a file would be
    measured neither way, or both."""
    from ai_council_shared.file_discovery import AMBIGUOUS_EXTENSIONS, LANGUAGE_EXTENSIONS
    from analysis_worker.reanalyze import SUPPORTED_EXTENSIONS

    every = {ext for exts in LANGUAGE_EXTENSIONS.values() for ext in exts} | set(AMBIGUOUS_EXTENSIONS)
    assert {ext for ext in every if is_parsed_extension(ext)} == set(SUPPORTED_EXTENSIONS)
