"""Temporal activities for the dev-server preview lifecycle (T10.4.c.2.a).

Wires together state-service (durable registry, T10.4.b), council-agent
(in-memory PID registry, T10.4.a), and Caddy preview proxy (per-task
reverse-proxy route, T10.1 + T10.4.c.1) into four end-to-end activities:

  * ``allocate_dev_server_port`` — pick the lowest free port from the
    Council-managed pool (config: ``dev_server_port_range_start..end``,
    default 30000..30999) for a given VM.  Foundation for C-1.

  * ``start_dev_server`` — full Start sequence per C-1+C-2+C-3:
    1. Validate caller's ``env`` doesn't carry a PORT that disagrees
       with the allocated port (C-2 — drift would route Caddy at a
       dead port).
    2. ``state.GetDeveloperVM(vm_id)`` to read the operator-managed
       ``vm_host`` (T10.4.c.0).  Fail-fast on empty.
    3. ``state.RegisterDevServer`` with status=starting and ``pid=0`` /
       ``started_at=now`` as placeholders (the agent reports the real
       values back; we refresh on the Update flip).
    4. ``dispatch_to_agent(StartDevServerRequest)`` — the agent spawns
       the subprocess and returns the actual port + pid + started_at.
    5. **Bind-verification window (C-3)** — poll ``GetDevServerStatus``
       every 500 ms for up to 5 s.  RUNNING → continue; CRASHED →
       tear down; timeout still STARTING → tear down (agent never
       made it past spawn).
    6. ``register_preview_route`` on Caddy admin API (T10.4.c.1).
    7. ``state.UpdateDevServerStatus(status=running)``.

    Any failure after step 3 triggers best-effort cleanup of the state
    row + Caddy route so the caller's retry sees a clean slate.

  * ``stop_dev_server`` — symmetric tear-down:
    1. ``unregister_preview_route`` on Caddy (idempotent 404).
    2. ``dispatch_to_agent(StopDevServerRequest)`` — SIGTERM→SIGKILL
       the subprocess group.
    3. ``state.UnregisterDevServer`` (idempotent — empty row OK).

    Done in this order so a partial failure (Caddy gone but agent
    Stop fails) does NOT leave clients reaching a dead subprocess
    through a stale route.

  * ``reconcile_dev_server`` — per-row C-4 reconciliation:
    Calls ``GetDevServerStatus`` on the agent and translates the
    in-memory ``DevServerStatus`` back to durable ``state.dev_server``
    rows + Caddy route truth.  NOT_FOUND / CRASHED → tear down Caddy +
    flip state to ``crashed`` (agent restart erased the in-memory
    registry, so the durable row is stale).  STOPPED → tear down +
    flip to ``stopped``.  RUNNING → no-op (the durable row is already
    right; Caddy route presumed registered).  The TRIGGER for this
    activity (Temporal workflow that iterates ``state.ListDevServers``
    on agent reconnect) lands in T10.4.c.2.b.

Each activity uses ``dispatch_to_agent`` (T3.6.f) for VM ops and a
direct gRPC channel for state-service writes — mirrors the pattern
established by ``update_task`` / ``task_mr_poll`` activities.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass

import grpclib
import grpclib.const
from ai_council_proto.ai_council.agent.v1 import (
    DevServerStatus,
    GetDevServerStatusRequest,
    RpcRequest,
    StartDevServerRequest,
    StopDevServerRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    GetDeveloperVmRequest,
    GetDevServerRequest,
    ListDevServersRequest,
    RegisterDevServerRequest,
    StateServiceStub,
    UnregisterDevServerRequest,
    UpdateDevServerStatusRequest,
)
from ai_council_shared.caddy_admin import (
    CaddyAdminError,
    register_preview_route,
    unregister_preview_route,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from temporalio import activity
from temporalio.exceptions import ApplicationError

from orchestrator_service.activities.dispatch_agent import (
    dispatch_to_agent,
    parse_rpc_response,
)
from orchestrator_service.config import settings

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Error types — non-retryable ApplicationErrors so Temporal stops fast
# ---------------------------------------------------------------------------


# Caller-side mistakes (empty vm_id, bad port, etc.) — Temporal must NOT
# retry; the workflow should surface to the operator instead.
DEV_SERVER_INVALID_ARG_ERROR_TYPE = "DevServerInvalidArgument"

# VM has no ``vm_host`` registered yet (T10.4.c.0 NULL sentinel).
# Non-retryable because retrying without an operator action just rings
# the same bell.  Workflow surfaces "Set the VM's network address in
# Settings → VMs" to the UI.
DEV_SERVER_VM_HOST_MISSING_ERROR_TYPE = "DevServerVMHostMissing"

# Port pool exhausted (all 30000..30999 in use).  Non-retryable until
# operator either bumps the range or stops some dev servers.
DEV_SERVER_PORT_POOL_EXHAUSTED_ERROR_TYPE = "DevServerPortPoolExhausted"

# Agent reported CRASHED within the C-3 bind-verification window OR
# the window expired while status was still STARTING (agent never made
# it past spawn).  Non-retryable for this specific dispatch — workflow
# surfaces the agent's exit_code + error_message to the UI.  Operator
# fixes the command and starts again.
DEV_SERVER_BIND_FAILED_ERROR_TYPE = "DevServerBindFailed"


# ---------------------------------------------------------------------------
# Result dataclasses — kept narrow so Temporal history stays compact
# ---------------------------------------------------------------------------


@dataclass
class StartDevServerResult:
    """Outcome of a successful Start sequence (post bind-verification).

    Surfaced to the workflow + downstream UI.  ``preview_url`` is the
    full URL the user should open — computed once here so the UI doesn't
    have to duplicate the ``<task_id>.{preview_domain}`` composition.
    """

    task_id: str
    vm_id: str
    port: int
    pid: int
    preview_url: str


@dataclass(frozen=True)
class _AgentStartReply:
    """Parsed agent ``StartDevServerResponse``.

    ``container_host`` + ``entrypoints_json`` are populated only in Model B
    (sysbox) preview — the agent relays the pooled port into the task container
    and reports its IP + the discovered web entry points (JSON). Both empty in
    host mode.
    """

    started_at: int
    pid: int
    container_host: str = ""
    entrypoints_json: str = ""


@dataclass
class StopDevServerResult:
    """Outcome of a Stop sequence.

    ``was_running`` mirrors agent's contract: True when an actual
    subprocess was terminated, False when the agent's registry had no
    entry for this task (idempotent stop).  ``exit_code`` is meaningful
    only when ``was_running=True``; agent convention is ``128 + signum``
    for signal-induced exits (Stop sends SIGTERM → typically 143).
    """

    task_id: str
    was_running: bool
    exit_code: int


@dataclass
class DevServerStatusResult:
    """Outcome of a status query.

    Mirrors the agent's ``DevServerStatus`` enum back to the workflow
    as a string for Temporal-history readability — workflows shouldn't
    have to import betterproto enums.  ``pid`` is non-zero when the
    agent has any record (RUNNING / STOPPED / CRASHED); zero for
    NOT_FOUND.
    """

    task_id: str
    # One of: "UNSPECIFIED", "NOT_FOUND", "RUNNING", "STOPPED", "CRASHED".
    status: str
    pid: int


@dataclass
class ReconcileDevServerResult:
    """Outcome of a per-row reconciliation pass (C-4).

    ``state_status_before`` and ``state_status_after`` let the workflow
    log + telemetry whether reconciliation actually flipped anything;
    True for ``state_changed`` when the durable row moved.
    """

    task_id: str
    agent_status: str  # mirror of DevServerStatus enum name
    state_status_before: str
    state_status_after: str
    state_changed: bool


@dataclass
class RunningDevServer:
    """Minimal (task_id, vm_id) pair surfaced to the reconciliation
    sweep workflow (T10.4.c.2.b).

    The sweep workflow iterates these to fire one ``reconcile_dev_server``
    activity per row.  Narrow shape so Temporal history stays compact
    even if a deployment has hundreds of running dev servers — the
    full ``DevServer`` row is fetched per-task by the reconcile
    activity if it needs more fields.
    """

    task_id: str
    vm_id: str


# ---------------------------------------------------------------------------
# RpcRequest builders — wrap the betterproto oneof, return JSON for
# dispatch_to_agent.  Pure functions, no I/O — easy to unit-test.
# ---------------------------------------------------------------------------


def build_start_dev_server_rpc_request(
    *,
    request_id: str,
    task_id: str,
    command: str,
    port: int,
    env: dict[str, str] | None = None,
) -> str:
    """``RpcRequest.start_dev_server`` JSON for ``dispatch_to_agent``.

    ``port`` MUST be non-zero — Council allocates from the pool (C-1);
    passing zero would tell the agent to pick an ephemeral port and
    Caddy would route to the wrong number.  Caller (the activity) is
    expected to have run port allocation already.
    """
    return RpcRequest(
        request_id=request_id,
        start_dev_server=StartDevServerRequest(
            task_id=task_id,
            command=command,
            port=port,
            env=env or {},
        ),
    ).to_json()


def build_stop_dev_server_rpc_request(
    *,
    request_id: str,
    task_id: str,
) -> str:
    """``RpcRequest.stop_dev_server`` JSON for ``dispatch_to_agent``."""
    return RpcRequest(
        request_id=request_id,
        stop_dev_server=StopDevServerRequest(task_id=task_id),
    ).to_json()


def build_get_dev_server_status_rpc_request(
    *,
    request_id: str,
    task_id: str,
) -> str:
    """``RpcRequest.get_dev_server_status`` JSON for ``dispatch_to_agent``."""
    return RpcRequest(
        request_id=request_id,
        get_dev_server_status=GetDevServerStatusRequest(task_id=task_id),
    ).to_json()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now_epoch_seconds() -> int:
    """Single source of monotonic-ish time for state writes.

    Wrapped so tests can monkeypatch one symbol instead of chasing
    ``time.time`` across the module.  Returns int because both the
    proto field and the DB column are int64 epoch seconds.
    """
    return int(time.time())


def _new_request_id() -> str:
    """Mint a fresh RpcRequest correlation id.

    Each agent-bound RPC must have a unique id (T3.6.d).  We use UUID4
    hex so concurrent activities for the same task don't collide.
    Tests can monkeypatch by patching ``uuid.uuid4`` in this module's
    namespace.
    """
    return uuid.uuid4().hex


def _dev_server_status_name(status: DevServerStatus) -> str:
    """Stringify a ``DevServerStatus`` enum value for telemetry / result.

    Workflows shouldn't have to import the proto enum; surfaces as the
    enum's symbolic name (``"RUNNING"``, ``"NOT_FOUND"``, …).
    """
    # ``DevServerStatus`` is a betterproto.Enum; ``.name`` is the
    # canonical symbol.  Defensive fallback for unknown values (e.g.
    # if the agent ships a newer enum than this orchestrator knows).
    try:
        # ``.name`` is typed as Optional on betterproto enums but the
        # base ``enum.Enum`` always returns a str for a valid member;
        # default to the ``UNKNOWN(...)`` fallback only when ``name``
        # is somehow None.
        name = DevServerStatus(status).name
        return name or f"UNKNOWN({int(status)})"
    except (ValueError, TypeError):
        return f"UNKNOWN({int(status)})"


def _validate_env_port_consistency(
    env: dict[str, str], allocated_port: int,
) -> None:
    """Guard C-2: if the caller passes a ``PORT`` env, it MUST match
    the allocated port.

    Mismatch would route Caddy at ``allocated_port`` while the
    subprocess binds whatever ``env["PORT"]`` is — reverse-proxy
    hits a dead port → 502 to the user.  Raise non-retryable so the
    workflow surfaces the misconfiguration immediately.
    """
    if "PORT" not in env:
        return
    try:
        env_port = int(env["PORT"])
    except ValueError as exc:
        raise ApplicationError(
            f"env['PORT']={env['PORT']!r} is not an integer; C-2 "
            f"requires it to equal the allocated port {allocated_port}",
            type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
            non_retryable=True,
        ) from exc
    if env_port != allocated_port:
        raise ApplicationError(
            f"env['PORT']={env_port} disagrees with allocated port "
            f"{allocated_port}; C-2 requires equality or omit PORT to "
            f"let Council own port allocation",
            type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
            non_retryable=True,
        )


# ---------------------------------------------------------------------------
# Activity 1: list_running_dev_servers (C-4 sweep foundation)
# ---------------------------------------------------------------------------


@activity.defn
async def list_running_dev_servers() -> list[RunningDevServer]:
    """Return all (task_id, vm_id) pairs for ``status=running`` rows.

    Used by ``DevServerReconciliationSweepWorkflow`` (T10.4.c.2.b) to
    iterate the set of dev servers that *should* still be alive on
    their agent — the sweep then reconciles each one against the
    agent's actual in-memory registry.

    Intentionally narrow output (``RunningDevServer`` with only
    task_id + vm_id) to keep Temporal history compact even with
    hundreds of rows.  The reconciliation activity per row re-reads
    the full state row if it needs more fields.

    No filter by vm_id — the sweep is global, not per-VM.  A future
    optimisation could narrow to a single VM on agent-reconnect
    events (see T10.4.c.2.b followup), but for the periodic-sweep
    foundation, listing all running rows is simpler and the cost is
    one state-service round-trip per tick.

    Raises:
      grpclib.GRPCError: state-service transport failure.  Propagates
        so Temporal's retry policy can re-run the activity (the sweep
        workflow is fine to skip a tick if state-service is briefly
        unavailable — the next scheduled tick recovers).
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.list_dev_servers(
            ListDevServersRequest(status_filter=["running"]),
        )
    finally:
        await close_channel_safely(channel)
    return [
        RunningDevServer(task_id=ds.task_id, vm_id=ds.vm_id)
        for ds in resp.dev_servers
    ]


