"""Which file of a project an absolute path in a tool call names, or that it names none.

A path from a repository's root means the same on every machine. An absolute path says nothing to a
server: the most it could do is compare the path's end with what it stores, and
`~/projects/keycloak/.gitignore` ends the way `ai-council/.gitignore` does. Measured 2026-10-28 and
again 2026-11-03: a keycloak file got three of ai_council's entries, a scratch `.md` two of its rules
(knowledge/note/620c5d5d4a3a41b987b3235681e7b473). And a new file at the top of a repository, in a
checkout named otherwise, has no segment in common with anything, so a tail cannot place it at all.

So the end of a path is not evidence here, and this module asks for evidence, strongest first:

    the bridge's facts   git on the machine the file lies on: `params._meta["ai-council/paths"]`
                         (`council-hooks mcp-bridge`, `placement::file_facts`). The path from the repository's
                         root, whether it is the session's repository, and a digest of its remote
    the caller's tree    `X-AI-Council-Tree` is a digest of the directory the client works in, so the
                         prefix of the path that hashes to it IS that directory, and the rest is the
                         path from it. No new data leaves the machine: the path was in the call
    neither              a direct registration names nothing; the answer says so and how to ask

Which project a repository belongs to is decided here, where the project's repositories are known. A
remote listed among them is that repository, under its name. The session's own repository counts for
the project the session works in, and for a session with no readings yet, which has named no other.

What it does not do. It does not authenticate: every fact is set by a process on the caller's machine
and any process there can lie, like the headers in `mcp_server.caller`; a lie costs only the liar
another project's rules, which their token could read anyway. It does not resolve a symbolic link in a
path checked against the tree, because the directory it hashes was printed by git with the links
resolved: such a path is answered as outside the tree and goes through only with the bridge's facts.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from ai_council_shared.mcp_config import PATH_FACTS_META
from ai_council_shared.repo_identity import identity_digest, repository_identity

from mcp_server.caller import caller_identity
from mcp_server.client import projects_the_caller_works_in
from mcp_server.incoming import incoming_context
from mcp_server.xml_text import xml_attr

logger = logging.getLogger(__name__)

#: Why a path gets nothing, in the words the agent reads next to it.
NOT_ONE_OF_THIS_PROJECT_S = "it is in another repository, not one of this project's"
REPOSITORIES_UNREADABLE = "the project's repositories could not be read"
ANOTHER_PROJECT_S_SESSION = "it is in this session's repository, and this session works in another project"
OUTSIDE_THE_TREE = (
    "it is outside the working tree this client runs in, and this client says nothing more about it: "
    "if it is this project's, name it from its repository's root"
)
NO_EVIDENCE = (
    "this client says nothing about which repository holds it, and the end of a path does not say "
    "whose it is: name it from its repository's root"
)


class _ProjectsClient(Protocol):
    async def get_project(self, project_id: str) -> dict[str, Any]: ...

    async def get_session_projects(self, *, session_id: str = "", tree: str = "") -> dict[str, Any]: ...


@dataclass(frozen=True)
class OutsidePath:
    """A path the call named that is not this project's, and why."""

    path: str
    why: str


@dataclass(frozen=True)
class CallerPaths:
    """What to ask the project about, in the caller's order and each once, and what was left out."""

    asked: tuple[str, ...] = ()
    outside: tuple[OutsidePath, ...] = ()


def _bridge_facts() -> Mapping[str, Any]:
    """What the bridge said about the paths of this call; nothing outside a call or from another client."""
    meta = getattr(incoming_context(), "meta", None)
    facts = meta.get(PATH_FACTS_META) if isinstance(meta, Mapping) else None
    return facts if isinstance(facts, Mapping) else {}


def path_below_tree(path: str, tree_id: str) -> str | None:
    """The path below the directory that hashes to *tree_id*, or None when no prefix of it does.

    The digest is `hook_tree_id`'s: sha256 of the directory as git printed it, first 16 hex digits.
    Deepest first, so a tree nested in another is the nearer one.
    """
    segments = path.split("/")
    for cut in range(len(segments) - 1, 1, -1):
        directory = "/".join(segments[:cut])
        if hashlib.sha256(directory.encode("utf-8", "surrogateescape")).hexdigest()[:16] == tree_id:
            return "/".join(segments[cut:])
    return None


