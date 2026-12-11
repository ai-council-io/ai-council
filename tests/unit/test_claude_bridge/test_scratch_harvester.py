"""ScratchHarvester — picks up new/changed agent-written files once each.

Pins: first scan returns all files; a second scan dedups unchanged ones; a
rewritten file (new sha) is re-published; empty / oversized / symlinked files
are skipped; and the per-turn file cap is honoured.
"""
from __future__ import annotations

import os
from pathlib import Path

from claude_bridge.scratch_harvester import ScratchHarvester


def _harvester(scratch: str, **kw) -> ScratchHarvester:  # noqa: ANN003
    return ScratchHarvester(
        scratch,
        max_file_bytes=kw.get("max_file_bytes", 1024),
        max_files_per_turn=kw.get("max_files_per_turn", 20),
    )


def test_first_harvest_returns_all_files(tmp_path: Path) -> None:
    scratch = tmp_path / "s"
    scratch.mkdir()
    (scratch / "a.md").write_text("alpha")
    (scratch / "sub").mkdir()
    (scratch / "sub" / "b.json").write_text("{}")
    got = _harvester(str(scratch)).harvest()
    assert sorted(f.filename for f in got) == ["a.md", "b.json"]
    by_name = {f.filename: f for f in got}
    assert by_name["a.md"].content == b"alpha"
    assert by_name["a.md"].mime_type  # guessed from .md
    assert by_name["b.json"].relpath == os.path.join("sub", "b.json")


def test_second_harvest_dedups_unchanged(tmp_path: Path) -> None:
    scratch = tmp_path / "s"
    scratch.mkdir()
    (scratch / "a.md").write_text("alpha")
    h = _harvester(str(scratch))
    assert len(h.harvest()) == 1
    assert h.harvest() == []  # unchanged → nothing new


def test_changed_file_republished(tmp_path: Path) -> None:
    scratch = tmp_path / "s"
    scratch.mkdir()
    f = scratch / "a.md"
    f.write_text("v1")
    h = _harvester(str(scratch))
    first = h.harvest()
    assert first[0].sha256 != ""
    f.write_text("v2-different")
    second = h.harvest()
    assert [x.filename for x in second] == ["a.md"]
    assert second[0].content == b"v2-different"
    assert second[0].sha256 != first[0].sha256


def test_skips_empty_and_oversized(tmp_path: Path) -> None:
    scratch = tmp_path / "s"
    scratch.mkdir()
    (scratch / "empty.md").write_text("")
    (scratch / "big.md").write_text("x" * 5000)
    (scratch / "ok.md").write_text("fine")
    got = _harvester(str(scratch), max_file_bytes=1024).harvest()
    assert [f.filename for f in got] == ["ok.md"]


def test_skips_symlinks(tmp_path: Path) -> None:
    scratch = tmp_path / "s"
    scratch.mkdir()
    target = tmp_path / "outside.md"
    target.write_text("secret")
    os.symlink(target, scratch / "link.md")
    (scratch / "real.md").write_text("real")
    got = _harvester(str(scratch)).harvest()
    assert [f.filename for f in got] == ["real.md"]


def test_caps_files_per_turn(tmp_path: Path) -> None:
    scratch = tmp_path / "s"
    scratch.mkdir()
    for i in range(10):
        (scratch / f"f{i}.md").write_text(f"content-{i}")
    got = _harvester(str(scratch), max_files_per_turn=3).harvest()
    assert len(got) == 3


def test_missing_dir_is_empty(tmp_path: Path) -> None:
    assert _harvester(str(tmp_path / "nope")).harvest() == []
