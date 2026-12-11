"""Repo-prefix normalization for incremental analysis paths (ADR-046, M2.6).

Hook-driven incremental triggers (per-file reanalyze, session-batch
``changed_files``) originate in a developer's working copy of ONE repository,
so their relative paths are repo-blind (``src/main.py``). Under the ADR-046
multi-repo layout the project root is a container directory and every stored
graph path carries the repository-name prefix (``repo_a/src/main.py``).

Normalization is EXISTENCE-driven against the actual root layout, so it
adapts to the project's migration state with no hook changes:

* legacy root (the root IS the repo): ``root/rel`` exists → path unchanged;
* multi-repo root: ``root/<repo>/rel`` exists in exactly one repo → prefix;
* ambiguous (same relative path in several repos): deterministic first match
  (sorted) with a warning — re-analysing an existing file of the wrong repo
  stores correct content for THAT file, which is a far smaller failure than
  dropping the trigger;
* nowhere on disk (deleted file): returned unchanged — the caller may probe
  the graph for prefixed variants (see ``reanalyze_file``).
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)


def repo_dir_names(project_root: Path) -> list[str]:
    """Top-level repository directory names under a multi-repo root.

    A repository is a direct subdirectory carrying ``.git`` — a clone — **or a SYMLINK to a
    directory**, which is how Council plants a local repository's live tree in the root
    (``_ensure_local_symlink``). Sorted for deterministic ambiguity handling.

    The symlink half is not a convenience. A ``local`` project's tree need not be a git
    repository at all; that shape is supported and the smoke fixture is one. Requiring ``.git``
    made every per-file reanalysis of such a project resolve to nothing — measured 2026-09-14 on
    the live stack: the file was written into ``/clones/<pid>/ai-council-smoke/inventory/`` and
    was visible there from inside the worker, ``repo_dir_names`` returned ``[]``, the path stayed
    repo-blind, nothing existed at ``root/<rel>`` — and the worker read the edit as a DELETION
    (``File deleted, cleaned up 0 FQNs``, at INFO) on every pass. The graph never followed the
    code for that project, and nothing said so.

    An ordinary subdirectory with neither mark is NOT a repository: in a legacy single-repo root
    every source folder would otherwise become a prefix candidate for a path the root does not
    hold, and the trigger would be answered about a file nobody edited.
    """
    names: list[str] = []
    try:
        entries = list(os.scandir(project_root))
    except OSError:
        return names
    for entry in entries:
        try:
            if not entry.is_dir(follow_symlinks=True):
                continue
            if entry.is_symlink() or (Path(entry.path) / ".git").exists():
                names.append(entry.name)
        except OSError:
            continue
    return sorted(names)


def normalize_incremental_path(project_root: Path, rel_path: str) -> str:
    """Map a possibly repo-blind relative path onto the project root layout."""
    if not rel_path:
        return rel_path
    if (project_root / rel_path).exists():
        return rel_path
    candidates = [
        name for name in repo_dir_names(project_root)
        if (project_root / name / rel_path).exists()
    ]
    if not candidates:
        return rel_path
    if len(candidates) > 1:
        logger.warning(
            "Ambiguous incremental path %r exists in repos %s — using %r",
            rel_path, candidates, candidates[0],
        )
    return f"{candidates[0]}/{rel_path}"