# ---------------------------------------------------------------------------
# Activity 2: allocate_dev_server_port (C-1 foundation)
# ---------------------------------------------------------------------------


@activity.defn
async def allocate_dev_server_port(vm_id: str) -> int:
    """Pick the lowest free port from the pool for ``vm_id``.

    Queries ``state.ListDevServers([starting, running])``, filters by
    ``vm_id`` (proto RPC has no vm_id filter — small N, local filter is
    cheap), collects in-use ports, picks the lowest unused integer in
    ``[port_range_start, port_range_end]``.

    "In use" means the durable row's status is ``starting`` or
    ``running``.  Stopped/crashed rows are intentionally NOT considered
    in-use — the agent has released the port and a new subprocess can
    bind it.  (Note: the row stays around for the UI to render exit_code
    until ``unregister_dev_server`` cleans it up; the activity-side
    Stop flow does call unregister, but a crashed row may linger until
    reconciliation.)

    Race window: two concurrent ``allocate`` calls can pick the same
    port because there's no DB-side reservation.  The agent's
    duplicate-Start protection (T10.4.a — ALREADY_EXISTS on PK
    collision) bounds the damage — the second Start fails with a
    distinguishable error and the workflow can retry allocation.
    Acceptable for the foundation; T10.4.c.2.followup could add a
    SELECT FOR UPDATE-style reservation if proves flaky.

    Raises:
      ApplicationError(DEV_SERVER_INVALID_ARG_ERROR_TYPE, non-retryable):
        ``vm_id`` is empty.
      ApplicationError(DEV_SERVER_PORT_POOL_EXHAUSTED_ERROR_TYPE,
        non-retryable): every port in the configured range is in use
        by a starting / running dev server on this VM.
      grpclib.GRPCError: state-service transport failure — propagates
        so Temporal's retry policy can retry the allocation.
    """
    if not vm_id:
        raise ApplicationError(
            "vm_id is required",
            type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
            non_retryable=True,
        )
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.list_dev_servers(
            ListDevServersRequest(status_filter=["starting", "running"]),
        )
    finally:
        await close_channel_safely(channel)
    used_ports = {
        ds.port for ds in resp.dev_servers
        if ds.vm_id == vm_id and ds.port != 0
    }
    start = settings.dev_server_port_range_start
    end = settings.dev_server_port_range_end
    for port in range(start, end + 1):
        if port not in used_ports:
            logger.info(
                "Allocated dev-server port %d on VM %s "
                "(used=%d, pool=%d..%d)",
                port, vm_id, len(used_ports), start, end,
            )
            return port
    raise ApplicationError(
        f"Dev-server port pool exhausted on VM {vm_id}: all "
        f"{end - start + 1} ports in [{start}, {end}] in use",
        type=DEV_SERVER_PORT_POOL_EXHAUSTED_ERROR_TYPE,
        non_retryable=True,
    )


