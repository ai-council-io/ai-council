from __future__ import annotations

from typing import Annotated, Any, Literal

from ai_council_shared.forge_providers import FORGE_PROVIDER_KEYS, PROJECT_PROVIDER_KEYS, forge_names
from pydantic import AfterValidator, BaseModel, Field


def _project_provider(value: str) -> str:
    if value not in PROJECT_PROVIDER_KEYS:
        msg = f"provider must be one of {forge_names(PROJECT_PROVIDER_KEYS)}, not {value!r}"
        raise ValueError(msg)
    return value


def _forge(value: str) -> str:
    if value not in FORGE_PROVIDER_KEYS:
        msg = f"provider must be a forge — one of {forge_names()}, not {value!r}"
        raise ValueError(msg)
    return value


#: A repository's provider: one of the forges (``ai_council_shared.forge_providers``, the same
#: list the ``ck_repositories_provider`` CHECK is derived from, ADR-213) or ``local``.
ProjectProvider = Annotated[str, AfterValidator(_project_provider)]
#: A forge — never ``local``.
ForgeProviderName = Annotated[str, AfterValidator(_forge)]


class CreateProjectRequest(BaseModel):
    """Request to create a project.

    After T2.1 (ADR-024/ADR-025) projects are identified by ``canonical_url``
    rather than a local filesystem path. The legacy ``repository_url`` field
    stays for back-compat with the existing local-project flow — for forge
    projects callers populate ``canonical_url`` + ``provider`` +
    ``provider_project_id``; ``repository_url`` can mirror ``canonical_url``
    so existing UI readers (project cards, breadcrumbs) keep working.
    """

    name: str = Field(..., min_length=1, max_length=255, description="Project name")
    # ADR-046: optional — a project may be created without code (0 repos);
    # repositories are added afterwards via POST /projects/{id}/repositories.
    repository_url: str | None = Field(
        None, description="Path to project directory or remote URL (legacy 1-repo shortcut)",
    )
    description: str | None = Field(None, max_length=2000, description="Project description")
    default_branch: str = Field("main", description="Default branch")

    # Forge-identity fields (T1.7.c wires these from NewProjectFromForgeDialog).
    canonical_url: str | None = Field(
        None,
        description="Canonical forge URL (HTTPS). Empty ⇒ state-service synthesises ``local://<id>``.",
    )
    provider: ProjectProvider | None = Field(
        None,
        description="Forge family. Empty or omitted ⇒ server defaults to 'local'.",
    )
    provider_project_id: str | None = Field(
        None,
        description="Forge-internal id, in the forge's own form ('owner/name' on GitHub). None for provider='local'.",
    )


class RepositoryResponse(BaseModel):
    """A git repository belonging to a project (ADR-046)."""

    id: str
    project_id: str
    # Filesystem-safe directory name under the project root; immutable.
    name: str
    description: str = ""
    provider: ProjectProvider = "local"
    canonical_url: str
    provider_repo_id: str | None = None
    default_branch: str | None = None
    # provider='local' only: path under the projects mount.
    local_path: str | None = None
    last_polled_sha: str | None = None
    last_batch_sha: str | None = None
    # Live HEAD of the working tree (local repos only).
    current_branch: str | None = None
    # Commit-poll backoff (migration 063). A repository the forge refuses —
    # deleted, renamed, access revoked — is asked less and less often instead of
    # every sweep forever. These three are the only surface that tells an
    # operator WHY a repository went quiet; without them the repository simply
    # stops being polled and nothing anywhere says so.
    poll_consecutive_failures: int = 0
    # ISO-8601, or null when the repository is due now (never failed, or the
    # last poll succeeded).
    poll_next_at: str | None = None
    # The forge's own words from the last refusal. Null once a poll succeeds.
    poll_last_error: str | None = None


