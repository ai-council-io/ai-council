"""Stand layout resolution for multi-repo tasks (ADR-046, M5.2).

A task stand ``task-<id>`` comes in two shapes:

* **legacy** — the stand directory IS the git repository (single-repo
  projects; kept until M8);
* **container** — the stand is a directory of repositories, one
  subdirectory per repo (multi-repo projects, M5.1).

Every git-facing handler resolves the shape through
:func:`stand_repos` and operates per repository, so the two layouts
share one code path: legacy is simply the single-entry case with an
empty repo name (paths stay unprefixed — wire-compatible with every
existing caller).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class StandRepo:
    """One repository of a task stand.

    ``name`` is empty for the legacy layout (the stand is the repo) —
    path prefixes collapse to the bare relative path then.
    """

    name: str
    path: Path


def stand_repos(stand_dir: Path) -> list[StandRepo]:
    """Resolve the repositories of a stand (see module docstring).

    Legacy stand → one entry with an empty name. Container stand → one
    entry per direct subdirectory containing ``.git``, sorted by name
    (deterministic aggregation order). Neither → empty list; the caller
    surfaces its own "not a git repo" error.
    """
    # Every probe here is a stat on a directory this process may not be able to
    # read. A build running as root inside the container leaves root-owned,
    # mode-0500 subdirectories in the worktree, and `Path.exists()` raises
    # PermissionError on those rather than returning False — which used to
    # escape all the way out of the file watcher's periodic loop and stop change
    # detection for EVERY task on the VM, not just the unreadable one.
    #
    # A directory we cannot look inside is not a repo. That is the whole of it.
    if _has_git_dir(stand_dir):
        return [StandRepo(name="", path=stand_dir)]
    repos: list[StandRepo] = []
    try:
        entries = sorted(stand_dir.iterdir(), key=lambda e: e.name)
    except OSError:
        return []
    for entry in entries:
        try:
            is_repo = entry.is_dir() and _has_git_dir(entry)
        except OSError:
            continue
        if is_repo:
            repos.append(StandRepo(name=entry.name, path=entry))
    return repos


def _has_git_dir(path: Path) -> bool:
    """``(path / ".git").exists()`` that answers False instead of raising."""
    try:
        return (path / ".git").exists()
    except OSError:
        return False


def prefix_rel_path(repo_name: str, rel_path: str) -> str:
    """Project-root-relative path of a repo-relative path."""
    return f"{repo_name}/{rel_path}" if repo_name else rel_path


def split_path_filter(
    paths: list[str], repos: list[StandRepo],
) -> dict[str, list[str]]:
    """Split project-root-relative path filters per repository.

    Legacy (single unnamed repo): everything belongs to it verbatim.
    Container: an entry ``<repo>/<rest>`` maps to that repo as
    ``<rest>``; a bare ``<repo>`` entry selects the whole repo (empty
    filter list would mean "no filter", so it maps to ``.``). Entries
    matching no repo are dropped — a filter must never silently widen
    to the whole stand.
    """
    if len(repos) == 1 and not repos[0].name:
        return {"": list(paths)}
    by_name: dict[str, list[str]] = {}
    names = {r.name for r in repos}
    for raw in paths:
        head, _, rest = raw.partition("/")
        if head not in names:
            continue
        by_name.setdefault(head, []).append(rest or ".")
    return by_name