# ---------------------------------------------------------------------------
# Activity 2: start_dev_server (C-1 + C-2 + C-3)
# ---------------------------------------------------------------------------


# C-3 polling: poll every 500 ms for up to 5 s.  Tighter intervals
# would spam the agent for minimal gain; looser would miss the typical
# Node/Django startup window where a real bind happens within 1-2 s.
# Total deadline mirrors the T10.4.a docstring's "~5 seconds" pin.
_BIND_VERIFICATION_TIMEOUT_SECONDS = 5.0
_BIND_VERIFICATION_POLL_INTERVAL_SECONDS = 0.5


@activity.defn
async def start_dev_server(
    task_id: str,
    vm_id: str,
    command: str,
    port: int,
    env: dict[str, str] | None = None,
) -> StartDevServerResult:
    """Full Start sequence per C-1 + C-2 + C-3.

    ``port`` MUST be non-zero — Council owns allocation (C-1); caller
    runs ``allocate_dev_server_port`` first.  ``env`` mapping is
    optional; when populated, MUST satisfy C-2 (no PORT or PORT ==
    allocated port).

    Sequence (see module docstring for prose):
      1. Validate inputs + C-2 PORT consistency.
      2. Fetch ``vm_host`` from state-service.
      3. ``RegisterDevServer(status=starting)``.
      4. Dispatch ``StartDevServerRequest`` to agent.
      5. Poll ``GetDevServerStatus`` for up to 5 s (C-3).
      6. Register Caddy route.
      7. ``UpdateDevServerStatus(status=running)``.

    Any failure after step 3 best-effort-cleans the state row + Caddy
    route so retry sees a clean slate.

    Raises:
      ApplicationError (non-retryable) for input / VM-host / bind
        failures.  ``DEV_SERVER_BIND_FAILED_ERROR_TYPE`` carries the
        agent's reported exit_code + error_message via the error's
        ``details`` payload so the workflow can surface it to the UI.
      grpclib.GRPCError on transport failures — propagates for
        Temporal retry to decide.
      CaddyAdminError on Caddy admin API failure (wrapped into
        non-retryable ApplicationError for 4xx, propagates 5xx for
        retry).
    """
    if not task_id:
        raise ApplicationError(
            "task_id is required",
            type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
            non_retryable=True,
        )
    if not vm_id:
        raise ApplicationError(
            "vm_id is required",
            type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
            non_retryable=True,
        )
    if not command:
        raise ApplicationError(
            "command is required",
            type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
            non_retryable=True,
        )
    if port == 0:
        raise ApplicationError(
            "port must be non-zero — Council owns allocation (C-1); "
            "call allocate_dev_server_port first",
            type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
            non_retryable=True,
        )
    env_map = dict(env) if env else {}
    _validate_env_port_consistency(env_map, port)

    # Step 2: vm_host from state-service.
    vm_host = await _get_vm_host(vm_id)

    started_at = _now_epoch_seconds()
    try:
        # Step 3: dispatch Start to agent. In Model B the agent brings the task
        # container's stack up + relays the pooled port; the reply carries the
        # container IP + discovered entry points to persist.
        agent_reply = await _dispatch_start(
            task_id=task_id, vm_id=vm_id, command=command,
            port=port, env=env_map,
        )

        # Step 4: bind-verification window (C-3).
        final_status, final_pid, error_detail = await _poll_until_running(
            task_id=task_id, vm_id=vm_id,
        )
        if final_status != "RUNNING":
            # CRASHED within the window OR timed out still STARTING.
            # error_detail carries the agent's reason when CRASHED; for
            # timeout we synthesise one.
            raise ApplicationError(
                f"Dev server did not reach RUNNING within "
                f"{_BIND_VERIFICATION_TIMEOUT_SECONDS:.0f}s "
                f"(final agent status: {final_status}). "
                f"Reason: {error_detail or '(no detail reported)'}",
                type=DEV_SERVER_BIND_FAILED_ERROR_TYPE,
                non_retryable=True,
            )

        # Step 5: durable row in status=starting — written ONCE here (after
        # bind-verification) with the agent's real pid + the Model B container
        # fields, so there is no pid=0 placeholder and no second write to carry
        # container_host/entrypoints. A crash before this point left no row, so
        # cleanup's unregister is a harmless no-op.
        await _register_dev_server_row(
            task_id=task_id, vm_id=vm_id, port=port,
            pid=final_pid or agent_reply.pid, started_at=started_at,
            container_host=agent_reply.container_host,
            entrypoints_json=agent_reply.entrypoints_json,
        )

        # Step 6: Caddy route.  vm_host is already validated non-empty
        # by _get_vm_host.  CaddyAdminError on 4xx → wrap non-retryable;
        # on 5xx → propagate as retryable so Temporal can retry the
        # whole activity.
        try:
            await register_preview_route(
                task_id=task_id,
                vm_host=vm_host,
                port=port,
                admin_url=settings.caddy_admin_url,
                preview_domain=settings.preview_domain,
                # T10.3: when configured, every per-task route gets a
                # forward_auth handler in front of reverse_proxy.  Empty
                # string → None → foundation-only routing (no gate),
                # matching the backward-compat path documented in
                # caddy_admin._build_route_json.
                auth_upstream=settings.preview_auth_upstream or None,
            )
        except CaddyAdminError as exc:
            if exc.status_code is not None and 400 <= exc.status_code < 500:
                raise ApplicationError(
                    f"Caddy admin rejected route registration: {exc}",
                    type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
                    non_retryable=True,
                ) from exc
            raise

        # Step 7: flip durable row to running with the real pid +
        # started_at echo (the Register call wrote pid=0 placeholder).
        # NB: state-service UpdateDevServerStatus does not let us flip
        # pid or started_at; those were locked at Register.  This is a
        # deliberate schema choice (T10.4.b) — pid is diagnostic only,
        # and "agent-reported PID" can be recovered via GetDevServerStatus
        # if anyone needs it later.  The pid we hold here is for the
        # result dataclass.
        #
        # T10.4.followup-e: the ``expected_from_statuses=("starting",)``
        # guard refuses the flip if the row left ``starting`` between
        # Step 3 and now (parallel Stop deleted it, sweep transitioned
        # to crashed, …).  Gate firing → raise so the except branch
        # below runs cleanup — we cannot leave a half-set-up dev server
        # behind.
        flipped = await _update_dev_server_status(
            task_id=task_id, status="running",
            exit_code=0, error_message="",
            expected_from_statuses=("starting",),
        )
        if not flipped:
            raise ApplicationError(
                f"Dev server row for task {task_id} left ``starting`` "
                f"before bind-verification flip; a concurrent Stop or "
                f"reconciliation sweep changed the state.",
                type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
                non_retryable=True,
            )

    except BaseException:
        # Best-effort cleanup.  Order: Caddy first (might not exist),
        # then state row.  Failures during cleanup are logged but do
        # NOT mask the original error.
        await _cleanup_failed_start(task_id=task_id)
        raise

    preview_port = f":{settings.preview_port}" if settings.preview_port else ""
    preview_url = (
        f"{settings.preview_scheme}://{task_id}.{settings.preview_domain}{preview_port}"
    )
    logger.info(
        "Dev server started: task=%s vm=%s port=%d pid=%d url=%s",
        task_id, vm_id, port, final_pid, preview_url,
    )
    # The recorded started_at on the durable row is our local one;
    # surface that in the result so it agrees with what the UI will
    # read back from state-service.
    logger.debug(
        "Agent-reported started_at for task=%s: %d (durable row used %d)",
        task_id, agent_reply.started_at, started_at,
    )
    return StartDevServerResult(
        task_id=task_id, vm_id=vm_id, port=port, pid=final_pid,
        preview_url=preview_url,
    )