class ProjectPurgeResponse(BaseModel):
    """A project's deletion or clear, as state-service records it (ADR-180)."""

    kind: Literal["delete", "clear"]
    # ISO-8601; when it was asked for.
    requested_at: str | None = None
    requested_by: str | None = None
    # ``None`` while the work runs. Otherwise the step that ran out and why, in words a person
    # reads; asking again resumes.
    error: str | None = None


class ProjectClearOutcomeResponse(BaseModel):
    """What the last finished clear did, as the stores counted it (ADR-180).

    A clear runs in the background, so this is how the person who asked sees that their
    knowledge and conventions were kept — the reason the button promises it.
    """

    # ISO-8601; when the clear finished.
    finished_at: str
    requested_by: str | None = None
    # Nodes the analysis had marked as its own, and deleted.
    nodes_deleted: int
    # The project's nodes still there: repositories, branches, review verdicts, and nodes an
    # analysis wrote before it marked what it wrote.
    nodes_kept: int
    # Of the kept, the authored ones: knowledge, conventions, review overlays.
    nodes_kept_authored: int
    # Points deleted from the vector collections the analysis fills.
    points_deleted: int


class ProjectPurgeAccepted(BaseModel):
    """The answer to "delete" and "clear": the work is under way (202), not done (ADR-180).

    Deleting a project's data takes as long as the data is large, so the request returns as soon
    as the project is marked and the run started; the project itself then says how it is going
    (``ProjectResponse.purge``), and disappears from the listing when the deletion finishes.
    """

    kind: Literal["delete", "clear"]
    workflow_id: str
    # False when the same purge was already running and this request joined it.
    started: bool


class ProjectResponse(BaseModel):
    """Response with project data.

    ``canonical_url`` / ``provider`` / ``provider_project_id`` / ``default_branch``
    round-trip the T2.1 columns. Older clients that only read legacy fields
    (``repository_url``, ``languages``) keep working — the new fields are
    additive, and ``provider`` carries an explicit ``"local"`` default so
    grouping logic on the UI side does not have to handle ``None``.
    """

    id: str
    name: str
    repository_url: str | None = None
    languages: list[str] = []
    # What the creator said the project is; ``None`` when nobody said.
    description: str | None = None
    # No ``status``: it was a constant the gateway made up ("active" on reads, "created" on
    # create) that no service stored, and the dashboard card read it as the analysis state.
    canonical_url: str | None = None
    provider: ProjectProvider = "local"
    provider_project_id: str | None = None
    default_branch: str | None = None
    # Live HEAD ref of the local working tree, populated only for
    # ``provider='local'`` projects (we read ``<repo>/.git/HEAD`` cheaply
    # at request time). ``None`` for forge-backed projects (no local tree
    # to inspect from the gateway) and for local projects in detached-HEAD
    # state. Drives the New Task dialog's branch auto-fill so the user
    # sees the branch they're actually checked out on, not the stale
    # ``default_branch`` column the row was seeded with.
    current_branch: str | None = None
    # Owner UUID — ``None`` on legacy rows created before T1.8.a populated
    # this column from the authenticated user. The commit-poll sweep needs
    # a non-null owner to resolve the OAuth token for ``PollSince``.
    owner_id: str | None = None
    # Owning company (ADR-041). Declared here because a listing legitimately
    # spans MORE THAN ONE company: ``GET /projects?all_companies=true`` answers
    # with every tenant for a platform admin, and with every company the caller
    # is a member of for everyone else — and belonging to two companies is the
    # ordinary case, not the exotic one. All three consumers of that flag are
    # machine resolvers (the MCP ``list_projects`` tool, ``resolve_project``,
    # and the Claude Code hooks); the UI never sets it.
    #
    # Without this field a caller holding rows from two companies has nothing
    # to tell them apart, and two companies may each hold a project called
    # ``api``. That is why the gateway lists the ACTIVE company first and its
    # consumers take the first name match — a tie-break, not an answer: it was
    # written after knowledge was stored into a same-named project of a
    # DIFFERENT company. Exposing it leaks nothing, because the caller has
    # already received the row: the per-company gate decides which rows exist
    # for them, and this only says which of their companies each one is in.
    #
    # ``None`` on legacy rows predating the default-company backfill.
    company_id: str | None = None
    # Commit-poll watermark (T1.8.a). ``None`` = never polled; non-null
    # values advance monotonically via ``SetProjectLastPolledSha`` RPC.
    last_polled_sha: str | None = None
    # Nightly-batch dedup watermark + timestamp (T11.3.b/T11.4). ``None`` =
    # never batched. ``last_batch_at`` is ISO-8601; the quality pages render it
    # as "Metrics as of <date> (<relative> ago)".
    last_batch_sha: str | None = None
    last_batch_at: str | None = None
    # Extensible per-project settings (ADR-035, T8.2.d.2.a). Feature-namespaced
    # JSON object, e.g. ``{"precommit": {"lint_command": "...", ...}}``. Empty
    # ``{}`` when unset.
    settings: dict[str, Any] = {}
    # ADR-046: the project's repositories (0..N, ordered by creation time).
    # The legacy scalar fields above mirror the FIRST repository until M8.1.
    repositories: list[RepositoryResponse] = []
    # When somebody asked review to watch this project's merge requests (Step 6).
    # ISO-8601, and ``None`` means nobody has. A TIMESTAMP rather than a boolean
    # because the moment IS the sweep's watermark: enabling on a repository with
    # a hundred open merge requests must not queue a hundred reviews, so only
    # requests opened after this instant are considered. Two fields could
    # disagree; one cannot.
    mr_watch_enabled_at: str | None = None
    # A deletion or clear asked for and not finished (ADR-180); ``None`` when none is set.
    # A project being deleted keeps its row until the last step, so the UI shows it going
    # away — and, when a step ran out, why, with a way to ask again.
    purge: ProjectPurgeResponse | None = None
    # The last finished clear (ADR-180); ``None`` when the project was never cleared — not a
    # clear that removed nothing.
    last_clear: ProjectClearOutcomeResponse | None = None


