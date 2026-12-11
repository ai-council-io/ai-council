"""How much space a filesystem has, read one way for every reader.

WHAT THIS DOES NOT DO
* It measures the ONE filesystem a path lives on. On a single-host install the filesystem
  holding /clones is also the disk every database writes to; where a database or Docker's
  data sits on another filesystem, a reading here says nothing about that one.
* It does not cache and does not guess. A path that cannot be measured raises OSError: zero
  would read as "the disk is full" and a remembered value as "the disk is fine", and neither
  is known. The caller decides what not knowing means.
* It declares no metric. A gauge declared in this shared package is exported — as zero — by
  every service that imports it (knowledge/decision/49cc77f054834cd0a58da294dffedcc5); the
  metric lives with the service that owns the filesystem.

`available` is `f_bavail`: what a process WITHOUT root may still write. The databases and the
services do not run as root, so the reserve `f_bfree` adds is not theirs to use.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class DiskSpace:
    """A filesystem's size and the bytes an unprivileged writer can still use on it."""

    total: int
    available: int

    @property
    def free_fraction(self) -> float:
        """Available over total, 0.0 for a filesystem that reports no size."""
        return self.available / self.total if self.total > 0 else 0.0


def measure(path: Path | str) -> DiskSpace:
    """Read the filesystem `path` lives on. Raises OSError when it cannot be read."""
    st = os.statvfs(path)
    return DiskSpace(total=st.f_blocks * st.f_frsize, available=st.f_bavail * st.f_frsize)
