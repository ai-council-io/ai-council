"""Which visible project a hook's directory belongs to (HK-1.2, step 5).

What it does not do: see a project the caller cannot see. It matches over the listing the gateway
gives the caller, so a checkout of a repository whose project is hidden from them is matched by its
directory's name, as before the remote rule existed, and may land on another project of that name.
And it does not fold `-` and `_`: that is `mcp_server.client.resolve_project`'s rule for a name an
agent typed, a different question with a different refusal. Both are written down in
`knowledge/decision/fa754e2de88f4a64bdbbf62319d6b518` (step 5).

The rules, first answer wins — the hook's own, which ran on the developer's machine until HK-1.2,
with the remote rule added after the exact id:

1. ``id`` — the directory is named by a project's id (the AI-chat bridge's clone root).
2. ``remote`` — the digest of the checkout's ``origin`` equals that of a repository of exactly one
   visible project. A folder's name is whatever somebody called it; the remote is what git says the
   checkout is. Two projects holding the repository decide nothing.
3. ``name`` — the project's name, ignoring case.
4. ``repository_url`` — the last segment of the project's ``repository_url``.
5. ``repository`` — a repository's name or the last segment of its ``local_path`` (ADR-046: a
   session inside one repository of a multi-repo project); answers the repository's name.
6. ``partial`` — the only project whose name contains the directory's name.

``repository`` in the answer is the prefix a hook puts before its paths (ADR-046). The remote rule
names it only for a project of several repositories, where a path starts with the repository's name;
the name rule never named one, and a project found by its remote is the same project.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from ai_council_shared.repo_identity import identity_digest, repository_identity

__all__ = ["Found", "lookup"]

_Project = Mapping[str, object]


@dataclass(frozen=True)
class Found:
    """A project, the repository prefix a hook puts before its paths ("" for none), and the rule."""

    project_id: str
    repository: str
    matched_by: str


def lookup(projects: Iterable[_Project], name: str, remote: str = "") -> Found | None:
    """The project *name* (a directory's) and *remote* (the digest of its ``origin``) belong to."""
    visible = [p for p in projects if isinstance(p, Mapping)]
    wanted = name.lower()
    if not wanted:
        return None
    return (
        _first(visible, lambda p: _text(p, "id").lower() == wanted, "id")
        or _by_remote(visible, remote)
        or _first(visible, lambda p: _text(p, "name").lower() == wanted, "name")
        or _first(visible, lambda p: _last_segment(_text(p, "repository_url")) == wanted, "repository_url")
        or _by_repository(visible, wanted)
        or _by_part(visible, wanted)
    )


def _text(row: Mapping[str, object], key: str) -> str:
    value = row.get(key)
    return value if isinstance(value, str) else ""


def _last_segment(path: str) -> str:
    return path.rstrip("/").rsplit("/", 1)[-1].lower()


def _repositories(project: _Project) -> list[Mapping[str, object]]:
    rows = project.get("repositories")
    return [r for r in rows if isinstance(r, Mapping)] if isinstance(rows, list) else []


def _first(projects: list[_Project], rule: Callable[[_Project], bool], matched_by: str) -> Found | None:
    for project in projects:
        if rule(project):
            return Found(_text(project, "id"), "", matched_by)
    return None


def _by_remote(projects: list[_Project], remote: str) -> Found | None:
    if not remote:
        return None
    holders: dict[str, Found] = {}
    for project in projects:
        repositories = _repositories(project)
        for repository in repositories:
            if identity_digest(repository_identity(_text(repository, "canonical_url"))) == remote:
                prefix = _text(repository, "name") if len(repositories) > 1 else ""
                holders.setdefault(_text(project, "id"), Found(_text(project, "id"), prefix, "remote"))
    return next(iter(holders.values())) if len(holders) == 1 else None


def _by_repository(projects: list[_Project], wanted: str) -> Found | None:
    for project in projects:
        for repository in _repositories(project):
            local = _text(repository, "local_path").rstrip("/")
            names = (_text(repository, "name").lower(), local.rsplit("/", 1)[-1].lower() if local else "")
            if wanted in names:
                return Found(_text(project, "id"), _text(repository, "name"), "repository")
    return None


def _by_part(projects: list[_Project], wanted: str) -> Found | None:
    hits = [p for p in projects if wanted in _text(p, "name").lower()]
    return Found(_text(hits[0], "id"), "", "partial") if len(hits) == 1 else None
