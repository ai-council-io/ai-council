"""Per-task lifecycle workflow (T4.2.b + T4.2.c, ADR-025).

Drives one workspace task through ADR-025's state machine:

    created ──CloneRepo──▶ analyzing ──analysis_complete──▶ active
                              │            │                    │
                       (abandon)            │           (mr_created)
                              │            ▼                    │
                              │         submitted ◀─────────────┘
                              │            │
                              │      (mr_merged)
                              │            │
                              │            ▼
                              │        completed ──(archive_confirmed)──▶ archived
                              ▼
                          abandoned

Forward transitions are signal-driven:

* ``created → analyzing``: ``dispatch_to_agent(CloneRepoRequest)`` returns
  successfully (synchronous; T4.2.b).
* ``analyzing → active``: auto-advance immediately after clone. The
  ``analysis_complete`` signal handler is kept for forward compatibility,
  but the workflow no longer blocks on it — L11 was removed in 2026-04-11
  and no source for the signal exists. See Step 2 in ``run()`` for detail.
* ``active → submitted``: ``mr_created`` signal from the create-MR UX (P8.5).
* ``submitted → completed``: ``mr_merged`` signal from ``task_mr_poll``
  sweep (T1.9).
* ``completed → archived``: ``archive_confirmed`` signal from the
  Workspace UI's archive-button confirmation flow.

``abandon`` is checked at every wait point and transitions the workflow
to ``abandoned`` (terminal) regardless of current state. ``archived`` is
the other terminal state; the workflow returns at that point.

The hard-delete path (``DeleteTask`` agent RPC + state-service
``DeleteTask``) lives outside this workflow — it's a separate,
user-initiated cleanup step driven by T4.4 / api-gateway, since it
needs to run even when the workflow has already exited (abandoned tasks
sit in the DB indefinitely until the operator removes them).

Design notes
------------

* The workflow assumes the ``task`` row already exists in state-service
  with ``status='created'``. The api-gateway (T4.7) creates it before
  starting the workflow — this keeps the workflow's input small and lets
  the synchronous create call surface validation errors directly to the
  user.
* ``git_username`` / ``git_token`` start empty in this skeleton. Wiring
  forge-service ``GetPushCredential`` (T1.10) into the clone is T4.3
  territory — the agent rejects authenticated clones with empty creds, so
  this skeleton is suitable only for public repos. Documented and
  enforced by the input dataclass default.
* The dispatch activity carries its own retry policy + heartbeat (T3.6.f);
  the workflow only adds an additional outer retry budget for the case
  where agent-gateway itself is briefly unreachable.
* ``request_id`` for the dispatched RpcRequest is workflow-deterministic
  via ``workflow.uuid4()`` so a Temporal replay reuses the same id —
  agent-gateway's in-flight registry then idempotently de-dupes any
  repeat send (T3.6.d contract).
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

with workflow.unsafe.imports_passed_through():
    from ai_council_proto.ai_council.agent.v1 import (
        CloneRepoRequest,
        FetchLocalBundleRequest,
        RepoCloneSpec,
        RpcRequest,
        RpcResponse,
        UndeliveredMessage,
    )
    from ai_council_shared.project_intro import (
        RepoIntro,
        generate_project_intro,
    )
    from ai_council_shared.prompt_events import DEFER_SIGN_IN_IN_PROGRESS

    from orchestrator_service.activities.capture_task_knowledge import (
        CAPTURE_KNOWLEDGE_BUDGET_S,
        CaptureInput,
        capture_knowledge_after_merge,
    )
    from orchestrator_service.activities.discover_local_origin import (
        LocalDiscoveryResult,
        discover_local_origin,
    )
    from orchestrator_service.activities.dispatch_agent import (
        DISPATCH_NEVER_STARTED_ERROR_TYPE,
        DispatchToAgentResult,
        dispatch_to_agent,
        parse_rpc_response,
    )
    from orchestrator_service.activities.dispatch_local_bundle import (
        dispatch_local_bundle,
    )
    from orchestrator_service.activities.forge_credentials import (
        FORGE_CREDENTIAL_BUDGET_S,
        get_forge_push_credential,
    )
    from orchestrator_service.activities.mentor_activities import (
        set_task_session_id,
    )
    from orchestrator_service.activities.persist_forge_identity import (
        persist_forge_identity,
    )
    from orchestrator_service.activities.prompt_dispatch import (
        build_answer_permission_rpc_request,
        build_answer_question_rpc_request,
        build_cancel_turn_rpc_request,
        build_interject_rpc_request,
        build_run_prompt_rpc_request,
    )
    from orchestrator_service.activities.provision_deployment import (
        PROVISION_TIMEOUT_SECONDS,
        ProvisionDeploymentResult,
        provision_task_deployment,
    )
    from orchestrator_service.activities.record_turn_error import record_turn_error
    from orchestrator_service.activities.record_user_message import (
        record_user_message,
    )
    from orchestrator_service.activities.session_recovery_brief import (
        SESSION_RECOVERY_BRIEF_BUDGET_S,
        build_session_recovery_brief,
    )
    from orchestrator_service.activities.sync_branches import register_task_branch
    from orchestrator_service.activities.update_task import (
        TASK_NOT_FOUND_ERROR_TYPE,
        UpdateTaskStateResult,
        update_task_state,
    )
    from orchestrator_service.failure_messages import human_reason


# Default shallow-clone depth. Roadmap P4.3 chose 1 for task isolation —
# full history is rarely needed for the diff-and-MR flow; analysis pipelines
# that want history use the central project clone, not a task clone.
_DEFAULT_CLONE_DEPTH = 1

# Outer dispatch retry — the inner activity already retries transport-level
# blips. This budget covers agent-gateway brief unreachability (deploy
# rolling, network glitch). Activity-level errors propagate after the
# budget is exhausted; the workflow translates them into ``abandoned``.
_DISPATCH_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    maximum_interval=timedelta(seconds=30),
    backoff_coefficient=2.0,
    maximum_attempts=3,
)
_UPDATE_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    maximum_interval=timedelta(seconds=10),
    backoff_coefficient=2.0,
    maximum_attempts=4,
)

# Hard cap on the dispatch + log-tail latency before the activity's
# heartbeat-timeout kicks in.  CloneRepo on a 100k-LOC monorepo + push of
# images is < 5 min on a healthy VM; 10 min leaves 2x headroom.
_CLONE_DISPATCH_TIMEOUT = timedelta(minutes=10)
# agent-gateway per-op wait for the CloneRepo RPC. ``0`` would fall back to the
# gateway's 60s default — far too short: the agent retries a clone internally
# (3x w/ backoff), and a real clone of a large repo legitimately exceeds 60s, so
# the gateway would DEADLINE_EXCEEDED while the agent is still cloning. That both
# abandons valid clones AND masks the real clone error (TLS/early EOF) behind a
# generic "dispatch failed". Give it room within _CLONE_DISPATCH_TIMEOUT.
_CLONE_AGENT_OP_TIMEOUT_SECONDS = 480
_UPDATE_TIMEOUT = timedelta(seconds=30)

# The recovery brief's allowance is declared ONCE, in the activity that spends it, and
# imported here — never restated as a literal. A second number is a second cap, and the
# shorter one wins silently (incident b2d6b03a). See SESSION_RECOVERY_BRIEF_BUDGET_S for
# why it is deliberately shorter than the generic gRPC default.
_BRIEF_TIMEOUT = timedelta(seconds=SESSION_RECOVERY_BRIEF_BUDGET_S)
# One retry, not four. The generic policy was measured doing the opposite: with the
# activity simply unregistered, four retries with backoff turned two tests about message
# ORDERING into timeouts, because the next turn queued behind a brief nobody needed.
_BRIEF_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    maximum_interval=timedelta(seconds=2),
    backoff_coefficient=2.0,
    maximum_attempts=2,
)

# AM-11.2: knowledge capture makes two outbound calls (forge, then the task diff) plus a
# graph write. More generous than a state update, and still bounded — it must not hold the
# lifecycle open waiting on a slow forge.
_CAPTURE_TIMEOUT = timedelta(seconds=CAPTURE_KNOWLEDGE_BUDGET_S)

# ADR-033 timeouts for the local-provider clone path.
# Discovery is one ``git remote get-url`` + a state-service ListInstallations
# round-trip — sub-second on a healthy stack; 30s is a generous cap that
# still surfaces a hung subprocess fast.
_DISCOVER_LOCAL_TIMEOUT = timedelta(seconds=30)
# Combined build + stream activity: covers ``git bundle create`` (bounded
# at 5 min internally) + bundle upload + agent's ``git clone`` from the
# bundle + handler response.  20 min upper-bounds a 1 GiB-class bundle on
# a healthy in-cluster network with retry headroom.  Set generously so
# Temporal's activity-task timeout never fires before the activity's own
# subprocess timeouts; the heartbeat-timeout below catches genuine hangs.
_LOCAL_BUNDLE_DISPATCH_TIMEOUT = timedelta(minutes=20)
# Per-frame agent reply timeout (seconds, not timedelta — proto field is
# uint32).  Same 5 min envelope as the unary dispatch's _DEFAULT_TIMEOUT;
# covers the agent-side ``git clone`` from the assembled bundle.
_STREAMING_DISPATCH_AGENT_TIMEOUT_SECONDS = 300

# Workspace chat dispatch (P6.5, T6.10.d).
#
# A workspace turn is supervised by agent-gateway's IDLE watchdog, not by a
# lifetime budget: the value below is the MAX SILENCE the gateway tolerates
# from a working turn (every event refreshes the deadline; waiting for a
# human suspends the clock entirely). The VM's own tiered watchdog kills a
# genuinely hung runner long before this backstop fires, so 60 min of true
# silence means the worker is dead and the turn must be terminalized.
#
# History: this used to be an ABSOLUTE 60-min budget on four layers at once
# (gateway watchdog, gateway wait_for, transport deadline, Temporal
# start_to_close). That terminalized two live turns of task 50952b78 at
# exactly +3600 s while the agent was actively generating text. The budget
# now measures silence, and armed dispatches carry NO transport deadline.
_RUN_PROMPT_MAX_SILENCE_SECONDS = 60 * 60  # 1 h of silence, not of work
# Temporal activity timeout for the turn dispatch. The activity heartbeats
# every 5 s for as long as the turn runs (armed dispatches have no transport
# deadline), so this is only a backstop against a wedged activity TASK: 24 h
# without a single heartbeat means the worker process is gone, not the turn.
# A turn parked on a human question waits inside ONE attempt for as long as
# it takes.
_RUN_PROMPT_DISPATCH_TIMEOUT = timedelta(hours=24)
# Cancel / answer ops are fast — they just deliver one signal-style
# frame to the in-flight runner.  Tight timeout so a stuck dispatch
# surfaces fast in the UI as a failed action.
_PROMPT_SIGNAL_DISPATCH_TIMEOUT = timedelta(seconds=30)
#: Patch id gating the post-clone deployment provisioning (ADR-047 rule 1: a
#: command-sequence change is gated AT INTRODUCTION). This workflow keeps
#: Temporal's default infinite retry on nondeterminism because it holds days of
#: task state, so an ungated extra activity would not fail loudly — it would
#: zombify the execution and retry forever, silently.
#: Patch id gating the task-branch registration (ADR-061 B1.5.a; ADR-047 rule 1).
#: Adds one activity per repository after a successful clone; a history recorded
#: without it diverges on replay.
TASK_BRANCH_REGISTER_PATCH = "register-task-branch"

PROVISION_DEPLOYMENT_PATCH = "provision-deployment-after-clone"
# Writing a handful of small files; the activity carries its own budget and
# the margin lets its specific error surface instead of a Temporal timeout.
_PROVISION_TIMEOUT = timedelta(seconds=PROVISION_TIMEOUT_SECONDS + 60)
_PROVISION_RETRY = RetryPolicy(maximum_attempts=2)

# Workspace dispatch retry — match the existing CloneRepo policy.
# Cancel-on-error is the right default because the user can re-issue.
_PROMPT_DISPATCH_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    maximum_interval=timedelta(seconds=15),
    backoff_coefficient=2.0,
    maximum_attempts=2,
)

# The TURN dispatch waits for the agent to come back; the signal dispatches above
# do not.
#
# An agent is unreachable for a minute at a time in ordinary operation — a
# deploy, an upgrade, a crash and respawn — and none of that means the user's
# work failed. Under a tight policy (2 attempts, first retry after 2 s) a turn
# submitted during any restart died with "no agent connected", its queued message
# was dropped, and the user was left holding text nobody would run (observed
# twice on 2026-08-05, task ddc545bb).
#
# Every failure that reaches this policy is retryable BY CONSTRUCTION for armed
# turns: the dispatch activity raises ``AgentDispatchNeverStarted`` (provably
# nothing ran) or ``AgentDispatchLost`` (contact lost, turn may have run) — and
# the gateway attach-or-arms, so a re-dispatch either starts the turn or
# attaches to the already-running one and waits for the same terminal. A
# duplicate second worker in the same stand is impossible through this path.
#
# Bounded on purpose: an agent that is genuinely gone must still produce a
# terminal row rather than leaving the turn pending forever. 14 attempts with
# a 60 s cap is ~9 min of waiting — but ONLY because a failing armed dispatch
# fails FAST: the gateway either refuses it synchronously or the connection
# drops. The budget counts the intervals BETWEEN attempts, not the attempts,
# so it is a bound on "how long we wait for a missing agent to come back", not
# a bound on the turn.
#
# The distinction is load-bearing, and getting it wrong is invisible: a
# transport deadline on the dispatch turns each attempt into its own wait, and
# the same 14 attempts silently become a ~36-minute wall-clock cap on the TURN
# — which is what killed two turns parked on a human question on 2026-08-18
# (see the stub construction in ``activities/dispatch_agent.py``). If an armed
# attempt can ever end while the turn is still running, this policy is a turn
# lifetime cap and this comment is a lie.
_TURN_DISPATCH_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    maximum_interval=timedelta(seconds=60),
    backoff_coefficient=2.0,
    maximum_attempts=14,
)


def turn_dispatch_failure_message(reason: str) -> str:
    """The chat row a person reads when a turn never reached the agent.

    Kept pure and out of the workflow body so the wording — which is a contract
    with the reader — is unit-testable (the `Carry the cause into the
    user-visible failure record` convention).

    Three things the reader needs and the old text gave none of: that nothing
    ran (so re-sending cannot duplicate work), which thing is offline (a bare
    ``vm_id`` is an internal fact they cannot act on), and what to do next.
    """
    return (
        "The workspace agent could not be reached, so this turn never started "
        "— nothing ran and nothing was changed.\n\n"
        f"Cause: {reason}\n\n"
        "Next step: the task's VM is offline or restarting. Council waited for "
        "it to come back and it did not. Check the VM on the Workspace page, "
        "then send your message again — it is safe to re-send, because the turn "
        "never started."
    )


def turn_dispatch_lost_message(reason: str) -> str:
    """The chat row a person reads when a turn's dispatch lost contact.

    The honest counterpart of :func:`turn_dispatch_failure_message` for the
    case where Council CANNOT say the turn never started: contact was lost
    during dispatch, and the turn may have run (fully or partially) on the
    VM. Telling the reader "nothing ran, safe to re-send" here is how the
    50952b78 incident lied to its users — the message must name the
    uncertainty and the one check that resolves it (the stand's diff).
    """
    return (
        "Council lost contact with the workspace agent while dispatching "
        "this turn, and cannot tell whether it ran.\n\n"
        f"Cause: {reason}\n\n"
        "Next step: check the task's stand for changes before doing anything "
        "else. If the diff is empty, nothing ran and it is safe to send your "
        "message again. If there are changes, the turn did at least partial "
        "work — re-sending would repeat it, so review the diff first."
    )


def _dispatch_error_type(exc: BaseException) -> str:
    """The ``ApplicationError.type`` at the bottom of a Temporal failure chain.

    Temporal wraps the activity's error in ``ActivityError``; the typed
    verdict (``AgentDispatchNeverStarted`` / ``AgentDispatchLost``) lives on
    the cause. Returns ``""`` when no typed application error is present.
    """
    current: BaseException | None = exc
    for _ in range(10):  # failure chains are shallow; bound anyway
        if current is None:
            break
        if isinstance(current, ApplicationError) and current.type:
            return current.type
        current = current.__cause__
    return ""


def turn_failure_terminal(exc: BaseException) -> tuple[str, str]:
    """The terminal ``(code, message)`` for a failed turn dispatch.

    Only ``AgentDispatchNeverStarted`` may write the ``dispatch_failed``
    ("nothing ran, safe to re-send") terminal: the dispatch activity proves
    that verdict with an unbroken chain of synchronous refusals from a live
    gateway (its sticky heartbeat tag). ANYTHING else — including
    ``AgentDispatchLost`` — means the turn may have run, and the terminal
    must say so rather than invite a blind re-send.
    """
    reason = human_reason(exc)
    if _dispatch_error_type(exc) == DISPATCH_NEVER_STARTED_ERROR_TYPE:
        return "dispatch_failed", turn_dispatch_failure_message(reason)
    return "dispatch_lost", turn_dispatch_lost_message(reason)

#: Patch id gating the terminal chat row written when a RunPrompt dispatch fails
#: (ADR-047 rule 1: gate a command-sequence change AT INTRODUCTION). The failure
#: branch used to schedule NOTHING, so any live history that already recorded a
#: failed dispatch has no ``record_turn_error`` event. Replaying it on this code
#: without the gate would schedule one, diverge, and — because this workflow
#: keeps Temporal's default infinite retry rather than failing fast — ZOMBIE a
#: real user's task at ~1 workflow task/min instead of dying loudly. Tasks live
#: for days, so that exposure is not theoretical.
RUN_PROMPT_TERMINALIZE_PATCH = "run-prompt-dispatch-terminalizes"

#: Patch id gating the knowledge-capture activity scheduled right after the
#: ``submitted → completed`` transition (AM-11.2, ADR-047 rule 1: gate a
#: command-sequence change AT INTRODUCTION). Every live history recorded before
#: this schedules NOTHING there, so replaying one on this code would schedule a
#: ``capture_knowledge_after_merge`` command, diverge, and — since this workflow
#: keeps Temporal's default infinite retry — zombie a real task at ~1 workflow
#: task/min rather than failing loudly. Tasks live for DAYS and this transition
#: sits near the end of that life, so the exposure is maximal: the histories most
#: likely to be in flight are exactly the ones about to reach this line.
CAPTURE_KNOWLEDGE_PATCH = "capture-knowledge-after-merge"

#: Patch id gating the ``user_message`` chat row persisted at submit time
#: (ADR-047 rule 1). The row used to be written by the api-gateway submit
#: handlers, so ``submit_user_prompt`` scheduled NOTHING for it and every live
#: history has a bare signal event. Replaying such a history on this code
#: without the gate would schedule a ``record_user_message`` that is not in
#: the history, diverge, and zombie the task the same way the ungated
#: interjection did (2026-08-05).
USER_MESSAGE_PERSIST_PATCH = "user-message-row-persisted-by-orchestrator"

#: Patch id gating the mid-turn interjection (ADR-047 rule 1). ``submit_user_prompt``
#: used to schedule NOTHING — it appended to a list — so every live history has a
#: signal event with no activity after it. Replaying such a history on this code
#: without the gate schedules an ``Interject`` dispatch that is not in the history
#: and the execution diverges. Observed the moment this shipped ungated
#: (2026-08-05): the workflow started failing its task with "[TMPRL1100]
#: Nondeterminism error … no corresponding change command", and because this
#: workflow keeps Temporal's default infinite retry it did not die loudly — it
#: zombified, and the user's message sat undelivered while the task looked alive.
HUMAN_INTERJECTION_PATCH = "human-interjection-during-turn"

#: Patch id gating the settle step that runs after every worker turn (ADR-047
#: rule 1). It can schedule commands the old code never did — a ``workflow.sleep``
#: timer when the agent reports the turn was DEFERRED, and a re-dispatch of
#: messages handed back unread — so a history recorded before it would diverge
#: on replay and, with this workflow's infinite retry, zombie a live task rather
#: than fail loudly.
TURN_DEFERRAL_PATCH = "deferred-turns-and-undelivered-messages-requeued"

#: How long the driver waits before re-offering a turn the agent deferred.
#: A deferral means someone else is mid-sign-in; the wait is for a HUMAN
#: finishing a card, so seconds-scale polling would only burn dispatches.
_TURN_DEFER_INTERVAL = timedelta(seconds=30)

#: How many times one prompt may be deferred before Council stops waiting and
#: says so. 30 × 30 s = 15 min, just past the sign-in window the bridge gives
#: the human (``claude_reauth_wait_seconds`` = 600 s) plus the turn that owns
#: the card. Counted rather than clock-compared so replay stays deterministic.
_MAX_TURN_DEFERRALS = 30


def turn_not_run_message(reason: str) -> str:
    """The chat row for a message Council waited to run and never could.

    The failure this replaces was silence: the message sat in a queue behind a
    sign-in nobody completed, the UI span forever, and nothing in the task ever
    said why. A person needs to know their words did not run, that nothing was
    changed, and what unblocks them.
    """
    if reason == DEFER_SIGN_IN_IN_PROGRESS:
        detail = (
            "Claude on this task's VM needs a sign-in, and the sign-in card "
            "open in another turn was never completed."
        )
    else:
        detail = f"The workspace agent kept deferring it ({reason})."
    return (
        "This message never ran — nothing was started and nothing was "
        f"changed.\n\n{detail}\n\n"
        "Next step: complete the Claude sign-in card, then send your message "
        "again. It is safe to re-send: no work was done for it."
    )


@dataclass
class TaskRepoSpec:
    """One repository of a multi-repo task (ADR-046, M5.1).

    Built by the orchestrator servicer from ``project.repositories`` at
    workflow start. Credentials are NOT carried here — the workflow mints
    per-repo tokens just before dispatch (M5.1.c), mirroring the analysis
    pipeline's prepare step.
    """

    name: str
    provider: str = "local"
    canonical_url: str = ""
    local_path: str = ""
    provider_repo_id: str = ""
    default_branch: str = ""
    repository_id: str = ""
    # Rendered into the generated stand intro (M5.3).
    description: str = ""


@dataclass
class TaskLifecycleInput:
    """Inputs the api-gateway hands to the workflow at start time.

    All fields land here at start; the workflow does not call back into
    state-service to re-fetch the task row. Rationale: a single Temporal
    payload is cheaper than two extra RPCs + the workflow already needs
    these fields verbatim to build CloneRepoRequest.

    ``git_username`` / ``git_token`` are *fallback* credentials provided
    by the caller (api-gateway forwards what it received in the request
    body — typically empty). When ``user_id`` + ``provider`` +
    ``provider_repo_id`` are also set, the workflow will mint fresh
    short-lived credentials via ``get_forge_push_credential`` and prefer
    those — that's the T4.3 wiring for private repos. If the mint fails
    (cred row missing, forge-service down, public repo with no
    associated forge identity), the workflow falls back to whatever the
    caller passed; the agent surfaces a clean auth error if those are
    insufficient.
    """

    task_id: str
    vm_id: str
    canonical_url: str
    branch: str
    git_username: str = ""
    git_token: str = ""
    clone_depth: int = _DEFAULT_CLONE_DEPTH
    # T4.3: identity needed to mint a fresh git credential just before
    # the clone dispatch. ``user_id`` keys the OAuth-token row in
    # state-service (per-user, per-provider). ``provider`` is the forge
    # vendor (``gitlab`` / ``github``); ``provider_repo_id`` is the
    # vendor-specific id (e.g. GitLab numeric project id). All three
    # default empty so legacy callers still type-check; an empty triple
    # short-circuits the mint and uses whatever ``git_username`` /
    # ``git_token`` the caller passed.
    user_id: str = ""
    provider: str = ""
    provider_repo_id: str = ""
    # Project identity, set by the api-gateway for ALL providers: the on-disk
    # directory name for ``provider=local`` (ADR-033 — used by the discovery +
    # bundle-build activities as ``settings.projects_dir / project_name``), and
    # the display ``Project.name`` for forge-backed projects. Threaded onto
    # ``CloneRepoRequest`` / ``FetchLocalBundleRequest`` so the agent stamps
    # ``AI_COUNCIL_PROJECT_NAME`` into the task's ``.claude/settings.json`` env —
    # the AI Council convention hooks resolve the project from it (by name or by
    # ``repository_url`` basename), since the stand dir is ``task-<id>``. Empty
    # only for legacy callers that predate the field.
    project_name: str = ""
    # The state-service ``Project.repository_url`` is the host filesystem
    # path for ``provider=local`` rows.  Carried for symmetry — the
    # activities use ``settings.projects_dir / project_name`` so this
    # field is informational only, but tests and future workflow steps
    # may want it.
    repository_url: str = ""
    # Base branch the feature branch diverges from.  When set AND
    # different from ``branch``, the workflow forwards it on
    # ``CloneRepoRequest.base_branch`` so the agent clones the base and
    # creates the feature branch locally (no remote push).  Empty (or
    # equal to ``branch``) keeps the legacy "branch exists on remote"
    # contract.
    base_branch: str = ""
    # Owning ``project.id``.  Used by the local-provider Path A branch to
    # persist the discovered forge identity back to the project row so push/MR
    # is unblocked on subsequent tasks.  Empty for legacy callers (persist
    # step is skipped).
    project_id: str = ""
    # ADR-046 (M5.1): the project's repository set. Non-empty switches the
    # clone step to multi-repo mode (one CloneRepo dispatch carrying
    # ``repos[]``; the stand becomes a container directory). Empty keeps
    # every legacy single-repo path intact.
    repos: list[TaskRepoSpec] = field(default_factory=list)
    # Human project name for the generated stand intro (M5.3).
    # ``project_name`` above keeps its ADR-033 contract (on-disk dir
    # basename for local-provider activities) and may be a UUID for
    # Council-cloned projects, so the display name rides separately.
    project_display_name: str = ""


@dataclass
class TaskLifecycleOutput:
    """Terminal state of the workflow.

    Carried back to ``await client.execute_workflow(...)`` callers (mainly
    tests; the api-gateway uses the workflow's status query, not its
    return value, since the workflow is long-lived).
    """

    task_id: str
    final_status: str
    abandoned: bool = False
    # True when the workflow exited because the underlying ``task`` row
    # was hard-deleted out from under it (e.g. user hit Delete while the
    # workflow was mid-transition, or the ``task_mr_poll`` sweep
    # signalled ``mr_merged`` on a task whose row had just been
    # removed).  Mutually exclusive with ``abandoned``.
    deleted: bool = False
    error: str = ""
    base_commit: str = ""
    stand_path: str = ""
    transitions: list[str] = field(default_factory=list)


@dataclass
class _QueuedPrompt:
    """One user message waiting for the mentor/worker driver.

    The ``submit_user_prompt`` signal enqueues these; the driver coroutine
    pops one at a time and runs the full mentor→worker→review cycle. Carries
    the servicer-resolved dispatch fields so the driver needs no extra reads.
    """

    prompt_request_id: str
    message: str
    attachment_paths: list[str]
    session_id: str  # worker session resolved by the servicer (seeds on restart)
    provider: str
    model: str
    mcp_config_path: str
    # The project's own quality-gate command (``task override ?? project
    # default``), resolved by the servicer. Defaulted so a history recorded
    # before this field existed replays unchanged — an ARGS change, which the
    # replay-determinism convention allows; no command sequence moves.
    precommit_command: str = ""
    # How many times the agent has said "not now" for this prompt. Bounds the
    # wait for a human-driven unblock (a sign-in card) without a clock, so the
    # decision replays identically.
    defer_count: int = 0


@dataclass
class _TurnResult:
    """What one RunPrompt dispatch came back with.

    ``deferred_reason`` is the one that changes control flow: a turn that never
    ran is not a finished turn, so the prompt goes back in the queue instead of
    being counted as delivered. ``undelivered`` carries mid-turn messages the
    agent accepted but no leg ever read — they belong to the queue's owner.
    """

    session_id: str = ""
    final_text: str = ""
    deferred_reason: str = ""
    undelivered: list[UndeliveredMessage] = field(default_factory=list)


@workflow.defn(name="TaskLifecycleWorkflow")
class TaskLifecycleWorkflow:
    """Per-task lifecycle driver.

    One workflow per task; lives until the task reaches a terminal state:
    ``abandoned`` (via ``abandon`` signal at any non-terminal state) or
    ``archived`` (via the full forward chain analyze → mr_create → mr_merge
    → archive_confirm). Long-lived between transitions — most signals
    arrive minutes-to-days after the prior one, so the workflow spends
    most of its life in ``workflow.wait_condition``.
    """

    def __init__(self) -> None:
        # Set by the ``abandon`` signal. Polled at every transition point.
        self._abandon_requested = False
        # Forward-transition signals (T4.2.c). Each signal flag stays sticky
        # — the workflow only consumes a signal when it has reached the
        # corresponding state. A signal that arrives early (e.g. mr_merged
        # while still analyzing) waits in the flag until the workflow gets
        # there. Out-of-order signals are not retro-applied: the workflow
        # walks the state machine in order and ignores signal flags for
        # states it has already passed.
        self._analysis_complete = False
        self._mr_created = False
        self._mr_merged = False
        self._archive_confirmed = False

        # Workspace chat (P6.5, T6.10.d) — task_id + vm_id captured
        # during ``run()`` for use by signal handlers.  Empty until the
        # workflow has validated its inputs; signals that arrive
        # before that are rejected (returns early without dispatching).
        self._task_id: str = ""
        self._vm_id: str = ""
        # Task stand directory (cwd for the agent). Captured in ``run()`` after
        # CloneRepo.
        self._stand_path: str = ""
        # Owner user id (for chat-row persistence). Captured in ``run()``.
        self._user_id: str = ""
        # Mentor/worker dual-session state.
        #   * ``_pending_user_messages`` — FIFO queue; ``submit_user_prompt``
        #     enqueues, the driver coroutine drains one cycle at a time
        #     (replaces the old reject-on-concurrent guard → mid-turn user
        #     messages now queue and run at the turn boundary).
        #   * ``_seen_prompt_request_ids`` — idempotency: a re-signalled id
        #     (UI retry / network blip) is not enqueued twice.
        #   * ``_worker_session_id`` — the worker's claude session, updated from
        #     each dispatch's terminal ``RunPromptResponse.session_id``.
        self._pending_user_messages: list[_QueuedPrompt] = []
        #   * ``_in_flight_prompt_request_id`` — the turn the worker is running
        #     right now, or "" between turns. A message arriving while this is
        #     set is the human speaking INTO that work, not queuing behind it.
        self._in_flight_prompt_request_id: str = ""
        self._seen_prompt_request_ids: set[str] = set()
        self._worker_session_id: str = ""
        # The mentor/worker driver coroutine (started in ``run()`` once active;
        # cancelled at terminal exit). ``None`` until started.
        self._driver_task: asyncio.Task[None] | None = None
        # True once the workflow has finished its analyzing step and
        # ``run()`` is past Step 2's update_task_state.  Workspace chat
        # signals only dispatch when the task is in ``active`` (or
        # later) — earlier signals would race with the clone/analyze
        # steps and have nothing on the agent to talk to anyway.
        self._workspace_active = False

    @workflow.signal
    def abandon(self) -> None:
        """User-triggered abandon. Workflow flips status and exits.

        ADR-025's diagram only shows ``active → abandoned``, but a real user
        will want to cancel during clone too — and the DB CHECK accepts
        ``abandoned`` from any state. We document the early-cancel path
        explicitly here rather than blocking the user with a "wait for
        clone first" UX.
        """
        self._abandon_requested = True

    @workflow.signal
    def analysis_complete(self) -> None:
        """Hot-analysis pipeline (T11) signals when L1+L2+L5+L6+L7 finish.

        Drives the ``analyzing → active`` transition. Sticky: a signal that
        arrives while the workflow is still in the CloneRepo dispatch is
        held until the analyzing-state wait reaches the polling loop.
        """
        self._analysis_complete = True

    @workflow.signal
    def mr_created(self) -> None:
        """Create-MR UX (P8.5) signals after a successful ``ForgeAdapter.create_mr``.

        Drives ``active → submitted``.
        """
        self._mr_created = True

    @workflow.signal
    def mr_merged(self) -> None:
        """``task_mr_poll`` sweep (T1.9) signals when the MR transitions to merged.

        Drives ``submitted → completed``.
        """
        self._mr_merged = True

    @workflow.signal
    def archive_confirmed(self) -> None:
        """User explicitly confirms task archival from the Workspace UI.

        Drives ``completed → archived`` (terminal). This is intentionally
        a separate user step — the post-merge completed state is useful for
        retrospection (UI shows recent merged tasks); archival makes the
        task disappear from the active list.
        """
        self._archive_confirmed = True

    # ------------------------------------------------------------------
    # Workspace chat signals (P6.5, T6.10.d)
    # ------------------------------------------------------------------
    #
    # All four are ``async def`` so Temporal's deterministic event loop
    # can interleave them with the main ``run()`` coroutine.  Each one
    # dispatches a fire-and-forget ``dispatch_to_agent`` activity (the
    # agent-gateway transport is the same as for CloneRepo) and waits
    # for the agent's terminal RpcResponse before returning.  Multiple
    # signals can be in flight simultaneously: ``submit_user_prompt``
    # often runs for minutes while ``cancel_turn`` arrives mid-flight
    # to stop it — Temporal interleaves them onto the same workflow
    # event loop, the agent-gateway sees them as independent
    # DispatchToAgent calls, and council-agent's runner_registry routes
    # the cancel to the right in-flight runner.
    #
    # ``self._vm_id`` and ``self._workspace_active`` gate the dispatch:
    # signals that arrive before the workflow has finished its clone
    # step (or after it has terminated) are no-ops with a warning log.

    @workflow.signal
    async def submit_user_prompt(
        self,
        prompt_request_id: str,
        message: str,
        attachment_paths: list[str],
        session_id: str,
        provider: str,
        model: str,
        mcp_config_path: str,
        retired_dollar_budget: float = 0.0,  # noqa: ARG002 — kept so recorded signals replay
        precommit_command: str = "",
    ) -> None:
        """Take a workspace chat message: into the running turn, or onto the queue.

        ``retired_dollar_budget`` (a dollar cap until 2026-10-28) is read by nothing, but the arguments are
        positional and recorded signals carry nine: dropping it hands the next one ``precommit_command``.

        Between turns this enqueues and the driver coroutine
        (``_mentor_worker_driver``) runs the mentor/worker choreography for it.

        DURING a turn it is an interjection. The human is watching the worker
        work and speaking to THAT work; making them wait for the turn boundary
        means the correction arrives after the thing it was about is finished,
        and the only mid-turn voice was the mentor's — so a person wanting to
        redirect the worker had to be paraphrased by its supervisor. The message
        now goes to the worker's own session, verbatim, and the mentor is told
        it outranks its own steer.

        The agent answers whether it landed. If the turn ended in the gap
        between the human pressing enter and the dispatch arriving, nothing was
        delivered and the message falls through to the queue — which is then the
        right place for it.
        """
        if not prompt_request_id:
            workflow.logger.warning("submit_user_prompt: empty prompt_request_id")
            return
        if prompt_request_id in self._seen_prompt_request_ids:
            # Idempotent re-signal — UI retried (network blip) or Temporal
            # redelivered. Already persisted and queued; do neither twice.
            return
        self._seen_prompt_request_ids.add(prompt_request_id)
        # The question row is owned HERE, not in the submitter: every submit
        # path (gateway WS, gateway REST, anything future) funnels through
        # this signal, so persisting at this choke point is what makes "the
        # transcript always contains the question" true by construction.
        # Written before the drop branches — a signal dropped for processing
        # (pre-clone) still keeps its question in history, exactly as when
        # the gateway wrote it unconditionally.
        if workflow.patched(USER_MESSAGE_PERSIST_PATCH):
            await self._persist_user_message_row(
                prompt_request_id, message, attachment_paths,
            )
        if not self._workspace_active:
            workflow.logger.warning(
                "submit_user_prompt arrived before workspace active "
                "(task=%s, prompt_request_id=%s) — dropping",
                self._vm_id, prompt_request_id,
            )
            return
        if (
            self._in_flight_prompt_request_id
            and workflow.patched(HUMAN_INTERJECTION_PATCH)
            and await self._interject(
                self._in_flight_prompt_request_id, message, prompt_request_id,
            )
        ):
            return
        self._pending_user_messages.append(
            _QueuedPrompt(
                prompt_request_id=prompt_request_id,
                message=message,
                attachment_paths=list(attachment_paths),
                session_id=session_id,
                provider=provider,
                model=model,
                mcp_config_path=mcp_config_path,
                precommit_command=precommit_command,
            ),
        )

    async def _persist_user_message_row(
        self,
        prompt_request_id: str,
        message: str,
        attachment_paths: list[str],
    ) -> None:
        """Write the chat's ``user_message`` row for a submitted prompt.

        Best-effort by design, same rationale as ``_terminalize_turn``: if
        state-service is down we have already lost, and raising here would
        eat the user's message instead of merely its history. The write is
        idempotent per (task, prompt_request), so a retry cannot duplicate
        the row.
        """
        try:
            await workflow.execute_activity(
                record_user_message,
                args=[
                    self._task_id,
                    self._user_id,
                    prompt_request_id,
                    message,
                    json.dumps(list(attachment_paths))
                    if attachment_paths
                    else "",
                ],
                start_to_close_timeout=_UPDATE_TIMEOUT,
                retry_policy=_UPDATE_RETRY,
            )
        except Exception:  # noqa: BLE001 — history must not eat the message
            workflow.logger.exception(
                "failed to persist user_message row for turn %s",
                prompt_request_id,
            )

    async def _interject(
        self, prompt_request_id: str, message: str, message_id: str = "",
    ) -> bool:
        """Hand ``message`` to the turn in flight. True when the agent took it.

        False means the worker had nothing to hear it — the turn ended in the
        gap, or this backend cannot speak into a running turn (Codex / Gemini
        spawn a fresh subprocess per turn). The caller then queues it, so the
        human's words are never lost either way.

        A dispatch failure also returns False for the same reason: falling back
        to the queue delivers the message late, and losing it delivers it never.
        """
        try:
            rpc_request_json = build_interject_rpc_request(
                request_id=workflow.uuid4().hex,
                prompt_request_id=prompt_request_id,
                content=message,
                message_prompt_request_id=message_id,
            )
            dispatched = await workflow.execute_activity(
                dispatch_to_agent,
                args=[self._vm_id, rpc_request_json, 0],
                start_to_close_timeout=_PROMPT_SIGNAL_DISPATCH_TIMEOUT,
                heartbeat_timeout=timedelta(seconds=10),
                retry_policy=_PROMPT_DISPATCH_RETRY,
            )
        except Exception:  # noqa: BLE001 — fall back to the queue, never drop
            workflow.logger.exception(
                "interject dispatch failed (prompt_request_id=%s) — queueing",
                prompt_request_id,
            )
            return False
        response = RpcResponse().from_json(dispatched.rpc_response_json)
        if response.error:
            workflow.logger.warning(
                "interject rejected (prompt_request_id=%s): %s — queueing",
                prompt_request_id, response.error,
            )
            return False
        # Read the branch, don't assume it. betterproto RAISES on access to a
        # non-selected oneof member, so an agent that answered with a different
        # branch — an older build that does not know this op, a mismatched
        # response — would blow up the signal handler instead of falling back to
        # the queue, and the human's words would be lost to an exception.
        branch = (getattr(response, "_group_current", {}) or {}).get("payload")
        if branch != "interject":
            workflow.logger.warning(
                "interject got a %s response (prompt_request_id=%s) — queueing",
                branch or "empty", prompt_request_id,
            )
            return False
        result = response.interject
        # ``queued_for_next_leg`` counts as delivery ONLY because the agent no
        # longer claims it for a turn whose legs have not started, and hands
        # back anything it held but never read (``undelivered_messages``). It
        # used to be an unbacked promise: a turn parked on a sign-in card
        # claimed the message, dropped it from this queue, and let it die with
        # the turn (2026-08-18, task 0b5ef2ec).
        took_it = bool(
            result is not None
            and (result.delivered_live or result.queued_for_next_leg),
        )
        workflow.logger.info(
            "interject %s (prompt_request_id=%s)",
            "delivered" if took_it else "had no turn to reach — queueing",
            prompt_request_id,
        )
        return took_it

    # ------------------------------------------------------------------
    # Mentor/worker driver + choreography
    # ------------------------------------------------------------------

    async def _mentor_worker_driver(self) -> None:
        """Drain the user-message queue, one full mentor↔worker cycle at a time.

        Started in ``run()`` once the workspace is active; runs concurrently
        with the lifecycle state machine on the workflow's deterministic event
        loop. Exits on abandon (``run()`` completing also tears it down).
        """
        while not self._abandon_requested:
            await workflow.wait_condition(
                lambda: bool(self._pending_user_messages)
                or self._abandon_requested,
            )
            if self._abandon_requested:
                return
            item = self._pending_user_messages.pop(0)
            self._in_flight_prompt_request_id = item.prompt_request_id
            result = _TurnResult()
            try:
                result = await self._run_mentor_worker_cycle(item)
            except Exception:  # noqa: BLE001 — never let one turn poison the loop
                workflow.logger.exception(
                    "mentor/worker cycle failed (prompt_request_id=%s)",
                    item.prompt_request_id,
                )
            finally:
                self._in_flight_prompt_request_id = ""
            if workflow.patched(TURN_DEFERRAL_PATCH):
                await self._settle_turn_result(item, result)

    async def _settle_turn_result(
        self, item: _QueuedPrompt, result: _TurnResult,
    ) -> None:
        """Account for a finished turn: nothing the human said may be dropped.

        Two things the old loop got wrong, both by treating "the dispatch
        returned" as "the work is done":

        * A turn the agent DEFERRED never ran. Counting it as done ate the
          prompt. It goes back to the head of the queue and is re-offered on a
          durable timer until the sign-in it is waiting for settles — or until
          Council gives up and says so in the chat.
        * Messages the agent accepted mid-turn but never read came home in
          ``undelivered_messages``. They run as their own turns, under the chat
          rows they already own.
        """
        for held in result.undelivered:
            workflow.logger.info(
                "re-queueing a mid-turn message the agent never read "
                "(prompt_request_id=%s)",
                held.prompt_request_id or "(no id)",
            )
            self._pending_user_messages.append(
                replace(
                    item,
                    prompt_request_id=(
                        held.prompt_request_id or workflow.uuid4().hex
                    ),
                    message=held.content,
                    attachment_paths=[],
                    defer_count=0,
                ),
            )

        if not result.deferred_reason:
            return

        item.defer_count += 1
        if item.defer_count > _MAX_TURN_DEFERRALS:
            workflow.logger.warning(
                "giving up on a deferred turn (prompt_request_id=%s, reason=%s)",
                item.prompt_request_id, result.deferred_reason,
            )
            await self._record_turn_not_run(item, result.deferred_reason)
            return
        workflow.logger.info(
            "turn deferred (prompt_request_id=%s, reason=%s, attempt=%d) — "
            "holding the prompt and retrying",
            item.prompt_request_id, result.deferred_reason, item.defer_count,
        )
        self._pending_user_messages.insert(0, item)
        await workflow.sleep(_TURN_DEFER_INTERVAL)

    async def _record_turn_not_run(
        self, item: _QueuedPrompt, reason: str,
    ) -> None:
        """Tell the chat that a queued message was never run, and why.

        Best-effort like every other chat write from here: a lost row is worse
        than a lost workflow, but not worth taking the task down for.
        """
        try:
            await workflow.execute_activity(
                record_turn_error,
                args=[
                    self._task_id,
                    item.prompt_request_id,
                    "not_run",
                    turn_not_run_message(reason),
                ],
                start_to_close_timeout=_UPDATE_TIMEOUT,
                retry_policy=_UPDATE_RETRY,
            )
        except Exception:  # noqa: BLE001 — the task outlives its chat rows
            workflow.logger.exception(
                "failed to record the not-run row for turn %s",
                item.prompt_request_id,
            )

    async def _run_mentor_worker_cycle(self, item: _QueuedPrompt) -> _TurnResult:
        """One user message → one worker turn.

        Supervision is LIVE on the agent: the mentor gate watches the worker's
        stream and blocks convention-violating mutations at the PreToolUse
        boundary (``AI_COUNCIL_AGENT_MENTOR_LIVE``). The legacy turn-based mentor
        cycle (augment → review → steer) was removed in the live-mentor redesign.
        """
        # Seed the worker session from the servicer-resolved id on the first
        # turn (or after a workflow restart that re-read task.session_id).
        if not self._worker_session_id and item.session_id:
            self._worker_session_id = item.session_id
        return await self._worker_turn(
            item.message, item,
            request_id=item.prompt_request_id, stream=True,
        )

    async def _worker_turn(
        self,
        message: str,
        item: _QueuedPrompt,
        *,
        request_id: str,
        stream: bool,
    ) -> _TurnResult:
        """Run one worker turn (verbatim message); return what came back.

        ``request_id`` is ``item.prompt_request_id`` for the live-streamed
        first turn, or a fresh id for a steer turn. ``stream`` is informational
        — the api-gateway streams iff it subscribed to ``request_id``.
        """
        rpc_request_json = build_run_prompt_rpc_request(
            request_id=request_id,
            task_id=self._task_id,
            message=message,
            session_id=self._worker_session_id,
            provider=item.provider,
            model=item.model,
            attachment_paths=list(item.attachment_paths) if stream else [],
            mcp_config_path=item.mcp_config_path,
            precommit_command=item.precommit_command,
            session_recovery_brief=await self._session_recovery_brief(),
        )
        result = await self._dispatch_run_prompt(request_id, rpc_request_json)
        if result.session_id and result.session_id != self._worker_session_id:
            self._worker_session_id = result.session_id
            await workflow.execute_activity(
                set_task_session_id,
                args=[self._task_id, result.session_id],
                start_to_close_timeout=_UPDATE_TIMEOUT,
                retry_policy=_UPDATE_RETRY,
            )
        return result

    async def _session_recovery_brief(self) -> str:
        """The context to hand the agent if this turn's ``--resume`` is dead.

        Built ONLY when a resume will actually be attempted. A first turn has
        no session to lose, so it has nothing to recover and pays nothing; a
        later turn carries the brief so the agent has something to fall back
        on at the moment it discovers the session is gone — which it discovers
        on the VM, mid-turn, far too late to ask Council for anything.

        Best-effort by construction. A brief that cannot be built leaves the
        turn exactly as it behaved before this existed; failing the turn over
        a summary would trade a degraded recovery for no turn at all.
        """
        if not self._worker_session_id:
            return ""
        # ADDING this activity added a COMMAND to a live path, and an in-flight
        # TaskLifecycleWorkflow recorded before it would replay `dispatch_to_agent`
        # where the new code schedules a brief — a NondeterminismError. This workflow
        # deliberately keeps Temporal's default infinite retry (it can hold days of
        # state and must survive a worker rollback), so that failure does not crash:
        # it retries the workflow task forever, silently, which is incident
        # 2026-07-08 exactly — analyses stuck at attempt 773+, one a minute, for four
        # days.
        #
        # No workflow INPUT distinguishes old from new here, so this is the
        # `workflow.patched` case (ADR-047). On replay of a history without the
        # marker it returns False and the old execution keeps its old command
        # sequence; new executions get the brief.
        #
        # It sits AFTER the session check on purpose: a first turn has nothing to
        # recover, so it records no marker and its history stays as small as before.
        if not workflow.patched("session-recovery-brief"):
            return ""
        try:
            return await workflow.execute_activity(
                build_session_recovery_brief,
                args=[self._task_id],
                start_to_close_timeout=_BRIEF_TIMEOUT,
                retry_policy=_BRIEF_RETRY,
            )
        except Exception:  # noqa: BLE001 — a turn outlives its brief
            workflow.logger.exception(
                "could not build the session-recovery brief for task %s — "
                "the turn runs without one",
                self._task_id,
            )
            return ""

    async def _dispatch_run_prompt(
        self, request_id: str, rpc_request_json: str,
    ) -> _TurnResult:
        """Dispatch one RunPrompt; return what the agent reported.

        Returns an empty result on dispatch failure so a single failed turn
        degrades the cycle gracefully instead of poisoning the workflow — but
        the user is TOLD. A failure here means either the turn never reached
        the agent (``AgentDispatchNeverStarted``) or contact was lost with
        the outcome unknown (``AgentDispatchLost``); the workflow writes its
        own honest terminal row via :meth:`_terminalize_turn`. If the agent
        also terminalizes the turn (the lost case where it did run),
        state-service keeps at most ONE terminal row per turn, so the two
        writers dedupe instead of racing visibly.
        """
        try:
            result = await workflow.execute_activity(
                dispatch_to_agent,
                args=[
                    self._vm_id,
                    rpc_request_json,
                    _RUN_PROMPT_MAX_SILENCE_SECONDS,
                ],
                start_to_close_timeout=_RUN_PROMPT_DISPATCH_TIMEOUT,
                heartbeat_timeout=timedelta(seconds=30),
                retry_policy=_TURN_DISPATCH_RETRY,
            )
        except (ActivityError, ApplicationError) as exc:
            workflow.logger.exception(
                "RunPrompt dispatch failed (request_id=%s)", request_id,
            )
            if workflow.patched(RUN_PROMPT_TERMINALIZE_PATCH):
                await self._terminalize_turn(request_id, exc)
            return _TurnResult()
        if result.error:
            workflow.logger.warning(
                "RunPrompt returned error (request_id=%s): %s",
                request_id, result.error,
            )
        rpc_response = parse_rpc_response(
            result.rpc_response_json, error_type="RunPromptParse",
        )
        run = rpc_response.run_prompt
        if run is None:
            # Terminal RpcResponse without a run_prompt payload (agent error
            # before the turn started). Treat as empty — fail-open.
            return _TurnResult()
        return _TurnResult(
            session_id=run.session_id,
            final_text=run.final_text,
            deferred_reason=run.deferred_reason,
            undelivered=list(run.undelivered_messages),
        )

    async def _terminalize_turn(self, request_id: str, exc: BaseException) -> None:
        """Write the chat's terminal row for a turn whose dispatch failed.

        The code and wording come from :func:`turn_failure_terminal`: only a
        provably-never-started dispatch may claim "nothing ran", everything
        else is reported as lost contact with the outcome unknown.

        Best-effort by design: if state-service is also down we have already
        lost, and raising here would take the whole task workflow with it. The
        write is idempotent per turn (state-service keeps at most one terminal
        row), so it is harmless when agent-gateway's turn supervisor also
        decided to terminalize the same turn.
        """
        code, message = turn_failure_terminal(exc)
        try:
            await workflow.execute_activity(
                record_turn_error,
                args=[self._task_id, request_id, code, message],
                start_to_close_timeout=_UPDATE_TIMEOUT,
                retry_policy=_UPDATE_RETRY,
            )
        except Exception:  # noqa: BLE001 — last resort; never mask the original
            workflow.logger.exception(
                "failed to record terminal error for turn %s", request_id,
            )

    # ------------------------------------------------------------------
    # LEGACY control-frame signals — replay only, never signalled any more
    # ------------------------------------------------------------------
    #
    # ``cancel_turn`` / ``answer_permission`` / ``answer_question`` used to be
    # how a control frame reached the runner. They no longer are: the
    # orchestrator servicer dispatches those frames to agent-gateway directly,
    # because a signal is one-way and the AGENT'S VERDICT — "no runner is
    # executing this turn" — had nowhere to go from in here. It was dropped on
    # the floor while the caller was told the frame had been delivered
    # (task 836b87d2, 2026-08-20). See ``orchestrator_service/agent_control.py``.
    #
    # They must nevertheless STAY, byte-for-byte in what they schedule. Every
    # live history that ever received one of these signals recorded the
    # ``dispatch_to_agent`` activity it scheduled; a replay on code that no
    # longer schedules it diverges, and this workflow keeps Temporal's default
    # infinite retry rather than failing fast — so the divergence would not be
    # loud, it would ZOMBIE a real task at ~1 workflow task/min. Workspace
    # tasks live for days, so that exposure is not theoretical: the incident
    # that motivated this change was itself a two-day-old execution.
    #
    # ``tests/unit/test_orchestrator/test_signal_command_changes_are_gated.py``
    # holds this rule so that it survives without anyone remembering it.

    @workflow.signal
    async def cancel_turn(self, prompt_request_id: str) -> None:
        """Stop the in-flight workspace turn for ``prompt_request_id``.

        LEGACY (replay only) — new cancels go straight to agent-gateway from
        the servicer. Do not delete: see the block comment above.

        Idempotent: if the turn already finished, agent-gateway returns
        ``was_running=False`` in the terminal response and the call is
        a clean no-op.  Workflow doesn't track "did the cancel succeed"
        — the UI gets the answer from the streaming ``error`` frame the
        runner emits when its subprocess receives SIGTERM.
        """
        if not self._workspace_active or not prompt_request_id:
            return
        try:
            rpc_request_json = build_cancel_turn_rpc_request(
                request_id=workflow.uuid4().hex,
                prompt_request_id=prompt_request_id,
            )
            await workflow.execute_activity(
                dispatch_to_agent,
                args=[self._vm_id, rpc_request_json, 0],
                start_to_close_timeout=_PROMPT_SIGNAL_DISPATCH_TIMEOUT,
                heartbeat_timeout=timedelta(seconds=10),
                retry_policy=_PROMPT_DISPATCH_RETRY,
            )
        except Exception:  # noqa: BLE001
            workflow.logger.exception(
                "cancel_turn dispatch failed (prompt_request_id=%s)",
                prompt_request_id,
            )

    @workflow.signal
    async def answer_permission(
        self,
        prompt_request_id: str,
        permission_request_id: str,
        decision: str,
    ) -> None:
        """Forward a UI approve/deny decision to the in-flight runner.

        LEGACY (replay only) — new decisions go straight to agent-gateway from
        the servicer. Do not delete: see the block comment above ``cancel_turn``.
        """
        if not self._workspace_active or not prompt_request_id:
            return
        try:
            rpc_request_json = build_answer_permission_rpc_request(
                request_id=workflow.uuid4().hex,
                prompt_request_id=prompt_request_id,
                permission_request_id=permission_request_id,
                decision=decision,
            )
            await workflow.execute_activity(
                dispatch_to_agent,
                args=[self._vm_id, rpc_request_json, 0],
                start_to_close_timeout=_PROMPT_SIGNAL_DISPATCH_TIMEOUT,
                heartbeat_timeout=timedelta(seconds=10),
                retry_policy=_PROMPT_DISPATCH_RETRY,
            )
        except Exception:  # noqa: BLE001
            workflow.logger.exception(
                "answer_permission dispatch failed "
                "(prompt_request_id=%s, decision=%s)",
                prompt_request_id, decision,
            )

    @workflow.signal
    async def answer_question(
        self,
        prompt_request_id: str,
        question_id: str,
        answer: str,
    ) -> None:
        """Forward a UI free-form answer to the in-flight runner.

        LEGACY (replay only) — new answers go straight to agent-gateway from
        the servicer, which is the only way the agent's verdict can reach the
        person who typed the answer. Do not delete: see the block comment
        above ``cancel_turn``.
        """
        if not self._workspace_active or not prompt_request_id:
            return
        try:
            rpc_request_json = build_answer_question_rpc_request(
                request_id=workflow.uuid4().hex,
                prompt_request_id=prompt_request_id,
                question_id=question_id,
                answer=answer,
            )
            await workflow.execute_activity(
                dispatch_to_agent,
                args=[self._vm_id, rpc_request_json, 0],
                start_to_close_timeout=_PROMPT_SIGNAL_DISPATCH_TIMEOUT,
                heartbeat_timeout=timedelta(seconds=10),
                retry_policy=_PROMPT_DISPATCH_RETRY,
            )
        except Exception:  # noqa: BLE001
            workflow.logger.exception(
                "answer_question dispatch failed "
                "(prompt_request_id=%s, question_id=%s)",
                prompt_request_id, question_id,
            )

    @workflow.run
    async def run(self, inp: TaskLifecycleInput) -> TaskLifecycleOutput:
        # Inputs are caller-supplied (api-gateway → start_workflow). Empty
        # required fields are misuse, not transient — raise non-retryable so
        # Temporal fails the workflow immediately rather than retrying for
        # eternity. Default workflow retry policy is "forever"; treating bad
        # input as retryable would hang the worker.
        if not inp.task_id:
            raise ApplicationError("task_id is required", non_retryable=True)
        if not inp.vm_id:
            raise ApplicationError("vm_id is required", non_retryable=True)
        if not inp.canonical_url:
            raise ApplicationError("canonical_url is required", non_retryable=True)
        if not inp.branch:
            raise ApplicationError("branch is required", non_retryable=True)

        # Capture identity for the workspace chat signal handlers
        # (P6.5, T6.10.d).  ``_workspace_active`` flips once the clone
        # step succeeds and the task transitions to ``active``.
        self._task_id = inp.task_id
        self._vm_id = inp.vm_id
        self._user_id = inp.user_id

        transitions: list[str] = []
        workflow.logger.info(
            "TaskLifecycle starting: task=%s vm=%s branch=%s",
            inp.task_id, inp.vm_id, inp.branch,
        )

        # Pre-clone abandon check — race between workflow start and an
        # immediate user cancel.
        if self._abandon_requested:
            return await self._abandon_and_exit(inp.task_id, transitions)

        # ── Step 0 (ADR-033): local-provider clone-source resolution ──────
        # ``provider=local`` projects have a synthetic ``local://<uuid>``
        # canonical_url that is meaningless to ``git``.  The workflow's
        # job is to either (a) discover the project's real git origin
        # and rewrite the request to use it (so the existing forge mint
        # + CloneRepo path takes over), or (b) build a self-contained
        # ``git bundle`` server-side and stream it to the agent.
        canonical_url = inp.canonical_url
        provider = inp.provider
        provider_repo_id = inp.provider_repo_id
        # ``True`` after Step 0 picks the bundle path — signals Step 1
        # to skip the forge-credential mint (bundles are self-contained,
        # no remote fetch) and Step 2 to dispatch the combined build +
        # stream activity instead of a unary CloneRepo.
        use_bundle_path = False
        # ADR-046 (M5.1.c): multi-repo mode has its own per-repo dispatch —
        # skip the legacy local-origin discovery entirely (it reasons about
        # the project as ONE tree; per-repo kinds already say what each
        # repo is).
        multi_repo_mode = len(inp.repos) >= 2
        if provider == "local" and not multi_repo_mode:
            if not inp.repository_url:
                raise ApplicationError(
                    "repository_url is required for provider=local tasks",
                    non_retryable=True,
                )
            try:
                discovery: LocalDiscoveryResult = await workflow.execute_activity(
                    discover_local_origin,
                    args=[inp.repository_url, inp.user_id, inp.branch],
                    start_to_close_timeout=_DISCOVER_LOCAL_TIMEOUT,
                    retry_policy=RetryPolicy(maximum_attempts=2),
                )
            except Exception as exc:  # noqa: BLE001
                workflow.logger.exception(
                    "TaskLifecycle: discover_local_origin failed for task=%s",
                    inp.task_id,
                )
                return await self._abandon_and_exit(
                    inp.task_id, transitions,
                    error=f"local discovery failed: {human_reason(exc)}",
                )

            if discovery.matched_repo_id:
                # Path A — origin matched a registered forge.  Rewrite
                # the dispatch fields so the existing Step 1 + Step 2
                # do not need to know they are working with a local
                # project at all.
                workflow.logger.info(
                    "TaskLifecycle: local project %s matched forge "
                    "installation (provider=%s repo_id=%s)",
                    inp.project_name,
                    discovery.matched_provider,
                    discovery.matched_repo_id,
                )
                # Clone + persist the forge's HTTPS canonical URL, NOT the raw
                # origin (which is frequently a scp-like SSH remote the agent
                # refuses to clone, and the persisted identity must match the
                # forge's canonical HTTPS URL anyway).
                canonical_url = discovery.matched_canonical_url
                provider = discovery.matched_provider
                provider_repo_id = discovery.matched_repo_id
                # Persist the discovered identity back to the project row so the
                # api-gateway push/MR gate (which reads ``provider`` from the DB)
                # stops blocking this project.  Best-effort: a persist failure
                # must NEVER abandon the task — the clone proceeds via the
                # transient rewrite above regardless.  Naturally idempotent:
                # this whole block is gated on ``provider == "local"``, so once
                # the row is promoted later tasks skip discovery entirely.
                if inp.project_id:
                    try:
                        await workflow.execute_activity(
                            persist_forge_identity,
                            args=[
                                inp.project_id,
                                discovery.matched_provider,
                                discovery.matched_canonical_url,
                                discovery.matched_repo_id,
                            ],
                            start_to_close_timeout=timedelta(seconds=30),
                            retry_policy=RetryPolicy(maximum_attempts=2),
                        )
                    except Exception:  # noqa: BLE001
                        workflow.logger.warning(
                            "TaskLifecycle: forge-identity persist failed for "
                            "project %s — push/MR stays gated until a later "
                            "task retries, but this task proceeds",
                            inp.project_id, exc_info=True,
                        )
            else:
                # Path B — bundle stream.  The combined activity below
                # owns build + stream + cleanup as a single retry unit,
                # which avoids the velvet-tumbling-sunrise retry hazard
                # where a transport blip on attempt 1 unlinked the
                # bundle and starved attempts 2-3.
                workflow.logger.info(
                    "TaskLifecycle: local project %s — no forge match, "
                    "bundling locally for stream dispatch",
                    inp.project_name,
                )
                use_bundle_path = True

        # ── Step 1: mint fresh forge credential (T4.3) ─────────────────────
        # Best-effort: a failure here doesn't abort. Empty creds work for
        # public repos; the agent surfaces a clean ``auth failed`` error
        # for private repos that need credentials, and the caller-supplied
        # fallback (``inp.git_username`` / ``inp.git_token``) is preferred
        # over an empty mint. Mirrors the AnalyzeProjectWorkflow pattern
        # (T2.5.d) so the two clone paths share a single credential model.
        # Skipped on the bundle path — the bundle is self-contained, no
        # remote fetch, no creds needed.
        git_username = inp.git_username
        git_token = inp.git_token
        if not use_bundle_path and inp.user_id and provider and provider_repo_id:
            # The mint hits a self-hosted forge's OAuth endpoint over a flaky
            # link. forge-service's httpx client retries the cold connect
            # (connect=60s + 2 transport retries). The activity timeout MUST
            # exceed that budget — at 30s the activity cancelled the gRPC call
            # mid-retry (forge-service logged "stream reset by remote party")
            # so the retries never completed and the task abandoned on the first
            # blip. 150s covers a cold connect (~18-33s observed) plus a
            # transport retry; ``maximum_attempts=2`` adds an outer Temporal
            # retry as a second full window before falling back to caller creds.
            creds = await workflow.execute_activity(
                get_forge_push_credential,
                args=[inp.user_id, provider, provider_repo_id, canonical_url],
                start_to_close_timeout=timedelta(seconds=FORGE_CREDENTIAL_BUDGET_S),
                retry_policy=RetryPolicy(maximum_attempts=2),
            )
            if creds.error:
                workflow.logger.warning(
                    "Forge cred mint failed for task %s — proceeding with "
                    "caller-supplied creds (works for public repos): %s",
                    inp.task_id, creds.error,
                )
            elif creds.token:
                git_username = creds.username
                git_token = creds.token

        # ── Step 2: created → analyzing via CloneRepo or FetchLocalBundle ──
        request_id = workflow.uuid4().hex
        # ADR-046 (M5.1.c): a project with 2+ repositories prepares the stand
        # as a CONTAINER (one subdir per repo; ``multi_repo_mode`` computed
        # at step 0). Single-repo projects keep the legacy layout until M8 —
        # flipping them now would break the git handlers that expect
        # stand_path to BE a repo (fixed in M5.2).
        repo_state_json = ""
        dispatch_result: DispatchToAgentResult | None = None
        clone_response = _CloneResponseView(stand_path="", head_sha="")
        if multi_repo_mode:
            clone_response, repo_state_json, multi_error = (
                await self._dispatch_multi_repo_prepare(inp)
            )
            if multi_error:
                return await self._abandon_and_exit(
                    inp.task_id, transitions, error=multi_error,
                )
        elif use_bundle_path:
            # ADR-033 Path B — single combined build + stream activity.
            # Each retry rebuilds the bundle from the host working tree
            # so a transport blip on attempt 1 does not starve attempts
            # 2-3 (the velvet-tumbling-sunrise retry-after-unlink bug).
            # New-branch task: the feature ref does not exist yet, so the bundle
            # is built from the BASE (which does); the agent creates the feature
            # branch locally after cloning. Existing-branch task bundles ``branch``.
            new_branch_mode = bool(
                inp.base_branch and inp.base_branch != inp.branch,
            )
            bundle_ref = inp.base_branch if new_branch_mode else inp.branch
            bundle_request = FetchLocalBundleRequest(
                task_id=inp.task_id, branch=inp.branch,
                project_name=inp.project_name,
                base_branch=inp.base_branch if new_branch_mode else "",
            )
            rpc_request = RpcRequest(
                request_id=request_id, fetch_local_bundle=bundle_request,
            )
            rpc_request_json = rpc_request.to_json()
            try:
                dispatch_result = await workflow.execute_activity(
                    dispatch_local_bundle,
                    args=[
                        inp.vm_id,
                        rpc_request_json,
                        inp.repository_url,
                        bundle_ref,
                        _STREAMING_DISPATCH_AGENT_TIMEOUT_SECONDS,
                    ],
                    start_to_close_timeout=_LOCAL_BUNDLE_DISPATCH_TIMEOUT,
                    heartbeat_timeout=timedelta(seconds=30),
                    retry_policy=_DISPATCH_RETRY,
                )
            except Exception as exc:  # noqa: BLE001
                workflow.logger.exception(
                    "TaskLifecycle: dispatch_local_bundle failed for task=%s",
                    inp.task_id,
                )
                return await self._abandon_and_exit(
                    inp.task_id, transitions,
                    error=f"bundle dispatch failed: {human_reason(exc)}",
                )
        else:
            clone_request = CloneRepoRequest(
                task_id=inp.task_id,
                canonical_url=canonical_url,
                branch=inp.branch,
                git_username=git_username,
                git_token=git_token,
                depth=inp.clone_depth,
                base_branch=(
                    inp.base_branch
                    if inp.base_branch and inp.base_branch != inp.branch
                    else ""
                ),
                # Threaded so the agent stamps AI_COUNCIL_PROJECT_NAME into the
                # task's .claude/settings.json env — lets the convention hooks
                # resolve the project (the stand dir is task-<id>).
                project_name=inp.project_name,
            )
            rpc_request = RpcRequest(request_id=request_id, clone_repo=clone_request)
            rpc_request_json = rpc_request.to_json()
            try:
                dispatch_result = await workflow.execute_activity(
                    dispatch_to_agent,
                    args=[inp.vm_id, rpc_request_json, _CLONE_AGENT_OP_TIMEOUT_SECONDS],
                    start_to_close_timeout=_CLONE_DISPATCH_TIMEOUT,
                    heartbeat_timeout=timedelta(seconds=30),
                    retry_policy=_DISPATCH_RETRY,
                )
            except Exception as exc:  # noqa: BLE001 — translate to abandoned
                workflow.logger.exception(
                    "TaskLifecycle: CloneRepo dispatch failed for task=%s",
                    inp.task_id,
                )
                return await self._abandon_and_exit(
                    inp.task_id, transitions, error=f"dispatch failed: {human_reason(exc)}",
                )

        if not multi_repo_mode:
            # A failure rides as data (the agent's RpcResponse.error, or
            # Council's own refusal before dispatch) — see dispatch_agent.py.
            assert dispatch_result is not None  # set by the branch above
            if failure := dispatch_result.failure():
                workflow.logger.error(
                    "TaskLifecycle: clone dispatch failed for task=%s: %s",
                    inp.task_id, failure,
                )
                return await self._abandon_and_exit(
                    inp.task_id, transitions,
                    error=failure,
                )

            # Parse the agent's terminal response. JSON round-trip via
            # ``RpcResponse.from_dict`` matches the dispatch envelope shape
            # (T3.6.d).
            clone_response = _decode_clone_response(
                dispatch_result.rpc_response_json,
            )

            # Both clone paths produce ``stand_path + head_sha``.  An empty
            # pair here means the agent replied with neither ``cloneRepo``
            # nor ``fetchLocalBundle`` populated — proto incompatibility,
            # silent agent bug, or a future op type the workflow does not
            # know about.  Surface explicitly rather than persisting an
            # ``analyzing`` row with empty ``stand_path`` (UI would then
            # show a workspace pointing at nothing).
            if not clone_response.stand_path or not clone_response.head_sha:
                return await self._abandon_and_exit(
                    inp.task_id, transitions,
                    error=(
                        "agent returned an empty clone response — neither "
                        "stand_path nor head_sha populated; check agent "
                        "version against the workflow's proto"
                    ),
                )

        if self._abandon_requested:
            return await self._abandon_and_exit(inp.task_id, transitions)

        # Persist analyzing + base_commit + stand_path in one shot.
        # Wrapped in the same NOT_FOUND escape as ``_advance_or_none``
        # because a racing delete between CloneRepo and the first write
        # still kills the row the activity wants to update.
        try:
            update_result: UpdateTaskStateResult = await workflow.execute_activity(
                update_task_state,
                args=[
                    inp.task_id,
                    "analyzing",
                    clone_response.head_sha,
                    clone_response.stand_path,
                    "",
                    repo_state_json,
                ],
                start_to_close_timeout=_UPDATE_TIMEOUT,
                retry_policy=_UPDATE_RETRY,
            )
        except ActivityError as exc:
            if _is_task_not_found(exc):
                return self._exit_deleted(inp.task_id, transitions)
            raise
        transitions.append("analyzing")
        workflow.logger.info(
            "TaskLifecycle: task=%s now analyzing at %s (sha=%s)",
            inp.task_id, update_result.stand_path, update_result.base_commit,
        )

        base_commit = update_result.base_commit
        stand_path = update_result.stand_path
        # Capture for the mentor/worker driver (agent cwd + PromptFactory
        # project_root for mentor-prompt overrides).
        self._stand_path = stand_path

        # Hand the stand its environment before anything runs in it: the files
        # and variables the project needs but does not carry in its repo. A
        # worker that has to obtain these itself cannot, and starts faking the
        # verification instead (observed 2026-07-29).
        #
        # Failure here is DEGRADED, never fatal: a task that cannot deploy can
        # still be worked on, and killing a successful clone over a missing
        # ``.env`` would be worse than the problem it reports.
        # ADR-061 B1.5.a: put the task's branch into the graph now.
        #
        # The repository sweep cannot: this branch was created inside the VM
        # stand, and Council's own clone will not have it until someone pushes.
        # Waiting would leave every entry an agent writes on it unaddressable for
        # as long as the work lasts. The parent is a FACT here — the task was
        # told what to cut from — so it is written as such, not inferred.
        #
        # Best-effort by construction: nothing reads the branch dimension yet,
        # and a task must not fail to start because the graph blinked.
        if (
            inp.base_branch
            and inp.base_branch != inp.branch
            and workflow.patched(TASK_BRANCH_REGISTER_PATCH)
        ):
            for repo in inp.repos:
                if not repo.repository_id:
                    continue
                try:
                    await workflow.execute_activity(
                        register_task_branch,
                        args=[
                            inp.project_id,
                            repo.repository_id,
                            inp.branch,
                            inp.base_branch,
                        ],
                        start_to_close_timeout=timedelta(seconds=60),
                        retry_policy=RetryPolicy(maximum_attempts=1),
                    )
                except Exception:
                    workflow.logger.warning(
                        "TaskLifecycle: task=%s branch registration failed "
                        "(non-critical)", inp.task_id,
                    )

        if workflow.patched(PROVISION_DEPLOYMENT_PATCH):
            provision: ProvisionDeploymentResult = await workflow.execute_activity(
                provision_task_deployment,
                args=[inp.task_id, inp.project_id, inp.vm_id],
                start_to_close_timeout=_PROVISION_TIMEOUT,
                retry_policy=_PROVISION_RETRY,
            )
            if provision.error:
                workflow.logger.warning(
                    "TaskLifecycle: task=%s deployment provisioning failed: %s",
                    inp.task_id, provision.error,
                )
            elif provision.placed_paths or provision.exported_variables:
                workflow.logger.info(
                    "TaskLifecycle: task=%s provisioned %d file(s), %d variable(s)",
                    inp.task_id,
                    len(provision.placed_paths),
                    len(provision.exported_variables),
                )
            for refusal in provision.refusals:
                workflow.logger.warning(
                    "TaskLifecycle: task=%s deployment item refused: %s",
                    inp.task_id, refusal,
                )

        # Every ``_advance_or_none`` call below returns ``None`` on a
        # deletion race, which we translate into ``_exit_deleted`` instead
        # of failing the workflow.  The sweep from T1.9.b can signal
        # ``mr_merged`` on a task whose row has been hard-deleted in the
        # same 2-minute window; without this escape the workflow would
        # burn the retry budget and terminate with Failed status
        # requiring manual cleanup.

        # ── Step 2: analyzing → active ─────────────────────────────────────
        # Originally this step waited for the ``analysis_complete`` signal
        # from the T11 hot-analysis pipeline. L11 was removed 2026-04-11
        # in the dev-assist roadmap Stage 3.1 (synthesis-layer deletion +
        # knowledge-first refactor) and nothing emits that signal any
        # more — leaving this wait in place stranded every task in
        # ``analyzing`` indefinitely. After clone the agent is ready to
        # work, so the right semantics is "advance immediately".
        #
        # The ``_analysis_complete`` signal handler stays in place as a
        # forward-compatible no-op for any future re-introduction of a
        # hot-analysis pipeline; for now we honour an early signal too
        # (an abandon racing with a pre-set complete flag still abandons),
        # but never *block* on it.
        if self._abandon_requested:
            return await self._abandon_and_exit(
                inp.task_id, transitions,
                base_commit=base_commit, stand_path=stand_path,
            )
        # Workspace chat (P6.5, T6.10.d) — flip BEFORE the "active"
        # update activity so signal handlers see the flag immediately
        # when the workflow's deterministic event loop yields during
        # the activity await.  Tests polling on ``update_task_state``
        # callbacks would otherwise race the flag-flip-after-await.
        # The agent already has a clone (Step 1 finished); chat signal
        # dispatches don't depend on the DB row's ``status`` value.
        self._workspace_active = True
        # Start the mentor/worker driver: it drains the user-message queue and
        # runs the mentor↔worker choreography serially, concurrently with the
        # lifecycle state machine below. Cancelled at terminal exit
        # (``_stop_driver`` in the abandon/deleted helpers).
        self._driver_task = asyncio.ensure_future(self._mentor_worker_driver())
        if await self._advance_or_none(inp.task_id, "active", transitions) is None:
            self._workspace_active = False
            return self._exit_deleted(
                inp.task_id, transitions,
                base_commit=base_commit, stand_path=stand_path,
            )

        # ── Step 3: active → submitted (waits for mr_created) ───────────────
        if await self._wait_for_signal_or_abandon(
            lambda: self._mr_created,
            current_status="active",
        ):
            return await self._abandon_and_exit(
                inp.task_id, transitions,
                base_commit=base_commit, stand_path=stand_path,
            )
        if await self._advance_or_none(inp.task_id, "submitted", transitions) is None:
            return self._exit_deleted(
                inp.task_id, transitions,
                base_commit=base_commit, stand_path=stand_path,
            )

        # ── Step 4: submitted → completed (waits for mr_merged) ─────────────
        if await self._wait_for_signal_or_abandon(
            lambda: self._mr_merged,
            current_status="submitted",
        ):
            return await self._abandon_and_exit(
                inp.task_id, transitions,
                base_commit=base_commit, stand_path=stand_path,
            )
        if await self._advance_or_none(inp.task_id, "completed", transitions) is None:
            return self._exit_deleted(
                inp.task_id, transitions,
                base_commit=base_commit, stand_path=stand_path,
            )

        # ── AM-11.2: the merged work produces a knowledge DRAFT ──────────────
        # Here, and not in the ``mr_merged`` signal handler. Signals are
        # at-least-once and the poll sweep deliberately re-signals after a
        # crash; the sticky flag makes that a no-op for the state machine but
        # NOT for a side effect, which would then write one draft per
        # redelivery. This point is reached exactly once.
        #
        # The activity never raises: a task that shipped has shipped, and a
        # forge outage or a busy graph must not stop the workflow reaching
        # ``archived``. Its report is logged either way, so "nothing worth
        # capturing" stays distinguishable from "the trigger is broken".
        if workflow.patched(CAPTURE_KNOWLEDGE_PATCH):
            await self._capture_knowledge(inp)

        # ── Step 5: completed → archived (waits for archive_confirmed) ──────
        # ``archived`` is terminal. abandon from completed is still allowed
        # (user changes mind, wants the row out of the way without keeping
        # the post-merge entry).
        if await self._wait_for_signal_or_abandon(
            lambda: self._archive_confirmed,
            current_status="completed",
        ):
            return await self._abandon_and_exit(
                inp.task_id, transitions,
                base_commit=base_commit, stand_path=stand_path,
            )
        archived_update = await self._advance_or_none(
            inp.task_id, "archived", transitions,
        )
        if archived_update is None:
            return self._exit_deleted(
                inp.task_id, transitions,
                base_commit=base_commit, stand_path=stand_path,
            )

        return TaskLifecycleOutput(
            task_id=inp.task_id,
            final_status=archived_update.status,
            abandoned=False,
            base_commit=archived_update.base_commit or base_commit,
            stand_path=archived_update.stand_path or stand_path,
            transitions=transitions,
        )

    async def _wait_for_signal_or_abandon(
        self,
        signal_predicate: Callable[[], bool],
        *,
        current_status: str,
    ) -> bool:
        """Block until ``signal_predicate`` is true or abandon is signalled.

        Returns ``True`` when abandon was requested (caller flips to
        abandoned + exits), ``False`` when the forward signal arrived
        (caller proceeds to the next transition).

        Uses ``workflow.wait_condition`` so Temporal's deterministic event
        loop wakes on either of the two flags. The ``current_status``
        parameter is logged for observability — operators looking at a
        stuck workflow see exactly which signal it is waiting on.
        """
        workflow.logger.info(
            "TaskLifecycle: waiting in status=%s", current_status,
        )
        await workflow.wait_condition(
            lambda: signal_predicate() or self._abandon_requested,
        )
        return self._abandon_requested

    async def _capture_knowledge(self, inp: TaskLifecycleInput) -> None:
        """Turn the merged work into a knowledge draft (AM-11.2). Never fails the task.

        The activity itself swallows every error and returns a report; this wrapper adds the
        one thing the activity cannot guarantee — that a Temporal-level failure (worker gone,
        timeout) also cannot stop the workflow reaching ``archived``. A task that shipped has
        shipped, and knowledge capture is a consequence of that, not a condition for it.
        """
        try:
            report = await workflow.execute_activity(
                capture_knowledge_after_merge,
                args=[CaptureInput(task_id=inp.task_id, project_id=inp.project_id)],
                start_to_close_timeout=_CAPTURE_TIMEOUT,
                retry_policy=_UPDATE_RETRY,
            )
        except Exception as exc:  # noqa: BLE001 — capture must never cost the task
            workflow.logger.warning(
                "Knowledge capture activity failed for task %s: %s", inp.task_id, exc,
            )
            return
        workflow.logger.info(
            "Knowledge capture for task %s: %s", inp.task_id, report,
        )

    async def _advance_or_none(
        self,
        task_id: str,
        new_status: str,
        transitions: list[str],
    ) -> UpdateTaskStateResult | None:
        """Persist a forward transition; return ``None`` on task-deleted.

        Activity-level retries handle transient state-service blips. A
        ``NOT_FOUND`` from state-service (the underlying row was hard-
        deleted mid-workflow) is surfaced by the activity as a
        non-retryable ``ApplicationError(type=TASK_NOT_FOUND_ERROR_TYPE)``
        so Temporal stops retrying immediately; we translate it here
        into ``None`` so ``run()`` can exit via ``_exit_deleted``
        rather than failing the workflow.

        Other exceptions (transient state-service outages after the
        retry budget, INVALID_ARGUMENT, bugs) still propagate out.
        """
        try:
            result = await workflow.execute_activity(
                update_task_state,
                args=[task_id, new_status, "", ""],
                start_to_close_timeout=_UPDATE_TIMEOUT,
                retry_policy=_UPDATE_RETRY,
            )
        except ActivityError as exc:
            if _is_task_not_found(exc):
                workflow.logger.info(
                    "TaskLifecycle: task=%s row deleted mid-transition "
                    "to %s — exiting gracefully",
                    task_id, new_status,
                )
                return None
            raise
        transitions.append(new_status)
        workflow.logger.info(
            "TaskLifecycle: task=%s now %s", task_id, new_status,
        )
        return result

    def _stop_driver(self) -> None:
        """Cancel the mentor/worker driver at terminal exit.

        Idempotent + safe before the driver starts (``None`` guard). Cancel
        (not await) so terminal exits stay synchronous-friendly; an in-flight
        dispatch is cancelled, an idle driver (blocked on ``wait_condition``)
        just stops — either way the workflow can complete cleanly.
        """
        if self._driver_task is not None and not self._driver_task.done():
            self._driver_task.cancel()

    def _exit_deleted(
        self,
        task_id: str,
        transitions: list[str],
        *,
        base_commit: str = "",
        stand_path: str = "",
    ) -> TaskLifecycleOutput:
        """Build the terminal output for a task that was hard-deleted.

        Unlike ``_abandon_and_exit`` this makes NO further state-service
        call — the row is already gone, so any write would just
        re-trigger the same ``NOT_FOUND``.  The workflow's view of
        ``final_status`` diverges from the (missing) DB row, which is
        correct: there is no row to reconcile with.
        """
        self._stop_driver()
        transitions.append("deleted")
        return TaskLifecycleOutput(
            task_id=task_id,
            final_status="deleted",
            abandoned=False,
            deleted=True,
            error="task row deleted from state-service",
            base_commit=base_commit,
            stand_path=stand_path,
            transitions=transitions,
        )

    async def _dispatch_multi_repo_prepare(
        self, inp: TaskLifecycleInput,
    ) -> tuple[_CloneResponseView, str, str]:
        """Prepare a multi-repo container stand (ADR-046, M5.1.c).

        Dispatches ONE ``CloneRepo`` carrying all forge specs, then one
        ``FetchLocalBundle`` per local repo (the agent cannot reach
        Council-host trees). Returns ``(view, repo_state_json, error)`` —
        non-empty ``error`` means the caller must abandon. ``view.head_sha``
        mirrors the FIRST repo (in ``inp.repos`` order) as the legacy
        ``base_commit`` anchor.
        """
        forge_specs: list[RepoCloneSpec] = []
        local_repos: list[TaskRepoSpec] = []
        base_by_name: dict[str, str] = {}
        # ONE mint per provider (ADR-046, M5.4 live finding): the GitLab
        # mint rotates the refresh token and REVOKES the previous access
        # token — a per-repo mint loop would invalidate repo #1's token
        # before the agent ever uses it.
        minted_by_provider: dict[str, tuple[str, str]] = {}
        for repo in inp.repos:
            base = inp.base_branch or repo.default_branch or "main"
            base_by_name[repo.name] = base
            if repo.provider not in ("", "local"):
                git_username = git_token = ""
                cached = minted_by_provider.get(repo.provider)
                if cached is not None:
                    git_username, git_token = cached
                elif inp.user_id and repo.provider_repo_id:
                    try:
                        creds = await workflow.execute_activity(
                            get_forge_push_credential,
                            args=[inp.user_id, repo.provider,
                                  repo.provider_repo_id],
                            start_to_close_timeout=timedelta(
                                seconds=FORGE_CREDENTIAL_BUDGET_S,
                            ),
                            retry_policy=RetryPolicy(maximum_attempts=2),
                        )
                        if not creds.error and creds.token:
                            git_username = creds.username
                            git_token = creds.token
                            minted_by_provider[repo.provider] = (
                                git_username, git_token,
                            )
                    except Exception:  # noqa: BLE001 — best-effort mint
                        workflow.logger.warning(
                            "Cred mint failed for repo %s — anonymous clone",
                            repo.name,
                        )
                forge_specs.append(RepoCloneSpec(
                    name=repo.name,
                    kind="forge",
                    canonical_url=repo.canonical_url,
                    branch=inp.branch,
                    base_branch=base,
                    git_username=git_username,
                    git_token=git_token,
                    depth=inp.clone_depth,
                ))
            else:
                local_repos.append(repo)

        repo_state: dict[str, dict[str, str]] = {}
        stand_path = ""

        # M5.3: Council composes the stand intro once; the agent writes it
        # at the stand root (worker cwd auto-loads it). Deterministic pure
        # function — safe inside the workflow.
        intro_markdown = generate_project_intro(
            inp.project_display_name or inp.project_name, [
            RepoIntro(
                name=r.name,
                provider=r.provider or "local",
                description=r.description,
                default_branch=r.default_branch,
            )
            for r in inp.repos
        ],
        )

        if forge_specs:
            request_id = workflow.uuid4().hex
            rpc_request = RpcRequest(
                request_id=request_id,
                clone_repo=CloneRepoRequest(
                    task_id=inp.task_id,
                    branch=inp.branch,
                    project_name=inp.project_name,
                    repos=forge_specs,
                    intro_markdown=intro_markdown,
                ),
            )
            try:
                result: DispatchToAgentResult = await workflow.execute_activity(
                    dispatch_to_agent,
                    args=[inp.vm_id, rpc_request.to_json(),
                          _CLONE_AGENT_OP_TIMEOUT_SECONDS],
                    start_to_close_timeout=_CLONE_DISPATCH_TIMEOUT,
                    heartbeat_timeout=timedelta(seconds=30),
                    retry_policy=_DISPATCH_RETRY,
                )
            except Exception as exc:  # noqa: BLE001 — translate to abandoned
                return _CloneResponseView("", ""), "", f"dispatch failed: {human_reason(exc)}"
            if failure := result.failure():
                return _CloneResponseView("", ""), "", failure
            stand_path, repo_results = _decode_multi_clone_response(
                result.rpc_response_json,
            )
            for item in repo_results:
                if item.get("error"):
                    return (
                        _CloneResponseView("", ""), "",
                        f"repo {item.get('name')}: {item.get('error')}",
                    )
                name = str(item.get("name") or "")
                repo_state[name] = {
                    "base_commit": str(item.get("head_sha") or ""),
                    "base_branch": (
                        str(item.get("base_branch_used") or "")
                        or base_by_name.get(name, "")
                    ),
                }

        for repo in local_repos:
            base = base_by_name[repo.name]
            new_branch_mode = bool(base and base != inp.branch)
            bundle_ref = base if new_branch_mode else inp.branch
            request_id = workflow.uuid4().hex
            rpc_request = RpcRequest(
                request_id=request_id,
                fetch_local_bundle=FetchLocalBundleRequest(
                    task_id=inp.task_id,
                    branch=inp.branch,
                    project_name=inp.project_name,
                    base_branch=base if new_branch_mode else "",
                    repo_name=repo.name,
                    intro_markdown=intro_markdown,
                ),
            )
            try:
                result = await workflow.execute_activity(
                    dispatch_local_bundle,
                    args=[
                        inp.vm_id,
                        rpc_request.to_json(),
                        repo.local_path,
                        bundle_ref,
                        _STREAMING_DISPATCH_AGENT_TIMEOUT_SECONDS,
                    ],
                    start_to_close_timeout=_LOCAL_BUNDLE_DISPATCH_TIMEOUT,
                    heartbeat_timeout=timedelta(seconds=30),
                    retry_policy=_DISPATCH_RETRY,
                )
            except Exception as exc:  # noqa: BLE001
                return (
                    _CloneResponseView("", ""), "",
                    f"bundle dispatch failed for {repo.name}: {human_reason(exc)}",
                )
            if failure := result.failure(repo.name):
                return (
                    _CloneResponseView("", ""), "",
                    failure,
                )
            view = _decode_clone_response(result.rpc_response_json)
            if not view.stand_path or not view.head_sha:
                return (
                    _CloneResponseView("", ""), "",
                    f"empty bundle response for repo {repo.name}",
                )
            stand_path = stand_path or view.stand_path
            repo_state[repo.name] = {
                "base_commit": view.head_sha,
                "base_branch": base,
            }

        if not stand_path or not repo_state:
            return (
                _CloneResponseView("", ""), "",
                "multi-repo prepare produced no stand — no repos dispatched",
            )
        first_name = inp.repos[0].name
        first_head = repo_state.get(first_name, {}).get("base_commit", "")
        if not first_head:
            # First repo missing from the state map — should be unreachable
            # (every failure above returns early), but never persist an
            # empty legacy anchor silently.
            return (
                _CloneResponseView("", ""), "",
                f"first repo {first_name} produced no head sha",
            )
        return (
            _CloneResponseView(stand_path=stand_path, head_sha=first_head),
            json.dumps(repo_state, sort_keys=True),
            "",
        )

    async def _abandon_and_exit(
        self,
        task_id: str,
        transitions: list[str],
        error: str = "",
        *,
        base_commit: str = "",
        stand_path: str = "",
    ) -> TaskLifecycleOutput:
        """Persist ``status='abandoned'`` and return a terminal output.

        Persistence is best-effort: if state-service itself is down, we still
        return the output so the caller knows the workflow gave up — the
        DB row may stay at its previous status until the next reconciliation.
        Error propagation is logged but not re-raised.

        ``base_commit`` and ``stand_path`` are passed in so the terminal
        output preserves what was learned during clone, even when the
        ``UpdateTask`` response on the abandon path returns empty strings
        (the proto's empty-string-means-unchanged semantics: passing
        ``""`` for these fields keeps the DB row's existing values).
        """
        self._stop_driver()
        try:
            # Persist the diagnosis on the row so the UI can show
            # "abandoned: <reason>" instead of just the terminal pill.
            # Truncate to a reasonable cap (the column is TEXT, but we
            # don't need a 100KB stack trace inline) — full detail
            # remains in the workflow log for postmortem.
            persisted_error = (error or "")[:1000]
            update = await workflow.execute_activity(
                update_task_state,
                args=[task_id, "abandoned", "", "", persisted_error],
                start_to_close_timeout=_UPDATE_TIMEOUT,
                retry_policy=_UPDATE_RETRY,
            )
            transitions.append("abandoned")
            return TaskLifecycleOutput(
                task_id=task_id,
                final_status=update.status,
                abandoned=True,
                error=error,
                # Prefer the freshly-persisted values, fall back to the
                # workflow-known values for the early-abandon path where
                # the DB row may still have NULL columns.
                base_commit=update.base_commit or base_commit,
                stand_path=update.stand_path or stand_path,
                transitions=transitions,
            )
        except Exception as exc:  # noqa: BLE001 — best-effort cleanup
            workflow.logger.error(
                "TaskLifecycle: failed to persist abandoned state for "
                "task=%s: %s (original error: %s)",
                task_id, exc, error,
            )
            return TaskLifecycleOutput(
                task_id=task_id,
                final_status="abandoned",  # workflow's view; DB may differ
                abandoned=True,
                error=error or f"persistence failed: {human_reason(exc)}",
                base_commit=base_commit,
                stand_path=stand_path,
                transitions=transitions,
            )


def _is_task_not_found(exc: ActivityError) -> bool:
    """True iff an ``ActivityError`` wraps the TaskNotFound non-retryable.

    ``update_task_state`` raises
    ``ApplicationError(type=TASK_NOT_FOUND_ERROR_TYPE, non_retryable=True)``
    when state-service responds ``NOT_FOUND``.  Temporal wraps that in
    an ``ActivityError`` whose ``.cause`` is the ``ApplicationError``.
    This helper encapsulates the unwrap so the workflow's forward chain
    stays readable.
    """
    cause = exc.cause
    return (
        isinstance(cause, ApplicationError)
        and cause.type == TASK_NOT_FOUND_ERROR_TYPE
    )


def _decode_multi_clone_response(
    rpc_response_json: str,
) -> tuple[str, list[dict]]:
    """Pull ``stand_path`` + ``repo_results[]`` out of a CloneRepo envelope.

    Normalises betterproto's camelCase JSON field names to snake_case keys
    (``head_sha``, ``base_branch_used``) so the workflow logic reads one
    shape.
    """
    payload = json.loads(rpc_response_json)
    body = payload.get("cloneRepo") or payload.get("clone_repo") or {}
    results: list[dict] = []
    for raw in body.get("repoResults") or body.get("repo_results") or []:
        results.append({
            "name": raw.get("name", ""),
            "head_sha": raw.get("headSha") or raw.get("head_sha") or "",
            "base_branch_used": (
                raw.get("baseBranchUsed") or raw.get("base_branch_used") or ""
            ),
            "error": raw.get("error", ""),
        })
    stand_path = str(body.get("standPath") or body.get("stand_path") or "")
    return stand_path, results


def _decode_clone_response(rpc_response_json: str) -> _CloneResponseView:
    """Pull ``stand_path`` + ``head_sha`` out of an RpcResponse JSON envelope.

    The full ``RpcResponse.from_dict`` round-trip is heavyweight — we only
    need two scalar fields. Going via ``json.loads`` keeps the workflow's
    proto surface narrow and avoids importing ``CloneRepoResponse`` solely
    for its field names.

    ADR-033: same shape works for the ``FetchLocalBundle`` response — it
    carries the same ``stand_path + head_sha`` fields under the
    ``fetchLocalBundle`` oneof branch.  Probe both oneof keys so the
    workflow does not have to fork its parser based on dispatch path.
    """
    payload = json.loads(rpc_response_json)
    # Betterproto encodes the oneof branch under its proto field name with
    # snake_case → camelCase folding. CloneRepoResponse's parent oneof
    # ships as ``cloneRepo`` in the JSON envelope; FetchLocalBundleResponse
    # ships as ``fetchLocalBundle``.
    body = (
        payload.get("cloneRepo")
        or payload.get("clone_repo")
        or payload.get("fetchLocalBundle")
        or payload.get("fetch_local_bundle")
        or {}
    )
    return _CloneResponseView(
        stand_path=str(body.get("standPath") or body.get("stand_path") or ""),
        head_sha=str(body.get("headSha") or body.get("head_sha") or ""),
    )


@dataclass
class _CloneResponseView:
    stand_path: str
    head_sha: str


# Re-export for unit tests that need to instantiate ``RpcResponse`` directly.
# Keeps test scaffolding from importing proto stubs in the workflow module
# directly — they get a stable seam.
__all__ = [
    "TaskLifecycleInput",
    "TaskLifecycleOutput",
    "TaskLifecycleWorkflow",
    "RpcResponse",
]
