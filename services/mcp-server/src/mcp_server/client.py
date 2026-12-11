from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping, Sequence
from typing import Any

from mcp_server.caller import caller_identity
from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.project_scope import ProjectScope, note_project

logger = logging.getLogger(__name__)

GATEWAY_URL = os.getenv("AI_COUNCIL_GATEWAY_URL", "http://api-gateway:8000")
DEFAULT_PROJECT = os.getenv("AI_COUNCIL_DEFAULT_PROJECT", "")
# T-WD-009 — workspace task chats can preset a default task_id so the
# diff/enrichment MCP tools can be called without an explicit argument.
# The VM-side launcher (council-agent .claude/settings.json generator)
# stamps this on the runner's environment.
DEFAULT_TASK = os.getenv("AI_COUNCIL_DEFAULT_TASK", "")

_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)

_client: AsyncHTTPClient | None = None


def get_client() -> AsyncHTTPClient:
    """Get the singleton gateway client instance.

    The client holds no token: each request forwards the caller's incoming
    ``Authorization`` header (see ``gateway_client._AuthenticatedClientBase``).
    """
    global _client  # noqa: PLW0603
    if _client is None:
        _client = AsyncHTTPClient(base_url=GATEWAY_URL)
    return _client


def _normalize_project_name(name: str | None) -> str:
    """Fold the separators projects disagree about into one form.

    ``ai-council``, ``ai_council`` and ``ai council`` name the same thing; only
    ``/`` is kept, because it separates a namespace from a project and dropping
    it would merge genuinely different rows.
    """
    return re.sub(r"[-_\s]+", "_", (name or "").strip().lower())


_PROJECT_QUALIFIED = re.compile(
    r"^(?P<project>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})::",
    re.IGNORECASE,
)


def project_named_by_an_address(address: str) -> str:
    """The project an entity address names, or "" when it names none.

    Every FQN this server HANDS OUT is project-qualified — ``<project-uuid>::knowledge/…`` — and
    the four tools that read or write one by address then demanded the same project again in a
    second argument, where omitting it is a validation error before any code runs. Measured on
    the Agent impediments journal, 2026-10-01..16: an agent passed the address exactly as
    `list_knowledge` had printed it and the call was refused with "project: Field required", so
    the one argument the caller had was not enough for the tool that had given it.

    An explicitly named ``project`` always wins over this — `resolve_project` is called with the
    caller's own value first. Nothing is widened by reading the address: the gateway still gates
    the project it resolves, and the address could only name a project the caller was already
    handed.
    """
    match = _PROJECT_QUALIFIED.match((address or "").strip())
    return match.group("project") if match else ""


def _ambiguous_message(project: str, matches: list[dict]) -> str:
    names = [f"  - {p.get('name')} ({p.get('id')})" for p in matches]
    return (
        f"Ambiguous project name '{project}'. Pass one of these ids instead:\n"
        + "\n".join(names)
    )


