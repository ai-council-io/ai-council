"""Harvest agent-written files from a per-session scratch directory.

The read-only AI Chat agent may write articles / analyses / reports to its
scratch directory — the only location the permission decider
(:func:`claude_bridge.chat_permission.build_permission_decider`)
lets it write. After each turn the :class:`ScratchHarvester` scans that
directory and, for every NEW or CHANGED file (keyed by relative path + content
SHA-256), yields a :class:`HarvestedFile` the bridge uploads as a downloadable
conversation artifact.

The dedup registry is in-memory per session, and the scratch directory is wiped
on session end, so a given file is published exactly once. A file the agent
rewrites in a later turn gets a new SHA and is published again as a new version.
"""
from __future__ import annotations

import hashlib
import mimetypes
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class HarvestedFile:
    """One newly-produced scratch file ready to become a download."""

    relpath: str
    filename: str
    content: bytes
    mime_type: str
    sha256: str


class ScratchHarvester:
    """Scans a scratch directory for new/changed files, once per session."""

    def __init__(
        self,
        scratch_dir: str,
        *,
        max_file_bytes: int,
        max_files_per_turn: int,
    ) -> None:
        self._root = Path(scratch_dir)
        self._max_file_bytes = max_file_bytes
        self._max_files_per_turn = max_files_per_turn
        # (relpath, sha256) pairs already published this session.
        self._published: set[tuple[str, str]] = set()

    def harvest(self) -> list[HarvestedFile]:
        """Return files written since the last harvest (new or content-changed).

        Best-effort and defensive: unreadable files, symlinks, empty files, and
        files over the size cap are skipped rather than raised. At most
        ``max_files_per_turn`` files are returned per call (a sanity backstop).
        """
        if not self._root.is_dir():
            return []
        out: list[HarvestedFile] = []
        for path in sorted(self._root.rglob("*")):
            if len(out) >= self._max_files_per_turn:
                break
            # Skip symlinks defensively — never follow one out of the scratch
            # tree (the agent cannot create one without Bash, but stay strict).
            if path.is_symlink() or not path.is_file():
                continue
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size == 0 or size > self._max_file_bytes:
                continue
            try:
                content = path.read_bytes()
            except OSError:
                continue
            try:
                rel = str(path.relative_to(self._root))
            except ValueError:
                continue
            sha = hashlib.sha256(content).hexdigest()
            key = (rel, sha)
            if key in self._published:
                continue
            self._published.add(key)
            mime, _ = mimetypes.guess_type(path.name)
            out.append(
                HarvestedFile(
                    relpath=rel,
                    filename=path.name,
                    content=content,
                    mime_type=mime or "application/octet-stream",
                    sha256=sha,
                ),
            )
        return out


__all__ = ["HarvestedFile", "ScratchHarvester"]