# ---------------------------------------------------------------------------
# Activity 3: stop_dev_server
# ---------------------------------------------------------------------------


@activity.defn
async def stop_dev_server(
    task_id: str, vm_id: str,
) -> StopDevServerResult:
    """Tear-down sequence: Caddy → agent → state.

    Idempotent end-to-end: missing Caddy route (404), missing agent
    registry entry (``was_running=False``), and missing state row
    (``deleted=False``) all surface as "the task already has no live
    dev server", which is the desired post-condition of Stop.

    Order matters — unregister Caddy FIRST so a partial failure leaves
    no stale route pointing at a dying subprocess.

    Raises:
      ApplicationError (non-retryable) on input failure.
      grpclib.GRPCError / CaddyAdminError on infrastructure failure —
        propagates so Temporal retry decides.
    """
    if not task_id:
        raise ApplicationError(
            "task_id is required",
            type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
            non_retryable=True,
        )
    if not vm_id:
        raise ApplicationError(
            "vm_id is required",
            type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
            non_retryable=True,
        )

    # Step 1: Caddy unregister.  caddy_admin treats 404 as idempotent
    # so a Caddy restart (which drops runtime routes) doesn't break
    # this path.
    try:
        await unregister_preview_route(
            task_id=task_id,
            admin_url=settings.caddy_admin_url,
        )
    except CaddyAdminError as exc:
        # 5xx → propagate so Temporal retries.  4xx other than 404 is
        # unexpected (we never POST an invalid id to /id/<id>); surface
        # as non-retryable since retry won't help.
        if exc.status_code is not None and 400 <= exc.status_code < 500:
            raise ApplicationError(
                f"Caddy admin rejected route unregistration: {exc}",
                type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
                non_retryable=True,
            ) from exc
        raise

    # Step 2: agent.StopDevServer.
    rpc_request_json = build_stop_dev_server_rpc_request(
        request_id=_new_request_id(), task_id=task_id,
    )
    dispatch_result = await dispatch_to_agent(vm_id, rpc_request_json)
    if dispatch_result.error:
        # Agent reported an op-level failure (e.g. handler raised).
        # Propagate as non-retryable — the agent's contract is clear,
        # retry won't help.
        raise ApplicationError(
            f"agent.StopDevServer failed: {dispatch_result.error}",
            type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
            non_retryable=True,
        )
    rpc_response = parse_rpc_response(
        dispatch_result.rpc_response_json,
        error_type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
    )
    stop_response = rpc_response.stop_dev_server
    if stop_response is None:
        raise ApplicationError(
            "agent.StopDevServer reply missing stop_dev_server oneof branch",
            type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
            non_retryable=True,
        )
    was_running = bool(stop_response.was_running)
    exit_code = int(stop_response.exit_code)

    # Step 3: state row.
    await _unregister_dev_server_row(task_id=task_id)

    logger.info(
        "Dev server stopped: task=%s vm=%s was_running=%s exit_code=%d",
        task_id, vm_id, was_running, exit_code,
    )
    return StopDevServerResult(
        task_id=task_id, was_running=was_running, exit_code=exit_code,
    )