async def resolve_project(project: str | None) -> str:
    """Resolve a project identifier to a UUID.

    Accepts either a UUID string or a project name.
    If the value looks like a UUID, it is returned as-is.
    Otherwise, fetches the project list and matches by name
    (case-insensitive).

    The lookup asks the gateway for everything the caller can reach
    (``all_companies``): every tenant for a platform admin, every company they
    are a member of for anyone else. It widens nobody's authority — each company
    is still gated by that company's own permissions — it only stops a *name*
    from being unresolvable for a caller who may already act on that project by
    id.

    The ``list_projects`` tool asks for the SAME scope, and must keep doing so.
    While it did not, a project this function resolved happily was missing from
    the listing an agent is told to consult first, and "not in the list" reads as
    "does not exist".

    With no project named (and no deployment default), the answer is the project the CALLER is
    working in: the gateway remembers which projects this caller's session — else its working
    tree — reported through the hooks. One such project is used, and the tool's answer says it
    was derived (`mcp_server.project_scope`); several are named back and refused; none leaves the
    old answer, the list of every project the caller can see. A derived id the caller can no
    longer see is dropped, so revoked access never resolves.

    Args:
        project: Project UUID, project name, or None.

    Returns:
        Project UUID string.

    Raises:
        ValueError: If project is None or name cannot be resolved.
    """
    # Fall back to env default if not specified
    if not project:
        project = DEFAULT_PROJECT or None

    if project and _UUID_RE.match(project):
        note_project(ProjectScope(project))
        return project

    client = get_client()
    derived_ids, derived_from = ([], "") if project else await projects_the_caller_works_in()
    result = await client.list_projects(all_companies=True)
    projects = result.get("projects", result if isinstance(result, list) else [])

    if not project:
        visible = {str(p.get("id")): p for p in projects}
        works_in = [visible[i] for i in derived_ids if i in visible]
        if len(works_in) == 1:
            chosen = works_in[0]
            note_project(ProjectScope(
                str(chosen["id"]), str(chosen.get("name") or ""), derived_from,
            ))
            logger.info("Derived project %s from the caller's %s", chosen["id"], derived_from)
            return str(chosen["id"])
        if works_in:
            names = [f"  - {p.get('name')} ({p.get('id')})" for p in works_in]
            raise ValueError(
                f"No project specified, and your {derived_from} has been working in "
                f"{len(works_in)} projects, so none was chosen. Pass one of them:\n"
                + "\n".join(names)
            )
        if len(projects) == 1:
            # Nothing derived, and nothing to be ambiguous about. This is the in-stack job's
            # case: a job token is minted for ONE project, so the only project it can reach IS
            # its project — and it has no session and no working tree, so the derivation above
            # can never fire for it. Measured on prod: nine impediment reports from distillation
            # jobs, every one with an empty project_id, each therefore unattributable to the
            # project whose ticket produced it.
            #
            # Safe for an interactive caller by construction: anybody who can see two projects
            # still gets the refusal below, so this widens no authority and guesses nothing —
            # with one visible project there is no second candidate to be wrong about.
            only = projects[0]
            note_project(ProjectScope(
                str(only["id"]), str(only.get("name") or ""), "only visible project",
            ))
            logger.info(
                "Derived project %s: it is the only one this caller can see", only["id"],
            )
            return str(only["id"])
        names = [f"  - {p.get('name')} ({p.get('id')})" for p in projects]
        raise ValueError(
            "No project specified. Available projects:\n" + "\n".join(names)
        )

    # Match by name — exact first, and exact means "the same name", not "the same
    # bytes". A repository directory, a GitLab path and a display name disagree
    # about ``-`` vs ``_`` for the same project, and treating that as a
    # difference is worse than cosmetic: on 2026-07-31 ``ai-council`` missed the
    # project actually called ``ai_council`` and fell through to a PARTIAL match
    # on the unrelated ``ai-council/license_gen``, which — being the only
    # substring hit — resolved silently. Knowledge was written into it.
    wanted = _normalize_project_name(project)
    exact = [p for p in projects if _normalize_project_name(p.get("name")) == wanted]
    if len(exact) == 1:
        logger.info("Resolved project name '%s' -> %s", project, exact[0]["id"])
        note_project(ProjectScope(str(exact[0]["id"]), str(exact[0].get("name") or "")))
        return exact[0]["id"]
    if len(exact) > 1:
        raise ValueError(
            _ambiguous_message(project, exact),
        )

    # Partial match (project name contains the query)
    matches = [p for p in projects if wanted in _normalize_project_name(p.get("name"))]
    if len(matches) == 1:
        p = matches[0]
        logger.info("Resolved project name '%s' (partial) -> %s", project, p["id"])
        note_project(ProjectScope(str(p["id"]), str(p.get("name") or "")))
        return p["id"]

    if len(matches) > 1:
        raise ValueError(_ambiguous_message(project, matches))

    names = [f"  - {p.get('name')} ({p.get('id')})" for p in projects]
    raise ValueError(
        f"Project '{project}' not found. Available projects:\n" + "\n".join(names)
    )


async def projects_the_caller_works_in(
    client: Any = None,  # noqa: ANN401 — the gateway client, typed structurally
) -> tuple[list[str], str]:
    """The projects this caller's session (else its tree) reported, and which one answered.

    Asked only with an identity to ask about: a client that names neither its session nor its tree
    has no readings of its own, and the gateway would answer nothing. A gateway that cannot answer
    is logged and read as "nothing recorded", which falls back to the full list — never to a guess.

    Two readers: `resolve_project` (a caller that named no project) and `review_branch` (a tree
    that reported no branch for the project it asked about — reported ELSEWHERE, or nowhere).
    `client` is the one the caller already holds; the singleton otherwise.
    """
    caller = caller_identity()
    if not caller.session_id and not caller.tree_id:
        return [], ""
    try:
        answer = await (client or get_client()).get_session_projects(
            session_id=caller.session_id, tree=caller.tree_id,
        )
    except Exception:
        logger.warning(
            "could not ask which projects this caller works in; listing every project instead",
            exc_info=True,
        )
        return [], ""
    raw = answer.get("projects") if isinstance(answer, dict) else None
    ids = [str(item) for item in raw] if isinstance(raw, list) else []
    return ids, str(answer.get("source") or "") if isinstance(answer, dict) else ""