class SetProjectMrWatchRequest(BaseModel):
    """Start or stop watching this project's merge requests (Step 6).

    The MOMENT carries no field on purpose: the server stamps it. A
    caller-supplied timestamp could be backdated, and backdating is exactly how
    enabling stops being cheap — every merge request opened before the ask would
    enter the sweep's window.
    """

    enabled: bool


class ProjectMrWatchResponse(BaseModel):
    """What watching this project now costs, read back from the server.

    ``enabled_at`` is the server's stamp, not the caller's clock, because the
    sweep's window is defined by the server's. ``enabled`` is derived from it
    rather than echoed from the request: the two cannot then disagree about a
    write that partially landed.
    """

    enabled: bool
    enabled_at: str | None = None


class MrSweepRepositorySchema(BaseModel):
    """One repository as the MR sweep's last look left it (ADR-147).

    ``state`` is the lower-cased ``MrSweepRepositoryState`` name: ``read``,
    ``unreadable`` or ``no_forge``. ``open_merge_requests`` is None unless ``read`` —
    "could not ask" and "has no forge" have no count, and a 0 would read as "none open".
    """

    repo_id: str
    state: str
    cause: str = ""
    open_merge_requests: int | None = None
    capped: bool = False
    observed_at: str | None = None


class MrSweepMergeRequestSchema(BaseModel):
    """One open merge request and what the sweep's last look did about it (ADR-147).

    ``outcome`` is the lower-cased ``MrSweepOutcome`` name. The three ``review_*`` /
    ``reviewed_head_sha`` fields are the merge request's watermark — the last review ever
    dispatched for it — and stay set when a later look refused a NEW head.
    """

    repo_id: str
    provider_mr_id: str
    number: int = 0
    title: str = ""
    source_branch: str = ""
    head_sha: str = ""
    web_url: str = ""
    opened_at: str | None = None
    outcome: str
    cause: str = ""
    observed_at: str | None = None
    reviewed_head_sha: str = ""
    review_run_id: str = ""
    review_dispatched_at: str | None = None


