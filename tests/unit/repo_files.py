"""The repository's files as git sees them — the population a repository-wide gate walks.

What this does NOT include: files git ignores. That is the point, and it has one cost —
a file a gate should see but that sits in an ignored directory is invisible here, so a
generated script under ``dist/`` is not gated.

Why not ``Path.rglob`` from the root: it also walks every OTHER checkout nested in the tree.
``.claude/worktrees/<agent>/`` holds a full copy of the repository at the commit an agent
started from. Measured 2026-09-17: four Dockerfile gates failed on files that existed only in
two agents' worktrees, while the main tree passed — a red suite about code nobody was
changing. Each walk had its own list of directories to skip (``.git``, ``node_modules``,
``dist``, ``.venv``), and none of those lists could know about the next nested checkout.

Asking git — tracked files plus untracked files that are not ignored — takes the exclusions
from the repository's own ``.gitignore`` and still includes a new file nobody has committed
yet, which is exactly the file a gate exists to catch.
"""

from __future__ import annotations

import fnmatch
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def repo_files(pattern: str = "*", *, root: Path = REPO_ROOT) -> list[Path]:
    """Files under ``root`` that git tracks or would track, whose NAME matches ``pattern``."""
    listing = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],  # noqa: S607
        cwd=root, capture_output=True, check=True,
    )
    names = listing.stdout.decode("utf-8", "surrogateescape").split("\0")
    return sorted(
        path
        for path in (root / name for name in names if name)
        if fnmatch.fnmatch(path.name, pattern) and path.is_file()
    )