async def resolve_repo(project_id: str, repo: str | None) -> str:
    """Resolve a repository identifier to its id. Empty stays empty.

    Reading on a branch is only unambiguous in a multi-repository project when
    the reader also names the repository (ADR-046): without one a branch NAME is
    project-wide identity, which is deliberate — a task branch spans every
    repository it touches — and which over-shares when two unrelated
    repositories merely reuse a name. Reproduced live (2026-08-02, ninth run): a
    reader who named a branch but no repository was served another repository's
    private knowledge.

    The trade-off is documented; the escape from it was not reachable. ``repo``
    took a Council-internal UUID, while a caller knows a checkout, a directory
    name and a branch — and is told in the same breath to read the branch from
    ``git rev-parse``. Nothing turned any of that into an id (D18).

    So a name is accepted here, exactly as :func:`resolve_project` accepts one,
    with the same separator folding: a directory, a forge path and a display
    name disagree about ``-`` versus ``_`` for one repository.

    Empty in, empty out. This widens what a caller can SAY, never what is
    assumed when they say nothing.

    An unknown or ambiguous name RAISES rather than falling back to empty:
    falling back would hand the caller the project-wide view they were trying to
    narrow, which is the leak this exists to let them avoid.
    """
    if not repo:
        return ""
    if _UUID_RE.match(repo):
        return repo

    project = await get_client().get_project(project_id)
    repos = project.get("repositories", []) or []
    matches = repositories_named(repos, repo)
    if len(matches) == 1:
        return str(matches[0]["id"])

    listing = repository_listing(repos)
    if len(matches) > 1:
        raise ValueError(
            f"Repository '{repo}' is ambiguous in this project:\n{listing}",
        )
    raise ValueError(
        f"Repository '{repo}' not found. This project has:\n{listing}",
    )


def repositories_named(
    repositories: Sequence[Mapping[str, Any]], repo: str,
) -> list[Mapping[str, Any]]:
    """The project's repositories that *repo* names — by id, else by name.

    ONE reading of "which repository did the caller mean" for every tool that takes
    one (`resolve_repo`, `review_local_changes`). An exact id wins; then the names,
    folded the way :func:`resolve_project` folds them (a directory, a forge path and a
    display name disagree about ``-`` versus ``_``); only when no name matches exactly
    does a unique fragment count. More than one result is the caller's ambiguity to
    resolve, never ours to pick from.
    """
    by_id = [r for r in repositories if str(r.get("id", "")) == repo]
    if by_id:
        return by_id
    wanted = _normalize_project_name(repo)
    exact = [
        r for r in repositories if _normalize_project_name(r.get("name")) == wanted
    ]
    if exact:
        return exact
    return [
        r for r in repositories if wanted in _normalize_project_name(r.get("name"))
    ]


def repository_listing(repositories: Sequence[Mapping[str, Any]]) -> str:
    """The project's repositories as a caller can pass them back: name and id."""
    return "\n".join(f"  - {r.get('name')} ({r.get('id')})" for r in repositories)


def current_task_id() -> str:
    """The workspace task this MCP server serves, or empty.

    Unlike :func:`resolve_task` this never raises: it answers "which stand is
    this?", and outside a stand the honest answer is "none". It decides two
    things (ADR-061 §4) — which uncommitted entries the caller may read back,
    and which entries leave when the task is deleted. Empty matches no anchor,
    which is exactly right for a reader outside any task.
    """
    return DEFAULT_TASK


def resolve_task(task_id: str | None) -> str:
    """Resolve a workspace task id from the explicit arg or env default.

    Task ids are always UUIDs — no name-based resolution.  Returns the
    arg verbatim when present; otherwise falls back to
    ``AI_COUNCIL_DEFAULT_TASK`` (set by the workspace runner).
    """
    if task_id:
        return task_id
    if DEFAULT_TASK:
        return DEFAULT_TASK
    raise ValueError(
        "task_id is required.  Pass it explicitly or set "
        "AI_COUNCIL_DEFAULT_TASK on the workspace runner.",
    )