# ---------------------------------------------------------------------------
# Activity 4: get_dev_server_status
# ---------------------------------------------------------------------------


@activity.defn
async def get_dev_server_status(
    task_id: str, vm_id: str,
) -> DevServerStatusResult:
    """Pass-through query to the agent's in-memory registry.

    The agent's response is the source of truth for "is the subprocess
    actually alive right now" — the durable row is a write-ahead log
    that can lag (e.g. between agent restart and the next
    reconciliation pass).

    Does NOT mutate state.  Use ``reconcile_dev_server`` when the
    caller wants the durable row updated based on what the agent
    reports.

    Raises:
      ApplicationError (non-retryable) on input failure.
      grpclib.GRPCError on agent-gateway transport failure — propagates.
    """
    if not task_id:
        raise ApplicationError(
            "task_id is required",
            type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
            non_retryable=True,
        )
    if not vm_id:
        raise ApplicationError(
            "vm_id is required",
            type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
            non_retryable=True,
        )
    rpc_request_json = build_get_dev_server_status_rpc_request(
        request_id=_new_request_id(), task_id=task_id,
    )
    dispatch_result = await dispatch_to_agent(vm_id, rpc_request_json)
    if dispatch_result.error:
        raise ApplicationError(
            f"agent.GetDevServerStatus failed: {dispatch_result.error}",
            type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
            non_retryable=True,
        )
    rpc_response = parse_rpc_response(
        dispatch_result.rpc_response_json,
        error_type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
    )
    status_response = rpc_response.get_dev_server_status
    if status_response is None:
        raise ApplicationError(
            "agent.GetDevServerStatus reply missing oneof branch",
            type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
            non_retryable=True,
        )
    status_name = _dev_server_status_name(status_response.status)
    return DevServerStatusResult(
        task_id=task_id,
        status=status_name,
        pid=int(status_response.pid),
    )


