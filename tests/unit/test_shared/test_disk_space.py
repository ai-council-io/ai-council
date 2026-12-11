"""ai_council_shared.disk_space — one reading of a filesystem's space for every reader.

Two readers ask the same question about the filesystem holding /clones: the orchestrator's
metric (what System Health's disk alerts read) and the branch-overlay export (whether a
working copy may be written at all). Two implementations of one question drift, so both
read this one — against the real `os.statvfs` here.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from ai_council_shared.disk_space import DiskSpace, measure

_BAND = 64 * 1024 * 1024  # another process may write between two readings


def test_available_is_what_an_unprivileged_writer_can_still_use(tmp_path: Path) -> None:
    before = os.statvfs(tmp_path)
    space = measure(tmp_path)
    after = os.statvfs(tmp_path)

    low, high = sorted((before.f_bavail * before.f_frsize, after.f_bavail * after.f_frsize))
    assert low - _BAND <= space.available <= high + _BAND
    assert space.total == before.f_blocks * before.f_frsize


def test_the_fraction_free_is_available_over_total() -> None:
    assert DiskSpace(total=200, available=30).free_fraction == pytest.approx(0.15)
    assert DiskSpace(total=0, available=0).free_fraction == 0.0


def test_a_path_that_cannot_be_measured_raises_instead_of_guessing(tmp_path: Path) -> None:
    """Zero would read as "full" and a remembered value as "fine"; the caller decides."""
    with pytest.raises(OSError):
        measure(tmp_path / "missing")