class MrSweepResponse(BaseModel):
    """What the MR sweep saw on its last look at this project (ADR-147).

    ``swept`` False means the sweep has never looked — a different answer from a look
    that found nothing open. ``interval_seconds`` is the sweep's own statement of how
    often it looks, None when it did not say, so a reader can tell a quiet project from
    a sweep that stopped without assuming a cadence.
    """

    swept: bool
    swept_at: str | None = None
    interval_seconds: int | None = None
    failure: str = ""
    repositories: list[MrSweepRepositorySchema] = Field(default_factory=list)
    merge_requests: list[MrSweepMergeRequestSchema] = Field(default_factory=list)


class RepositoryCreateRequest(BaseModel):
    """Add a repository to a project (ADR-046).

    Forge repos are identified by ``canonical_url`` (+ ``provider_repo_id``
    from the repo picker); local repos by ``local_path``. ``name`` is
    optional — empty triggers server-side slug derivation from the URL/path.
    """

    provider: ProjectProvider = Field(..., description="a forge, or local")
    canonical_url: str | None = Field(
        None, description="Canonical forge URL (required for a forge repository)",
    )
    provider_repo_id: str | None = Field(
        None, description="Forge-internal repo id, in the forge's own form ('owner/name' on GitHub)",
    )
    local_path: str | None = Field(
        None, description="Host path under the projects mount (required for local)",
    )
    name: str | None = Field(
        None, max_length=255, description="Directory name override (server slugs when empty)",
    )
    description: str | None = Field(None, max_length=2000)
    default_branch: str | None = Field(None, max_length=255)


class RepositoryUpdateRequest(BaseModel):
    """Update mutable repository fields; ``name``/``canonical_url`` are immutable."""

    description: str | None = Field(None, max_length=2000)
    default_branch: str | None = Field(None, max_length=255)


class RepositoryListResponse(BaseModel):
    """Repositories of a project."""

    repositories: list[RepositoryResponse]


class FriendlyProjectResponse(BaseModel):
    """A project befriended by the requested one (symmetric relation).

    Deliberately minimal: the friend list is filtered per caller, so it must
    not be embedded in the shared, project-keyed ``ProjectResponse``.
    """

    id: str
    name: str


class FriendlyProjectListResponse(BaseModel):
    """A project's friends, filtered to those the caller may see."""

    friends: list[FriendlyProjectResponse]


class FriendlyProjectCreateRequest(BaseModel):
    """Befriend another project. The link is symmetric — both projects gain it."""

    friend_project_id: str = Field(
        ..., min_length=1, description="UUID of the project to befriend",
    )


class UpdateProjectSettingsRequest(BaseModel):
    """Patch merged into a project's settings (ADR-035). Top-level merge —
    send a full section to change its sub-keys."""

    settings: dict[str, Any]


class ForgeLinkRequest(BaseModel):
    """Link a ``provider=local`` project to an existing forge repository
    (Tier 2). Persists the forge identity via ``UpdateProjectForgeIdentity``
    so the push/MR gate (which rejects ``provider='local'``) is unblocked.

    ``provider`` is restricted to forge families — linking *to* ``local`` is
    not a thing. The repo fields come from the forge repo picker, which is
    fed by ``GET /auth/forge/{provider}/repos`` (forge-service ``ListRepos``).
    """

    provider: ForgeProviderName = Field(
        ..., description="Forge family to link to",
    )
    provider_repo_id: str = Field(
        ..., min_length=1,
        description="Forge-internal repo id, in the forge's own form ('owner/name' on GitHub)",
    )
    canonical_url: str = Field(
        ..., min_length=1, description="Canonical forge URL (HTTPS) of the repo",
    )
    default_branch: str | None = Field(
        None,
        description="Repo default branch. None ⇒ leaves the current value untouched.",
    )