# ---------------------------------------------------------------------------
# Activity 5: reconcile_dev_server (C-4)
# ---------------------------------------------------------------------------


@activity.defn
async def reconcile_dev_server(
    task_id: str, vm_id: str,
) -> ReconcileDevServerResult:
    """Per-row reconciliation: align durable row + Caddy route with the
    agent's in-memory truth.

    Called by the C-4 trigger workflow (T10.4.c.2.b) after an agent
    reconnect, iterating ``state.ListDevServers([running])``.  Also
    callable on-demand by the UI's "force reconcile" button when one
    lands.

    Decision matrix (agent_status → action):
      * RUNNING: no-op.  Durable row is presumed already ``running``;
        Caddy route is presumed registered.  Returns ``state_changed=False``.
      * STOPPED: clean exit.  Tear down Caddy, flip state to ``stopped``.
      * CRASHED: dirty exit.  Tear down Caddy, flip state to ``crashed``.
      * NOT_FOUND: agent restarted since the row was written (in-memory
        registry doesn't survive).  Tear down Caddy, flip state to
        ``crashed`` with error_message indicating the cause.

    All Caddy unregister + state update operations are idempotent so
    re-running reconciliation on an already-reconciled row is safe.

    Returns the before/after state status pair so the trigger workflow
    can log + telemetry the transitions.

    Raises:
      ApplicationError (non-retryable) on input failure.
      grpclib.GRPCError / CaddyAdminError on infra failure — propagates.
    """
    if not task_id:
        raise ApplicationError(
            "task_id is required",
            type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
            non_retryable=True,
        )
    if not vm_id:
        raise ApplicationError(
            "vm_id is required",
            type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
            non_retryable=True,
        )

    # Read durable row first so we can report state_status_before
    # accurately.  NOT_FOUND on the state side means there's nothing
    # to reconcile (durable row already gone) — return early.
    state_status_before = await _get_dev_server_state_status(task_id=task_id)
    if state_status_before is None:
        return ReconcileDevServerResult(
            task_id=task_id, agent_status="UNKNOWN",
            state_status_before="(no row)",
            state_status_after="(no row)",
            state_changed=False,
        )

    # Ask the agent.
    status = await get_dev_server_status(task_id=task_id, vm_id=vm_id)
    agent_status = status.status

    if agent_status == "RUNNING":
        # Healthy — no-op.
        return ReconcileDevServerResult(
            task_id=task_id, agent_status=agent_status,
            state_status_before=state_status_before,
            state_status_after=state_status_before,
            state_changed=False,
        )

    # Anything else — tear down Caddy + flip state.  Map agent status
    # to state-status:
    #   NOT_FOUND  → "crashed"  (agent restarted)
    #   CRASHED    → "crashed"
    #   STOPPED    → "stopped"
    #   UNSPECIFIED → "crashed"  (treat as failure — should never happen)
    new_state_status: str
    error_message: str
    if agent_status == "STOPPED":
        new_state_status = "stopped"
        error_message = ""
    elif agent_status == "NOT_FOUND":
        new_state_status = "crashed"
        error_message = "agent restart lost in-memory dev-server registry"
    else:
        # CRASHED or UNSPECIFIED.
        new_state_status = "crashed"
        error_message = f"agent reported {agent_status}"

    # Caddy first (idempotent on 404).
    try:
        await unregister_preview_route(
            task_id=task_id, admin_url=settings.caddy_admin_url,
        )
    except CaddyAdminError as exc:
        if exc.status_code is not None and 400 <= exc.status_code < 500:
            raise ApplicationError(
                f"Caddy admin rejected route unregistration during "
                f"reconciliation: {exc}",
                type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
                non_retryable=True,
            ) from exc
        raise

    # State flip — exit_code unknown from this path; pass 0 (servicer
    # writes NULL for non-terminal status, but new_state_status here
    # IS terminal, so 0 is written).  This is a known gap: if a future
    # T10.x adds exit-code propagation to GetDevServerStatus (the
    # agent has it cached), we should thread it through here.
    await _update_dev_server_status(
        task_id=task_id, status=new_state_status,
        exit_code=0, error_message=error_message,
    )

    logger.info(
        "Reconciled dev server: task=%s vm=%s agent=%s "
        "state %s → %s",
        task_id, vm_id, agent_status,
        state_status_before, new_state_status,
    )
    return ReconcileDevServerResult(
        task_id=task_id, agent_status=agent_status,
        state_status_before=state_status_before,
        state_status_after=new_state_status,
        state_changed=True,
    )