class _Evidence:
    """What this one call can say about its paths. Each question goes to the gateway at most once."""

    def __init__(self, client: _ProjectsClient, project_id: str) -> None:
        self._client = client
        self._project_id = project_id
        self._facts = _bridge_facts()
        self._tree_id = caller_identity().tree_id
        self._repositories: dict[str, str] | None = None
        self._repositories_read = False
        self._session_may_speak: bool | None = None

    async def _names_by_remote(self) -> dict[str, str]:
        """{digest of a repository's identity: its name} for this project; empty when unreadable."""
        if self._repositories is None:
            self._repositories = {}
            try:
                project = await self._client.get_project(self._project_id)
            except Exception:  # noqa: BLE001 — the answer says it could not tell
                logger.warning("could not read the repositories of project %s", self._project_id, exc_info=True)
                return self._repositories
            self._repositories_read = True
            for row in project.get("repositories") or []:
                digest = identity_digest(repository_identity(str(row.get("canonical_url") or "")))
                if digest and row.get("name"):
                    self._repositories[digest] = str(row["name"])
        return self._repositories

    async def _session_works_here(self) -> bool:
        """Whether a session's own repository may speak for this project.

        A session with no readings has named no other project, and the agent named this one.
        """
        if self._session_may_speak is None:
            ids, _source = await projects_the_caller_works_in(self._client)  # type: ignore[arg-type]
            self._session_may_speak = not ids or self._project_id in ids
        return self._session_may_speak

    async def _by_facts(self, path: str, fact: Mapping[str, Any]) -> str | OutsidePath:
        repo_path = str(fact.get("repo_path") or "")
        why = str(fact.get("why") or "")
        if not repo_path:
            return OutsidePath(path, why or NOT_ONE_OF_THIS_PROJECT_S)
        name = (await self._names_by_remote()).get(str(fact.get("remote") or ""))
        if name:
            return f"{name}/{repo_path}"
        if fact.get("same_repository"):
            return repo_path if await self._session_works_here() else OutsidePath(path, ANOTHER_PROJECT_S_SESSION)
        if why:
            return OutsidePath(path, why)
        return OutsidePath(path, NOT_ONE_OF_THIS_PROJECT_S if self._repositories_read else REPOSITORIES_UNREADABLE)

    async def _by_tree(self, path: str) -> str | OutsidePath:
        below = path_below_tree(path, self._tree_id) if self._tree_id else None
        if below is None:
            return OutsidePath(path, OUTSIDE_THE_TREE if self._tree_id else NO_EVIDENCE)
        return below if await self._session_works_here() else OutsidePath(path, ANOTHER_PROJECT_S_SESSION)

    async def place(self, path: str) -> str | OutsidePath:
        """The path to ask the project about, or why there is none."""
        fact = self._facts.get(path)
        return await (self._by_facts(path, fact) if isinstance(fact, Mapping) else self._by_tree(path))


async def place_caller_paths(
    client: _ProjectsClient, project_id: str, paths: Sequence[str],
) -> CallerPaths:
    """Every road from a tool's path argument to a project starts here.

    A relative path passes as written and costs nothing: `file_scope` reads it as the project stores
    it. Only an absolute path asks for evidence.
    """
    evidence: _Evidence | None = None
    asked: dict[str, None] = {}
    outside: list[OutsidePath] = []
    for path in dict.fromkeys(paths):
        if not path.startswith("/"):
            asked[path] = None
            continue
        evidence = evidence or _Evidence(client, project_id)
        placed = await evidence.place(path)
        if isinstance(placed, OutsidePath):
            outside.append(placed)
        else:
            asked[placed] = None
    return CallerPaths(tuple(asked), tuple(outside))


def outside_lines(outside: Sequence[OutsidePath]) -> list[str]:
    """One line per path that got nothing, each saying why, so an empty answer cannot read as "no rules"."""
    return [f'<not_this_project path="{xml_attr(item.path)}" why="{xml_attr(item.why)}" />' for item in outside]


__all__ = [
    "CallerPaths",
    "OutsidePath",
    "outside_lines",
    "path_below_tree",
    "place_caller_paths",
]
