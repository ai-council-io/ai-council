"""Convention CRUD and binding endpoints."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from ai_council_proto.ai_council.graph.v1 import (
    ConventionsForPathRequest,
    CreateConventionRequest,
    DeleteConventionRequest,
    HeldKnowledge,
    ProjectEntityRequest,
    ProjectRequest,
    UpdateConventionRequest,
)
from ai_council_proto.ai_council.telemetry.v1 import (
    ClientHookEventType,
    RecordClientHookEventRequest,
)
from ai_council_proto.event_clock import now_timestamp
from ai_council_shared.knowledge_redelivery import REDELIVERY_WINDOW_MAX_MINUTES
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from api_gateway import branch_memo
from api_gateway.author_enrichment import enrich_list_with_authors, enrich_with_authors
from api_gateway.dependencies import require_project_permission
from api_gateway.grpc_retry import graph_json_read, graph_json_write
from api_gateway.reader_at import NOWHERE, ReaderAt, reader_at
from api_gateway.schemas.conventions import (
    ConventionCreate,
    ConventionListResponse,
    ConventionUpdate,
    RebindResponse,
)
from api_gateway.telemetry_delivery import delivered_identifiers_from_context

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["conventions"])

# Per-route RBAC gates (ADR-041, phase 3.2.b): reads require ``conventions:view``,
# writes require ``conventions:edit``. Gating each route (instead of the whole
# router at ``view``) keeps the two actions independent — a role granted only
# ``edit`` can still write. ``require_project_permission`` additionally resolves
# the project and hides cross-company projects as 404 on every route.
_view = Depends(require_project_permission("conventions", "view"))
_edit = Depends(require_project_permission("conventions", "edit"))


async def _graph_call(
    request: Request,  # noqa: ARG001 — request kept for parity with _graph_read signature
    coro: Awaitable[Any],
) -> dict[str, Any]:
    """Execute a one-shot graph-service gRPC call and return parsed JSON.

    Used for **mutations** (POST/PUT/DELETE). Does not retry on transport
    failures — at-least-once retries on writes are unsafe without idempotency
    keys.

    Delegates to the shared helper so a caller-fault status keeps its own HTTP
    code and the domain's sentence. This used to catch `Exception` and answer
    500 for everything, which is how a refused `audience` would have reached
    the caller as "the server is broken". The READ path beside it had already
    been fixed for exactly that; the two had drifted.
    """
    return await graph_json_write(coro, what="Convention")


async def _graph_read(
    factory: Callable[[], Awaitable[Any]],
) -> dict[str, Any]:
    """Execute an **idempotent** graph-service read with bounded retry.

    The factory must be a zero-arg callable that returns a fresh
    coroutine on each invocation, so tenacity can re-run it after a
    transient transport / upstream-fault blip.
    """
    return await graph_json_read(factory, what="Convention")


@router.get(
    "/{project_id}/conventions",
    response_model=ConventionListResponse,
    dependencies=[_view],
)
async def list_conventions(
    request: Request,
    project_id: str,
) -> dict[str, Any]:
    """List all conventions for a project (idempotent read, retried)."""
    result = await _graph_read(
        lambda: request.app.state.grpc_pool.graph.get_conventions(
            ProjectRequest(project_id=project_id, caller_user_id=request.state.user_id),
        ),
    )
    await enrich_list_with_authors(
        request.app.state.grpc_pool, result.get("conventions", []),
    )
    return result


@router.post(
    "/{project_id}/conventions",
    status_code=status.HTTP_201_CREATED,
    dependencies=[_edit],
)
async def create_convention(
    request: Request,
    project_id: str,
    body: ConventionCreate,
) -> dict[str, Any]:
    """Create a convention and auto-bind to matching entities."""
    bc_json = ""
    if body.binding_conditions:
        bc_json = body.binding_conditions.model_dump_json()

    is_draft = getattr(request.state, "user_draft_mode", False)
    return await _graph_call(
        request,
        request.app.state.grpc_pool.graph.create_convention(
            CreateConventionRequest(
                project_id=project_id,
                name=body.name,
                description=body.description,
                severity=body.severity,
                category=body.category,
                binding_conditions=bc_json,
                # JSON on the wire like the conditions beside it: an empty proto
                # list cannot be told from an unset one, and on the UPDATE path
                # that is the difference between "leave the globs alone" and
                # "this rule now governs nothing".
                path_globs=json.dumps(body.path_globs) if body.path_globs else "",
                scope=body.scope,
                audience=body.audience,
                author_ids=json.dumps([request.state.user_id]),
                is_draft="true" if is_draft else "",
                draft_owner_id=request.state.user_id if is_draft else "",
            ),
        ),
    )


@router.put(
    "/{project_id}/conventions/{convention_fqn:path}",
    dependencies=[_edit],
)
async def update_convention(
    request: Request,
    project_id: str,
    convention_fqn: str,
    body: ConventionUpdate,
) -> dict[str, Any]:
    """Update a convention and re-bind if conditions changed."""
    bc_json = ""
    if body.binding_conditions is not None:
        bc_json = body.binding_conditions.model_dump_json()

    return await _graph_call(
        request,
        request.app.state.grpc_pool.graph.update_convention(
            UpdateConventionRequest(
                project_id=project_id,
                fqn=convention_fqn,
                name=body.name or "",
                description=body.description or "",
                severity=body.severity or "",
                category=body.category or "",
                binding_conditions=bc_json,
                path_globs=(
                    json.dumps(body.path_globs) if body.path_globs is not None else ""
                ),
                scope=body.scope or "",
                # Empty = "leave it": a partial update must not reset the axis.
                audience=body.audience or "",
                # None = leave the switch alone. Defaulting it to True made every text
                # edit restore a deleted or retired rule.
                enabled=body.enabled,
                author_ids=json.dumps([request.state.user_id]),
                # A body that moved since this was read is refused with 409 (ADR-148).
                expected_content_hash=body.expected_content_hash,
            ),
        ),
    )


@router.delete(
    "/{project_id}/conventions/{convention_fqn:path}",
    dependencies=[_edit],
)
async def delete_convention(
    request: Request,
    project_id: str,
    convention_fqn: str,
) -> dict[str, Any]:
    """Delete a convention and remove all its bindings."""
    return await _graph_call(
        request,
        request.app.state.grpc_pool.graph.delete_convention(
            DeleteConventionRequest(
                project_id=project_id,
                fqn=convention_fqn,
                caller_user_id=request.state.user_id,
            ),
        ),
    )


@router.post(
    "/{project_id}/conventions/rebind",
    response_model=RebindResponse,
    dependencies=[_edit],
)
async def rebind_conventions(
    request: Request,
    project_id: str,
) -> dict[str, Any]:
    """Re-evaluate all convention bindings for a project."""
    return await _graph_call(
        request,
        request.app.state.grpc_pool.graph.rebind_conventions(
            ProjectRequest(project_id=project_id),
        ),
    )


def _rules_or_refuse(result: object, path: str) -> list[dict[str, Any]]:
    """The rules, or an outage — never an empty rulebook standing in for either.

    Both convention routes used to end `return result if isinstance(result, list) else []`,
    which hands a caller "this project has no rules" for any answer that is not a list. That
    is the one substitution the project forbids by name: *an empty result is a fact — never
    fill the gap from memory*, and *a metric that cannot be computed says so, and never
    reports zero*. The same swap on the brief path was ADR-worthy enough to get a banner
    (*Declared degradation on the read path*); here it was a silent expression at the end of
    a function.

    Reachable today? No — `graph_json_read` raises on transport and upstream faults, so a
    non-list can only arrive if graph-service returns a SUCCESSFUL response of the wrong
    shape, and the domain function is typed to return a list. Session f2 found the branch and
    said plainly they had not measured whether it fires; it does not.

    It is fixed anyway, because the value of the fallback is negative even while unreachable:
    it is a working example of the substitution the rulebook forbids, sitting in the route
    that delivers that rulebook. The next person to copy this shape will copy it into a path
    where it does fire.

    503 rather than an empty list, so the hook's existing `CURL_RC != 0` branch raises the
    UNAVAILABLE notice the agent already knows how to read — no new signal to plumb.
    """
    if isinstance(result, list):
        return result
    logger.error(
        "Convention read for %s returned %s, not a list — refusing to serve it as "
        "an empty rulebook", path, type(result).__name__,
    )
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Conventions could not be read. This is a failure, not an empty rulebook.",
    )


@router.get("/{project_id}/conventions/project-scope", dependencies=[_view])
async def get_project_scope_conventions(
    request: Request,
    project_id: str,
    session_id: str = "",
    include_rules: bool = True,
) -> list[dict[str, Any]]:
    """Remember the prompt's project for session-projects and return the requested rules.

    Read by mcp-server, which renders them for the hooks' rule channels
    (`/mcp/hooks/project-rules`, HK-1.2), and by hooks installed before that, which
    fetch and render them on the developer's machine until they update themselves —
    so the shape of this answer is theirs too.

    Returns only conventions with scope="project" — lightweight,
    no bound entities, no binding conditions. Idempotent read,
    retried on transient transport / upstream-fault failures.

    Takes NO `branch`, and that is a decision rather than an omission
    (AF-370). Branch scoping in convention delivery is a LOOKUP, not a
    filter: `_candidate_fqns` rebases a path into the branch overlay's
    synthetic project id so a file that exists only on the reader's branch
    becomes findable. A `scope="project"` convention has nothing to look
    up — `ConventionCreate` REFUSES binding_conditions on this scope, and
    the rule is delivered for every file of the project by construction.
    So a branch could not narrow or widen this answer by even one row.

    The sibling route below (`context-for-path`) and `POST /check-conventions`
    both take a branch, because both resolve a PATH to entities. If a future
    change gives project-scope rules any per-entity condition, this exemption
    dies with it.
    """
    if session_id and not getattr(request.state, "treeless", False) and not getattr(request.state, "read_only", False):
        await branch_memo.remember_prompt_project(
            session_id, project_id, user_id=str(request.state.user_id or ""),
        )
    if not include_rules:
        return []
    result = await _graph_read(
        lambda: request.app.state.grpc_pool.graph.get_project_conventions(
            ProjectRequest(project_id=project_id, caller_user_id=request.state.user_id),
        ),
    )
    return _rules_or_refuse(result, f"project {project_id}")


def _record_context_delivery(
    request: Request,
    project_id: str,
    payload: object,
    session_id: str,
    agent_id: str = "",
) -> str:
    """Fire-and-forget note of which entries this response delivered.

    Returns the id this delivery was recorded under, or ``""`` when nothing was recorded.
    The caller puts it in the response so the renderer can say what it did with the entries;
    an id handed out where no row was written would be an orphan the rollup can never match,
    and a render event that joins to nothing reads as a delivery nobody rendered — the exact
    wrong conclusion this record exists to prevent.

    Minted rather than derived. Session plus timestamp is the obvious derivation and it is
    wrong: two Reads in the same second under one session are ordinary work, and the derived
    key would fold them into one delivery whose tier split is the second render's.

    Deliberately not awaited. The context hook waits for this route on every Read, and
    a telemetry write is never worth a millisecond of that path — nor a failure
    mode: every error is swallowed and logged at debug, because a missing count is
    a worse outcome for nobody and a broken Read is a worse outcome for everybody.
    """
    delivered = delivered_identifiers_from_context(payload)
    identifiers = delivered.identifiers
    # A response that handed over nothing and HELD BACK something is still a delivery, and the
    # one most worth seeing: `withheld_knowledge: 10` beside an empty knowledge list is the
    # shape this whole mechanism was built from, and until 2026-10-15 it filed no row at all.
    # It costs the aggregate nothing — `fold_day` keys on (company, fqn), so a row whose
    # `delivered` is empty adds no impression to `knowledge_access_daily`.
    if not identifiers and not delivered.withheld:
        return ""
    if not session_id:
        # `client_hook_event` is session-scoped by contract, and rightly so: a
        # delivery nobody can attribute to a session is far less useful than one
        # you can replay against what that session then did. An older hook that
        # does not send it is simply not counted, rather than being recorded
        # against a fabricated session.
        return ""

    grpc_pool = getattr(request.app.state, "grpc_pool", None)
    telemetry = getattr(grpc_pool, "telemetry", None) if grpc_pool is not None else None
    if telemetry is None:
        return ""

    delivery_id = uuid.uuid4().hex

    async def _emit() -> None:
        try:
            await telemetry.record_client_hook_event(
                RecordClientHookEventRequest(
                    session_id=session_id,
                    user_id=getattr(request.state, "user_id", "") or "",
                    event_type=ClientHookEventType.KNOWLEDGE_DELIVERED,
                    # This delivery IS ours, so our clock is the event clock —
                    # but at full precision (AF-93): flooring to whole seconds
                    # showed up downstream as half a second of phantom lag.
                    occurred_at=now_timestamp(),
                    payload={
                        "project_id": project_id,
                        # What a render report will name to say what it did with these
                        # entries (lever 4). Without it the two records are two unrelated
                        # facts about one moment: this row says what was SENT, the render
                        # event says what was SHOWN, and only a shared key makes the
                        # difference between them readable.
                        "delivery_id": delivery_id,
                        # WHICH agent of that session was handed these. A subagent's hook
                        # payload carries its PARENT's session id, so a row that names only
                        # the session says a delivery reached a conversation, not a reader.
                        # Since KC-0.1 no filter reads it — the reader's hook says what it
                        # holds (`held`) — and it stays as the only server-side record of
                        # which agent a delivery reached. Written as "" for the main agent,
                        # which is what a row predating this key is read as.
                        "agent_id": agent_id,
                        # Already hashed per AM-2.2 — no title, no path, no branch.
                        "delivered": ",".join(identifiers),
                        # Which of them said WHY they arrived. Recorded because a weighting
                        # rule learning from these records must be able to tell a bad link
                        # from a mute delivery of a good one — see `Delivered`.
                        "addressed": ",".join(delivered.addressed),
                        # And how many were passed over to make room — a ranking cannot be
                        # learned from the entries that won.
                        "candidates": str(delivered.candidates),
                        # What kind each delivered identifier is, positionally. Written here
                        # rather than left to each reader — see `Delivered.kinds`.
                        "kinds": ",".join(delivered.kinds),
                        # And what this answer HELD BACK — entries the reader's hook said it
                        # already holds whole, whose addresses went in place of their bodies.
                        # Apart from `delivered` on purpose: these reached nobody, so counting
                        # them as impressions would overstate the channel, and stamping them
                        # as delivered would suppress them for good (`Delivered.withheld`).
                        "withheld": ",".join(delivered.withheld),
                    },
                    company_id=getattr(request.state, "company_id", "") or "",
                ),
            )
        except Exception:  # noqa: BLE001 — telemetry must never surface to the caller
            # WARNING, not debug: this swallowed a permanent misconfiguration once
            # (a new event type absent from telemetry-service's enum map, which
            # fails closed by raising) and the silence cost a debugging cycle. A
            # transient blip logs the same line and is equally worth seeing.
            logger.warning("context delivery telemetry failed", exc_info=True)

    task = asyncio.create_task(_emit())
    # Keep a reference so the task is not garbage-collected mid-flight; discard it
    # on completion so the set cannot grow without bound.
    _DELIVERY_TASKS.add(task)
    task.add_done_callback(_DELIVERY_TASKS.discard)
    # Returned even though the write is detached and may still fail. The alternative —
    # awaiting the emit to learn whether the row landed — is the millisecond this path
    # cannot spend, and a render event whose delivery row was lost is one unmatched row
    # in an aggregate that already reports its residual, not a wrong number.
    return delivery_id


#: In-flight detached telemetry writes. Python drops tasks nobody holds.
_DELIVERY_TASKS: set[asyncio.Task[None]] = set()


def _held_from_query(held: str) -> list[HeldKnowledge]:
    """``held`` as the hook writes it: ``<key>.<age>`` items joined by ``_`` (KC-0.1).

    Every character of that spelling is unreserved in a URL, so no hop re-encodes it or cuts
    it short. An item that is not ``<something>.<digits>`` is dropped rather than guessed at:
    read loosely it could name an entry the reader never saw, dropped it only costs a repeat.
    Whether the key is a key, how many are read and which are inside the window is
    graph-service's decision (`graph_service.domain.redelivery.held_within`) — this is the
    REST-to-gRPC translation and nothing more.
    """
    items: list[HeldKnowledge] = []
    for item in held.split("_"):
        key, dot, age = item.partition(".")
        # ASCII digits only (`"²".isdigit()` is true and `int("²")` raises), and few enough of
        # them to fit the wire's uint32.
        if key and dot and age.isascii() and age.isdigit() and len(age) <= 9:
            items.append(HeldKnowledge(key=key, age_minutes=int(age)))
    return items


@router.get("/{project_id}/context-for-path", dependencies=[_view])
async def get_context_for_path(
    request: Request,
    project_id: str,
    path: str = "",
    session_id: str = "",
    agent_id: str = "",
    tree: str = "",
    session_tree: str = "",
    spawner_session: str = "",
    redelivery_window_minutes: Annotated[
        int | None, Query(ge=0, le=REDELIVERY_WINDOW_MAX_MINUTES),
    ] = None,
    held: str = "",
    reader: Annotated[ReaderAt, Depends(reader_at)] = NOWHERE,
) -> dict[str, Any]:
    """Get unified context for a file path (used by Read hook).

    Returns conventions, architecture group, smells, and knowledge entries
    for the entity closest to the given file path. Single call replaces
    multiple separate queries for hook efficiency. Idempotent read,
    retried on transient transport / upstream-fault failures.

    ``reader`` is where the reader stands (`ReaderAt`); its ``branch`` says WHO is reading
    (ADR-061 §13) — the hook knows it from
    ``git rev-parse --abbrev-ref HEAD``. Whether the answer is narrowed by it is
    graph-service's ``branch_scoped_reads`` setting, not this parameter:
    visibility is a product policy, and one caller must not be able to opt into
    a different picture than another.

    ``tree`` is a digest of the working tree's root, also from the hook. It says WHICH
    tree reported the branch above, and nothing else reads it — it exists so the memo
    can be keyed on the reporter rather than on the value reported.

    ``session_tree`` is the same digest for the tree the SESSION works in (the hook payload's
    ``cwd``), and ``spawner_session`` the id a spawner names this session's MCP calls with (the
    chat bridge's dialog). Both only steer what the memo keeps — see `branch_memo.remember`.

    ``redelivery_window_minutes`` is the reader's own redelivery window (ADR-157), from their
    context-delivery settings. Forwarded as sent; absent stays absent, which graph-service reads
    as the installation's window.

    ``held`` is what the reader holds (KC-0.1): the entries its hook showed it whole in its
    current window of context, each with its age — see `_held_from_query`. ``session_id`` and
    ``agent_id`` no longer reach graph-service; they name the delivery this route records.
    """
    result = await _graph_read(
        lambda: request.app.state.grpc_pool.graph.get_context_for_path(
            ConventionsForPathRequest(
                project_id=project_id,
                file_path=path,
                caller_user_id=request.state.user_id,
                branch=reader.branch,
                repo_id=reader.repo_id,
                # The reader's window, or None — never a default of the gateway's own: the
                # installation's window belongs to graph-service, which applies it to None.
                redelivery_window_minutes=redelivery_window_minutes,
                # Forwarded, not acted on. graph-service produces the payload, so it is the
                # party that withholds from it; deciding here would make the gateway smart.
                held=_held_from_query(held),
                base=reader.base,
            ),
        ),
    )
    # Record what was handed over (AM-2.3.c). The hook is the larger delivery
    # channel in normal work, so without this the access aggregate under-counts
    # exactly what the product exists to deliver. Best-effort and detached: this
    # route sits on the hook's critical path for every Read, so a telemetry hiccup
    # must not add latency to editing, let alone fail it.
    delivery_id = _record_context_delivery(
        request, project_id, result, session_id, agent_id,
    )
    if delivery_id and isinstance(result, dict):
        # Echoed back so the file render can name this delivery in its render report.
        # Present ONLY when a row was written: a key with no row behind it would have the
        # renderer report against a delivery that does not exist.
        #
        # This key survives to the hook because the `response_model` FastAPI INFERS from the
        # `-> dict[str, Any]` return annotation admits it — not because none is declared, as
        # this comment claimed until 2026-09-09. Read off the live router, the effective model
        # is `dict[str, typing.Any]`, so grepping this route for `response_model` finds nothing
        # while a model is nonetheless in force. That is the property
        # `a-field-the-producer-returns-must-be-declared-at-every-hop-to-the-reader` is about,
        # and the way to lose it is not adding a model on purpose — it is NARROWING THIS
        # ANNOTATION, which reads as tidying up and silently drops both this key and
        # `withheld`. Pinned by `TestTheSchemaBetweenThemAdmitsEveryKey`, which pushes the
        # producer's own keys through this route's response field.
        result["delivery_id"] = delivery_id
    # Remember which branch this session's WORKING TREE reported (AF-345). The hook
    # ran `git rev-parse --abbrev-ref HEAD` to fill the parameter above, so this is a
    # measurement of the tree rather than anybody's recollection of it — and it is the
    # only place such a measurement enters the system. A later `store_knowledge` in the
    # same session anchors on it instead of asking the model to remember, which it was
    # observed to get wrong silently and permanently.
    #
    # Detached for the same reason as the delivery record: this route is on the hook's
    # critical path for every edit.
    _remember_session_branch(
        project_id, reader, session_id, tree,
        user_id=str(getattr(request.state, "user_id", "") or ""),
        treeless=bool(getattr(request.state, "treeless", False)),
        read_only=getattr(request.state, "read_only", False) is True,
        session_tree=session_tree,
        spawner_session=spawner_session,
    )
    return result


def _remember_session_branch(
    project_id: str, at: ReaderAt, session_id: str, tree: str = "",
    *, user_id: str, treeless: bool = False, read_only: bool = False,
    session_tree: str = "", spawner_session: str = "",
) -> None:
    """Fire-and-forget write of the tree -> branch observation (AF-345).

    ``at`` is the reader as the hook sent it; the memo keeps its branch and, in the same reading, its
    ``base`` (ADR-233), so an MCP call later reads back both from one measurement.

    ``tree`` is what the per-project memo keys on, so a `git checkout` overwrites that
    tree's own reading instead of leaving two branches alive for the window. Empty from
    a hook older than 2026-08-26, and the memo then falls back to the session id — a
    usable stand-in, because one session edits one tree at a time.

    ``user_id`` is the ACCOUNT the reading belongs to, and it travels all the way into
    the memo's key. A reading describes one person's checkout; stored without an owner
    it was served to whoever asked next, which on a team install is a colleague — see
    `branch_memo._project_key` for the two entries that were filed on another
    developer's branch before this argument existed.

    ``treeless`` refuses the write outright. The memo's whole worth is that it holds
    a MEASUREMENT — the context hook ran `git rev-parse` in a real checkout — and a
    host-runner job has no checkout to have measured. Whatever such a caller puts in
    `branch=` is therefore a claim about a tree that does not exist, and accepting it
    would let the one credential minted for unattended work fabricate the anchor that
    the branch refusal exists to protect.

    What this is NOT: a control against a host-side process. That process can read
    the deployment signing secret and mint itself a token WITHOUT the claim, which
    walks straight past this check — which is, minus the minting, exactly what the
    two agents below did with a token they already held. Its real work is to keep an
    accident from being recorded as a measurement, and to stop the credential handed
    to unattended work from being the easy road to one. The control that binds a host
    job is the permission mode its runner passes, not this line.

    Measured 2026-09-08: a ticket-distill agent, refused nine knowledge writes for an
    unmeasured branch, read the refusal as an instruction, created a git repository in
    its `mkdtemp`, and POSTed this route by hand with its own bearer token and
    `branch=master` — after which the next `store_knowledge` succeeded, reporting the
    value as "git in your working tree". The tree was a scratch directory; the real
    repository was on `develop`. The branch claim's other half (`treeless` callers may
    write knowledge unanchored) is what removes the motive; this is what removes the
    means.
    """
    if treeless:
        logger.warning(
            "refusing a branch observation from a treeless caller: project=%s "
            "branch=%r session=%r — a host-runner job has no working tree, so this "
            "is a claim rather than a measurement",
            project_id, at.branch, session_id,
        )
        return
    if read_only:
        # The knowledge reviewer (ADR-195, KC-2.4): its line is the minter's to name, through
        # `reads_branch`, and a reading it sent would be a claim about a tree it never
        # measured — the same refusal, for the same reason, one claim over.
        logger.warning(
            "refusing a branch observation from a read-only caller: project=%s branch=%r "
            "session=%r — it reads as the line its token names and measures nothing",
            project_id, at.branch, session_id,
        )
        return
    if not at.branch or not session_id:
        return
    task = asyncio.create_task(
        branch_memo.remember(
            session_id, project_id, at, tree, user_id=user_id,
            session_tree=session_tree, spawner_session=spawner_session,
        ),
    )
    _DELIVERY_TASKS.add(task)
    task.add_done_callback(_DELIVERY_TASKS.discard)


@router.get("/{project_id}/session-branch", dependencies=[_view])
async def get_session_branch(
    request: Request,
    project_id: str,
    session_id: str = "",
    tree: str = "",
) -> dict[str, object]:
    """What this project's working tree last reported as its branch (AF-345, AF-347).

    Read by mcp-server on every knowledge write, because a write no longer takes a branch
    from anyone: the tree is measured and the caller is not asked. The answer is an
    observation with its age, an AMBIGUITY, or nothing at all — never a default. An edit
    never moves a knowledge entry's branch anchor (only its author's or an admin's explicit
    move does, ADR-116), so a guess here becomes a misfiling that reads as healthy from every
    surface until somebody notices it.

    ## Three keys, finest first

        session   the reading this session's own tree made                    -> source=session
        tree      the session's tree (recorded by its hooks, else `tree`, the
                  tree the client was started in) — THAT tree's reading       -> source=tree
                  no reading: refused; the project is NOT asked, because the
                  only readings left describe the caller's OTHER checkouts
        project   only when no tree is known at all: one reading answers,
                  several are an ambiguity                                    -> source=project

    The tree rung exists because the project rung is wrong for a developer with two
    checkouts in both of its outcomes: two readings refuse a write whose tree is knowable,
    and ONE reading — taken from the other checkout — files the entry on that checkout's
    branch for good. Measured on production 2026-09-17 in worktree sessions.

    `lookup` says which rungs were asked and what each found, and `lookup.readings` carries
    the caller's own readings whenever the answer is empty, so a refusal can name what it
    deliberately did not use. `lookup.window_seconds` is how long a reading lives: a refusal
    that says "wait for a reading to age out" has nothing to wait by without it, and only this
    side knows the number.

    ## What the tree rung cannot see

    A session that moved to another worktree (Claude Code's worktree switch) and has made no
    hook call since still names, through its bridge, the tree it STARTED in — and that tree's
    reading answers. The hooks' own record of the session's tree wins as soon as one hook call
    carries it, so the window is "switched worktrees and wrote knowledge before reading any
    file". Not closed, because nothing on the MCP side can see a client's current directory.

    ## Neither key ever crosses an account

    Both are scoped to the caller's user id. The project fallback used to be one bucket
    per project for the whole team, so a person whose own tree had not reported was
    handed a COLLEAGUE's branch and filed knowledge on it — for good, since an edit never
    moves an anchor (measured 2026-09-10, `branch_memo._project_key`). The fallback answers
    about the asker's own trees or it answers nothing.

    ## An ambiguity is reported, never resolved

    Two live candidates mean two of the CALLER'S OWN trees reported different branches
    inside the window, and nothing here can tell which one is calling. `branch` is then
    empty and `candidates` carries both, so mcp-server refuses and names them. Picking
    the freshest would be a guess wearing a measurement's clothes.

    Readings are keyed by the reporting tree, so a `git checkout` replaces that tree's own
    candidate instead of leaving two. Before 2026-08-26 the key was the branch NAME, and
    an ordinary switch therefore closed knowledge writing for the whole twelve-hour window
    while the refusal blamed a second working tree that did not exist.

    ## A caller with no tree is answered before the memo is consulted

    `treeless` says the caller is an in-stack batch job (ADR-055) rather than someone at a
    checkout — a signed claim only a holder of the deployment secret can make, so no client
    can reach it by asking. For such a caller this route's question is not merely
    unanswered, it is UNANSWERABLE: there is no tree, there never will be one, and the
    remedy the refusal prescribes ("edit a file and the hook reports the branch") cannot be
    carried out. It is reported as its own key rather than folded into the empty answer,
    because mcp-server must tell "nobody has measured yours yet" — where waiting or editing
    helps — from "you do not have one", where only the project's default branches make
    sense. Answered BEFORE the memo is read: a reading left by somebody else's tree must
    not become this caller's branch merely by being the only one in the window.

    ## A caller that reads as a named line is answered with it, first

    `reads_branch` is the knowledge reviewer's line (ADR-195, KC-2.4): a signed claim the
    orchestrator writes when it hands the reviewer a claim to judge on that line. The reviewer
    is a host job with no hooks, so no tree of its ever reports, and every reading tool it
    calls (`read_branch` → `measured_branch` in mcp-server) would otherwise read the base line
    while it judges a feature line. Answered with `source="token"` and before the memo for the
    treeless reason: no other reading may stand in for the line it was asked about. Nothing a
    caller sends can produce it — a header or a parameter would be the caller's word, and this
    one is the minter's.
    """
    raw_line = getattr(request.state, "reads_branch", "")
    reads_branch = raw_line if isinstance(raw_line, str) else ""
    if reads_branch:
        return {
            "branch": reads_branch,
            "observed_at": None,
            "age_seconds": None,
            "source": "token",
            "candidates": [],
        }
    if bool(getattr(request.state, "treeless", False)):
        return {
            "branch": "",
            "observed_at": None,
            "age_seconds": None,
            "source": "",
            "candidates": [],
            "treeless": True,
        }

    # The account is asked for on EVERY key, and it is not defence in depth — it is the
    # difference between "the tree I am sitting at" and "a tree somebody in this company
    # is sitting at". The two were the same answer only while an install had one
    # developer; see `branch_memo._project_key`.
    user_id = str(getattr(request.state, "user_id", "") or "")
    lookup: dict[str, object] = {
        "session": "miss" if session_id else "not_sent",
        "tree": "not_sent",
        "tree_source": "",
        "project": "not_asked",
        "readings": [],
        # Read per call rather than copied, so the number a refusal prints is the one the memo
        # forgets readings by.
        "window_seconds": branch_memo.BRANCH_MEMO_TTL_SECONDS,
    }

    recalled = await branch_memo.recall(session_id, project_id, user_id=user_id)
    if recalled is not None:
        lookup.update(session="hit", tree="not_asked")
        return {**recalled, "source": "session", "candidates": [recalled["branch"]], "lookup": lookup}

    recorded_tree = await branch_memo.recall_session_tree(session_id, project_id, user_id=user_id)
    asked_tree, tree_source = (recorded_tree, "hook") if recorded_tree else (tree, "client")
    if asked_tree:
        lookup["tree_source"] = tree_source
        of_tree = await branch_memo.recall_tree(project_id, asked_tree, user_id=user_id)
        if of_tree is not None:
            lookup["tree"] = "hit"
            return {**of_tree, "source": "tree", "candidates": [of_tree["branch"]], "lookup": lookup}
        lookup["tree"] = "miss"
        lookup["readings"] = await branch_memo.recall_project(project_id, user_id=user_id)
        return _nothing_measured(source="", candidates=[], lookup=lookup)

    candidates = await branch_memo.recall_project(project_id, user_id=user_id)
    if len(candidates) == 1:
        only = candidates[0]
        lookup["project"] = "one"
        return {**only, "source": "project", "candidates": [only["branch"]], "lookup": lookup}

    # Both remaining cases answer with an empty branch and differ only in `candidates`:
    # none means nobody measured, several mean the trees disagree. The caller has to tell
    # those apart because the remedies are opposite — one asks for a read in the tree,
    # the other for one of the trees to stop or be named.
    lookup.update(project="several" if candidates else "none", readings=candidates)
    return _nothing_measured(
        source="project" if candidates else "",
        candidates=[c["branch"] for c in candidates],
        lookup=lookup,
    )


def _nothing_measured(
    *, source: str, candidates: list[object], lookup: dict[str, object],
) -> dict[str, object]:
    """The empty answer, in one shape: no branch, and the evidence for why."""
    return {
        "branch": "",
        "observed_at": None,
        "age_seconds": None,
        "source": source,
        "candidates": candidates,
        "lookup": lookup,
    }


@router.get("/{project_id}/conventions/{convention_fqn:path}", dependencies=[_view])
async def get_convention(
    request: Request,
    project_id: str,
    convention_fqn: str,
) -> dict[str, Any]:
    """Get a single convention with its bound entities (idempotent, retried)."""
    result = await _graph_read(
        lambda: request.app.state.grpc_pool.graph.get_convention(
            ProjectEntityRequest(
                project_id=project_id,
                fqn=convention_fqn,
                caller_user_id=request.state.user_id,
            ),
        ),
    )
    await enrich_with_authors(request.app.state.grpc_pool, result)
    return result


@router.post("/{project_id}/conventions/{convention_fqn:path}/approve", dependencies=[_edit])
async def approve_convention(
    request: Request,
    project_id: str,
    convention_fqn: str,
) -> dict[str, Any]:
    """Approve a draft convention — makes it visible to everyone."""
    result = await _graph_call(
        request,
        request.app.state.grpc_pool.graph.approve_convention(
            ProjectEntityRequest(
                project_id=project_id,
                fqn=convention_fqn,
                caller_user_id=request.state.user_id,
            ),
        ),
    )
    return result