# ---------------------------------------------------------------------------
# Internal helpers — state-service calls
# ---------------------------------------------------------------------------


async def _get_vm_host(vm_id: str) -> str:
    """Read ``vm_host`` from state-service.

    Empty string → ``DEV_SERVER_VM_HOST_MISSING_ERROR_TYPE``
    non-retryable (operator must register the VM's network address
    via the Settings → VMs UI / install-script).
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        try:
            resp = await stub.get_developer_vm(
                GetDeveloperVmRequest(vm_id=vm_id),
            )
        except grpclib.GRPCError as exc:
            if exc.status == grpclib.const.Status.NOT_FOUND:
                raise ApplicationError(
                    f"VM {vm_id} not found in state-service",
                    type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
                    non_retryable=True,
                ) from exc
            raise
    finally:
        await close_channel_safely(channel)
    vm_host = resp.vm.vm_host  # empty string sentinel for NULL (T10.4.c.0)
    if not vm_host:
        raise ApplicationError(
            f"VM {vm_id} has no vm_host registered — operator must "
            f"set the VM's network address (Settings → VMs) before "
            f"starting a dev server",
            type=DEV_SERVER_VM_HOST_MISSING_ERROR_TYPE,
            non_retryable=True,
        )
    return vm_host


async def _register_dev_server_row(
    *, task_id: str, vm_id: str, port: int, pid: int,
    started_at: int, container_host: str = "", entrypoints_json: str = "",
) -> None:
    """Insert the ``dev_server`` row in status=starting.

    ``container_host`` / ``entrypoints_json`` are the Model B (sysbox) preview
    fields echoed from the agent's StartDevServerResponse; empty in host mode
    (state-service maps empty → NULL).
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        await stub.register_dev_server(
            RegisterDevServerRequest(
                task_id=task_id, vm_id=vm_id, port=port,
                pid=pid, started_at=started_at,
                container_host=container_host,
                entrypoints_json=entrypoints_json,
            ),
        )
    finally:
        await close_channel_safely(channel)


