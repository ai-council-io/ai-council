"""Workspace task REST endpoints (T4.7.a, ADR-025).

Thin proxy surface for the Workspace UI:

* ``POST   /api/v1/tasks``          — create task + start lifecycle workflow.
* ``GET    /api/v1/tasks``          — list user's tasks (optional filters).
* ``GET    /api/v1/tasks/{id}``     — single task row (status polling).
* ``POST   /api/v1/tasks/{id}/abandon`` — signal abandon to the workflow.
* ``DELETE /api/v1/tasks/{id}``     — hard-delete the row in state-service
  (does NOT call ``council-agent.DeleteTask`` to remove the VM-side
  filesystem clone — that is a separate cleanup step the operator
  triggers explicitly when they want the dir gone).

Business logic lives in state-service (T4.2.a) and orchestrator
(T4.7.a's new ``StartTaskLifecycle`` / ``AbandonTask`` RPCs). This
file only converts REST ↔ gRPC shapes, plumbs the authenticated user
id, and chains the two service calls atomically per request.
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from pathlib import PurePosixPath
from typing import Any, NamedTuple

from ai_council_proto.ai_council.agent.v1 import (
    CopyAttachmentRequest as ProtoCopyAttachment,
)
from ai_council_proto.ai_council.agent.v1 import (
    DeleteTaskRequest as ProtoAgentDeleteTask,
)
from ai_council_proto.ai_council.agent.v1 import (
    RpcRequest as ProtoRpcRequest,
)
from ai_council_proto.ai_council.agent_gateway.v1 import (
    DispatchToAgentRequest as ProtoDispatchToAgent,
)
from ai_council_proto.ai_council.graph.v1 import (
    DeleteProjectDataRequest as ProtoDeleteProjectData,
)
from ai_council_proto.ai_council.graph.v1 import (
    DiscardTaskKnowledgeRequest as ProtoDiscardTaskKnowledge,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    AbandonTaskRequest as ProtoAbandonTask,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    AnswerQuestionRequest as ProtoAnswerQuestion,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    DeliveryOutcome as ProtoDeliveryOutcome,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    GetTaskAnalysisStatusRequest as ProtoGetTaskAnalysisStatus,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    StartDevServerRequest as ProtoStartDevServer,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    StartTaskAnalysisRequest as ProtoStartTaskAnalysis,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    StartTaskLifecycleRequest as ProtoStartLifecycle,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    StopDevServerRequest as ProtoStopDevServer,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    SuggestBranchNameRequest as ProtoSuggestBranchName,
)
from ai_council_proto.ai_council.rag.v1 import (
    CommitForTaskRequest as ProtoCommitForTask,
)
from ai_council_proto.ai_council.rag.v1 import (
    CreateMrForTaskRequest as ProtoCreateMrForTask,
)
from ai_council_proto.ai_council.rag.v1 import (
    PushForTaskRequest as ProtoPushForTask,
)
from ai_council_proto.ai_council.rag.v1 import (
    RunPreCommitCheckForTaskRequest as ProtoRunPreCommitCheck,
)
from ai_council_proto.ai_council.rag.v1 import (
    SuggestCommitMessageForTaskRequest as ProtoSuggestCommit,
)
from ai_council_proto.ai_council.state.v1 import (
    AppendChatMessageRequest as ProtoAppendChatMessage,
)
from ai_council_proto.ai_council.state.v1 import (
    ChatMessage as ProtoChatMessage,
)
from ai_council_proto.ai_council.state.v1 import (
    CreateTaskRequest as ProtoCreateTask,
)
from ai_council_proto.ai_council.state.v1 import (
    DeleteTaskRequest as ProtoDeleteTask,
)
from ai_council_proto.ai_council.state.v1 import (
    FindChatRowsByQuestionRequest,
    GetTaskTokenSummaryRequest,
    GetTurnChatRowsRequest,
    SetTaskWorkingNoteRequest,
    TaskWorkingNoteRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    GetDevServerRequest as ProtoGetDevServer,
)
from ai_council_proto.ai_council.state.v1 import (
    GetProjectRequest as ProtoGetProject,
)
from ai_council_proto.ai_council.state.v1 import (
    GetTaskRequest as ProtoGetTask,
)
from ai_council_proto.ai_council.state.v1 import (
    ListChatMessagesRequest as ProtoListChatMessages,
)
from ai_council_proto.ai_council.state.v1 import (
    ListProjectDeploymentSecretsRequest as ProtoListDeploymentSecretsForCommit,
)
from ai_council_proto.ai_council.state.v1 import (
    ListTasksRequest as ProtoListTasks,
)
from ai_council_proto.ai_council.state.v1 import (
    Repository as ProtoRepository,
)
from ai_council_proto.ai_council.state.v1 import (
    Task as ProtoTask,
)
from ai_council_proto.ai_council.state.v1 import (
    UpdateTaskRequest as ProtoUpdateTask,
)
from ai_council_proto.ai_council.task_workspace.v1 import (
    EnrichTaskDiffRequest as ProtoEnrichTaskDiff,
)
from ai_council_proto.ai_council.task_workspace.v1 import (
    GetTaskAnalysisReportRequest as ProtoGetTaskAnalysisReport,
)
from ai_council_proto.ai_council.task_workspace.v1 import (
    GetTaskDiffRequest as ProtoGetTaskDiff,
)
from ai_council_shared.agent_budgets import (
    COMMIT_BUDGET_SECONDS,
    PRECOMMIT_CHECK_BUDGET_SECONDS,
    PUSH_BUDGET_SECONDS,
    SUGGEST_BRANCH_NAME_BUDGET_SECONDS,
    SUGGEST_COMMIT_MESSAGE_BUDGET_SECONDS,
)
from ai_council_shared.grpc_client import deadline_for_budget
from ai_council_shared.overlays import task_overlay_id
from fastapi import APIRouter, File, Header, HTTPException, Query, Request, UploadFile, status
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from api_gateway.config import settings
from api_gateway.dependencies import (
    authorize_project_permission,
    enforce_project_permission,
    is_project_visible,
    list_tenant_scope,
)
from api_gateway.grpc_clients import GRPCClientPool
from api_gateway.grpc_errors import AGENT_AWAY_IS_503, grpc_error_to_http_text
from api_gateway.schemas.tasks import (
    AbandonTaskResponse,
    AnswerQuestionRequest,
    AnswerQuestionResponse,
    ApplicableConventionSchema,
    AttachmentUploadResponse,
    ChatMessageOut,
    ChatMessagesResponse,
    CommitTaskRequest,
    CommitTaskResponse,
    CreateMRTaskRequest,
    CreateMRTaskResponse,
    CreateTaskRequest,
    CreateTaskResponse,
    DevServerEntrypoint,
    DevServerResponse,
    DiffEnrichmentDegradedSchema,
    DiffFileSchema,
    FileFqnBindingSchema,
    ImpactSummarySchema,
    ListTasksResponse,
    PreCommitCheckRequest,
    PreCommitCheckResponse,
    PushPolicyViolationDetail,
    PushTaskRequest,
    PushTaskResponse,
    RenameTaskRequest,
    SetTaskNoteRequest,
    SmellDeltaSchema,
    StartDevServerRequest,
    StartDevServerResponse,
    StartTaskAnalysisResponse,
    StopDevServerResponse,
    SubmitMessageRequest,
    SubmitMessageResponse,
    SuggestBranchNameRequest,
    SuggestBranchNameResponse,
    SuggestCommitMessageRequest,
    SuggestCommitMessageResponse,
    TaskAnalysisDeltaResponse,
    TaskAnalysisReportResponse,
    TaskCommitSchema,
    TaskDiffEnrichmentResponse,
    TaskDiffResponse,
    TaskResponse,
    TaskSmellResponse,
    TaskTokenSummaryResponse,
)
from api_gateway.task_submit import BudgetExceededError, submit_task_prompt, token_caps_of
from api_gateway.vm_access import require_vm

logger = logging.getLogger(__name__)

# Strong refs for fire-and-forget transcript writes — without these the
# tasks can be garbage-collected mid-flight (asyncio holds only weak refs).
_BACKGROUND_PERSISTS: set[asyncio.Task[object]] = set()

# Rows that mean a turn has ended (ADR-043 I3: the terminal row is the oracle).
_TURN_TERMINAL_KINDS = frozenset({"turn_complete", "error"})

# The one terminal that is NOT evidence the turn ended. ``dispatch_lost`` is
# written by the orchestrator when it gives up re-dispatching, and its entire
# meaning — stated in its own user-facing text — is "contact was lost and we
# CANNOT tell whether the turn ran". Reading it as proof of an ended turn
# inverts that: the agent is most likely still parked on the very question
# whose card this row would seal, and sealing it removes the only control that
# unblocks them (observed 2026-08-18 on tasks 836b87d2 / b3e3e78c, where a
# 120 s transport deadline exhausted the dispatch retries while both agents sat
# waiting for a human answer).
#
# Letting the answer through is safe on both branches. If the turn IS alive the
# signal reaches the parked runner and the turn finishes — state-service's
# supersede rule then replaces this row with the real ``turn_complete`` and
# moves it to the tail, so history ends up telling the truth. If the turn is
# genuinely gone, the answer is dropped one hop away exactly as it would have
# been before, and the user is no worse off than with a dead card.
_INCONCLUSIVE_TERMINAL_CODE = "dispatch_lost"


router = APIRouter(prefix="/api/v1/tasks", tags=["tasks"])


def _require_user(request: Request) -> str:
    """Fetch ``request.state.user_id`` or raise 401.

    AuthMiddleware stamps ``user_id`` on every authenticated request.
    """
    user_id = getattr(request.state, "user_id", None)
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user required",
        )
    return user_id


def _proto_task_to_dict(task: Any) -> dict[str, Any]:  # noqa: ANN401 — betterproto dataclass
    """Shape the betterproto ``Task`` for the pydantic ``TaskResponse``.

    ``backend_config_json`` decodes to a dict at the boundary so the
    UI doesn't have to re-parse. Malformed JSON (corrupt row) renders
    as an empty dict + warning log rather than 500.
    """
    try:
        backend_config = (
            json.loads(task.backend_config_json) if task.backend_config_json else {}
        )
    except (json.JSONDecodeError, TypeError):
        logger.warning(
            "Malformed backend_config_json for task %s — rendering empty",
            task.id,
        )
        backend_config = {}
    raw_repo_state = getattr(task, "repo_state_json", "")
    try:
        repo_state = json.loads(raw_repo_state) if raw_repo_state else None
    except (json.JSONDecodeError, TypeError):
        logger.warning(
            "Malformed repo_state_json for task %s — rendering null", task.id,
        )
        repo_state = None
    return {
        "id": task.id,
        "user_id": task.user_id,
        "project_id": task.project_id,
        "vm_id": task.vm_id or "",
        "branch": task.branch,
        "base_commit": task.base_commit or "",
        "stand_path": task.stand_path or "",
        "status": task.status,
        "backend_config": backend_config,
        # ADR-046 (M6.4): per-repo working state of a multi-repo task —
        # {repo_name: {base_commit, base_branch, mr_provider_id?, ...}}.
        # None for legacy single-repo tasks.
        "repo_state": repo_state,
        "created_at": task.created_at,
        "updated_at": task.updated_at,
        # Empty wire string promotes to None so the UI gets a clean
        # `null` for unnamed tasks rather than an ambiguous "" that
        # would coerce to a falsy display value.
        "name": task.name or None,
        # Workflow-captured failure reason. Empty wire string → None so
        # the UI's `if (task.error_message)` branch fires only when the
        # workflow actually had something to say.
        "error_message": task.error_message or None,
        # MR tracking (T1.9.a + T8.4 + T8.5). Empty strings / 0 wire
        # straight through — the UI uses ``mr_provider_id`` truthiness
        # as the "render MR badge?" gate, so leaving "" here yields a
        # clean "no MR" state.
        "mr_provider_id": task.mr_provider_id or "",
        "mr_state": task.mr_state or "",
        "mr_web_url": task.mr_web_url or "",
        "mr_target_branch": task.mr_target_branch or "",
        "mr_last_polled_at": task.mr_last_polled_at or 0,
    }


def _translate_grpc_error(exc: GRPCError) -> HTTPException:
    """The gateway's one table, with the server's sentence as the detail (ADR-122).

    Two statuses carry contracts on this router, and the table already answers both with
    409: ``ALREADY_EXISTS`` for the Create-MR idempotency short-circuit (T8.5.followup-b —
    the detail names the existing MR so the UI renders "MR already exists — view !42"),
    and ``FAILED_PRECONDITION`` for the dev-server cross-op races (T10.4.followup-e —
    "wait for the current operation"). This used to be a private table of its own, which
    sent every status it did not name — PERMISSION_DENIED among them — to 500.
    """
    return grpc_error_to_http_text(exc)


# ---------------------------------------------------------------------------
# Task-ownership gate (T10.4.followup-d)
# ---------------------------------------------------------------------------


async def _require_task_ownership(
    request: Request, task_id: str, *, op_label: str,
) -> tuple[str, Any]:  # noqa: ANN401 — second slot is betterproto Task dataclass
    """Verify the caller owns ``task_id`` and return ``(user_id, task)``.

    Single source of truth for "may this caller act on this task?"
    across every owner-gated endpoint in this router.  Replaces the
    pre-followup-d scatter of inline ``if task.user_id != user_id``
    checks (some returning 403, some 404, some missing entirely).

    Failure semantics (uniformly **404 Task not found**):
      * task row absent in state-service (NOT_FOUND from GetTask)
      * task row present but owned by a different user

    Both surface as 404 so the URL space looks identical to a
    non-owner caller — they can't probe for task existence by
    diffing 403-vs-404 responses.  Security-best-practice non-
    disclosure; matches the pattern called out in T10.4.followup-d.

    Returns:
        (user_id, task_proto) — caller uses the loaded task for any
        downstream logic (avoids a second state.GetTask round-trip).

    Raises:
        HTTPException 401 — unauthenticated.
        HTTPException 404 — task missing OR not owned by caller.
        HTTPException 503 — state-service transport blip.
        HTTPException 500 — anything else.
    """
    user_id = _require_user(request)
    grpc_pool = request.app.state.grpc_pool
    try:
        task_resp = await grpc_pool.state.get_task(
            ProtoGetTask(task_id=task_id),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            # Don't leak "this task id exists but is owned by
            # someone else" via a distinct status code.
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Task not found",
            ) from exc
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception(
            "Failed to fetch task %s for ownership check (%s)",
            task_id, op_label,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    task = task_resp.task
    if task.user_id != user_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Task not found",
        )
    return user_id, task


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.post(
    "",
    response_model=CreateTaskResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_task(
    request: Request, body: CreateTaskRequest,
) -> dict[str, Any]:
    """Create a task row + start ``TaskLifecycleWorkflow``.

    Two-step flow that's atomic from the user's POV:

    1. Resolve the project's ``canonical_url`` (workflow needs it for
       CloneRepo) by calling ``state-service.GetProject``. 404 if the
       project doesn't exist or doesn't belong to the user.
    2. ``state-service.CreateTask`` — synchronous; surfaces field
       validation errors directly.
    3. ``orchestrator.StartTaskLifecycle`` — fire-and-forget; the
       workflow drives ``created → analyzing → ...`` from there.

    If step 3 fails after step 2 succeeded, the row is left at
    ``status='created'``. A future janitor sweep can mop these up;
    surfacing the 500 lets the user retry without leaving Council in
    a confusing state.
    """
    user_id = _require_user(request)
    grpc_pool = request.app.state.grpc_pool

    # --- Step 1: resolve canonical_url from the project row.
    try:
        project_resp = await grpc_pool.state.get_project(
            ProtoGetProject(id=body.project_id),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception("Failed to resolve project %s", body.project_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    project = project_resp.project
    # ADR-045: you can only start a task on a project you can see. This keeps
    # task creation consistent with the visibility gate and guarantees the task
    # owner (whose vm_agent runs the workspace) can resolve the project via MCP —
    # otherwise the on-VM agent would 404 on its own task's project. Existence-
    # hiding 404 (never disclose a project outside the caller's reach).
    if not project.id or not await is_project_visible(request, project):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {body.project_id} not found",
        )
    # Seeing the project is not enough to set an agent loose on its code (ADR-120): a
    # caller who can see it but lacks `code:edit` is told which grant is missing — on the
    # row already read, so creating a task still fetches its project once.
    await authorize_project_permission(
        request, project, feature="code", action="edit", denial_detail=_CODE_EDIT_DENIED,
    )
    # And the VM the agent will run on must be one the caller may put to work — the rule the
    # VM page uses (ADR-120). Before, any vm_id was written into the row and dispatched to:
    # someone else's machine and vendor subscription, another company's included.
    await require_vm(request, body.vm_id, to="run", refusal=_VM_USE_DENIED)
    canonical_url = project.canonical_url
    if not canonical_url:
        # Legacy ``provider='local'`` rows missing canonical_url shouldn't
        # exist after migration 008, but guard explicitly so the failure
        # surfaces clearly rather than as a CloneRepo ssh-rejection deep
        # inside the workflow.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Project {body.project_id} has no canonical_url; cannot start task",
        )

    # --- Step 2: create the task row.
    try:
        create_resp = await grpc_pool.state.create_task(
            ProtoCreateTask(
                user_id=user_id,
                project_id=body.project_id,
                vm_id=body.vm_id,
                branch=body.branch,
                backend_config_json=json.dumps(body.backend_config),
                # Optional name from the New Task dialog — the wire
                # convention for state-service is empty string = NULL
                # in the DB column, so promote None to "" here.
                name=(body.name or "").strip(),
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception("Failed to create task")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    task = create_resp.task

    # --- Step 3: start the lifecycle workflow.
    try:
        start_resp = await grpc_pool.orchestrator.start_task_lifecycle(
            ProtoStartLifecycle(
                task_id=task.id,
                vm_id=body.vm_id,
                canonical_url=canonical_url,
                branch=body.branch,
                git_username=body.git_username,
                git_token=body.git_token,
                # T4.3: identity for the workflow's forge-credential mint.
                # The workflow prefers a fresh short-lived token over the
                # caller-supplied fallback when these are populated.
                user_id=user_id,
                provider=project.provider,
                provider_repo_id=project.provider_project_id,
                # ADR-033: ``provider=local`` workspace tasks need the
                # on-host project name + path so the workflow can run
                # discover_local_origin / dispatch_local_bundle against
                # the mounted working tree.  Source ``project_name`` from
                # the on-disk basename rather than ``Project.name`` —
                # the activity uses it as ``<projects_dir>/<project_name>``
                # so directory-name-truth must be authoritative; the
                # display name in ``Project.name`` may diverge in the
                # future.  ``project.path`` is empty for forge-backed
                # projects, falling back to ``project.name`` keeps the
                # field non-empty for legacy callers without changing
                # forge behaviour (the workflow only consumes these
                # fields when ``provider=local``).
                project_name=(
                    PurePosixPath(project.path).name
                    if project.path
                    else project.name
                ),
                repository_url=project.path,
                # gitflow new-branch flow (workspace "create new branch").
                # The dialog sends an explicit ``base_branch`` (the existing
                # branch to start from) alongside the new ``branch`` name;
                # the workflow then tells the agent to clone ``base_branch``
                # and ``git checkout -b <branch>`` off it. Empty (or equal
                # to ``branch``) → legacy single-clone of an existing branch.
                # Forwarded verbatim — the gateway no longer guesses the base
                # from the project default, so checking out an existing
                # non-default branch (base_branch empty) now works too.
                base_branch=(
                    body.base_branch
                    if body.base_branch and body.base_branch != body.branch
                    else ""
                ),
                # Owning project id — lets the workflow's local-provider Path A
                # persist the discovered forge identity back to the row so
                # push/MR is unblocked on subsequent tasks (Tier 1).
                project_id=project.id,
            ),
        )
    except GRPCError as exc:
        # Row exists at ``status='created'`` but the workflow didn't
        # start. Surface the failure; the user can retry (POST is
        # non-idempotent here, but the user picks a new branch/VM and
        # tries again — the orphan row is harmless).
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception(
            "Failed to start TaskLifecycleWorkflow for task %s", task.id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    return {
        "task": _proto_task_to_dict(task),
        "workflow_id": start_resp.workflow_id,
    }


@router.get("", response_model=ListTasksResponse)
async def list_tasks(
    request: Request,
    project_id: str | None = Query(
        default=None,
        description=(
            "Narrow to a single project. When unset the list spans "
            "every project the calling user owns tasks in."
        ),
    ),
    status_filter: list[str] = Query(  # noqa: B008 — FastAPI dep injection idiom
        default_factory=list,
        alias="status",
        description=(
            "Repeated filter — task.status IN (...). Empty/absent = any."
        ),
    ),
) -> dict[str, Any]:
    """List the calling user's tasks in the active company, newest first."""
    user_id = _require_user(request)
    # ADR-041 / ADR-065: a collection endpoint takes no ``project_id`` in its
    # path, so ``require_project_permission`` never sees it and the tenant lens
    # has to be stated here. ``None`` means the caller has no active company:
    # answer empty WITHOUT calling, the same fail-closed shape as
    # ``routes/projects.py`` — never "no lens = every tenant".
    #
    # Owning a task is not the same question as which company is on screen: the
    # owner is a member of several, so filtering by them alone put Default
    # Company's tasks on Demo's Workspace hub, with the project names unresolvable
    # (the hub reads them from the company-scoped ``GET /projects``) and printed
    # as raw UUIDs.
    scope = list_tenant_scope(request)
    if scope is None:
        return {"tasks": []}
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.list_tasks(
            ProtoListTasks(
                user_id=user_id,
                project_id=project_id or "",
                status_filter=status_filter,
                scope=scope,
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception("Failed to list tasks")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    return {"tasks": [_proto_task_to_dict(t) for t in resp.tasks]}


@router.get("/{task_id}", response_model=TaskResponse)
async def get_task(request: Request, task_id: str) -> dict[str, Any]:
    """Fetch a single task by id.

    Owner-gated via ``_require_task_ownership`` (T10.4.followup-d):
    non-owners see 404 regardless of whether the row exists, so the
    URL space looks empty to a cross-user probe.
    """
    _, task = await _require_task_ownership(
        request, task_id, op_label="get-task",
    )
    return _proto_task_to_dict(task)


@router.get("/{task_id}/note")
async def get_task_note(request: Request, task_id: str) -> dict[str, Any]:
    """The task's working note — "where am I, mid-task" (AM-12.1).

    Owner-gated like every other task sub-route: the note is the agent's own scratch area for
    this task, and a cross-user probe must not be able to read it.
    """
    await _require_task_ownership(request, task_id, op_label="get-task-note")
    resp = await request.app.state.grpc_pool.state.get_task_working_note(
        TaskWorkingNoteRequest(task_id=task_id),
    )
    if not resp.found:
        raise HTTPException(status_code=404, detail="Task not found")
    return {"note": resp.note, "updated_at": resp.updated_at}


@router.get("/{task_id}/token-summary", response_model=TaskTokenSummaryResponse)
async def get_task_token_summary(request: Request, task_id: str) -> dict[str, Any]:
    """What the task's turns spent, by kind of token, beside the caps its budget gate reads.

    Owner-gated like every task sub-route. A stored ``token_caps`` the gate cannot read comes back as no
    caps, the way the gate itself lets the turn go (``task_submit.check_budget``).
    """
    _, task = await _require_task_ownership(request, task_id, op_label="get-task-token-summary")
    summary = await request.app.state.grpc_pool.state.get_task_token_summary(
        GetTaskTokenSummaryRequest(task_id=task_id),
    )
    try:
        caps = token_caps_of(task.backend_config_json)
    except ValueError:
        logger.warning("task %s carries token_caps the gate cannot read", task_id, exc_info=True)
        caps = {}
    figures = {name: getattr(summary, name) for name in TaskTokenSummaryResponse.model_fields if name != "token_caps"}
    return {**figures, "token_caps": caps}


@router.put("/{task_id}/note")
async def set_task_note(
    request: Request, task_id: str, body: SetTaskNoteRequest,
) -> dict[str, Any]:
    """Replace the task's working note (AM-12.1).

    A full replace, because "freely editable" means the agent restructures the note rather than
    appending forever. state-service refuses anything over the cap with both numbers, and that
    INVALID_ARGUMENT surfaces as a 400 rather than being flattened into a 500.
    """
    await _require_task_ownership(request, task_id, op_label="set-task-note")
    try:
        resp = await request.app.state.grpc_pool.state.set_task_working_note(
            SetTaskWorkingNoteRequest(task_id=task_id, note=body.note),
        )
    except GRPCError as exc:
        # The project's own translator, so an over-cap note surfaces as 400 with
        # state-service's message rather than falling through to a 500 (see the
        # "caller-fault gRPC status never falls through to 500" convention).
        raise _translate_grpc_error(exc) from exc
    if not resp.found:
        raise HTTPException(status_code=404, detail="Task not found")
    return {"note": resp.note, "updated_at": resp.updated_at}


@router.patch("/{task_id}/name", response_model=TaskResponse)
async def rename_task(
    request: Request, task_id: str, body: RenameTaskRequest,
) -> dict[str, Any]:
    """Rename a task — set / replace the user-editable ``name`` column.

    Body validates 1..200 chars on the gateway side; state-service trims
    + caps defensively as a second line of defence.  Owner-gated via
    ``_require_task_ownership`` (T10.4.followup-d): non-owners see 404
    so they can't probe for task existence by renaming.
    """
    await _require_task_ownership(
        request, task_id, op_label="rename-task",
    )
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.update_task(
            ProtoUpdateTask(task_id=task_id, name=body.name.strip()),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception("Failed to rename task %s", task_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    return _proto_task_to_dict(resp.task)


@router.post(
    "/{task_id}/abandon",
    response_model=AbandonTaskResponse,
)
async def abandon_task(request: Request, task_id: str) -> dict[str, Any]:
    """Send the abandon signal to the running ``TaskLifecycleWorkflow``.

    Owner-gated via ``_require_task_ownership`` (T10.4.followup-d):
    abandoning someone else's task would be a mutation visible across
    user boundaries, so 404 for non-owners.
    """
    await _require_task_ownership(
        request, task_id, op_label="abandon-task",
    )
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.orchestrator.abandon_task(
            ProtoAbandonTask(task_id=task_id),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception("Failed to abandon task %s", task_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    return {"workflow_id": resp.workflow_id}


# ---------------------------------------------------------------------------
# Workspace chat — non-WS REST surface (P6.5, T6.10.f)
# ---------------------------------------------------------------------------
#
# The primary path for workspace chat is the WebSocket
# ``/api/v1/ws/tasks/{id}`` (see ``routes/task_ws.py``).  The two REST
# endpoints below cover non-WS clients (smoke tests, CLI tooling) and
# attachment upload — file upload doesn't fit cleanly into a WS frame.


@router.post(
    "/{task_id}/answer-question",
    response_model=AnswerQuestionResponse,
)
async def answer_question(
    request: Request, task_id: str, body: AnswerQuestionRequest,
) -> dict[str, Any]:
    """Answer a question the agent is waiting on, without a live WebSocket.

    A question card appears exactly when the agent is BLOCKED and needs a human
    — sign-in expired, a permission decision, a plan to approve. Requiring an
    open socket *and* an in-memory ``prompt_request_id`` to answer made the one
    action that unblocks the agent depend on the browser's session surviving
    intact. It frequently does not, and the failure was silent: the card stayed
    interactive, the click did nothing, and the agent timed out waiting
    (measured 2026-07-29 on a sign-in card).

    So the answer is addressed to the QUESTION, which is durable. The owning
    turn is resolved here from the persisted ``question_raised`` row; the caller
    sends only ``question_id`` + ``answer``.

    404 for a question this task never raised (also how a foreign task is
    hidden); 409 when the turn is no longer awaiting it, so the user is told
    rather than left watching a dead control.
    """
    user_id, _task = await _require_task_ownership(
        request, task_id, op_label="answer-question",
    )
    grpc_pool = request.app.state.grpc_pool

    question_turn = await _resolve_question_turn(
        grpc_pool, task_id=task_id, user_id=user_id, question_id=body.question_id,
    )
    prompt_request_id = question_turn.prompt_request_id
    turn_finished = question_turn.finished
    if prompt_request_id is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No such question on this task",
        )
    if turn_finished:
        # ADR-043 I3 — "is the turn done?" is answered by the persisted terminal
        # row, never by live socket state. Refusing HERE is what makes a stale
        # card honest: the orchestrator would happily accept the signal (its
        # ``delivered`` only means the workflow received it) and the agent would
        # drop it as a "late reply" one hop away, where nobody sees it.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "This question is no longer awaiting an answer — its turn has "
                "ended. Re-send your message to start a new one."
            ),
        )

    try:
        resp = await grpc_pool.orchestrator.answer_question(
            ProtoAnswerQuestion(
                task_id=task_id,
                prompt_request_id=prompt_request_id,
                question_id=body.question_id,
                answer=body.answer,
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception("answer_question failed for task %s", task_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    # betterproto's pydantic dataclass COERCES an enum field to a plain int on
    # construction and restores the enum only on wire decode, so ``is`` holds
    # for a decoded message and silently fails for a constructed one — which
    # would send every answer down the last branch. Compare with ``==``.
    if resp.outcome == ProtoDeliveryOutcome.DELIVERED:
        _persist_question_answer(
            grpc_pool,
            task_id=task_id,
            user_id=user_id,
            prompt_request_id=prompt_request_id,
            question_id=body.question_id,
            answer=body.answer,
        )
        return {"delivered": True}

    if resp.outcome == ProtoDeliveryOutcome.NO_LISTENER:
        # PROVEN that nobody was waiting: the agent looked and found no runner
        # for this turn. The answer is still the person's intent to continue,
        # so it becomes a turn of its own instead of being dropped — the same
        # "never lose the human's words" rule ``_interject`` follows in the
        # orchestrator when a turn ends under it.
        #
        # Only on this outcome. On UNREACHABLE the runner may be alive and
        # parked on this very question, and a fresh turn would put a second
        # worker into the same stand.
        if not question_turn.resumable:
            # A sign-in code is the one answer that must never become a chat
            # message: it would persist a live credential in the transcript and
            # reach the agent as prose. The window is simply over.
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "That sign-in window has closed — the turn waiting for the "
                    "code has ended. Send a message to start a new turn; the "
                    "agent will ask for the code again if it still needs it."
                ),
            )
        return await _resume_with_answer(
            grpc_pool,
            task_id=task_id,
            user_id=user_id,
            prompt_request_id=prompt_request_id,
            question_id=body.question_id,
            answer=body.answer,
        )

    if resp.outcome == ProtoDeliveryOutcome.TASK_GONE:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "This question is no longer awaiting an answer — the turn "
                "ended. Re-send your message to start a new one."
            ),
        )

    # UNREACHABLE (and any outcome a newer orchestrator might add): Council
    # could not find out. The card stays answerable and no history row is
    # written, because claiming either way here is exactly the lie this path
    # was built to stop telling.
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=(
            "Council could not reach the workspace agent, so it cannot tell "
            "whether your answer arrived. Nothing was recorded — try again in "
            f"a moment. Cause: {resp.detail or 'the agent did not respond'}"
        ),
    )


def resumed_turn_prompt(answer: str) -> str:
    """The message a re-sent answer runs as, when its turn is already gone.

    Kept pure and out of the route so the wording — which the agent reads as
    its prompt AND the person reads as their own chat row — is unit-testable,
    same reason ``turn_dispatch_failure_message`` lives apart in the workflow.

    It names the situation because the agent otherwise receives an answer to a
    question it has no memory of asking: the session that asked it is gone, so
    the words have to carry their own context.
    """
    return (
        "Answering the question you asked earlier — the turn that asked it had "
        "already ended, so this is a new one:\n\n"
        f"{answer}"
    )


async def _resume_with_answer(
    grpc_pool: GRPCClientPool,
    *,
    task_id: str,
    user_id: str,
    prompt_request_id: str,
    question_id: str,
    answer: str,
) -> dict[str, Any]:
    """Turn an answer nobody was waiting for into a fresh turn.

    Goes through ``submit_task_prompt`` — the same choke point (and the same
    budget gate) an ordinary composed message uses — so the turn this produces
    is indistinguishable from one the person typed themselves.
    """
    try:
        new_prompt_request_id = await submit_task_prompt(
            grpc_pool, task_id, resumed_turn_prompt(answer), [],
        )
    except BudgetExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error": "budget_exceeded", "message": str(exc)},
        ) from exc
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception(
            "answer-question: could not start the resuming turn for task %s",
            task_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    # The card is answered — and says which turn carried it, so the transcript
    # does not read as an answer that went nowhere.
    _persist_question_answer(
        grpc_pool,
        task_id=task_id,
        user_id=user_id,
        prompt_request_id=prompt_request_id,
        question_id=question_id,
        answer=answer,
        resumed_prompt_request_id=new_prompt_request_id,
    )
    return {
        "delivered": False,
        "resumed": True,
        "prompt_request_id": new_prompt_request_id,
    }


class _QuestionTurn(NamedTuple):
    """Everything the answer route needs to know about a persisted question."""

    prompt_request_id: str | None
    finished: bool
    #: False when the answer is a secret the transcript must never hold — see
    #: :func:`_answer_is_a_credential`.
    resumable: bool


def _answer_is_a_credential(question_body: str) -> bool:
    """True when answering this card means typing a secret.

    The sign-in card (``kind="reauth"``) is answered with a one-time OAuth
    code. If its runner is gone, the answer must NOT be re-sent as an ordinary
    message: that would write a live credential into the task transcript and
    hand it to the agent as prose. It is also pointless — a code is only
    meaningful to the token exchange the dead runner was holding open.
    """
    try:
        payload = json.loads(question_body or "{}")
    except ValueError:
        return False
    return isinstance(payload, dict) and payload.get("kind") == "reauth"


async def _resolve_question_turn(
    grpc_pool: GRPCClientPool,
    *,
    task_id: str,
    user_id: str,
    question_id: str,
) -> _QuestionTurn:
    """What is known about the turn that raised ``question_id``.

    Reads the task's persisted chat rows — the same durable record the chat panel
    renders — and takes the NEWEST match: re-sending a prompt raises a fresh card
    with the same shape, and the live turn is always the last one.

    ``turn_finished`` follows ADR-043 I3: a terminal row (``turn_complete`` /
    ``error``) persisted for that same turn AFTER the question means nobody is
    waiting for the answer any more. Deriving it from history rather than from a
    live socket is the whole point of the invariant — and it is the only place
    that can tell an awaited question from an abandoned one, because the
    orchestrator's ``delivered`` flag reports signal receipt, not readership.

    The single exception is ``error{code:"dispatch_lost"}`` — see
    :data:`_INCONCLUSIVE_TERMINAL_CODE`. It is a terminal row for the UI's
    completion oracle (a turn must end exactly once) but it is not EVIDENCE,
    and this function is the one place that needs the difference.

    ``prompt_request_id`` is ``None`` when this task never raised that question.

    Two TARGETED reads, not a window. This used to fetch the last 2000 rows
    and search them, which is a search only while a task stays short: past
    that the card silently stops being found and a person's answer goes
    nowhere with a 200 in front of it. Asking the database for the rows
    carrying this ``question_id``, and then for that turn's rows, is the same
    logic over an answer that does not depend on how much was said afterwards.
    """
    try:
        raised = await grpc_pool.state.find_chat_rows_by_question(
            FindChatRowsByQuestionRequest(
                task_id=task_id, user_id=user_id, question_id=question_id,
            ),
        )
    except Exception:
        logger.exception("answer-question: could not read chat history for %s", task_id)
        return _QuestionTurn(None, False, False)
    # Newest match wins: re-sending a prompt raises a fresh card with the same
    # shape, and the live turn is always the last one.
    cards = [m for m in raised.messages if m.kind == "question_raised"]
    if not cards:
        return _QuestionTurn(None, False, True)
    card = cards[-1]
    found = card.prompt_request_id
    resumable = not _answer_is_a_credential(card.content)
    if not found:
        return _QuestionTurn(None, False, resumable)

    try:
        turn = await grpc_pool.state.get_turn_chat_rows(
            GetTurnChatRowsRequest(
                task_id=task_id, user_id=user_id, prompt_request_id=found,
            ),
        )
    except Exception:
        logger.exception("answer-question: could not read turn %s", found)
        return _QuestionTurn(found, False, resumable)
    finished = False
    for msg in turn.messages:  # chronological ascending
        # AFTER the card, per ADR-043 I3 — a terminal that precedes the card
        # belongs to an earlier stretch of the same turn and says nothing
        # about whether anyone is still waiting on THIS question.
        if msg.seq <= card.seq or msg.kind not in _TURN_TERMINAL_KINDS:
            continue
        finished = _chat_payload(msg.payload_json).get(
            "code",
        ) != _INCONCLUSIVE_TERMINAL_CODE
    return _QuestionTurn(found, finished, resumable)


def _chat_payload(payload_json: str) -> dict[str, Any]:
    """A chat row's payload as a dict; ``{}`` when absent or malformed.

    A row whose payload will not parse is a row that can answer no question
    about the turn — treating it as empty makes every caller's ``.get`` fall
    through to its default instead of needing a try/except of its own.
    """
    try:
        payload = json.loads(payload_json or "{}")
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _persist_question_answer(
    grpc_pool: GRPCClientPool,
    *,
    task_id: str,
    user_id: str,
    prompt_request_id: str,
    question_id: str,
    answer: str,
    resumed_prompt_request_id: str = "",
) -> None:
    """Mirror the WebSocket path's transcript row. Best-effort: the answer has
    already been delivered, so a history hiccup must not fail the request.

    ``resumed_prompt_request_id`` marks the row as an answer whose own turn was
    already gone, naming the turn Council started to carry it. The UI reads it
    to say so on the card — without it the transcript shows an answered card
    followed by an unexplained new turn.
    """
    payload: dict[str, Any] = {"question_id": question_id}
    if resumed_prompt_request_id:
        payload["resumed_as_new_turn"] = True
        payload["resumed_prompt_request_id"] = resumed_prompt_request_id
    msg = ProtoChatMessage(
        task_id=task_id,
        user_id=user_id,
        prompt_request_id=prompt_request_id,
        role="user",
        kind="question_answered",
        content=answer,
        payload_json=json.dumps(payload),
        turn_seq=-1,
    )
    task = asyncio.create_task(
        grpc_pool.state.append_chat_message(ProtoAppendChatMessage(message=msg)),
    )
    _BACKGROUND_PERSISTS.add(task)
    task.add_done_callback(_BACKGROUND_PERSISTS.discard)



async def _staged_deployment_secrets(
    grpc_pool: GRPCClientPool,
    *,
    project_id: str,
    staged_paths: list[str],
) -> set[str]:
    """Which of ``staged_paths`` are deployment secrets Council placed.

    Empty when nothing was explicitly staged: ``git add -A`` is already covered
    by ``.git/info/exclude`` inside the stand, and re-listing on every commit
    would cost a round-trip for the common case.

    A failure to read the list returns EMPTY rather than blocking the commit:
    the exclude entries are the primary guard, and refusing every commit because
    state-service blinked would be a worse outcome than this backstop being
    briefly unavailable. Logged so the gap is visible.
    """
    if not staged_paths:
        return set()
    try:
        resp = await grpc_pool.state.list_project_deployment_secrets(
            ProtoListDeploymentSecretsForCommit(project_id=project_id),
        )
    except Exception:
        logger.warning(
            "commit: could not verify staged paths against deployment secrets "
            "for project %s — relying on .git/info/exclude alone",
            project_id, exc_info=True,
        )
        return set()
    secret_paths = {s.target_path for s in resp.secrets if s.target_path}
    return {p for p in staged_paths if p in secret_paths}

@router.post(
    "/{task_id}/messages",
    response_model=SubmitMessageResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def submit_message(
    request: Request, task_id: str, body: SubmitMessageRequest,
) -> dict[str, Any]:
    """Submit a workspace prompt without holding a WebSocket open (P6.5).

    Returns the minted ``prompt_request_id`` immediately; caller can
    then attach to ``/api/v1/ws/tasks/{id}`` to stream the events, or
    poll the orchestrator's progress separately.  Does NOT block on
    runner completion — that's what the WS streaming path is for.

    This is also the workspace composer's FALLBACK road: when the task socket
    is not open, ``use-task-ws.ts`` submits here instead of dropping the
    message. That makes it a first-class submit path, not a convenience — it
    runs the same budget gate the socket does (``task_submit``), and a turn it
    starts is indistinguishable from a socket-started one.

    Ownership: the caller must own the task. Foreign callers see 404
    so we don't disclose existence — same shape as the WS endpoint.

    No chat row is written here — see the comment at the return.
    """
    # Ownership gate via shared helper (T10.4.followup-d).  Otherwise
    # a foreign caller could trigger a workflow signal against someone
    # else's task — the helper's 404 fires before we hit orchestrator.
    user_id, _task = await _require_task_ownership(
        request, task_id, op_label="submit-message",
    )
    grpc_pool = request.app.state.grpc_pool

    try:
        prompt_request_id = await submit_task_prompt(
            grpc_pool, task_id, body.content, list(body.attachments),
        )
    except BudgetExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error": "budget_exceeded", "message": str(exc)},
        ) from exc
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception("submit_user_prompt failed for task %s", task_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    # No chat persist here: the ``user_message`` row is owned by the
    # orchestrator's ``submit_user_prompt`` — the single choke point every
    # submit path funnels through (this REST route included). Writing it here
    # as well would leave two owners of one row and keep the orchestrator-only
    # transcript-without-question defect for whichever writer we dropped.
    return {"prompt_request_id": prompt_request_id}


@router.get(
    "/{task_id}/messages",
    response_model=ChatMessagesResponse,
)
async def list_task_messages(
    request: Request,
    task_id: str,
    limit: int = Query(default=500, ge=1, le=2000),
    before_seq: int = Query(
        default=0, ge=0,
        description=(
            "Page BACK: return the rows immediately older than this seq. "
            "How the chat reaches history beyond the opening window — the "
            "limit is a tail size, not a way to read a long transcript."
        ),
    ),
    since_change_seq: int = Query(
        default=0, ge=0,
        description=(
            "DELTA: return only rows whose change_seq exceeds this cursor, "
            "including rows edited in place after they were written. What "
            "the chat polls on instead of re-fetching the whole transcript."
        ),
    ),
) -> ChatMessagesResponse:
    """Read one window of a workspace task's transcript.

    Three shapes, chosen by cursor (see ``ListChatMessagesRequest`` in the
    state proto): tail, page back, delta. They are mutually exclusive and
    state-service rejects a request that sets both cursors — a caller
    asking two questions at once does not know which answer it is
    rendering.

    Strict scoping: the caller must own the task.  We do NOT distinguish
    "task does not exist" from "task belongs to someone else" — both
    surface as 404 so the endpoint can't be used to enumerate other
    users' tasks.
    """
    # Ownership gate via shared helper (T10.4.followup-d).
    user_id, _task = await _require_task_ownership(
        request, task_id, op_label="list-task-messages",
    )
    grpc_pool = request.app.state.grpc_pool

    try:
        resp = await grpc_pool.state.list_chat_messages(
            ProtoListChatMessages(
                task_id=task_id,
                user_id=user_id,
                limit=limit,
                before_seq=before_seq,
                since_change_seq=since_change_seq,
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    return ChatMessagesResponse(
        messages=[_chat_message_to_schema(m) for m in resp.messages],
        has_more_before=resp.has_more_before,
        oldest_seq=resp.oldest_seq,
        latest_change_seq=resp.latest_change_seq,
        total_count=resp.total_count,
    )


def _chat_message_to_schema(msg: Any) -> ChatMessageOut:  # noqa: ANN401 — betterproto dataclass
    """Decode a wire ``ChatMessage`` into the UI-facing schema."""
    payload: dict[str, Any] | None = None
    if msg.payload_json:
        try:
            decoded = json.loads(msg.payload_json)
            if isinstance(decoded, dict):
                payload = decoded
        except json.JSONDecodeError:
            logger.warning(
                "chat list: malformed payload_json on row %s; returning None",
                msg.id,
            )
    attachments: list[Any] | None = None
    if msg.attachments_json:
        try:
            decoded_attachments = json.loads(msg.attachments_json)
            if isinstance(decoded_attachments, list):
                attachments = decoded_attachments
        except json.JSONDecodeError:
            logger.warning(
                "chat list: malformed attachments_json on row %s; returning None",
                msg.id,
            )
    created_at_seconds = 0
    if msg.created_at and msg.created_at.seconds:
        created_at_seconds = int(msg.created_at.seconds)
    return ChatMessageOut(
        id=msg.id,
        task_id=msg.task_id,
        user_id=msg.user_id,
        project_id=msg.project_id,
        session_id=msg.session_id,
        prompt_request_id=msg.prompt_request_id,
        role=msg.role,
        kind=msg.kind,
        content=msg.content,
        payload=payload,
        attachments=attachments,
        seq=msg.seq,
        change_seq=msg.change_seq,
        turn_seq=msg.turn_seq,
        created_at=created_at_seconds,
    )


# Canonical upload size ceiling — enforced at the api-gateway edge so
# the UI sees a clear error before bytes cross the trust boundary.  The
# agent-side handler also caps at 10 MiB defensively.
_ATTACHMENT_MAX_BYTES = 25 * 1024 * 1024


@router.post(
    "/{task_id}/attachments",
    response_model=AttachmentUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_attachment(
    request: Request,
    task_id: str,
    file: UploadFile = File(...),  # noqa: B008 — FastAPI dependency injection idiom
) -> dict[str, Any]:
    """Forward a multipart upload to the task's VM (P6.5, T6.10.h).

    Pipeline:

      1. Authenticate + load the task row to discover ``vm_id`` and
         enforce ownership.
      2. Read the uploaded bytes (up to ``_ATTACHMENT_MAX_BYTES``).
      3. Build an ``RpcRequest.copy_attachment`` and dispatch through
         agent-gateway → council-agent.  The handler writes the file
         under ``~/dev/task-<task_id>/.attachments/<uuid>-<filename>``
         and returns the absolute path.
      4. Echo path + sanitised filename back to the UI; the UI cites
         the path in the next ``user_message.attachments`` envelope.

    Status mapping:

    * 201 — uploaded, path returned.
    * 400 — empty or malformed file metadata.
    * 401 — missing / invalid auth.
    * 404 — task row not found OR not owned by caller (uniform 404
            hides existence per T10.4.followup-d).
    * 409 — task has no ``vm_id`` (orphan row).
    * 413 — payload over ``_ATTACHMENT_MAX_BYTES``.
    * 502 — agent reported an op-level failure (path traversal, write
            error, oversize at the agent's defensive cap).
    * 503 — agent-gateway / forge transport flap.
    """
    if not file.filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="filename is required (multipart 'file' missing 'filename')",
        )

    # Step 1: load + ownership-gate the task row (T10.4.followup-d
    # via shared helper — 404 hides both missing and non-owned).
    task = await _load_task_for_owner(
        request, task_id, op_label="attachment upload",
    )
    grpc_pool = request.app.state.grpc_pool

    # Step 2: read bytes with a hard cap.  ``UploadFile.read`` on
    # FastAPI returns ``bytes`` and respects upstream multipart limits
    # set in ``main.py`` — the explicit length check is defence against
    # a generous limit there.
    try:
        content = await file.read(_ATTACHMENT_MAX_BYTES + 1)
    finally:
        await file.close()
    if not content:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="empty file payload",
        )
    if len(content) > _ATTACHMENT_MAX_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=(
                f"attachment exceeds the {_ATTACHMENT_MAX_BYTES} byte limit"
            ),
        )

    # Step 3: dispatch CopyAttachment via agent-gateway.  request_id
    # uniqueness is guaranteed by uuid4 — collision risk is negligible
    # but the agent-gateway InFlightRegistry rejects duplicates loudly
    # so we'd see a 409 if it happened.
    request_id = uuid.uuid4().hex
    rpc_request = ProtoRpcRequest(
        request_id=request_id,
        copy_attachment=ProtoCopyAttachment(
            task_id=task_id,
            original_filename=file.filename,
            mime_type=file.content_type or "",
            content=content,
        ),
    )

    try:
        dispatch_resp = await grpc_pool.agent_gateway.dispatch_to_agent(
            ProtoDispatchToAgent(
                vm_id=task.vm_id,
                rpc_request=rpc_request,
                # Generous — single-blob writes are fast but we also pay
                # for the 25 MiB transport across the gRPC fabric.
                timeout_seconds=120,
            ),
        )
    except GRPCError as exc:
        # No agent connected for the VM, or its session ended before it answered: the agent
        # is away, 503. Every other status keeps the table.
        raise grpc_error_to_http_text(
            exc, fallback="the task's VM agent is unavailable", overrides=AGENT_AWAY_IS_503,
        ) from exc
    except Exception as exc:
        logger.exception(
            "Failed to dispatch CopyAttachment for task %s", task_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    rpc_response = dispatch_resp.rpc_response
    if rpc_response is None or rpc_response.copy_attachment is None:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="agent returned malformed response (missing copy_attachment)",
        )
    if rpc_response.error:
        # Agent-side failure — path traversal, write error, oversize at
        # agent's 10 MiB defensive cap.  Surface as 502 so the UI
        # distinguishes "user input bad" (400/413 at this layer) from
        # "agent rejected the write".
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"agent rejected attachment: {rpc_response.error}",
        )

    payload = rpc_response.copy_attachment
    return {
        "path": payload.path,
        "stored_filename": payload.stored_filename,
        "size_bytes": payload.size_bytes,
        "original_filename": file.filename,
        "mime_type": file.content_type or "",
    }


@router.delete("/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_task(request: Request, task_id: str) -> None:
    """Delete the task row in state-service AND reclaim its VM worktree.

    Returns 204 even when the row was absent — the frontend treats
    delete as idempotent.

    **VM worktree reclaim (eager cleanup).** Before deleting the row we
    look up the task's ``vm_id`` and fire a BEST-EFFORT
    ``council-agent.DeleteTask`` RPC so the on-VM clone
    (``<work_dir>/task-<id>``, often 0.5-1 GiB once deps are installed)
    is ``rmtree``-d instead of leaking forever. It is deliberately
    best-effort: any failure (agent offline, lookup miss, dispatch
    error) is logged and swallowed so a transient VM state NEVER blocks
    the user's delete. The orphan-reclaim reconciliation sweep
    (orchestrator ``task_lifecycle_reconciliation``) is the durable
    backstop for the cases this misses (agent offline at delete time).
    The agent handler is idempotent (absent dir → ``existed=false``), so
    a redundant or stale dispatch is harmless.

    **Ownership model** (T10.4.followup-d): the user_id is threaded
    directly into ``state.delete_task(task_id, user_id)`` and the DELETE
    WHERE clause filters on both. The pre-delete ``GetTask`` is the
    user-scoped read the cleanup needs anyway, so a non-owner can neither
    learn the vm_id nor trigger a cleanup on a task they don't own.
    """
    user_id = _require_user(request)
    grpc_pool = request.app.state.grpc_pool

    # Resolve the owning VM up-front (the row is about to be deleted, so
    # vm_id must be captured first). Ownership-gated the same way as
    # ``_require_task_ownership``: only the owner's own vm_id is used, so
    # a non-owner can neither learn it nor trigger a cleanup. Empty vm_id
    # (absent row, foreign owner, lookup error) → no cleanup dispatched.
    vm_id = ""
    # Captured with the vm_id and for the same reason: the row is about to go,
    # and the overlay teardown needs the project it belonged to (ADR-061 §5).
    project_id = ""
    try:
        task_resp = await grpc_pool.state.get_task(ProtoGetTask(task_id=task_id))
        if task_resp.task.user_id == user_id:
            vm_id = task_resp.task.vm_id
            project_id = task_resp.task.project_id
    except GRPCError as exc:
        # NOT_FOUND (already gone) is fine — delete is idempotent and
        # there's simply nothing to clean.
        if exc.status != GRPCStatus.NOT_FOUND:
            logger.warning(
                "delete_task: GetTask for worktree-cleanup failed "
                "(task=%s): %s — proceeding with row delete",
                task_id, exc,
            )
    except Exception:
        logger.warning(
            "delete_task: GetTask for worktree-cleanup raised (task=%s) "
            "— proceeding with row delete", task_id, exc_info=True,
        )

    try:
        await grpc_pool.state.delete_task(
            ProtoDeleteTask(task_id=task_id, user_id=user_id),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception("Failed to delete task %s", task_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    # Best-effort VM worktree reclaim. NEVER raises into the response:
    # the row is already deleted and the reconciliation sweep backstops
    # any miss, so a VM-side failure must not turn a successful delete
    # into a 5xx.
    # The knowledge the task wrote and never committed leaves with it
    # (ADR-061 §4): it describes work that exists nowhere, so leaving it behind
    # is rubbish that answers nobody. Only the uncommitted part — graph-service
    # decides that; anything that landed in the repository stays.
    await _discard_task_knowledge(grpc_pool, task_id=task_id)
    # And the working-copy overlay the task's analysis built (ADR-061 §5, §12).
    # It describes a work tree that no longer exists; an overlay outliving its
    # task is a picture of code nobody has, served to whoever reads that branch.
    await _drop_task_overlay(grpc_pool, project_id=project_id, task_id=task_id)

    if vm_id:
        await _reclaim_task_worktree(grpc_pool, vm_id=vm_id, task_id=task_id)


async def _drop_task_overlay(
    grpc_pool: object, *, project_id: str, task_id: str,
) -> None:
    """Best-effort teardown of the task's overlay, by the existing project-data
    delete: an overlay is a synthetic project (ADR-061 §5), so it is removed the
    same way any project's data is. Never raises, for the same reason the
    knowledge discard does not."""
    if not project_id:
        return
    scope = task_overlay_id(project_id, task_id)
    try:
        resp = await grpc_pool.graph.delete_project_data(  # type: ignore[attr-defined]
            ProtoDeleteProjectData(project_id=scope),
        )
    except Exception:
        logger.warning(
            "delete_task: could not drop the overlay of task %s", task_id,
            exc_info=True,
        )
        return
    # Say WHICH scope was emptied and how much came out of it. Removing nothing
    # is NOT an error and must never be raised to a warning: a task whose
    # analysis never ran legitimately has no overlay nodes, so a warning here
    # would fire on the common case and be tuned out before it ever caught
    # anything. What this line buys is that the two cases are now
    # distinguishable AT ALL — a teardown addressing a scope that never existed
    # used to be byte-identical to one that emptied a real overlay, which is
    # exactly how the misaddressing fixed by `OverlayKey` went unnoticed for
    # months. Read with the writer's own scope to confirm they agree.
    logger.info(
        "delete_task: dropped overlay scope=%s removed %d node(s)",
        scope, resp.deleted_count,
    )


async def _discard_task_knowledge(grpc_pool: object, *, task_id: str) -> None:
    """Best-effort. Never raises: the row is already deleted, and turning a
    successful delete into a 5xx over leftover graph rows would be worse than
    the leftovers."""
    try:
        await grpc_pool.graph.discard_task_knowledge(  # type: ignore[attr-defined]
            ProtoDiscardTaskKnowledge(task_id=task_id),
        )
    except Exception:
        logger.warning(
            "delete_task: could not discard uncommitted knowledge of task %s",
            task_id, exc_info=True,
        )


async def _reclaim_task_worktree(
    grpc_pool: object, *, vm_id: str, task_id: str,
) -> None:
    """Fire a best-effort ``council-agent.DeleteTask`` to ``rmtree`` the
    on-VM worktree. Swallows every failure (logs at WARNING) — callers
    rely on this never raising."""
    try:
        await grpc_pool.agent_gateway.dispatch_to_agent(  # type: ignore[attr-defined]
            ProtoDispatchToAgent(
                vm_id=vm_id,
                rpc_request=ProtoRpcRequest(
                    request_id=uuid.uuid4().hex,
                    delete_task=ProtoAgentDeleteTask(task_id=task_id),
                ),
                timeout_seconds=60,
            ),
        )
        logger.info(
            "delete_task: dispatched worktree cleanup (task=%s vm=%s)",
            task_id, vm_id,
        )
    except Exception:
        # Agent offline / no connection / transport error — the orphan
        # reconciliation sweep will reclaim the worktree later.
        logger.warning(
            "delete_task: best-effort worktree cleanup failed "
            "(task=%s vm=%s) — leaving it for the reconciliation sweep",
            task_id, vm_id, exc_info=True,
        )


@router.post(
    "/suggest-branch-name",
    response_model=SuggestBranchNameResponse,
)
async def suggest_branch_name(
    request: Request,
    body: SuggestBranchNameRequest,
) -> dict[str, str]:
    """Draft a git branch name for a task that does not exist yet.

    Thin proxy per ``no-smart-api-gateway``: authenticates the caller and
    forwards the task title to the orchestrator's ``SuggestBranchName`` RPC,
    which ferries a one-shot headless ``claude -p`` run on the host-side
    ``agent-job-worker`` and WAITS for the result (the dialog click needs
    the name inline). No task row, no VM, no provider choice — the worker
    runs whichever ``claude`` lives on the stack host.

    Status mapping (mirrors the orchestrator servicer's grpc statuses):

    * 200 — draft returned in ``branch_name``.
    * 401 — missing / invalid auth.
    * 400 — empty / whitespace-only task title.
    * 503 — agent-job-worker offline, ``claude`` spawn/timeout failed, or
      the run outlived its budget (``GRPCError(UNAVAILABLE)``).
    * 500 — anything else.
    """
    user_id = _require_user(request)
    if not body.task_title.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="task_title must not be empty",
        )
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.orchestrator.suggest_branch_name(
            ProtoSuggestBranchName(
                task_title=body.task_title.strip(),
                timeout_seconds=SUGGEST_BRANCH_NAME_BUDGET_SECONDS,
                user_id=user_id,
            ),
            # Budgeted RPC — the transport deadline derives from the budget,
            # never the generic default (which would be a second, shorter
            # deadline on the same call).
            timeout=deadline_for_budget(SUGGEST_BRANCH_NAME_BUDGET_SECONDS),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        # No task title in the log — it is the operator's words (PII).
        logger.exception("orchestrator failed for suggest-branch-name")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    return {"branch_name": resp.branch_name}


@router.post(
    "/{task_id}/suggest-commit-message",
    response_model=SuggestCommitMessageResponse,
)
async def suggest_commit_message(
    request: Request,
    task_id: str,
    body: SuggestCommitMessageRequest | None = None,
    include_untracked: bool = Query(  # noqa: FBT001 — FastAPI query param
        True,  # noqa: FBT003
        description=(
            "Include untracked files as synthetic 'new file' diffs in the "
            "prompt input. Default true matches the workspace-task model "
            "where AI runners commonly create new files."
        ),
    ),
) -> dict[str, str]:
    """Generate a commit-message draft for the task's working-tree diff.

    Thin proxy per ``no-smart-api-gateway``: the api-gateway loads the
    task row, enforces ownership, then forwards to rag-service's
    ``SuggestCommitMessageForTask`` RPC (T8.2.b.4.a). All Council-side
    orchestration (graph fetch + diff dispatch + LLM dispatch) lives
    in rag-service.

    Status mapping (mirrors the rag-service handler's grpc statuses):

    * 200 — draft returned in `commit_message`.
    * 401 — missing / invalid auth.
    * 403 — caller is not the task owner.
    * 400 — empty diff (nothing staged), bubbled up as
      ``GRPCError(INVALID_ARGUMENT)``.
    * 503 — agent on the VM offline / runner subprocess failed,
      bubbled up as ``GRPCError(UNAVAILABLE)``.
    * 500 — anything else.
    """
    # Step 1: load + ownership-gate + VM-attachment-gate via shared
    # helper (T10.4.followup-d).  404 hides existence from non-owners;
    # 409 surfaces orphan rows (no VM attached).
    task = await _load_task_for_owner(
        request, task_id, op_label="suggest-commit-message",
    )
    grpc_pool = request.app.state.grpc_pool

    # Step 2: extract provider + model from backend_config_json. Empty
    # provider falls through as INVALID_ARGUMENT from rag-service —
    # we don't second-guess the contract here.
    backend_config = _decode_backend_config(task)
    provider = str(backend_config.get("provider", ""))
    model = str(backend_config.get("model", ""))

    # Step 3: forward to rag-service. All Council-side orchestration
    # (convention fetch + diff fetch + LLM dispatch) happens there.
    # Per-call transport deadline derives from the op's shared budget
    # (budget + margin): the healing-stub default (120s) is a SECOND,
    # shorter deadline that would kill a healthy LLM draft before
    # rag-service answers — incident 2026-08-06 (504 on «Generate
    # Message» over a 92 KB diff). See ai_council_shared.agent_budgets.
    paths = list(body.paths) if body is not None else []
    try:
        rag_resp = await grpc_pool.rag.suggest_commit_message_for_task(
            ProtoSuggestCommit(
                project_id=task.project_id,
                task_id=task_id,
                vm_id=task.vm_id,
                provider=provider,
                model=model,
                caller_user_id=task.user_id,
                include_untracked=include_untracked,
                paths=paths,
            ),
            timeout=deadline_for_budget(SUGGEST_COMMIT_MESSAGE_BUDGET_SECONDS),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception(
            "rag-service failed for suggest-commit-message: task_id=%s",
            task_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    return {"commit_message": rag_resp.commit_message}


@router.post(
    "/{task_id}/commit",
    response_model=CommitTaskResponse,
)
async def commit_task(
    request: Request,
    task_id: str,
    body: CommitTaskRequest,
) -> dict[str, Any]:
    """Run `git add -A && git commit -m <message> [-S]` on the task's VM.

    Thin proxy per ``no-smart-api-gateway`` (mirror of
    ``/suggest-commit-message``). The api-gateway loads the task row,
    enforces ownership, then forwards to rag-service's
    ``CommitForTask`` RPC (T8.2.d.1.b.2). All Council-side dispatch
    (typed envelope to agent-gateway, agent-side `git add -A` +
    `git commit`, GPG auto-detect) lives in rag-service / council-agent.

    Status mapping (mirrors the rag-service handler's grpc statuses
    per the canonical-phrase substring protocol established in
    ``council_agent.handlers.commit``):

    * 200 — commit landed; body carries `commit_sha` + `commit_subject` + `signed`.
    * 401 — missing / invalid auth.
    * 403 — caller is not the task owner.
    * 404 — task row not found.
    * 409 — task is not attached to a VM (no `vm_id`).
    * 422 — empty / malformed `message` body (Pydantic validation).
    * 400 — agent reported "nothing to commit (working tree clean)" —
      operator has nothing staged in the working tree to commit.
    * 503 — agent offline / agent-gateway down / `git commit` failed
      (hook abort, GPG signing failure: «no secret key»).
    * 500 — anything else.
    """
    # Step 1: load + ownership-gate + VM-attachment-gate via shared
    # helper (T10.4.followup-d).  404 hides existence from non-owners;
    # 409 surfaces orphan rows (no VM attached).
    task = await _load_task_for_owner(
        request, task_id, op_label="commit",
    )
    grpc_pool = request.app.state.grpc_pool

    # Step 1b: never commit a deployment secret.
    #
    # ``.git/info/exclude`` already keeps placed secrets out of ``git add -A``
    # and out of the diff, but an explicit ``staged_paths`` naming one would
    # bypass it. This check is an EXACT match against the paths Council itself
    # registered for the project — not a "looks like a secret" scan — so it is
    # a guarantee rather than a heuristic, and it sits at the one chokepoint
    # every commit passes through.
    refused = await _staged_deployment_secrets(
        grpc_pool, project_id=task.project_id, staged_paths=body.staged_paths or [],
    )
    if refused:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Refusing to commit deployment secrets: "
                + ", ".join(sorted(refused))
                + ". These are provided by Council for running the project and "
                "must never enter the repository."
            ),
        )

    # Step 2: forward to rag-service. The dispatch (typed RPC to
    # council-agent + git invocation + GPG auto-detect + canonical
    # error phrases) all happens there.
    try:
        rag_resp = await grpc_pool.rag.commit_for_task(
            ProtoCommitForTask(
                project_id=task.project_id,
                task_id=task_id,
                vm_id=task.vm_id,
                message=body.message,
                staged_paths=list(body.staged_paths or []),
            ),
            # Derived transport deadline — see the suggest-commit-message
            # call site for why the healing-stub default is not enough.
            timeout=deadline_for_budget(COMMIT_BUDGET_SECONDS),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception(
            "rag-service failed for commit: task_id=%s",
            task_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    return {
        "commit_sha": rag_resp.commit_sha,
        "commit_subject": rag_resp.commit_subject,
        "signed": rag_resp.signed,
    }


@router.post(
    "/{task_id}/precommit-check",
    response_model=PreCommitCheckResponse,
)
async def precommit_check_task(
    request: Request,
    task_id: str,
    body: PreCommitCheckRequest,
) -> dict[str, Any]:
    """Run the operator-resolved pre-commit command on the task's VM (T8.2.d.2.d).

    Thin proxy per ``no-smart-api-gateway`` (mirror of ``/commit``). The
    command is resolved UI-side (task override ?? project default) and run via
    ``sh -c`` on the task's own working tree. ``_load_task_for_owner`` gates
    the endpoint to the task owner, so execution is confined to the caller's
    own VM (operator authority — they already run commands there via chat).

    A non-zero ``exit_code`` is a NORMAL 200 result (lint/test findings); the
    UI parses ``output`` into a Problems summary. Status mapping:

    * 200 — check ran; body carries `exit_code` + `output`.
    * 401/403/404/409 — auth / ownership / not-found / no-VM (shared gate).
    * 422 — empty `command` (Pydantic).
    * 503 — agent offline / agent-gateway down / dispatch raised.
    * 500 — anything else.
    """
    task = await _load_task_for_owner(
        request, task_id, op_label="precommit-check",
    )
    grpc_pool = request.app.state.grpc_pool
    try:
        rag_resp = await grpc_pool.rag.run_pre_commit_check_for_task(
            ProtoRunPreCommitCheck(
                project_id=task.project_id,
                task_id=task_id,
                vm_id=task.vm_id,
                command=body.command,
            ),
            # Derived transport deadline — see the suggest-commit-message
            # call site for why the healing-stub default is not enough.
            timeout=deadline_for_budget(PRECOMMIT_CHECK_BUDGET_SECONDS),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception(
            "rag-service failed for precommit-check: task_id=%s", task_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    return {
        "exit_code": rag_resp.exit_code,
        "output": rag_resp.output,
    }


# Wire-format parser for rag-service's FAILED_PRECONDITION push messages.
# Locked by T8.3.4.b.2.b.2: "<gloss>: reasons=<code1>,<code2>,...".  The
# two distinct gloss prefixes disambiguate the violation subtype without
# a second proto field.

_PUSH_BLOCKED_GLOSS = "push blocked by policy"
_PUSH_NEEDS_CONFIRMS_GLOSS = "push requires confirmations"
_REASONS_SEPARATOR = ": reasons="
# T-WD-011 — pre-MR critical-smell gate (ADR-034).  Wire format from
# rag-service is ``"push blocked by critical smells: <json>"`` where
# the JSON suffix carries the typed smell list.  api-gateway parses
# and emits as a structured 412 with violation_type
# ``smell_delta_violation`` so the UI renders the SmellDeltaModal.
_PUSH_SMELL_DELTA_GLOSS = "push blocked by critical smells"
_SMELL_DELTA_SEPARATOR = ": "
# The agent reached the remote over SSH (host-key / publickey) because an
# ambient ``insteadOf`` rewrite hijacked the ADR-025 HTTPS push. rag-service
# raises FAILED_PRECONDITION rather than UNAVAILABLE for it, and here it must
# NOT be read as a policy violation: there is no checkbox to tick and no modal
# to open, only a machine to fix. It goes out as 409 with the message intact —
# the message names the remedy, which is the whole point of it existing.
_PUSH_REMOTE_TRANSPORT_GLOSS = "push blocked by remote transport"


def _parse_push_policy_violation(message: str) -> tuple[str, list[str]] | None:
    """Parse a rag-service ``FAILED_PRECONDITION`` push error message.

    Returns ``(violation_type, reason_codes)`` or ``None`` if the
    message doesn't match the expected wire format.

    * ``violation_type`` ∈ ``{"policy_blocked", "confirmations_missing"}``
      based on the gloss prefix.
    * ``reason_codes`` is the parsed list (empty when the rag-service
      sentinel ``"(none)"`` is present — should never happen in
      practice but handled defensively).

    A ``None`` return signals "FAILED_PRECONDITION but not the expected
    push policy format" — caller should fall back to surfacing the raw
    message verbatim rather than swallowing it as a structured 412.
    """
    if _REASONS_SEPARATOR not in message:
        return None
    gloss, _, codes_str = message.partition(_REASONS_SEPARATOR)
    if gloss.startswith(_PUSH_BLOCKED_GLOSS):
        violation_type = "policy_blocked"
    elif gloss.startswith(_PUSH_NEEDS_CONFIRMS_GLOSS):
        violation_type = "confirmations_missing"
    else:
        return None
    if codes_str == "(none)" or not codes_str:
        return (violation_type, [])
    return (violation_type, codes_str.split(","))


def _parse_smell_delta_violation(
    message: str,
) -> list[dict[str, Any]] | None:
    """Parse the T-WD-011 pre-MR critical-smell gate wire format.

    Returns the list of smell dicts (each ``{smell_type, severity,
    description, file_path, entity_fqn}``) or ``None`` if the message
    doesn't start with the smell-delta gloss / has malformed JSON.
    Same wire shape as the must-convention parser — only the gloss
    prefix differs.
    """
    return _parse_gloss_json_payload(
        message, _PUSH_SMELL_DELTA_GLOSS, _SMELL_DELTA_SEPARATOR,
    )


def _parse_gloss_json_payload(
    message: str, gloss: str, separator: str,
) -> list[dict[str, Any]] | None:
    """Shared body of the gloss + ``: <json>`` wire-format parsers.

    The pre-MR critical-smell gate (T-WD-011) ships with this shape
    (gloss + separator + JSON list); centralising here keeps the
    parser logic identical so a future shape change (e.g. to a JSON
    object envelope) lands
    in one place.
    """
    if not message.startswith(gloss):
        return None
    suffix = message[len(gloss):]
    if not suffix.startswith(separator):
        return None
    payload = suffix[len(separator):]
    try:
        decoded = json.loads(payload)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(decoded, list):
        return None
    return decoded


# ---------------------------------------------------------------------------
# T-WD-007 / ADR-034 — task workspace diff + enrichment thin proxies
# ---------------------------------------------------------------------------


_CODE_EDIT_DENIED = (
    "Changing this project's code through an agent needs the Code · Edit permission"
)

# A VM on the caller's screen that they may not run work on: name it, and say who can.
_VM_USE_DENIED = (
    "You can see VM '{name}' but not run tasks on it: that needs its owner, a company "
    "manager, Edit on this VM (Settings → Developer VMs → Access), or the VM opened to your company."
)


async def _may_change_code(request: Request, project_id: str) -> Any:  # noqa: ANN401 — betterproto Project
    """The project, once the caller may change its code through an agent (``code:edit``).

    Starting a task, pushing its branch and opening its merge request are the three moments
    an agent's work reaches the repository, and all three ask this (ADR-120). Before, starting
    needed only project visibility and the other two only task ownership, so the grant could
    be ticked or not and nothing changed.

    Returns the resolved project, so a route that needs its forge identity reads it from here
    instead of fetching it a second time.
    """
    try:
        return await enforce_project_permission(
            request, project_id, feature="code", action="edit", denial_detail=_CODE_EDIT_DENIED,
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc


async def _load_task_for_owner(
    request: Request, task_id: str, *, op_label: str,
) -> Any:  # noqa: ANN401 — betterproto Task dataclass
    """Shared owner / VM gate used by ``/diff``, ``/diff/enrichment``,
    ``/commit``, ``/push``, ``/create-mr``.

    Layered on top of :func:`_require_task_ownership` (T10.4.followup-d
    — uniformly 404 for both missing and non-owned), with an additional
    409 check for VM attachment (specific to ops that dispatch to the
    agent and need a VM target).  Empty ``vm_id`` is the same
    FAILED_PRECONDITION condition the gRPC backend would raise;
    failing fast here saves a round-trip.
    """
    _, task = await _require_task_ownership(
        request, task_id, op_label=op_label,
    )
    if not task.vm_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Task is not attached to a developer VM",
        )
    return task


@router.get(
    "/{task_id}/diff",
    response_model=TaskDiffResponse,
)
async def get_task_diff(
    request: Request,
    task_id: str,
    include_untracked: bool = Query(
        True,
        description=(
            "Append untracked files as synthetic ``new file`` diffs.  "
            "Defaults true because workspace AI runners commonly create "
            "files; opting out is rare and explicit."
        ),
    ),
    base_commit: str = Query(
        "",
        description=(
            "Override the diff anchor.  Empty falls back to "
            "``task.base_commit`` recorded by CloneRepo."
        ),
    ),
    commit_sha: str = Query(
        "",
        description=(
            "Ask for the diff of ONE commit instead of the working tree — "
            "what the workspace commit timeline opens. Bare hex object name "
            "only; the agent refuses revision expressions and confirms the "
            "object is a commit in that repository."
        ),
    ),
    working_tree_only: bool = Query(
        False,
        description=(
            "Measure the diff against HEAD (``git diff HEAD``) instead of the "
            "task anchor — what the NEXT commit would contain, which is what "
            "the workspace shows by default. A response in this mode carries "
            "no commit timeline and ``commits_ahead = -1`` / basis "
            "``unknown``: measuring 'unpushed' against HEAD would report a "
            "confident zero on a branch the remote has never seen."
        ),
    ),
    if_none_match: str = Header(
        "",
        alias="If-None-Match",
        description=(
            "ETag from a prior response.  When it matches the current "
            "diff identity, the body fields (``raw_diff``, ``files``) "
            "are suppressed and ``not_modified=true``."
        ),
    ),
) -> TaskDiffResponse:
    """Fetch the working-tree diff for a task.

    Thin proxy per ``no-smart-api-gateway`` — the gateway loads the
    task row to enforce ownership + VM attachment, then forwards to
    ``task-workspace-service.GetTaskDiff`` (T-WD-005).  All Council-
    side intelligence (cache, agent dispatch, snapshot persistence)
    lives in task-workspace-service per ADR-034.

    Status mapping:

    * 200 — diff served (body present unless ``not_modified=true``).
    * 401 — missing / invalid auth.
    * 403 — caller is not the task owner.
    * 404 — task row not found.
    * 409 — task is not attached to a VM.
    * 503 — agent offline / agent-gateway down / state-service down
      (any UNAVAILABLE bubbled from the backend).
    * 500 — anything else.
    """
    task = await _load_task_for_owner(request, task_id, op_label="diff")
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.task_workspace.get_task_diff(
            ProtoGetTaskDiff(
                task_id=task.id,
                base_commit=base_commit,
                include_untracked=include_untracked,
                if_none_match=if_none_match,
                commit_sha=commit_sha,
                working_tree_only=working_tree_only,
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception("task-workspace GetTaskDiff failed: task=%s", task_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    return TaskDiffResponse(
        raw_diff=resp.raw_diff,
        files=[
            DiffFileSchema(
                path=f.path,
                old_path=f.old_path,
                change_type=f.change_type,
                lines_added=f.lines_added,
                lines_removed=f.lines_removed,
                is_untracked=f.is_untracked,
                collapsed_file_count=f.collapsed_file_count,
                in_working_tree=f.in_working_tree,
            )
            for f in resp.files
        ],
        files_changed=resp.files_changed,
        lines_added=resp.lines_added,
        lines_removed=resp.lines_removed,
        head_sha=resp.head_sha,
        working_tree_hash=resp.working_tree_hash,
        base_commit=resp.base_commit,
        etag=resp.etag,
        not_modified=resp.not_modified,
        commits_ahead=resp.commits_ahead,
        untracked_omitted=resp.untracked_omitted,
        commits_ahead_basis=resp.commits_ahead_basis,
        commits=[
            TaskCommitSchema(
                sha=c.sha,
                subject=c.subject,
                author_name=c.author_name,
                committed_at_unix=c.committed_at_unix,
                lines_added=c.lines_added,
                lines_removed=c.lines_removed,
                pushed=c.pushed,
                repo=c.repo,
                files=[
                    DiffFileSchema(
                        path=f.path,
                        old_path=f.old_path,
                        change_type=f.change_type,
                        lines_added=f.lines_added,
                        lines_removed=f.lines_removed,
                        is_untracked=f.is_untracked,
                        collapsed_file_count=f.collapsed_file_count,
                        in_working_tree=f.in_working_tree,
                    )
                    for f in c.files
                ],
                files_omitted=c.files_omitted,
            )
            for c in resp.commits
        ],
        commits_omitted=resp.commits_omitted,
    )


@router.get(
    "/{task_id}/diff/enrichment",
    response_model=TaskDiffEnrichmentResponse,
)
async def get_task_diff_enrichment(
    request: Request,
    task_id: str,
    if_none_match: str = Header(
        "",
        alias="If-None-Match",
        description=(
            "ETag from a prior enrichment response (separate cache "
            "key from ``/diff``).  When it matches the current diff "
            "identity, body lists are suppressed and "
            "``not_modified=true``."
        ),
    ),
) -> TaskDiffEnrichmentResponse:
    """Fetch the per-file FQN bindings + applicable conventions.

    Thin proxy per ``no-smart-api-gateway`` — forwards to
    ``task-workspace-service.EnrichTaskDiff`` (T-WD-006).  The
    backend runs the two-phase matcher (graph.GetConventionsForPath
    for known paths, in-process synthesised-FQN matcher for
    unknown / untracked paths) and returns the deduplicated
    convention list with a ``provisional`` flag per binding.

    Same status mapping as ``/diff``: 200 / 401 / 403 / 404 / 409 /
    503 / 500.
    """
    task = await _load_task_for_owner(
        request, task_id, op_label="diff/enrichment",
    )
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.task_workspace.enrich_task_diff(
            ProtoEnrichTaskDiff(
                task_id=task.id, if_none_match=if_none_match,
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception(
            "task-workspace EnrichTaskDiff failed: task=%s", task_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    return TaskDiffEnrichmentResponse(
        file_to_fqn=[
            FileFqnBindingSchema(
                path=b.path, fqns=list(b.fqns), provisional=b.provisional,
            )
            for b in resp.file_to_fqn
        ],
        applicable_conventions=[
            ApplicableConventionSchema(
                convention_fqn=c.convention_fqn,
                name=c.name,
                severity=c.severity,
                description=c.description,
                files=list(c.files),
                any_provisional=c.any_provisional,
            )
            for c in resp.applicable_conventions
        ],
        head_sha=resp.head_sha,
        working_tree_hash=resp.working_tree_hash,
        etag=resp.etag,
        not_modified=resp.not_modified,
        smells_delta=[
            SmellDeltaSchema(
                smell_type=s.smell_type,
                severity=s.severity,
                description=s.description,
                file_path=s.file_path,
                entity_fqn=s.entity_fqn,
            )
            for s in resp.smells_delta
        ],
        impact_summary=ImpactSummarySchema(
            affected_entities_count=resp.impact_summary.affected_entities_count,
            total_dependent_count=resp.impact_summary.total_dependent_count,
            max_transitive_dependents=resp.impact_summary.max_transitive_dependents,
        ),
        degraded=[
            DiffEnrichmentDegradedSchema(
                kind=d.kind, target=d.target, detail=d.detail,
            )
            for d in resp.degraded
        ],
    )


@router.post(
    "/{task_id}/push",
    response_model=PushTaskResponse,
)
async def push_task(
    request: Request,
    task_id: str,
    body: PushTaskRequest,
) -> dict[str, Any]:
    """Run the policy-aware push for a task on the operator's VM.

    Thin proxy per ``no-smart-api-gateway`` (mirror of ``/commit`` and
    ``/suggest-commit-message``).  Loads task + project rows for the
    forge identity tuple, then forwards to rag-service's
    ``PushForTask`` RPC (T8.3.4.b.2.b.2) which runs the policy gate +
    dispatches the agent's typed Push op (T8.3.2) on success.

    Status mapping:

    * 200 — push landed; body carries `pushed_sha` + `remote_ref`.
    * 401 — missing / invalid auth.
    * 403 — caller is not the task owner.
    * 404 — task or project row not found.
    * 409 — task is not attached to a VM (no `vm_id`), the project has no
      forge provider, or the push never reached the forge because git was
      re-routed to SSH (`insteadOf` rewrite on the VM).  The last one is
      deliberately NOT a 503: no retry can fix it, and the detail names the
      command that does.
    * 412 — policy gate refused.  Body is :class:`PushPolicyViolationDetail`
      with ``type`` ∈ ``{"policy_blocked", "confirmations_missing"}``
      and ``reasons`` carrying the wire-stable PolicyReason codes the
      UI uses to drive its per-reason confirmation modal.
    * 422 — empty / malformed body (Pydantic validation).
    * 400 — local validation rejected (empty required fields).
    * 503 — forge / agent / agent-gateway transient failure.
    * 500 — anything else.
    """
    # Step 1: load + ownership-gate + VM-attachment-gate via shared
    # helper (T10.4.followup-d).
    task = await _load_task_for_owner(
        request, task_id, op_label="push",
    )
    grpc_pool = request.app.state.grpc_pool

    # Step 2: load project row for the forge identity tuple
    # (provider + provider_repo_id).  Pushes only make sense for forge
    # projects; ``provider="local"`` projects have nowhere to push to.
    # Read through the `code:edit` gate (ADR-120): owning the task says the work is the
    # caller's, the grant says they may still send it to the repository — and the gate
    # returns the row, so there is no second fetch.
    try:
        project = await _may_change_code(request, task.project_id)
    except HTTPException:
        raise
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception(
            "Failed to fetch project %s for push (task=%s)",
            task.project_id, task_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    # ADR-046 (M5.4): multi-repo task — push fans out over the project's
    # FORGE repositories (each with its own provider identity + stand
    # subdirectory). Single-repo projects keep the exact legacy path.
    repositories = list(getattr(project, "repositories", []) or [])
    multi_repo = len(repositories) >= 2
    forge_repos = [
        r for r in repositories if r.provider and r.provider != "local"
    ]
    if multi_repo:
        if not forge_repos:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "Project has no forge repositories — push is only "
                    "supported for repositories on a forge"
                ),
            )
        return await _push_multi_repo(
            request, task_id, body, task=task, forge_repos=forge_repos,
        )

    if project.provider == "local" or not project.provider:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Project has no forge provider — push is only supported "
                "for projects on a forge"
            ),
        )

    # Step 3: forward to rag-service.  All policy + dispatch + audit
    # logic lives there.
    try:
        rag_resp = await grpc_pool.rag.push_for_task(
            ProtoPushForTask(
                user_id=task.user_id,
                project_id=task.project_id,
                task_id=task_id,
                vm_id=task.vm_id,
                branch=body.branch,
                force_push=body.force_push,
                confirmed_reasons=list(body.confirmed_reasons),
                provider=project.provider,
                provider_repo_id=project.provider_project_id,
                remote="origin",
            ),
            # Derived transport deadline — see the suggest-commit-message
            # call site for why the healing-stub default is not enough.
            timeout=deadline_for_budget(PUSH_BUDGET_SECONDS),
        )
    except GRPCError as exc:
        # Special-case FAILED_PRECONDITION (status code 9): parse the
        # rag-service wire format into a structured 412 response so the
        # UI can render its per-reason confirmation modal or its
        # smell-delta blocker.  Other statuses go through the generic
        # translator.
        if exc.status == GRPCStatus.FAILED_PRECONDITION:
            raw = exc.message or ""
            # Not a policy refusal at all — the push never got past git's
            # transport. Checked first so it cannot fall through to the
            # "malformed policy message" branch and surface as a 412 the UI
            # would try to render as a confirmation modal.
            if raw.startswith(_PUSH_REMOTE_TRANSPORT_GLOSS):
                logger.warning(
                    "push rejected by remote transport: task_id=%s branch=%s: %s",
                    task_id, body.branch, raw,
                )
                raise _translate_grpc_error(exc) from exc
            # T-WD-011 — pre-MR critical-smell gate fired.
            smell_violations = _parse_smell_delta_violation(raw)
            if smell_violations is not None:
                detail = {
                    "type": "smell_delta_violation",
                    "violations": smell_violations,
                    "message": raw,
                }
                raise HTTPException(
                    status_code=status.HTTP_412_PRECONDITION_FAILED,
                    detail=detail,
                ) from exc
            parsed = _parse_push_policy_violation(raw)
            if parsed is not None:
                violation_type, reasons = parsed
                detail = PushPolicyViolationDetail(
                    type=violation_type,
                    reasons=reasons,
                    message=raw,
                )
                raise HTTPException(
                    status_code=status.HTTP_412_PRECONDITION_FAILED,
                    detail=detail.model_dump(),
                ) from exc
            # Malformed wire format — surface as 412 with the raw
            # message rather than swallowing it as 500.  Operator gets
            # something they can act on; rag-service gets a bug report.
            logger.warning(
                "Malformed push policy violation message from rag-service: %r",
                raw,
            )
            raise HTTPException(
                status_code=status.HTTP_412_PRECONDITION_FAILED,
                detail=raw,
            ) from exc
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception(
            "rag-service failed for push: task_id=%s branch=%s",
            task_id, body.branch,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    return {
        "pushed_sha": rag_resp.pushed_sha, "remote_ref": rag_resp.remote_ref,
        "protection_unreadable_because": rag_resp.protection_unreadable_because,
    }




async def _push_multi_repo(
    request: Request,
    task_id: str,
    body: PushTaskRequest,
    *,
    task: ProtoTask,
    forge_repos: list[ProtoRepository],
) -> dict[str, Any]:
    """Fan the push out over every forge repository (ADR-046, M5.4).

    Each repo gets its own rag-service ``PushForTask`` call (policy gate
    + audit + agent dispatch scoped to ``<stand>/<repo>``). The FIRST
    policy violation aborts the sequence and surfaces with the repo name
    prefixed — partial pushes are reported in the raised detail so the
    operator knows what already landed.
    """
    grpc_pool = request.app.state.grpc_pool
    results: list[dict[str, str]] = []
    for repo in forge_repos:
        try:
            rag_resp = await grpc_pool.rag.push_for_task(
                ProtoPushForTask(
                    user_id=task.user_id,
                    project_id=task.project_id,
                    task_id=task_id,
                    vm_id=task.vm_id,
                    branch=body.branch,
                    force_push=body.force_push,
                    confirmed_reasons=list(body.confirmed_reasons),
                    provider=repo.provider,
                    provider_repo_id=repo.provider_repo_id,
                    remote="origin",
                    repo_name=repo.name,
                ),
                timeout=deadline_for_budget(PUSH_BUDGET_SECONDS),
            )
        except GRPCError as exc:
            pushed = ", ".join(r["repo"] for r in results) or "none"
            if exc.status == GRPCStatus.FAILED_PRECONDITION:
                raw = exc.message or ""
                # Same discrimination as the single-repo path: a transport
                # failure is not a policy refusal, and 412 here would send the
                # operator looking for a checkbox that does not exist.
                if raw.startswith(_PUSH_REMOTE_TRANSPORT_GLOSS):
                    logger.warning(
                        "multi-repo push rejected by remote transport: "
                        "task_id=%s repo=%s: %s",
                        task_id, repo.name, raw,
                    )
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=(
                            f"repo {repo.name}: {raw}"
                            f" (already pushed: {pushed})"
                        ),
                    ) from exc
                raise HTTPException(
                    status_code=status.HTTP_412_PRECONDITION_FAILED,
                    detail=(
                        f"repo {repo.name}: {raw or 'policy refused'}"
                        f" (already pushed: {pushed})"
                    ),
                ) from exc
            raise _translate_grpc_error(exc) from exc
        except Exception as exc:
            logger.exception(
                "rag-service failed for multi-repo push: task=%s repo=%s",
                task_id, repo.name,
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Internal server error (repo {repo.name})",
            ) from exc
        results.append({
            "repo": repo.name, "pushed_sha": rag_resp.pushed_sha, "remote_ref": rag_resp.remote_ref,
            "protection_unreadable_because": rag_resp.protection_unreadable_because,
        })
    first = results[0] if results else {}
    return {
        "repos": results,
        **{key: first.get(key, "") for key in ("pushed_sha", "remote_ref", "protection_unreadable_because")},
    }


@router.post(
    "/{task_id}/create-mr",
    response_model=CreateMRTaskResponse,
)
async def create_mr_task(
    request: Request,
    task_id: str,
    body: CreateMRTaskRequest,
) -> dict[str, Any]:
    """Open a merge / pull request for the just-pushed task branch (T8.4).

    Thin proxy per ``no-smart-api-gateway``.  Loads task + project rows
    for the forge identity tuple + source branch, then forwards to
    rag-service ``CreateMRForTask`` which orchestrates forge.CreateMR
    → state.SetTaskMR (best-effort) → state.UpdateTask status="submitted"
    (best-effort) + audit.

    Status mapping:

      * 200 — MR opened.  Body carries `provider_mr_id` + `number` +
        `web_url` + `mr_state` + `source_branch` + `target_branch`.
      * 401 — missing / invalid auth.
      * 403 — caller is not the task owner.
      * 404 — task or project row not found.
      * 409 — task project has no forge provider (`provider="local"`).
      * 422 — empty / malformed body (Pydantic validation).
      * 400 — local validation rejected (empty required fields).
      * 503 — forge / state / agent transient failure (translated from
        rag-service UNAVAILABLE).
      * 500 — anything else.
    """
    # Step 1: load + ownership-gate the task row via shared helper
    # (T10.4.followup-d).  No VM check here — MR creation works for
    # forge-managed projects regardless of VM attachment.  user_id
    # is threaded into the rag-service request further down.
    user_id, task = await _require_task_ownership(
        request, task_id, op_label="create-mr",
    )
    grpc_pool = request.app.state.grpc_pool

    # Step 2: load project row for the forge identity tuple.  Pushes /
    # MRs only make sense for forge projects.
    # Read through the `code:edit` gate (ADR-120): owning the task says the work is the
    # caller's, the grant says they may still send it to the repository — and the gate
    # returns the row, so there is no second fetch.
    try:
        project = await _may_change_code(request, task.project_id)
    except HTTPException:
        raise
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception(
            "Failed to fetch project %s for create-mr (task=%s)",
            task.project_id, task_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    # ADR-046 (M5.4): multi-repo task — MRs fan out over the project's
    # FORGE repositories (mirrors the push fan-out). Single-repo projects
    # keep the exact legacy path.
    repositories = list(getattr(project, "repositories", []) or [])
    if len(repositories) >= 2:
        forge_repos = [
            r for r in repositories if r.provider and r.provider != "local"
        ]
        if not forge_repos:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "Project has no forge repositories — Create MR is only "
                    "supported for repositories on a forge"
                ),
            )
        return await _create_mr_multi_repo(
            request, task_id, body,
            user_id=user_id, task=task, forge_repos=forge_repos,
        )

    if project.provider == "local" or not project.provider:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Project has no forge provider — Create MR is only "
                "supported for projects on a forge"
            ),
        )

    # Step 3: forward to rag-service.  All forge call + state stamping
    # + audit logic lives there.
    try:
        rag_resp = await grpc_pool.rag.create_mr_for_task(
            ProtoCreateMrForTask(
                user_id=user_id,
                project_id=task.project_id,
                task_id=task_id,
                provider=project.provider,
                provider_repo_id=project.provider_project_id,
                source_branch=task.branch,
                target_branch=body.target_branch,
                title=body.title,
                description=body.description,
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception(
            "rag-service failed for create-mr: task_id=%s target=%s",
            task_id, body.target_branch,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    return {
        "provider_mr_id": rag_resp.provider_mr_id,
        "number": rag_resp.number,
        "web_url": rag_resp.web_url,
        "mr_state": rag_resp.mr_state,
        "source_branch": rag_resp.source_branch,
        "target_branch": rag_resp.target_branch,
    }


async def _create_mr_multi_repo(
    request: Request,
    task_id: str,
    body: CreateMRTaskRequest,
    *,
    user_id: str,
    task: ProtoTask,
    forge_repos: list[ProtoRepository],
) -> dict[str, Any]:
    """Open one MR per forge repository (ADR-046, M5.4).

    Sequential; per-repo ALREADY_EXISTS is treated as "already opened"
    and skipped (idempotent re-click), any other failure aborts with the
    repo name and the already-opened list in the detail. The MR set is
    persisted per repo by rag-service into ``task.repo_state``.
    """
    grpc_pool = request.app.state.grpc_pool
    results: list[dict[str, Any]] = []
    for repo in forge_repos:
        try:
            rag_resp = await grpc_pool.rag.create_mr_for_task(
                ProtoCreateMrForTask(
                    user_id=user_id,
                    project_id=task.project_id,
                    task_id=task_id,
                    provider=repo.provider,
                    provider_repo_id=repo.provider_repo_id,
                    source_branch=task.branch,
                    target_branch=body.target_branch,
                    title=body.title,
                    description=body.description,
                    repo_name=repo.name,
                ),
            )
        except GRPCError as exc:
            if exc.status == GRPCStatus.ALREADY_EXISTS:
                logger.info(
                    "Create MR: repo %s already has an MR — skipping "
                    "(task=%s)", repo.name, task_id,
                )
                continue
            opened = ", ".join(str(r["repo"]) for r in results) or "none"
            raise HTTPException(
                status_code=_translate_grpc_error(exc).status_code,
                detail=(
                    f"repo {repo.name}: {exc.message or 'create MR failed'}"
                    f" (already opened: {opened})"
                ),
            ) from exc
        except Exception as exc:
            logger.exception(
                "rag-service failed for multi-repo create-mr: task=%s repo=%s",
                task_id, repo.name,
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Internal server error (repo {repo.name})",
            ) from exc
        results.append({
            "repo": repo.name,
            "provider_mr_id": rag_resp.provider_mr_id,
            "number": rag_resp.number,
            "web_url": rag_resp.web_url,
            "mr_state": rag_resp.mr_state,
        })
    if not results:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="every forge repository already has an MR for this task",
        )
    first = results[0]
    return {
        "repos": results,
        "provider_mr_id": first["provider_mr_id"],
        "number": first["number"],
        "web_url": first["web_url"],
        "mr_state": first["mr_state"],
        "source_branch": task.branch,
        "target_branch": body.target_branch,
    }


def _decode_backend_config(task: Any) -> dict[str, Any]:  # noqa: ANN401 — betterproto dataclass
    """Decode ``task.backend_config_json`` defensively.

    Same shape used by ``_proto_task_to_dict`` above — duplicated
    intentionally rather than refactoring _proto_task_to_dict, which
    has a different responsibility (build the user-facing TaskResponse
    dict, not extract a single field for downstream RPC).
    """
    try:
        loaded = json.loads(task.backend_config_json) if task.backend_config_json else {}
    except (json.JSONDecodeError, TypeError):
        logger.warning(
            "Malformed backend_config_json for task %s — treating as empty",
            task.id,
        )
        return {}
    return loaded if isinstance(loaded, dict) else {}


# ---------------------------------------------------------------------------
# Dev-server preview (T10.4.d, P10)
# ---------------------------------------------------------------------------


def _compose_preview_url(task_id: str) -> str:
    """Build the URL the UI opens for a task's dev-server preview.

    Mirrors orchestrator-side composition so the api-gateway can
    surface the URL on GET without an extra orchestrator round-trip.
    Both ends read the same env vars (``AI_COUNCIL_PREVIEW_SCHEME``
    + ``AI_COUNCIL_PREVIEW_DOMAIN`` + ``AI_COUNCIL_PREVIEW_PORT``) so operator
    overrides apply uniformly.
    """
    port = f":{settings.preview_port}" if settings.preview_port else ""
    return f"{settings.preview_scheme}://{task_id}.{settings.preview_domain}{port}"


@router.post(
    "/{task_id}/dev-server",
    response_model=StartDevServerResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_dev_server(
    task_id: str, body: StartDevServerRequest, request: Request,
) -> StartDevServerResponse:
    """Kick off the dev-server Start workflow.

    Fire-and-forget — returns ``202 Accepted`` with the deterministic
    workflow id; the UI polls ``GET /tasks/{id}/dev-server`` for the
    durable row's status as the workflow runs.

    Ownership gate via ``_require_task_ownership``
    (T10.4.followup-d): non-owners see 404 so they can't spawn
    subprocesses on someone else's VM by guessing task ids.
    """
    await _require_task_ownership(
        request, task_id, op_label="start-dev-server",
    )
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.orchestrator.start_dev_server(
            ProtoStartDevServer(
                task_id=task_id,
                vm_id=body.vm_id,
                command=body.command,
                env=dict(body.env),
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception("Failed to start dev-server for task %s", task_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    return StartDevServerResponse(workflow_id=resp.workflow_id)


@router.delete(
    "/{task_id}/dev-server",
    response_model=StopDevServerResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def stop_dev_server(
    task_id: str,
    request: Request,
    vm_id: str = Query(..., min_length=1, description="UUID of the developer_vm."),
) -> StopDevServerResponse:
    """Kick off the dev-server Stop workflow.

    Fire-and-forget — returns ``202 Accepted`` with the workflow id.
    Activity-layer idempotent (tear-down on a task with no live dev
    server is a clean no-op) but the workflow id collision check
    still surfaces ``ALREADY_EXISTS`` (409) if a Stop is already in
    flight.

    ``vm_id`` is a required query parameter — symmetric with POST,
    avoids accidental cross-VM tear-downs if a task hops VMs in a
    future feature.

    Owner-gated via ``_require_task_ownership`` (T10.4.followup-d).
    """
    await _require_task_ownership(
        request, task_id, op_label="stop-dev-server",
    )
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.orchestrator.stop_dev_server(
            ProtoStopDevServer(task_id=task_id, vm_id=vm_id),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception("Failed to stop dev-server for task %s", task_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    return StopDevServerResponse(workflow_id=resp.workflow_id)


@router.get(
    "/{task_id}/dev-server",
    response_model=DevServerResponse,
)
async def get_dev_server(
    task_id: str, request: Request,
) -> DevServerResponse:
    """Read the durable dev_server row from state-service.

    No orchestrator hop — the ``dev_server`` table IS the durable
    truth, kept fresh within ~60s by
    ``DevServerReconciliationSweepWorkflow`` (T10.4.c.2.b).  Routing
    reads through the orchestrator would add latency for no benefit.

    Returns ``status='not_registered'`` when no row exists (instead
    of 404) so the UI can render a "no dev server — click Start"
    state without distinguishing "task doesn't exist" from "task
    exists but never started a dev server".  Task-existence is the
    job of the parent ``GET /tasks/{id}`` endpoint.

    Owner-gated via ``_require_task_ownership`` (T10.4.followup-d) —
    non-owners see 404 from the task-ownership check, which fires
    BEFORE the dev_server lookup so the synthetic
    ``not_registered`` payload is never used to leak task existence.
    """
    await _require_task_ownership(
        request, task_id, op_label="get-dev-server",
    )
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.get_dev_server(
            ProtoGetDevServer(task_id=task_id),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            # Synthesise a "not_registered" payload so the UI gets a
            # consistent shape regardless of whether Start has fired.
            # All other fields use their schema defaults (empty/0)
            # but pyright doesn't pick up pydantic ``Field(default)``
            # so they're passed explicitly here.
            return DevServerResponse(
                task_id=task_id, status="not_registered",
                vm_id="", port=0, pid=0,
                started_at=0, updated_at=0,
                exit_code=0, error_message="", preview_url="",
                container_host="", entrypoints=[],
            )
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception("Failed to get dev-server for task %s", task_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    row = resp.dev_server
    return DevServerResponse(
        task_id=row.task_id,
        vm_id=row.vm_id,
        port=row.port,
        pid=row.pid,
        status=row.status,
        started_at=row.started_at,
        updated_at=row.updated_at,
        exit_code=row.exit_code,
        error_message=row.error_message,
        preview_url=_compose_preview_url(task_id),
        container_host=row.container_host,
        entrypoints=_parse_dev_server_entrypoints(row.entrypoints_json),
    )


def _parse_dev_server_entrypoints(entrypoints_json: str) -> list[DevServerEntrypoint]:
    """Parse the dev_server row's ``entrypoints`` JSON blob → typed list.

    Tolerant: a malformed/empty blob (host mode → "") yields []. Each item is
    ``{service, port, name, path, primary}`` as written by the orchestrator.
    """
    if not entrypoints_json:
        return []
    try:
        data = json.loads(entrypoints_json)
    except ValueError:
        logger.warning("dev_server entrypoints blob was not valid JSON")
        return []
    if not isinstance(data, list):
        return []
    out: list[DevServerEntrypoint] = []
    for item in data:
        if isinstance(item, dict):
            out.append(DevServerEntrypoint(**{
                k: item[k]
                for k in ("service", "port", "name", "path", "primary")
                if k in item
            }))
    return out


# ---------------------------------------------------------------------------
# Task-local analysis (T11.5.c.2.c)
# ---------------------------------------------------------------------------


def _to_smell_response(smell: Any) -> TaskSmellResponse:  # noqa: ANN401 — betterproto TaskSmell
    """Map a proto ``TaskSmell`` to its REST schema (used for added + resolved)."""
    return TaskSmellResponse(
        smell_type=smell.smell_type,
        severity=smell.severity,
        category=smell.category,
        description=smell.description,
        entity_fqn=smell.entity_fqn,
        file_path=smell.file_path,
    )


@router.post(
    "/{task_id}/analysis",
    response_model=StartTaskAnalysisResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_task_analysis(
    task_id: str, request: Request,
) -> StartTaskAnalysisResponse:
    """Trigger a task-local L1-L10 quality analysis (ADR-027, option C).

    Fire-and-forget — returns ``202 Accepted`` with the deterministic
    workflow id; the UI polls ``GET /tasks/{id}/analysis`` for the report
    once the minutes-long pipeline lands it in the cache.  Re-triggering
    while a run is in flight is idempotent (same workflow id).

    Owner + VM-attachment gated via ``_load_task_for_owner`` — the agent
    on the task's VM ships the work-tree snapshot, so a task with no VM
    (409) can't be analysed.

    The project's ``languages`` are passed through so the task analysis
    uses the **same** language set as the project's main-branch analysis —
    otherwise a language detected only in the task tree would surface
    spurious "added" smells the main baseline never analysed.
    """
    task = await _load_task_for_owner(
        request, task_id, op_label="start-task-analysis",
    )
    grpc_pool = request.app.state.grpc_pool

    try:
        project_resp = await grpc_pool.state.get_project(
            ProtoGetProject(id=task.project_id),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception(
            "Failed to fetch project %s for task analysis (task=%s)",
            task.project_id, task_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    languages = [lang.lower() for lang in project_resp.project.languages]

    try:
        resp = await grpc_pool.orchestrator.start_task_analysis(
            ProtoStartTaskAnalysis(
                task_id=task_id,
                project_id=task.project_id,
                vm_id=task.vm_id,
                languages=languages,
                base_commit=task.base_commit,
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception("Failed to start task analysis for task %s", task_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    return StartTaskAnalysisResponse(workflow_id=resp.workflow_id)


@router.get(
    "/{task_id}/analysis",
    response_model=TaskAnalysisReportResponse,
)
async def get_task_analysis(
    task_id: str, request: Request,
) -> TaskAnalysisReportResponse:
    """Read the latest cached task-local analysis report (T11.5.c.2.c).

    Returns ``404`` when no analysis has run for the task (or the cached
    entry expired) — the UI renders "no analysis yet, click Run".

    Owner-gated via ``_require_task_ownership`` (no VM gate — reading a
    cached report doesn't need a live VM).  The report's ``report_json``
    is parsed into a structured ``report`` object for the UI.
    """
    await _require_task_ownership(
        request, task_id, op_label="get-task-analysis",
    )
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.task_workspace.get_task_analysis_report(
            ProtoGetTaskAnalysisReport(task_id=task_id),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:  # no cached report
            # No report yet. Ask the orchestrator the analysis-workflow state
            # to tell "still running / never ran" (→ 404, the UI keeps polling
            # or stays idle) apart from "failed" (→ 200 ``status=failed``, the
            # UI shows an error and STOPS the spinner — the KI-13 fix). A
            # status-query failure degrades to "keep polling" (404), never a
            # fabricated failure or a 500 on the read path.
            try:
                status_resp = await grpc_pool.orchestrator.get_task_analysis_status(
                    ProtoGetTaskAnalysisStatus(task_id=task_id),
                )
                wf_status = status_resp.status
            except Exception:  # noqa: BLE001 — degrade to "not ready, keep polling"
                logger.warning(
                    "Task-analysis status query failed for task %s; "
                    "treating as not-ready",
                    task_id,
                )
                wf_status = "running"
            if wf_status not in ("running", "not_found"):
                # Terminal workflow with no cached report (failed / canceled /
                # terminated / completed-but-report-missing) → surface failure
                # so the quality tab stops spinning. report/delta stay empty.
                # All fields explicit — project pyright treats pydantic
                # ``Field(<positional default>)`` as required, so partial
                # construction is a type error.
                return TaskAnalysisReportResponse(
                    task_id=task_id,
                    status="failed",
                    project_id="",
                    head_sha="",
                    base_commit="",
                    generated_at="",
                    computed_at="",
                    report={},
                    delta=TaskAnalysisDeltaResponse(
                        added=[],
                        resolved=[],
                        unchanged_count=0,
                        main_smell_count=0,
                        task_smell_count=0,
                        delta_available=False,
                    ),
                )
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No analysis report for this task yet",
            ) from exc
        raise _translate_grpc_error(exc) from exc
    except Exception as exc:
        logger.exception("Failed to get task analysis for task %s", task_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    report_msg = resp.report
    try:
        report = json.loads(report_msg.report_json) if report_msg.report_json else {}
    except ValueError:
        # Defensive: a corrupt cached blob shouldn't 500 the read — surface
        # an empty report rather than crashing the UI.
        logger.warning(
            "Cached analysis report_json for task %s is not valid JSON", task_id,
        )
        report = {}
    delta_msg = report_msg.delta
    return TaskAnalysisReportResponse(
        task_id=report_msg.task_id,
        status="completed",
        project_id=report_msg.project_id,
        head_sha=report_msg.head_sha,
        base_commit=report_msg.base_commit,
        generated_at=report_msg.generated_at,
        computed_at=report_msg.computed_at,
        report=report,
        delta=TaskAnalysisDeltaResponse(
            added=[_to_smell_response(s) for s in delta_msg.added],
            resolved=[_to_smell_response(s) for s in delta_msg.resolved],
            unchanged_count=delta_msg.unchanged_count,
            main_smell_count=delta_msg.main_smell_count,
            task_smell_count=delta_msg.task_smell_count,
            delta_available=delta_msg.delta_available,
        ),
    )
