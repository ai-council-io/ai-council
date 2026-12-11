"""The patch-id memory survives a pass, and a damaged file never costs one (ADR-167).

A patch-id is a fact about a commit: the same commit diffs to the same patch under the same
options, whoever asks and whenever. So the branch sweep keeps what it has computed on disk, and
the next pass — including one that follows a pass killed half-way — diffs only commits it has
never seen. That is what lets a repository whose content-merge phase does not fit one pass
converge over several instead of starting from nothing every hour.

Three properties, each with the failure it guards against:

* **round trip** — a memory saved and loaded answers the same, and the save leaves no
  half-written file behind for the next load to trip over;
* **a damaged file is an empty memory** — the cache is derived data; losing it costs one
  pass's diffs, while raising would cost the whole branch sweep;
* **the file names its recipe** — the options that pin a diff are part of what a stored
  patch-id MEANS, so changing them must start a new file rather than reuse answers computed
  under the old ones. Derived from the options themselves, so nobody has to remember a bump.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest
from ai_council_shared.git_branches.content_merges import _PATCH_ID_LOG_OPTIONS, PatchIds, patch_id_file_name

from tests.git_branches_modules import patch_everywhere

A = "a" * 40
B = "b" * 40
C = "c" * 40
PID_A = "1" * 40
PID_B = "2" * 40


class TestARoundTrip:
    def test_what_was_saved_is_what_is_loaded(self, tmp_path: Path) -> None:
        memory = PatchIds({A: PID_A, B: PID_B, C: ""})
        path = tmp_path / "deep" / "dir" / patch_id_file_name()

        assert memory.save(path) is True
        loaded = PatchIds.load(path)

        assert dict(loaded.items()) == {A: PID_A, B: PID_B, C: ""}

    def test_an_empty_patch_is_kept_as_an_answer(self, tmp_path: Path) -> None:
        """A commit with no diff has no patch-id. That is an ANSWER — asked, and git said
        nothing — and it must not be re-asked every pass as though it were missing."""
        path = tmp_path / patch_id_file_name()
        PatchIds({C: ""}).save(path)

        assert PatchIds.load(path).get(C) == ""

    def test_the_save_leaves_no_temporary_file_behind(self, tmp_path: Path) -> None:
        path = tmp_path / patch_id_file_name()
        PatchIds({A: PID_A}).save(path)
        PatchIds({A: PID_A, B: PID_B}).save(path)

        assert sorted(p.name for p in tmp_path.iterdir()) == [path.name]


class TestADamagedFileIsAnEmptyMemory:
    def test_a_missing_file_is_nothing_remembered(self, tmp_path: Path) -> None:
        assert len(PatchIds.load(tmp_path / "absent.tsv")) == 0

    def test_garbage_is_nothing_remembered_and_said(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture,
    ) -> None:
        path = tmp_path / patch_id_file_name()
        path.write_bytes(b"\x00\xff\xfe not a memory \x80")

        with caplog.at_level(logging.WARNING):
            loaded = PatchIds.load(path)

        assert len(loaded) == 0
        assert any("patch-id" in rec.getMessage() for rec in caplog.records)

    def test_a_malformed_line_costs_that_line_only(self, tmp_path: Path) -> None:
        path = tmp_path / patch_id_file_name()
        path.write_text(f"{A}\t{PID_A}\nnot-a-commit\t{PID_B}\n{B}\tnot-a-patch-id\n{C}\t\n")

        loaded = PatchIds.load(path)

        assert dict(loaded.items()) == {A: PID_A, C: ""}

    def test_a_save_that_cannot_be_written_is_refused_not_raised(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture,
    ) -> None:
        if os.geteuid() == 0:
            pytest.skip("root writes through a read-only directory")
        locked = tmp_path / "locked"
        locked.mkdir()
        locked.chmod(0o500)
        try:
            with caplog.at_level(logging.WARNING):
                assert PatchIds({A: PID_A}).save(locked / patch_id_file_name()) is False
        finally:
            locked.chmod(0o700)
        assert any("patch-id" in rec.getMessage() for rec in caplog.records)


class TestTheFileNamesItsRecipe:
    def test_other_diff_options_mean_another_file(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        before = patch_id_file_name()
        patch_everywhere(monkeypatch, "_PATCH_ID_LOG_OPTIONS",
            (*_PATCH_ID_LOG_OPTIONS, "--find-renames"),
        )

        assert patch_id_file_name() != before

    def test_the_same_options_mean_the_same_file(self) -> None:
        """Control: the name is a function of the options and nothing else, or every pass
        would start a new file and the memory would never be read."""
        assert patch_id_file_name() == patch_id_file_name()