async def _update_dev_server_status(
    *,
    task_id: str,
    status: str,
    exit_code: int,
    error_message: str,
    expected_from_statuses: tuple[str, ...] = (),
) -> bool:
    """Conditionally flip ``dev_server.status`` durably.

    ``expected_from_statuses`` is forwarded to state-service as the
    L1 state-machine guard (T10.4.followup-e).  Empty tuple = no gate
    (back-compat: reconciliation sweep, success-path flips that don't
    need the safety net).  Returns ``True`` when the write landed,
    ``False`` when the state-machine gate fired (caller decides retry
    vs. give-up).
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.update_dev_server_status(
            UpdateDevServerStatusRequest(
                task_id=task_id, status=status,
                exit_code=exit_code, error_message=error_message,
                expected_from_statuses=list(expected_from_statuses),
            ),
        )
    finally:
        await close_channel_safely(channel)
    return not resp.not_in_expected_state


async def _unregister_dev_server_row(
    *,
    task_id: str,
    expected_statuses: tuple[str, ...] = (),
) -> None:
    """Delete the ``dev_server`` row idempotently.

    ``expected_statuses`` is forwarded as the L1 conditional-delete gate
    (T10.4.followup-e) — empty tuple = unconditional delete
    (back-compat: Stop activity's normal path).  The Start activity's
    failure-cleanup passes ``("crashed",)`` so a parallel Stop's
    succesful delete is not silently overwritten by a stale cleanup.
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        await stub.unregister_dev_server(
            UnregisterDevServerRequest(
                task_id=task_id,
                expected_statuses=list(expected_statuses),
            ),
        )
    finally:
        await close_channel_safely(channel)


async def _get_dev_server_state_status(*, task_id: str) -> str | None:
    """Read ``dev_server.status`` from state-service.

    Returns None when no row exists (NOT_FOUND from state-service).
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        try:
            resp = await stub.get_dev_server(
                GetDevServerRequest(task_id=task_id),
            )
        except grpclib.GRPCError as exc:
            if exc.status == grpclib.const.Status.NOT_FOUND:
                return None
            raise
    finally:
        await close_channel_safely(channel)
    return resp.dev_server.status


# ---------------------------------------------------------------------------
# Internal helpers — agent dispatch
# ---------------------------------------------------------------------------


async def _dispatch_start(
    *, task_id: str, vm_id: str, command: str, port: int,
    env: dict[str, str],
) -> _AgentStartReply:
    """Dispatch ``StartDevServerRequest`` to the agent and parse the reply.

    Returns the agent-reported started_at + pid + (Model B) container_host +
    the discovered entry points serialised to JSON. Raises on agent op-level
    error or transport failure.
    """
    rpc_request_json = build_start_dev_server_rpc_request(
        request_id=_new_request_id(), task_id=task_id,
        command=command, port=port, env=env,
    )
    dispatch_result = await dispatch_to_agent(vm_id, rpc_request_json)
    if dispatch_result.error:
        raise ApplicationError(
            f"agent.StartDevServer failed: {dispatch_result.error}",
            type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
            non_retryable=True,
        )
    rpc_response = parse_rpc_response(
        dispatch_result.rpc_response_json,
        error_type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
    )
    start_response = rpc_response.start_dev_server
    if start_response is None:
        raise ApplicationError(
            "agent.StartDevServer reply missing start_dev_server oneof branch",
            type=DEV_SERVER_INVALID_ARG_ERROR_TYPE,
            non_retryable=True,
        )
    started_at_ts = start_response.started_at
    # proto Timestamp → epoch seconds.  Ignore nanos (agent reports
    # whole seconds at spawn time).
    return _AgentStartReply(
        started_at=int(started_at_ts.seconds) if started_at_ts else 0,
        pid=int(start_response.pid),
        container_host=start_response.container_host or "",
        entrypoints_json=_entrypoints_to_json(start_response.entrypoints),
    )


def _entrypoints_to_json(entrypoints: list) -> str:
    """Serialise the agent's repeated ``DevServerEntrypoint`` → a JSON array the
    state row stores verbatim and api-gateway parses for the UI. Empty list →
    "" (host mode → NULL in the DB)."""
    if not entrypoints:
        return ""
    return json.dumps([
        {
            "service": e.service,
            "port": int(e.port),
            "name": e.name,
            "path": e.path or "/",
            "primary": bool(e.primary),
        }
        for e in entrypoints
    ])


async def _poll_until_running(
    *, task_id: str, vm_id: str,
) -> tuple[str, int, str]:
    """C-3 bind-verification poll.

    Returns (final_status_name, pid, error_message) when one of:
      * agent reports RUNNING → ("RUNNING", pid, "")
      * agent reports CRASHED → ("CRASHED", pid, error_detail)
      * total deadline expired still STARTING/UNSPECIFIED →
        ("STARTING", pid, "bind-verification timeout")

    The polling cadence + total deadline are tunables on this module
    (``_BIND_VERIFICATION_*``) — see module docstring for rationale.
    Heartbeats are NOT emitted here because the activity's own
    ``start_to_close_timeout`` should be set by the caller-workflow
    to accommodate ~10s (5s poll + buffer for dispatch + Caddy + state).

    Uses ``time.monotonic()`` for the deadline so the calculation is
    immune to wall-clock changes mid-poll (NTP sync, manual operator
    adjustment).  Earlier draft used ``asyncio.get_event_loop().time()``
    which is deprecated in Python 3.12+ when no loop is running and
    couples this helper to whichever event loop happens to be active.
    """
    deadline = time.monotonic() + _BIND_VERIFICATION_TIMEOUT_SECONDS
    last_status = "UNSPECIFIED"
    last_pid = 0
    while True:
        # Each poll is its own dispatch_to_agent call.  No agent-side
        # cost is incurred when status is RUNNING (the agent just
        # checks proc.returncode is None and replies).
        status_result = await get_dev_server_status(
            task_id=task_id, vm_id=vm_id,
        )
        last_status = status_result.status
        last_pid = status_result.pid
        if last_status == "RUNNING":
            return ("RUNNING", last_pid, "")
        if last_status == "CRASHED":
            # We don't have the agent's error_message exposed in the
            # GetDevServerStatusResponse — the agent's
            # _ProcessHandle.error_message cache could be surfaced in
            # a future proto field.  For now, synthesise a generic
            # reason; the actual subprocess stderr is in
            # ``docker logs council-agent``.
            return (
                "CRASHED", last_pid,
                "subprocess exited within the bind-verification window",
            )
        if time.monotonic() >= deadline:
            return (
                last_status, last_pid,
                f"bind-verification window of "
                f"{_BIND_VERIFICATION_TIMEOUT_SECONDS:.0f}s expired with "
                f"agent status still {last_status}",
            )
        await asyncio.sleep(_BIND_VERIFICATION_POLL_INTERVAL_SECONDS)


async def _cleanup_failed_start(*, task_id: str) -> None:
    """Best-effort teardown after a failed Start.

    Order: Caddy → state row.  Each step swallows its own exception so
    a failure here can NOT mask the original Start failure that
    triggered cleanup.
    """
    try:
        await unregister_preview_route(
            task_id=task_id, admin_url=settings.caddy_admin_url,
        )
    except Exception:  # noqa: BLE001 — cleanup is best-effort
        logger.exception(
            "Caddy unregister during failed-Start cleanup failed "
            "(task=%s); continuing with state cleanup",
            task_id,
        )
    try:
        # T10.4.followup-e: gate on ``starting``/``crashed`` so a
        # parallel Stop that already cleaned up to ``not_registered``
        # (or transitioned to ``running`` somehow) doesn't get its
        # work overwritten by stale cleanup.  Empty-result is the
        # idempotent path (no row → nothing to do).
        await _unregister_dev_server_row(
            task_id=task_id, expected_statuses=("starting", "crashed"),
        )
    except Exception:  # noqa: BLE001 — cleanup is best-effort
        logger.exception(
            "state.UnregisterDevServer during failed-Start cleanup "
            "failed (task=%s); manual cleanup may be required",
            task_id,
        )


__all__ = [
    "DEV_SERVER_BIND_FAILED_ERROR_TYPE",
    "DEV_SERVER_INVALID_ARG_ERROR_TYPE",
    "DEV_SERVER_PORT_POOL_EXHAUSTED_ERROR_TYPE",
    "DEV_SERVER_VM_HOST_MISSING_ERROR_TYPE",
    "DevServerStatusResult",
    "ReconcileDevServerResult",
    "RunningDevServer",
    "StartDevServerResult",
    "StopDevServerResult",
    "allocate_dev_server_port",
    "build_get_dev_server_status_rpc_request",
    "build_start_dev_server_rpc_request",
    "build_stop_dev_server_rpc_request",
    "get_dev_server_status",
    "list_running_dev_servers",
    "reconcile_dev_server",
    "start_dev_server",
    "stop_dev_server",
]
