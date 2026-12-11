"""Choosing which of a session's files a knowledge entry should cite (AM-10.1).

Pure, and deliberately so. The caller is the hook program's `knowledge-provenance` hook, which only
asks; this choice decides which files an entry reaches readers of, so it lives here, under test.

Why this exists at all: `cited_files` become the entry's :TOUCHED links, so an entry that names
no files reaches the readers of the code it was written about only through its anchors. Asking
the agent to name them was the alternative and it loses on evidence — across ~20 entries written in one
session before this landed, not one would have named a file, because nobody remembers a
parameter that is optional. The session's own file events already say what was worked on.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

__all__ = ["MAX_CITED_FILES", "select_cited_files"]

#: The same ceiling `graph_service.domain.provenance.MAX_CITED_FILES` enforces on write. Kept
#: equal on purpose: a larger number here would be silently trimmed one layer down, where the
#: truncation is invisible to whoever asked. A pinned test compares the two.
MAX_CITED_FILES = 50


def _usable(paths: Iterable[str]) -> list[str]:
    """Repo-relative paths only, deduplicated and sorted.

    The telemetry hook stores each path relative to the project root, so a path that is STILL
    absolute is a file outside the project — an agent's own notes, something in `$HOME` — and
    git cannot say anything about it. Same for anything reaching outside the root with `..`.
    Sorted so a run is reproducible and a truncation is not arbitrary.
    """
    cleaned = {
        stripped
        for path in paths
        if (stripped := str(path).strip())
        and not stripped.startswith("/")
        and not stripped.startswith("../")
        and "/../" not in stripped
    }
    return sorted(cleaned)


def select_cited_files(
    edited: Sequence[str],
    read: Sequence[str],
    limit: int = MAX_CITED_FILES,
) -> tuple[list[str], str]:
    """The files to cite, and which channel they came from.

    Edits win whenever the window has any, because an entry is usually about what changed.
    Reads are the fallback rather than an addition: in a normal session reads outnumber the
    edits that matter, so merging them would spend the cap on files the agent merely glanced
    at — and every extra citation delivers the entry to the readers of a file it is not about.

    Reads are still used when nothing was edited. An audit or a diagnosis produces knowledge
    about the code it read, and citing nothing would leave it reachable only by its anchors.

    Returns ``([], "")`` when the window holds nothing usable. The empty source is the signal
    for the caller to write NOTHING: recording an empty list is the positive claim "this entry
    rests on no files", which is a different thing from "nobody has said yet" and would stop
    the backfill from ever filling it.
    """
    cap = MAX_CITED_FILES if limit <= 0 else min(limit, MAX_CITED_FILES)

    for source, paths in (("edited", edited), ("read", read)):
        usable = _usable(paths)
        if usable:
            return usable[:cap], source
    return [], ""
