"""Pydantic schemas for Workspace task REST endpoints (T4.7.a, ADR-025)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from api_gateway.task_submit import refuse_budget_config


class CreateTaskRequest(BaseModel):
    """Input for the ``New Task`` modal.

    The api-gateway calls state-service ``CreateTask`` with these fields
    plus the authenticated user_id, then asks the orchestrator to start
    the lifecycle workflow with the canonical_url + branch resolved
    from the project row.
    """

    project_id: str = Field(..., description="UUID of the project row.")
    vm_id: str = Field(..., description="UUID of the developer_vm to attach.")
    branch: str = Field(..., min_length=1, max_length=255)
    # gitflow new-branch flow (workspace New Task → "create new branch").
    # When non-empty AND different from ``branch``, the workflow tells the
    # agent to clone ``base_branch`` and ``git checkout -b <branch>`` off it
    # (clone_repo new_branch_mode). Empty / equal to ``branch`` → legacy
    # single-clone of an existing ``branch``. Forwarded verbatim to the
    # orchestrator; never persisted on the task row (clone-time only).
    base_branch: str = Field(
        "",
        max_length=255,
        description=(
            "Existing branch to start a new ``branch`` from. Empty = work on "
            "``branch`` directly (it must already exist on the remote)."
        ),
    )
    backend_config: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Runner config (provider/model/token_caps). Opaque to the "
            "api-gateway except ``token_caps``, which its budget gate reads; "
            "the runner reads the rest from the persisted row."
        ),
    )
    # Optional credentials forwarded into CloneRepo. Empty for public
    # repos. The api-gateway DOES NOT persist these — they pass through
    # straight to the workflow's input dataclass.
    git_username: str = Field("", description="Git push username (oauth2/x-access-token).")
    git_token: str = Field("", description="Short-lived OAuth token (kept in-memory only).")
    # Optional user-editable task name. Empty / missing → DB column
    # stays NULL, UI renders "Untitled task" placeholder.
    name: str | None = Field(
        None,
        max_length=200,
        description="Optional task name (max 200 chars). Empty/null = unnamed.",
    )

    @field_validator("backend_config")
    @classmethod
    def _budget_means_limits(cls, value: dict[str, Any]) -> dict[str, Any]:
        # Refused here, before the task exists: a cap the gate later reads as "no cap" is a limit the
        # person believes is in force (``api_gateway.task_submit``).
        refuse_budget_config(value)
        return value


class TaskResponse(BaseModel):
    """Single task row. Matches proto Task with epoch-second timestamps."""

    id: str
    user_id: str
    project_id: str
    # Empty string when the VM FK has been reset to NULL (defensive
    # path; normal tasks always carry a vm_id).
    vm_id: str
    branch: str
    base_commit: str = Field(
        "", description="HEAD SHA at clone time. Empty until CloneRepo completes.",
    )
    stand_path: str = Field(
        "", description="Absolute path on the VM. Empty until CloneRepo completes.",
    )
    status: str = Field(
        ...,
        description=(
            "One of: created, analyzing, active, submitted, completed, "
            "abandoned, archived, deleted."
        ),
    )
    backend_config: dict[str, Any] = Field(default_factory=dict)
    created_at: int = Field(..., description="Epoch seconds.")
    updated_at: int = Field(..., description="Epoch seconds.")
    name: str | None = Field(
        None,
        description=(
            "User-editable task name. Null when the task has not been "
            "named — the UI surfaces 'Untitled task' placeholder."
        ),
    )
    error_message: str | None = Field(
        None,
        description=(
            "Workflow-captured failure reason for terminal abandons. "
            "Null for healthy tasks; populated when "
            "``TaskLifecycleWorkflow`` exits via ``_abandon_and_exit`` "
            "with a non-empty error (clone failure, missing branch, "
            "agent crash, dispatch timeout). UI renders next to the "
            "abandoned status pill."
        ),
    )
    # MR tracking (T1.9.a + T8.4 + T8.5). Empty / None when no MR has
    # been opened for this task — the sidebar uses ``mr_provider_id``
    # as the "render badge?" gate.
    mr_provider_id: str = Field(
        "",
        description=(
            "Forge-side merge request id, as the forge numbers it (the PR number on "
            "GitHub). Empty until ``CreateMRForTask`` writes the row."
        ),
    )
    mr_state: str = Field(
        "",
        description=(
            "One of: open, merged, closed, locked. Empty when no MR "
            "exists. Refreshed by the ``task_mr_poll`` sweep."
        ),
    )
    mr_web_url: str = Field(
        "",
        description="Forge-side URL — UI badge opens it in a new tab.",
    )
    mr_target_branch: str = Field(
        "",
        description="MR target branch (usually main / master).",
    )
    mr_last_polled_at: int = Field(
        0,
        description=(
            "Epoch seconds of the last ``task_mr_poll`` sweep tick. "
            "Zero when the sweep has not observed this row yet."
        ),
    )
    # ADR-046 (M6.4): per-repo working state of a multi-repo task —
    # ``{repo_name: {base_commit, base_branch, mr_provider_id?, mr_state?,
    # mr_web_url?, mr_target_branch?}}``. None for legacy tasks.
    repo_state: dict[str, dict[str, Any]] | None = None


class TaskTokenSummaryResponse(BaseModel):
    """What a task's turns spent, by kind of token, and the caps its budget gate reads.

    The same figures ``task_submit.check_budget`` judges by (``state.GetTaskTokenSummary``), so the page's
    meter cannot read "under the cap" while the gate refuses. ``turns_without_tokens`` counts turns whose
    spend nobody measured: the sums are a lower bound while it is above zero.
    """

    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_creation_tokens: int
    turns_with_tokens: int
    turns_without_tokens: int
    token_caps: dict[str, int] = Field(default_factory=dict)


class SetTaskNoteRequest(BaseModel):
    """The task's working note (AM-12.1).

    Deliberately without a length bound here: state-service owns the cap and its refusal
    explains itself with both the size and the limit, whereas a pydantic error would only say
    "too long" — and the agent needs to know how much to trim.
    """

    note: str


class RenameTaskRequest(BaseModel):
    """Input for PATCH /tasks/{id}/name.

    Trimmed server-side; rejects empty / whitespace-only via min_length=1
    so the UI rename dialog can rely on a clean validation contract.
    """

    name: str = Field(..., min_length=1, max_length=200)


class CreateTaskResponse(BaseModel):
    """Response from POST /tasks — the persisted row + workflow handle."""

    task: TaskResponse
    workflow_id: str = Field(
        ..., description="Temporal workflow id driving this task.",
    )


class ListTasksResponse(BaseModel):
    tasks: list[TaskResponse]


class AbandonTaskResponse(BaseModel):
    """Response from POST /tasks/{id}/abandon.

    ``workflow_id`` is empty when the workflow was already terminal —
    the caller treats that as "task already done" rather than an error.
    """

    workflow_id: str


class SuggestCommitMessageRequest(BaseModel):
    """Body for POST /tasks/{id}/suggest-commit-message.

    ``paths`` mirrors the per-file selection the workspace UI tracks
    client-side (CommitBottomBar's ``stagedPaths``).  When non-empty
    the agent diffs only those files (``git diff [HEAD] -- <paths>``)
    so the LLM-drafted message describes exactly what ``git commit``
    will record.  Empty list means "everything in the working tree"
    — the legacy behaviour, kept for callers that don't track a
    selection.
    """

    paths: list[str] = []


class SuggestCommitMessageResponse(BaseModel):
    """Response from POST /tasks/{id}/suggest-commit-message (T8.2.b.4.b).

    The text is exactly what the runner produced (whitespace stripped,
    wrapping triple-backtick fence already removed by the runner-core
    extractor — see ``claude_bridge.commit_message``). The UI's commit
    bottom bar drops it into an editable textarea — operators tweak
    before clicking Commit.
    """

    commit_message: str


class SuggestBranchNameRequest(BaseModel):
    """Body for POST /tasks/suggest-branch-name.

    The task does not exist yet — the New Task dialog's «suggest» button
    drafts a branch name from the operator's task title alone. The LLM runs
    on the host-side ``agent-job-worker`` (headless ``claude -p``), ferried
    by the orchestrator's ``SuggestBranchName`` RPC.
    """

    task_title: str = Field(..., min_length=1, max_length=200)


class SuggestBranchNameResponse(BaseModel):
    """Response from POST /tasks/suggest-branch-name.

    The text is exactly what the runner produced (whitespace stripped,
    wrapping code fence removed, multi-line output reduced to the first
    non-empty line). The UI normalizes it into a valid git ref before
    filling the editable new-branch input — the operator can still edit it.
    """

    branch_name: str


class CommitTaskRequest(BaseModel):
    """Body for POST /tasks/{id}/commit (T8.2.d.1.c).

    The message can come straight from the operator-edited textarea in
    the workspace bottom bar (T8.2.c CommitBottomBar). Multi-line OK —
    the agent passes it through ``git commit -m`` argv (no shell), so
    embedded quotes / newlines / shell metas are safe.
    """

    message: str = Field(
        ...,
        min_length=1,
        description="Commit message body. Multi-line is supported.",
    )
    staged_paths: list[str] | None = Field(
        default=None,
        description=(
            "Optional explicit staging set: repo-relative paths the "
            "operator wants in this commit. When empty / omitted, the "
            "agent stages everything (``git add -A``). When non-empty, "
            "only those paths land in the commit; the rest stay dirty "
            "in the working tree."
        ),
    )


class CommitTaskResponse(BaseModel):
    """Response from POST /tasks/{id}/commit (T8.2.d.1.c).

    Carries the new commit's metadata so the UI can render a toast
    («committed abcdef0 — feat(scope): subject») and a "signed" badge.
    """

    commit_sha: str
    commit_subject: str
    signed: bool


class PreCommitCheckRequest(BaseModel):
    """Body for POST /tasks/{id}/precommit-check (T8.2.d.2.d).

    The command is resolved UI-side (task override ?? project default) and
    run via ``sh -c`` on the task's own VM — the operator owns that VM, and
    the endpoint is ownership-gated. Linter / test commands are shell strings
    (``make lint && pytest``, pipes), so this is intentional shell execution.
    """

    command: str = Field(
        ...,
        min_length=1,
        description="Resolved pre-commit shell command (lint or test).",
    )


class PreCommitCheckResponse(BaseModel):
    """Response from POST /tasks/{id}/precommit-check (T8.2.d.2.d).

    A non-zero ``exit_code`` is a normal result (findings); the UI parses
    ``output`` into a Problems summary.
    """

    exit_code: int
    output: str


class PushTaskRequest(BaseModel):
    """Body for POST /tasks/{id}/push (T8.3.5.a).

    The push pipeline is policy-gated: PushPolicyEvaluator (T8.3.4.a)
    reads forge protection rules, may require operator confirmations
    for protected branches.  Operator clicks Push without
    ``confirmed_reasons`` first → if 412 returns reason codes, the UI
    surfaces a checkbox modal → operator re-submits with each reason
    code in ``confirmed_reasons``.
    """

    branch: str = Field(
        ...,
        min_length=1,
        description="Local branch the agent should push (maps 1:1 to refs/heads/<branch>).",
    )
    force_push: bool = Field(
        default=False,
        description=(
            "Operator's explicit force-push flag.  Forge BLOCK rules "
            "(allow_force_pushes=False / per-user restrictions) cannot "
            "be confirmed away — UI shows them as a hard block."
        ),
    )
    confirmed_reasons: list[str] = Field(
        default_factory=list,
        description=(
            "Reason codes the operator has ticked in the confirmation "
            "modal — e.g. ['protected_branch', 'requires_approvals']. "
            "Empty on the first POST; populated on retry after a 412."
        ),
    )


class RepoPushResult(BaseModel):
    """Per-repository outcome of a multi-repo push (ADR-046, M5.4)."""

    repo: str
    pushed_sha: str
    remote_ref: str
    #: The forge's sentence for this repository's branch rules it did not show this connection
    #: (Bitbucket without repository admin, ADR-213): pushed, not judged by Council.
    protection_unreadable_because: str = ""


class PushTaskResponse(BaseModel):
    """Response from POST /tasks/{id}/push (T8.3.5.a) — success path.

    Carries the pushed commit SHA + canonical remote ref so the UI
    can render «Pushed abcdef0 to refs/heads/<branch>» and offer the
    Create MR affordance (T8.4). For a multi-repo task ``repos`` lists
    every pushed repository; the scalar fields mirror the first one.
    """

    repos: list[RepoPushResult] = []
    pushed_sha: str
    remote_ref: str
    #: As ``RepoPushResult.protection_unreadable_because``, for the first repository; empty when
    #: the branch's rules were read.
    protection_unreadable_because: str = ""


class CreateMRTaskRequest(BaseModel):
    """Body for POST /tasks/{id}/create-mr (T8.4).

    Operator fills the modal with title / description / target_branch
    after a successful push.  ``source_branch`` is implied from the
    task row (forwarded to rag-service as ``task.branch``); api-gateway
    resolves it server-side rather than trusting client input.
    """

    title: str = Field(
        ...,
        min_length=1,
        max_length=255,
        description=(
            "MR title — operator-edited, typically seeded from the "
            "latest commit subject by the UI.  Forwarded verbatim to "
            "ForgeAdapter.create_mr."
        ),
    )
    description: str = Field(
        default="",
        description=(
            "MR body / description.  Empty allowed — forge accepts "
            "MRs without a body."
        ),
    )
    target_branch: str = Field(
        ...,
        min_length=1,
        max_length=255,
        description=(
            "Branch the MR should merge into (typically ``main`` / "
            "``develop``).  Workspace-task model: source branch comes "
            "from the task row and is NOT a client-supplied field."
        ),
    )


class RepoMrResult(BaseModel):
    """Per-repository outcome of a multi-repo Create MR (ADR-046, M5.4)."""

    repo: str
    provider_mr_id: str
    number: int
    web_url: str
    mr_state: str


class CreateMRTaskResponse(BaseModel):
    """Response from POST /tasks/{id}/create-mr (T8.4).

    Carries the forge-assigned identity tuple so the UI can render
    «MR !42 opened» (GitLab) / «PR #42 opened» (GitHub) toast and a
    persistent badge in the task sidebar. For a multi-repo task
    ``repos`` lists every opened MR; the scalar fields mirror the
    first one.
    """

    repos: list[RepoMrResult] = []

    provider_mr_id: str = Field(
        ...,
        description=(
            "Forge-side identifier as a string, as the forge names it "
            "(the PR number on GitHub)."
        ),
    )
    number: int = Field(
        ...,
        description=(
            "Numeric MR number for human display, rendered with the "
            "forge's own sign («PR #N» on GitHub)."
        ),
    )
    web_url: str = Field(
        ...,
        description="Direct-link URL to the MR / PR on the forge.",
    )
    mr_state: str = Field(
        ...,
        description=(
            "One of ``open`` | ``merged`` | ``closed`` | ``locked``.  "
            "Always ``open`` immediately after create."
        ),
    )
    source_branch: str = Field(
        ...,
        description="Echo of the task's working branch.",
    )
    target_branch: str = Field(
        ...,
        description="Echo of the operator's chosen target branch.",
    )


class PushPolicyViolationDetail(BaseModel):
    """412 Precondition Failed body for policy violations (T8.3.5.a).

    Two distinct ``type`` values disambiguate the violation subtype
    (matches the rag-service wire-format gloss prefixes locked in
    T8.3.4.b.2.b.2):

    * ``"policy_blocked"`` — BLOCK reasons fired (force-push disallowed,
      etc.).  Cannot be confirmed away.  UI shows BLOCK section with
      Push button disabled.
    * ``"confirmations_missing"`` — operator hasn't ticked every
      ``requires_confirmation`` reason.  UI surfaces a checkbox per
      reason; ticking all + retry POST clears the gate.

    ``reasons`` is the list of stable string codes (``"protected_branch"``
    / ``"requires_approvals"`` / ``"required_status_checks"`` /
    ``"allowed_pushers_restricted"`` / ``"force_push_disallowed"`` /
    ``"force_push_user_restricted"``) — unchanged from T8.3.4.a's
    ``PolicyReason`` StrEnum values.

    ``message`` is the original rag-service error message (full wire
    format, e.g. ``"push blocked by policy: reasons=…"``) — kept for
    ops logs / the UI to render verbatim alongside the structured
    fields if it wants.
    """

    type: str
    reasons: list[str]
    message: str


# ---------------------------------------------------------------------------
# Workspace chat (P6.5, T6.10.f)
# ---------------------------------------------------------------------------


class SubmitMessageRequest(BaseModel):
    """Body for ``POST /tasks/{id}/messages`` — non-WS fallback (P6.5).

    The primary path for workspace chat is the WebSocket
    ``/api/v1/ws/tasks/{id}``; this REST endpoint exists so callers
    that can't open a WebSocket (CLI tools, smoke tests) can still
    submit a prompt.  The endpoint returns immediately with the minted
    ``prompt_request_id`` — caller then either polls or attaches a WS
    to observe the streaming events.
    """

    content: str = Field(
        ...,
        min_length=1,
        description="User prompt text.  Forwarded verbatim to the runner.",
    )
    attachments: list[str] = Field(
        default_factory=list,
        description=(
            "Absolute paths inside the task's stand directory.  T6.10.h "
            "wires the upload pipeline; first iteration accepts pre-existing "
            "paths only."
        ),
    )


class SubmitMessageResponse(BaseModel):
    """Response from ``POST /tasks/{id}/messages``."""

    prompt_request_id: str = Field(
        ...,
        description=(
            "Server-minted UUID4 hex.  Same id used to subscribe via "
            "the workspace WebSocket and to address subsequent "
            "cancel / answer ops for this turn."
        ),
    )


class ChatMessageOut(BaseModel):
    """One persisted workspace chat row (migration 019).

    The payload/attachments fields are pre-decoded from the on-the-wire
    JSON strings so the UI doesn't repeat the parse for every row.
    """

    id: int
    task_id: str
    user_id: str
    project_id: str
    session_id: str = ""
    prompt_request_id: str = ""
    role: str
    kind: str
    content: str = ""
    payload: dict[str, Any] | None = None
    attachments: list[Any] | None = None
    seq: int
    change_seq: int = Field(
        default=0,
        description=(
            "Per-task revision counter, bumped on insert AND on in-place "
            "edits. What a delta poll cursors on; seq cannot, because a "
            "superseded terminal row is rewritten where it lies."
        ),
    )
    turn_seq: int
    created_at: int = Field(
        0,
        description="Unix epoch seconds; 0 only for rows missing a stamp.",
    )


class ChatMessagesResponse(BaseModel):
    """Response from ``GET /tasks/{id}/messages`` — one window of a transcript.

    The counters are not decoration. A bare list of rows cannot tell the UI
    whether it holds the whole conversation or the tail of it, and that is
    exactly how a task's opening messages went missing in silence on
    2026-08-21: 684 rows persisted, 500 rendered, no marker anywhere. Every
    read now says how much exists behind the window and where the window
    sits.
    """

    messages: list[ChatMessageOut] = Field(
        default_factory=list,
        description=(
            "Chronological order ascending (oldest first) for the tail and "
            "page-back reads; change_seq order for a delta read, where a row "
            "edited in place can legitimately arrive out of seq order."
        ),
    )
    has_more_before: bool = Field(
        default=False,
        description=(
            "Older rows than the oldest returned exist — the UI's cue to "
            "offer (and auto-trigger) a page back. Always false for a delta."
        ),
    )
    oldest_seq: int = Field(
        default=0,
        description="seq of the oldest row returned; the next before_seq cursor.",
    )
    latest_change_seq: int = Field(
        default=0,
        description=(
            "The task's current max change_seq — the cursor to poll with next. "
            "Valid even when no rows came back, so an idle poll stays cheap."
        ),
    )
    total_count: int = Field(
        default=0,
        description="Rows the task has in total, regardless of this window.",
    )


class AttachmentUploadResponse(BaseModel):
    """Response from ``POST /tasks/{id}/attachments`` (P6.5, T6.10.h).

    The api-gateway has already forwarded the bytes to the council-agent
    via ``CopyAttachment``; the path returned here is absolute on the
    VM and what the UI must cite in the next ``user_message.attachments``
    so the runner sees the file in its working directory.
    """

    path: str = Field(
        ...,
        description="Absolute path on the VM inside the task's stand directory.",
    )
    stored_filename: str = Field(
        ...,
        description=(
            "Sanitised on-disk filename — useful for the UI's attachment "
            "chip when the original name needed mangling (path stripping, "
            "length truncation, hostile-char replacement)."
        ),
    )
    size_bytes: int = Field(
        ...,
        ge=0,
        description="Bytes the agent actually wrote to disk.",
    )
    original_filename: str = Field(
        ...,
        description=(
            "User-supplied filename echoed back so the UI can label the "
            "attachment chip without re-deriving from the upload form."
        ),
    )
    mime_type: str = Field(
        "",
        description=(
            "Echoed MIME type the upload advertised.  Empty when the "
            "upload omitted Content-Type."
        ),
    )


# ---------------------------------------------------------------------------
# T-WD-007 / ADR-034 — task workspace diff + enrichment thin proxies
# ---------------------------------------------------------------------------


class DiffFileSchema(BaseModel):
    """Per-file entry in :class:`TaskDiffResponse.files` (T-WD-007)."""

    path: str = Field(..., description="Path relative to the task's working tree.")
    old_path: str = Field(
        "", description="Old path on rename / copy; empty otherwise.",
    )
    change_type: str = Field(
        ...,
        description="ADDED | MODIFIED | DELETED | RENAMED | COPIED.",
    )
    lines_added: int = Field(0, ge=0)
    lines_removed: int = Field(0, ge=0)
    is_untracked: bool = Field(
        False,
        description=(
            "True when the file is in the working tree but not in HEAD "
            "(``include_untracked`` surfaced it).  Untracked paths fall "
            "into the provisional-binding branch in the enrichment "
            "response."
        ),
    )
    collapsed_file_count: int = Field(
        0,
        ge=0,
        description=(
            "Non-zero when this entry is an untracked DIRECTORY the agent "
            "declined to expand (a package store, a venv, a build output) — "
            "the value is how many files it holds. One row standing for "
            "content nobody has reviewed, so the UI leaves it out of the "
            "commit unless the operator ticks it deliberately."
        ),
    )
    in_working_tree: bool = Field(
        False,
        description=(
            "True when the file differs from HEAD right now — uncommitted "
            "work. False when it is in the diff only because an earlier "
            "commit on this task touched it and the anchor is "
            "``base_commit``. This is what lets the workspace show 'what "
            "changed in this round' instead of everything since the clone, "
            "and it decides the commit-staging default."
        ),
    )


class TaskCommitSchema(BaseModel):
    """One local commit on the task branch, with the files it touched.

    Exists because the working-tree diff alone cannot answer "what went into
    THIS commit?": a task's diff is cumulative from ``base_commit`` and never
    shrinks as commits land.
    """

    sha: str = Field(..., description="Full object name.")
    subject: str = Field("", description="First line of the commit message.")
    author_name: str = Field("")
    committed_at_unix: int = Field(0, description="Author date, epoch seconds.")
    lines_added: int = Field(0, ge=0)
    lines_removed: int = Field(0, ge=0)
    pushed: bool = Field(
        False,
        description=(
            "True when the commit is already reachable from the remote ref. "
            "False means it is part of what Push would send. Always false "
            "when no remote ref exists to compare against — a fact about the "
            "branch, not a default."
        ),
    )
    repo: str = Field("", description="Repository name on a multi-repo stand.")
    files: list[DiffFileSchema] = Field(default_factory=list)
    files_omitted: int = Field(0, ge=0)


class TaskDiffResponse(BaseModel):
    """Response for ``GET /api/v1/tasks/{task_id}/diff`` (T-WD-007).

    Mirrors the gRPC ``GetTaskDiffResponse`` shape but lives at the
    REST boundary so the UI consumes a stable JSON contract regardless
    of internal proto evolution.

    The ``etag`` is the cache key task-workspace-service uses
    internally; clients echo it as ``If-None-Match`` on subsequent
    requests to avoid downloading the body when the diff identity is
    unchanged.  ``not_modified=true`` means the body fields
    (``raw_diff`` / ``files``) are intentionally empty — the rest of
    the identity (``head_sha`` / ``working_tree_hash`` / ``etag``) is
    still populated.
    """

    raw_diff: str = Field(
        "",
        description="Unified diff blob.  Empty when ``not_modified`` is true.",
    )
    files: list[DiffFileSchema] = Field(default_factory=list)
    files_changed: int = Field(0, ge=0)
    lines_added: int = Field(0, ge=0)
    lines_removed: int = Field(0, ge=0)
    head_sha: str
    working_tree_hash: str
    base_commit: str
    etag: str
    not_modified: bool = False
    commits_ahead: int = Field(
        -1,
        description=(
            "Local commits on the task branch ahead of the upstream "
            "tracking branch.  ``-1`` when no upstream is configured "
            "or the count cannot be determined; UI surfaces it as "
            "'?' to distinguish 'unknown' from '0 ahead, all pushed'."
        ),
    )
    untracked_omitted: int = Field(
        0,
        description=(
            "Untracked paths the agent deliberately did not expand because a "
            "budget was exhausted.  Non-zero means this diff is PARTIAL — a "
            "working tree can hold tens of thousands of build artefacts, and "
            "expanding all of them once pushed this call past its dispatch "
            "budget while the UI showed 'clean working tree'."
        ),
    )
    commits_ahead_basis: str = Field(
        "unknown",
        description=(
            "WHICH reference ``commits_ahead`` was measured against: "
            "``upstream`` | ``remote_ref`` | ``branch_absent`` | ``mixed`` | "
            "``unknown``. A count without its basis is not interpretable — "
            "'3 ahead of origin/x' and '3 commits on a branch the remote has "
            "never seen' call for different actions from the operator."
        ),
    )
    commits: list[TaskCommitSchema] = Field(
        default_factory=list,
        description=(
            "Local commits on the task branch, newest first — the timeline "
            "the workspace renders beside the working-tree file list."
        ),
    )
    commits_omitted: int = Field(
        0, ge=0,
        description=(
            "Commits beyond the agent's cap that were not listed. Non-zero "
            "means the timeline is deliberately partial."
        ),
    )


class FileFqnBindingSchema(BaseModel):
    """Per-file FQN binding in :class:`TaskDiffEnrichmentResponse` (T-WD-007)."""

    path: str
    fqns: list[str] = Field(default_factory=list)
    provisional: bool = Field(
        False,
        description=(
            "True when the binding was synthesised from path heuristics "
            "(file is untracked or not yet ingested by the analyser).  "
            "UI styles these distinctly so users know the binding is "
            "anticipated, not proven."
        ),
    )


class ApplicableConventionSchema(BaseModel):
    """One convention that applies to the current diff (T-WD-007)."""

    convention_fqn: str
    name: str
    severity: str = Field(..., description="``must`` | ``should`` | ``note``.")
    description: str
    files: list[str] = Field(
        default_factory=list,
        description="Paths in the current diff that triggered this convention.",
    )
    any_provisional: bool = Field(
        False,
        description=(
            "True when at least one file binding to this convention is "
            "provisional (synthesised from a path-heuristic match)."
        ),
    )


class SmellDeltaSchema(BaseModel):
    """One smell on a file or entity the diff touches (T-WD-011, EnrichTaskDiff v2)."""

    smell_type: str
    severity: str = Field(
        ..., description="Smell vocab: ``critical`` | ``high`` | ``medium`` | ``low``.",
    )
    description: str
    file_path: str = ""
    entity_fqn: str = ""


class ImpactSummarySchema(BaseModel):
    """How far the diff reaches, aggregated over the affected entities (T-WD-011)."""

    affected_entities_count: int = 0
    total_dependent_count: int = 0
    max_transitive_dependents: int = 0


class DiffEnrichmentDegradedSchema(BaseModel):
    """A part of the enrichment that could not be read (AM-1.6.b-1, AF-75)."""

    kind: str = ""
    target: str = ""
    detail: str = ""


class TaskDiffEnrichmentResponse(BaseModel):
    """Response for ``GET /api/v1/tasks/{task_id}/diff/enrichment`` (T-WD-007)."""

    file_to_fqn: list[FileFqnBindingSchema] = Field(default_factory=list)
    applicable_conventions: list[ApplicableConventionSchema] = Field(
        default_factory=list,
    )
    head_sha: str
    working_tree_hash: str
    etag: str
    not_modified: bool = False
    # EnrichTaskDiff v2 (T-WD-011). Declared here since AF-75: the backend had computed
    # both since v2 shipped and this schema named neither, so pydantic dropped them and
    # the surface had no reader at all — the exact failure mode the "a field the
    # producer returns must be declared at every hop" convention exists for.
    smells_delta: list[SmellDeltaSchema] = Field(default_factory=list)
    impact_summary: ImpactSummarySchema = Field(default_factory=ImpactSummarySchema)
    # Non-empty = this enrichment is incomplete. An empty `smells_delta` named here
    # means "could not read", not "the code you touched is clean"; an empty
    # `applicable_conventions` beside a `diff_truncated` marker means the rules were
    # checked against fewer files than you changed.
    degraded: list[DiffEnrichmentDegradedSchema] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Dev-server preview (T10.4.d, P10)
# ---------------------------------------------------------------------------


class StartDevServerRequest(BaseModel):
    """Input for POST /tasks/{id}/dev-server.

    ``vm_id`` is required even though it could in principle be looked
    up from the task row — keeping it explicit on the request preserves
    symmetry with the rest of the dev-server surface (DELETE / GET) and
    avoids accidental cross-VM misconfigurations if a future feature
    lets a task hop VMs.

    ``env`` is optional.  C-2 contract (T10.4.c.2.a): if ``PORT`` is
    present it MUST equal the allocated port — but the api-gateway
    can't know the allocated port (Council allocates it inside the
    orchestrator workflow), so the safest pattern is to omit
    ``PORT`` entirely and let Council own port allocation.  The
    activity rejects mismatching ``PORT`` keys with a clean error.
    """

    vm_id: str = Field(
        ..., min_length=1,
        description="UUID of the developer_vm. Rejected at 422 if empty.",
    )
    command: str = Field(
        ..., min_length=1, max_length=2048,
        description="Command line to spawn (e.g. ``npm run dev``).",
    )
    env: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Optional environment variables for the subprocess. "
            "Omit ``PORT`` unless the command explicitly requires it; "
            "Council allocates the port and PORT-env mismatch fails."
        ),
    )


class StartDevServerResponse(BaseModel):
    """Response from POST /tasks/{id}/dev-server.

    The Start is fire-and-forget — the workflow runs async on
    Temporal.  ``workflow_id`` is the deterministic id
    (``dev-server-start-<task_id>``) so a retried POST returns the
    same id.  Clients should poll ``GET /tasks/{id}/dev-server`` to
    observe the dev_server row transitioning ``starting → running``.
    """

    workflow_id: str = Field(
        ..., description="Temporal workflow id driving this start.",
    )


class StopDevServerResponse(BaseModel):
    """Response from DELETE /tasks/{id}/dev-server."""

    workflow_id: str = Field(
        ..., description="Temporal workflow id driving this stop.",
    )


class DevServerEntrypoint(BaseModel):
    """One previewable web entry point of a Model B (sysbox) task container.

    Parsed from the dev_server row's ``entrypoints`` JSON blob. ``port`` is the
    port inside the task container; the human preview reaches the ``primary``
    one via the Caddy route + VM-host relay. Empty list in host mode.
    """

    service: str = Field("", description="Compose service name (e.g. 'web').")
    port: int = Field(0, description="Port inside the task container.")
    name: str = Field("", description="Human label for the UI tab.")
    path: str = Field("/", description="Default path to open.")
    primary: bool = Field(
        False, description="The entry fronted by the preview route.",
    )


class DevServerResponse(BaseModel):
    """Response from GET /tasks/{id}/dev-server.

    Mirrors the durable ``dev_server`` row from state-service.  Truth
    is eventual-consistent within ~60s — the
    ``DevServerReconciliationSweepWorkflow`` (T10.4.c.2.b) flips
    stale ``running`` rows to ``crashed`` after its periodic poll.
    ``status='not_registered'`` is the synthetic sentinel surfaced
    when no row exists for the task (UI renders "no dev server" CTA).
    """

    task_id: str
    vm_id: str = Field(
        "", description="Empty when status='not_registered'.",
    )
    port: int = Field(0, description="0 when status='not_registered'.")
    pid: int = Field(
        0, description="Agent-side PID; 0 for non-running rows.",
    )
    status: str = Field(
        ...,
        description=(
            "One of: not_registered, starting, running, stopped, "
            "crashed.  'not_registered' is the synthetic sentinel for "
            "tasks with no dev_server row."
        ),
    )
    started_at: int = Field(
        0, description="Epoch seconds. 0 when not yet registered.",
    )
    updated_at: int = Field(
        0, description="Epoch seconds of last status flip.",
    )
    exit_code: int = Field(
        0,
        description=(
            "Populated when status in ('stopped','crashed'); 0 "
            "otherwise (proto default; the underlying DB column is NULL)."
        ),
    )
    error_message: str = Field(
        "",
        description=(
            "Activity-side failure reason for crashed dev servers "
            "(e.g. 'agent restart' from C-4 reconciliation)."
        ),
    )
    preview_url: str = Field(
        "",
        description=(
            "Full URL the user opens to reach the dev server "
            "(scheme + ``<task_id>.<preview_domain>``).  Empty when "
            "status='not_registered'."
        ),
    )
    container_host: str = Field(
        "",
        description=(
            "Model B (sysbox) preview only: the task container's IP on the VM "
            "(diagnostic — Caddy still dials vm_host:port via the relay). Empty "
            "in host mode."
        ),
    )
    entrypoints: list[DevServerEntrypoint] = Field(
        default_factory=list,
        description=(
            "Model B only: all web entry points discovered in the task "
            "container's compose stack. Empty in host mode. The 'primary' one "
            "is fronted by ``preview_url``."
        ),
    )


# --- Task-local analysis (T11.5.c.2.c) ---


class StartTaskAnalysisResponse(BaseModel):
    """Response from POST /tasks/{id}/analysis.

    The analysis is fire-and-forget — the L1-L10 pipeline runs async on
    Temporal (minutes).  ``workflow_id`` is the deterministic id
    (``task-analysis-<task_id>``) so a retried POST returns the same id.
    Clients poll ``GET /tasks/{id}/analysis`` to read the report once it
    lands.
    """

    workflow_id: str = Field(
        ..., description="Temporal workflow id driving this analysis.",
    )


class TaskSmellResponse(BaseModel):
    """A single smell in the before/after delta."""

    smell_type: str
    severity: str = ""
    category: str = ""
    description: str = ""
    entity_fqn: str = ""
    file_path: str = ""


class TaskAnalysisDeltaResponse(BaseModel):
    """Real before/after smell delta of the task work-tree vs main."""

    added: list[TaskSmellResponse] = Field(default_factory=list)
    resolved: list[TaskSmellResponse] = Field(default_factory=list)
    unchanged_count: int = 0
    main_smell_count: int = 0
    task_smell_count: int = 0
    delta_available: bool = Field(
        False,
        description=(
            "False when the main baseline couldn't be read — added/resolved "
            "are then empty and the UI must show 'delta unavailable' rather "
            "than presenting every task smell as newly introduced."
        ),
    )


class TaskAnalysisReportResponse(BaseModel):
    """Response from GET /tasks/{id}/analysis.

    The latest cached task-local quality report (T11.5.c.2.c).  ``report``
    is the parsed quality report (schema:
    knowledge/note/f0d1e89d6d4b43ca815bd94f63dcafeb); ``delta`` is the computed
    before/after smell delta vs main.
    """

    task_id: str
    status: Literal["completed", "failed"] = Field(
        "completed",
        description=(
            "``completed`` — a cached report is present (report/delta below "
            "are populated). ``failed`` — the analysis workflow failed (or "
            "finished without a report); report/delta are empty and the UI "
            "shows an error + stops polling instead of spinning forever "
            "(T14.3/KI-13). A still-running analysis is NOT a 200 here — it "
            "stays a 404 (the UI keeps polling)."
        ),
    )
    project_id: str = ""
    head_sha: str = ""
    base_commit: str = ""
    generated_at: str = Field(
        "", description="ISO-8601 — when the L1-L10 pipeline ran.",
    )
    computed_at: str = Field(
        "", description="ISO-8601 — when the delta was computed + cached.",
    )
    report: dict[str, Any] = Field(
        default_factory=dict,
        description="Parsed task-local quality report (the absolute snapshot).",
    )
    # Required — the GET handler always constructs the delta explicitly from
    # the proto message (project pyright doesn't treat pydantic Field defaults
    # as optional, so a default_factory here would force an all-args call).
    delta: TaskAnalysisDeltaResponse


class AnswerQuestionRequest(BaseModel):
    """Body for ``POST /tasks/{id}/answer-question``.

    Deliberately does NOT carry ``prompt_request_id``. Which turn a question
    belongs to is server knowledge, recorded on the persisted ``question_raised``
    row; making the client supply it tied answering to session state the browser
    may no longer have (a reload, a dropped socket, a finished turn) — and the
    answer then vanished with no error at all.
    """

    question_id: str = Field(..., min_length=1, max_length=128)
    answer: str = Field(
        "",
        description="Free-form user text. Empty is allowed by the protocol.",
    )


class AnswerQuestionResponse(BaseModel):
    """What became of the answer — reported by the AGENT, not by a hop.

    ``delivered`` means a runner took it and the turn continues.

    ``resumed`` means nothing was waiting for it any more and Council turned
    the answer into a fresh turn rather than dropping it: ``prompt_request_id``
    is that new turn. Exactly one of the two is ever true — a card that shows
    a green tick for an answer nobody heard is the failure this field exists
    to make impossible.
    """

    delivered: bool
    resumed: bool = False
    prompt_request_id: str = ""
