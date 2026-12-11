"""The file inventory carries the requirements a file's tests name (KC-2.13, R-KR-45).

Read in `l1_structure/filesystem._build_file_properties` — the one builder both the full scan and the
per-file scan go through — so a mark added, edited or removed by an edit reaches the graph exactly as
a full analysis would put it.

Three answers, never two (the tri-state the coverage reads): a file of a kind that can carry a mark
says what it holds — its marks, or an empty list when it holds none; a file the inventory could not
read says `MARKS_UNREADABLE`; a file of any other kind is not asked, and NAMES the property absent so
the store removes a value. A file of a markable kind with no property at all was therefore stored
before the inventory read marks — and only then.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from ai_council_plugins.l1_structure.filesystem import scan_file, scan_filesystem
from ai_council_shared.requirements import MARKS_UNREADABLE
from analysis_worker.serialization import absent_keys, stringify_properties

pytestmark = pytest.mark.requirement("R-KR-45")

PID = "pid"
MARKED = (
    "import pytest\n"
    "\n"
    "pytestmark = pytest.mark.requirement('R-KR-01')\n"
    "\n"
    "@pytest.mark.requirement('R-KR-02')\n"
    "def test_a_change_is_reviewed():\n"
    "    pass\n"
)


def _project(tmp_path: Path) -> Path:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_review.py").write_text(MARKED)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "review.py").write_text("def review():\n    return 'requirement'\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "spec.md").write_text("Mark a test with `@pytest.mark.requirement('R-KR-03')`.\n")
    return tmp_path


def _file_props(result: object, rel: str) -> dict[str, object]:
    nodes = getattr(result, "nodes")  # noqa: B009 — AnalysisResult, read by name like every reader
    return next(n.properties for n in nodes if n.label == "File" and n.properties.get("path") == rel)


def test_a_test_file_carries_its_marks(tmp_path: Path) -> None:
    props = _file_props(scan_filesystem(PID, _project(tmp_path)), "tests/test_review.py")

    assert props["requirement_refs"] == [
        {"id": "R-KR-01", "test": "<module>", "line": 3},
        {"id": "R-KR-02", "test": "test_a_change_is_reviewed", "line": 5},
    ]


def test_a_file_read_without_marks_says_it_holds_none(tmp_path: Path) -> None:
    """An answer, not an absence: "read, holds none" must not look like "never read"."""
    props = _file_props(scan_filesystem(PID, _project(tmp_path)), "src/review.py")

    assert props["requirement_refs"] == []
    assert stringify_properties(props)["requirement_refs"] == "[]"


def test_a_file_that_cannot_carry_a_mark_is_not_asked(tmp_path: Path) -> None:
    props = _file_props(scan_filesystem(PID, _project(tmp_path)), "docs/spec.md")

    assert "requirement_refs" in props and props["requirement_refs"] is None
    assert absent_keys(props) == ["requirement_refs"]
    assert "requirement_refs" not in stringify_properties(props)


def test_a_mark_in_a_file_not_in_utf8_is_read(tmp_path: Path) -> None:
    """A mark is ASCII, so a cp1251 test file still names its requirement — not "could not read"."""
    root = _project(tmp_path)
    legacy = "# Проверка очереди\n@pytest.mark.requirement('R-KR-04')\ndef test_old():\n    pass\n"
    (root / "tests" / "test_legacy.py").write_bytes(legacy.encode("cp1251"))

    props = _file_props(scan_filesystem(PID, root), "tests/test_legacy.py")

    assert props["requirement_refs"] == [{"id": "R-KR-04", "test": "test_old", "line": 2}]


def test_a_file_that_cannot_be_read_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path)
    read = Path.read_bytes

    def refuse(self: Path) -> bytes:
        if self.name == "test_review.py":
            raise PermissionError(13, "Permission denied", str(self))
        return read(self)

    monkeypatch.setattr(Path, "read_bytes", refuse)

    props = _file_props(scan_filesystem(PID, root), "tests/test_review.py")

    assert props["requirement_refs"] == MARKS_UNREADABLE
    assert stringify_properties(props)["requirement_refs"] == MARKS_UNREADABLE


def test_the_marks_travel_as_json(tmp_path: Path) -> None:
    props = _file_props(scan_filesystem(PID, _project(tmp_path)), "tests/test_review.py")

    wire = stringify_properties(props)["requirement_refs"]
    assert json.loads(wire) == props["requirement_refs"]


def test_an_edited_file_lands_as_a_full_scan_puts_it(tmp_path: Path) -> None:
    root = _project(tmp_path)
    full = _file_props(scan_filesystem(PID, root), "tests/test_review.py")
    one = _file_props(scan_file(PID, root, "tests/test_review.py"), "tests/test_review.py")
    assert one == full

    (root / "tests" / "test_review.py").write_text("def test_a_change_is_reviewed():\n    pass\n")
    after = _file_props(scan_file(PID, root, "tests/test_review.py"), "tests/test_review.py")
    assert after["requirement_refs"] == []