class ProjectListResponse(BaseModel):
    """Response with a list of projects."""

    projects: list[ProjectResponse]
    total: int


class DeleteProjectRequest(BaseModel):
    """Request body for ``DELETE /projects/{id}``.

    Defense-in-depth type-to-confirm: caller must echo the project's name
    verbatim. Mismatch is rejected with HTTP 400 *before* any cascade runs,
    so curl-mistypes / XSRF / mis-clicked admin scripts cannot wipe the
    wrong project. Pairs with the route-level ``Depends(require_admin)``.
    """

    confirm_name: str = Field(
        ..., min_length=1,
        description="Must equal the project's `name` field verbatim",
    )


class ReassignOwnerRequest(BaseModel):
    """Request body for ``POST /projects/{id}/owner`` (M6).

    Transfers a project onto a new owner. The owner drives background sweeps
    (analysis + commit-poll under the owner's per-user forge credentials); an
    admin uses this to rescue a project whose owner was deactivated/deleted.
    ``new_owner_id`` must reference an existing, active user (validated in
    state-service). Pairs with the route-level ``Depends(require_admin)``.
    """

    new_owner_id: str = Field(
        ..., min_length=1,
        description="User id of the new owner; must be an existing active user",
    )


class MoveProjectRequest(BaseModel):
    """Request body for ``POST /projects/{id}/move`` (ADR-041).

    Moves a project to another company/tenant. The project's owner must end up
    an active member of the target company (owner-bypass visibility needs it):

    * ``new_owner_id`` empty → keep the current owner. That owner must already
      be a member of the target company, or ``add_owner_to_target`` must be set.
    * ``new_owner_id`` set → hand ownership to this user, who must be a member of
      the target company (or be added via ``add_owner_to_target``).

    Authorized for a platform admin or a Company Manager of BOTH the source and
    target companies (a manager may only move between companies they manage).
    """

    target_company_id: str = Field(
        ..., min_length=1,
        description="Company (tenant) the project is moved into",
    )
    new_owner_id: str = Field(
        default="",
        description=(
            "Optional new owner; empty keeps the current owner. Must be (or be "
            "added as) a member of the target company"
        ),
    )
    add_owner_to_target: bool = Field(
        default=False,
        description=(
            "When the resulting owner is not yet a member of the target company, "
            "add them as a member as part of the move"
        ),
    )


class DeploymentSecretView(BaseModel):
    """One deployment secret, WITHOUT its value.

    The value is never rendered: the settings screen manages these items, and a
    licence key echoed back into a browser is the leak this whole design exists
    to avoid. Only the stand-provisioning path ever sees plaintext.
    """

    kind: str = Field(..., description='"file" or "variable".')
    name: str = Field(
        ...,
        description=(
            "Variable: the environment variable name. File: a stable label, "
            "also the staging filename while the path is unknown."
        ),
    )
    target_path: str = Field(
        "",
        description=(
            "Repo-relative destination for a file. Empty means nobody has "
            "established where it belongs yet — it is staged outside the "
            "worktree and an agent records the real path once a run proves it."
        ),
    )
    description: str = Field(
        "",
        description=(
            "What this is and how the project uses it. Read by the agent; its "
            "main input when working out where an unplaced file goes."
        ),
    )


class DeploymentSecretListResponse(BaseModel):
    secrets: list[DeploymentSecretView] = Field(default_factory=list)


class DeploymentSecretUpsertRequest(BaseModel):
    kind: str = Field(..., pattern="^(file|variable)$")
    name: str = Field(..., min_length=1, max_length=255)
    target_path: str = Field("", max_length=1024)
    description: str = Field("")
    value: str = Field(
        "",
        description=(
            "Plaintext. Omit together with ``value_unchanged`` to edit only the "
            "metadata of an existing item."
        ),
    )
    value_unchanged: bool = Field(
        False,
        description=(
            "Edit metadata without touching the stored value. Refused on a "
            "create — an empty secret that looks real is worse than an error."
        ),
    )
