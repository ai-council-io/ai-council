"""``StartDevServer`` / ``StopDevServer`` / ``GetDevServerStatus`` op handlers
(T10.4.a, ADR-025, P10 Dev server preview).

Spawn a long-running dev-server subprocess in the task's stand
directory, track its PID + port, expose status snapshots, and tear
the process group down on Stop.

Lifecycle (per-task, in-memory)
-------------------------------

The agent keeps a single :class:`DevServerRegistry` for the lifetime
of the agent process.  Each ``StartDevServer`` registers an entry
keyed by ``task_id``; ``StopDevServer`` / GetDevServerStatus look up
by the same key.

Three terminal states (from :class:`DevServerStatus` proto enum):
  * RUNNING  — subprocess is alive (poll returns ``None``)
  * STOPPED  — subprocess exited with code 0 (clean shutdown)
  * CRASHED  — non-zero exit OR signal exit (rc < 0 → 128+signum)

Plus NOT_FOUND when the agent has no entry for the requested task —
e.g. the agent restarted (in-memory registry does not survive), the
task was never started, or the orchestrator already called Stop.

Reconciliation on agent restart
-------------------------------

T10.4.c orchestrator activity polls ``GetDevServerStatus`` for every
``dev_server`` row in the state-service registry after an agent
reconnect.  NOT_FOUND on a row the state-service still has marked
``running`` is the signal to (a) tear down the Caddy reverse-proxy
route via admin API, (b) flip the state-service row to ``crashed``,
and (c) optionally show the operator a "dev server lost on agent
restart" toast.  In-memory PID tracking is intentional: persisting
PIDs would tempt callers to trust them across process boundaries
when they aren't meaningful (the original process is gone).

Subprocess hygiene
------------------

Same shape as :mod:`council_agent.handlers.exec`:
  * ``start_new_session=True`` puts the subprocess in its own process
    group so SIGTERM/SIGKILL can target every child it spawned.
  * Working directory is ``<work_dir>/task-<task_id>`` — same
    convention as Clone/Exec/Commit/GetDiff.
  * stdout/stderr are pulled with PIPE so the agent's process tree
    doesn't accumulate orphan FDs across many dev-server cycles.
    Lines are forwarded to the agent's structlog logger (visible via
    ``docker logs council-agent``); UI-side log streaming is deferred
    to a follow-up — the foundation just needs the proxy to forward
    requests, not show server logs in the workspace yet.
  * On Stop: SIGTERM the process group, wait
    :data:`_SIGKILL_GRACE_SECONDS`, then SIGKILL as a last resort.

Path-traversal guard
--------------------

``task_id`` is interpolated into a filesystem path AND into the
registry key.  Defence in depth: the same ``[A-Za-z0-9_-]+`` regex
that :mod:`council_agent.handlers.delete_task` /
:mod:`council_agent.handlers.exec` use applies here too, plus a
post-resolve ``relative_to(work_dir)`` check.

Command whitelist
-----------------

DEFERRED: ``StartDevServer.command`` is operator-supplied (or runner-
supplied via T10.4.d) and not vetted against a whitelist in this
foundation cut.  ``Exec`` enforces a whitelist because it's a one-shot
hatch from chat; dev-server commands tend to be vendor-specific
(``npm run dev``, ``python manage.py runserver``, ``pnpm dev``,
``rails s``, ``hugo serve``, etc.) and a static whitelist would either
miss real use cases or grow into permissive ``.*``.  T10.4.d will gate
on api-gateway side via session auth + project membership.

Port-binding verification — operator's responsibility (T10.4.c)
---------------------------------------------------------------

This handler does NOT verify that the subprocess actually binds to
``request.port``.  Reasons:

  * Bind happens asynchronously after spawn; a sleep-and-check
    introduces an arbitrary delay + flakiness.
  * Dev servers vary wildly in startup time (~10 ms for ``python -m
    http.server``, several seconds for ``next dev``).
  * A bind failure (port taken) typically causes the subprocess to
    exit non-zero shortly after — ``GetDevServerStatus`` then reports
    ``CRASHED`` with the exit code, which is the right operator
    signal.

T10.4.c orchestrator activity is therefore responsible for:
  1. Choosing a free port (Council-side pool, not the agent).
  2. After ``StartDevServer`` returns, polling ``GetDevServerStatus``
     for a short window (a few seconds) before registering the Caddy
     route, so a subprocess that fails to bind is caught before the
     reverse-proxy starts pointing at a dead port.
  3. On ``CRASHED`` within the initial window: tear down the row,
     surface the error to the UI, do NOT register a Caddy route.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import shlex
import signal
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    DevServerEntrypoint,
    DevServerStatus,
    GetDevServerStatusRequest,
    GetDevServerStatusResponse,
    StartDevServerRequest,
    StartDevServerResponse,
    StopDevServerRequest,
    StopDevServerResponse,
)
from ai_council_proto.ai_council.common.v1 import Timestamp

from council_agent import workspace_container as wc
from council_agent.task_id_validation import validate_task_id
from council_agent.tcp_relay import relay_argv

logger = structlog.get_logger(__name__)

# Grace period between SIGTERM and SIGKILL when Stop tears down a
# subprocess (mirror of :data:`exec._SIGKILL_GRACE_SECONDS`).  Five
# seconds is long enough for well-behaved dev servers (e.g. webpack
# devserver, vite, uvicorn) to flush their port + exit cleanly and
# short enough to bound a worst-case Stop call.
_SIGKILL_GRACE_SECONDS = 5.0

# Upper bound on the port range we accept.  Privileged ports (<1024)
# are forbidden — council-agent runs unprivileged on the VM and would
# fail to bind anyway; explicit rejection lets us surface a clear
# error rather than the OS's permission-denied.  65535 is the IANA
# upper bound.
_MIN_PORT = 1024
_MAX_PORT = 65535


@dataclass
class _ProcessHandle:
    """Per-task subprocess state held in the in-memory registry.

    Lives only as long as the agent process.  T10.4.c reconciliation
    loop is the durable source of truth on the Council side; this
    struct just lets the agent answer Stop / GetStatus quickly without
    re-spawning anything.
    """

    proc: asyncio.subprocess.Process
    port: int
    started_at_unix: float
    # Model B only: the task container's IP the relay forwards to + the full
    # discovered entry-point map. Empty in host mode.
    container_host: str = ""
    entrypoints: list[DevServerEntrypoint] = field(default_factory=list)
    # Populated when the subprocess exits.  ``None`` while still running.
    # We capture this from ``proc.returncode`` on the first reap so
    # subsequent GetStatus calls return a stable value even though
    # ``proc.returncode`` would also keep returning the same int — the
    # explicit cache lets us answer without touching the subprocess
    # at all, useful when running in a constrained event loop.
    exit_code: int | None = None
    # Background log-pump tasks; cancelled on Stop so they don't
    # outlive the subprocess.
    pump_tasks: list[asyncio.Task[None]] = field(default_factory=list)


class DevServerRegistry:
    """In-memory ``task_id → _ProcessHandle`` map.

    Not threadsafe — the agent's event loop is single-threaded and all
    accesses go through async handler entry points.  If a future
    multi-loop deployment changes that, switch to an ``asyncio.Lock``-
    guarded shape.
    """

    def __init__(self) -> None:
        self._handles: dict[str, _ProcessHandle] = {}

    def get(self, task_id: str) -> _ProcessHandle | None:
        return self._handles.get(task_id)

    def put(self, task_id: str, handle: _ProcessHandle) -> None:
        self._handles[task_id] = handle

    def pop(self, task_id: str) -> _ProcessHandle | None:
        return self._handles.pop(task_id, None)

    def __contains__(self, task_id: str) -> bool:
        return task_id in self._handles


@dataclass
class StartDevServerOutcome:
    response: StartDevServerResponse
    error: str = ""


@dataclass
class StopDevServerOutcome:
    response: StopDevServerResponse
    error: str = ""


@dataclass
class GetDevServerStatusOutcome:
    response: GetDevServerStatusResponse
    error: str = ""


# --------------------------------------------------------------------------- #
# Handlers                                                                     #
# --------------------------------------------------------------------------- #


async def start_dev_server(
    request: StartDevServerRequest,
    *,
    work_dir: Path,
    registry: DevServerRegistry,
    sysbox: bool = False,
) -> StartDevServerOutcome:
    """Spawn a dev-server subprocess in the task's stand directory.

    In Model B (``sysbox=True``) the worker's app runs inside the per-task
    container, so instead of spawning ``command`` we bring the container's
    compose stack up (``workspace-env up``), discover its web entry points, and
    spawn a VM-host TCP relay that forwards ``request.port`` →
    ``<container_ip>:<primary_entrypoint_port>``. Council's Caddy route + the
    state-service row + the reconciliation sweep then behave identically to host
    mode (the relay IS the tracked subprocess).
    """
    task_id_err = validate_task_id(request.task_id)
    if task_id_err is not None:
        return StartDevServerOutcome(
            StartDevServerResponse(), error=task_id_err,
        )

    # ``command`` is host-mode-only — in Model B the worker's compose stack is
    # what gets previewed, so the command is irrelevant.
    command = request.command.strip()
    if not sysbox and not command:
        return StartDevServerOutcome(
            StartDevServerResponse(), error="command is required",
        )

    # T10.4.a does not implement ephemeral port allocation — the agent
    # has no clean way to reserve a port WITHOUT racing the subprocess
    # binding it (asyncio's getsockname trick leaks the listener).
    # T10.4.c is the right place to pick a port from a Council-side
    # pool and pass it in.  Reject 0 with a clear message instead of
    # silently spawning on the wrong port.  In Model B this port is the
    # VM-host port the relay binds.
    if request.port == 0:
        return StartDevServerOutcome(
            StartDevServerResponse(),
            error=(
                "port is required (T10.4.a does not allocate ephemeral "
                "ports; T10.4.c orchestrator chooses from a port pool)"
            ),
        )
    if request.port < _MIN_PORT or request.port > _MAX_PORT:
        return StartDevServerOutcome(
            StartDevServerResponse(),
            error=(
                f"port {request.port} out of range "
                f"({_MIN_PORT}..{_MAX_PORT}); privileged ports forbidden + "
                f"IANA-bounded"
            ),
        )

    # Duplicate-start protection.  Two concurrent StartDevServer calls
    # for the same task would otherwise leak the first subprocess
    # (its PID would be overwritten in the registry and no Stop would
    # ever reach it).  T10.4.c will avoid this on the Council side by
    # checking the state-service registry before dispatching, but the
    # agent enforces defence-in-depth here.
    existing = registry.get(request.task_id)
    if existing is not None and existing.exit_code is None:
        if sysbox:
            # Idempotent reclaim (Model B): a prior Start already spawned a live
            # relay for this task — e.g. one whose orchestrator dispatch timed
            # out on a slow first bring-up, leaving the agent's relay running but
            # no state row. Returning it (instead of erroring) lets a retry /
            # re-Start succeed so Council can (re)persist the row + Caddy route,
            # rather than leaving an unreclaimable orphan.
            logger.info(
                "StartDevServer: reclaiming existing container preview relay",
                task_id=request.task_id, pid=existing.proc.pid, port=existing.port,
            )
            return StartDevServerOutcome(
                StartDevServerResponse(
                    port=existing.port,
                    pid=existing.proc.pid,
                    started_at=_unix_to_timestamp(existing.started_at_unix),
                    container_host=existing.container_host,
                    entrypoints=existing.entrypoints,
                ),
            )
        return StartDevServerOutcome(
            StartDevServerResponse(),
            error=(
                f"task {request.task_id} already has a dev server running "
                f"(pid={existing.proc.pid}, port={existing.port}); "
                f"call StopDevServer first"
            ),
        )

    target_dir = (work_dir / f"task-{request.task_id}").resolve()
    work_dir_resolved = work_dir.resolve()
    try:
        target_dir.relative_to(work_dir_resolved)
    except ValueError:
        return StartDevServerOutcome(
            StartDevServerResponse(),
            error=(
                f"refusing to spawn: target path {target_dir} resolved "
                f"outside work_dir {work_dir_resolved}"
            ),
        )
    if not target_dir.exists():
        return StartDevServerOutcome(
            StartDevServerResponse(),
            error=f"task directory does not exist: {target_dir}",
        )

    # Model B: preview the worker's containerised stack via a VM-host relay
    # instead of spawning a host subprocess.
    if sysbox:
        return await _start_container_preview(
            request, target_dir=target_dir, registry=registry,
        )

    try:
        argv = shlex.split(command)
    except ValueError as exc:
        return StartDevServerOutcome(
            StartDevServerResponse(),
            error=f"command failed to parse: {exc}",
        )
    if not argv:
        return StartDevServerOutcome(
            StartDevServerResponse(), error="command parsed to empty argv",
        )

    # Build the subprocess environment.  Forward the agent's PATH /
    # HOME / USER / LANG so commands like ``npm`` / ``python`` can
    # find their interpreters and unicode-correct locale; layer the
    # caller-supplied ``env`` on top so they can set ``NODE_ENV``,
    # ``PORT``, ``PYTHONPATH``, etc.  Caller cannot override PATH /
    # HOME — those are operator-owned on the VM and overriding them
    # would surprise the next call.
    spawn_env = _build_env(extra=request.env, port=request.port)

    started_at_unix = time.time()
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(target_dir),
            env=spawn_env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        return StartDevServerOutcome(
            StartDevServerResponse(),
            error=f"executable not found: {argv[0]!r}: {exc}",
        )
    except OSError as exc:
        return StartDevServerOutcome(
            StartDevServerResponse(),
            error=f"failed to spawn subprocess: {exc}",
        )

    handle = _ProcessHandle(
        proc=proc, port=request.port, started_at_unix=started_at_unix,
    )
    # Background pumps drain stdout/stderr into structlog so the
    # subprocess doesn't block on full PIPE buffers (~64KiB each).
    # Cancellation lives in Stop / cleanup paths.
    assert proc.stdout is not None  # noqa: S101 — PIPEd above
    assert proc.stderr is not None  # noqa: S101 — PIPEd above
    handle.pump_tasks = [
        asyncio.create_task(
            _pump_to_log(
                proc.stdout, task_id=request.task_id, stream_label="stdout",
            ),
        ),
        asyncio.create_task(
            _pump_to_log(
                proc.stderr, task_id=request.task_id, stream_label="stderr",
            ),
        ),
    ]
    registry.put(request.task_id, handle)

    logger.info(
        "StartDevServer: spawned",
        task_id=request.task_id, command=command, port=request.port,
        pid=proc.pid, target_dir=str(target_dir),
    )

    return StartDevServerOutcome(
        StartDevServerResponse(
            port=request.port,
            pid=proc.pid,
            started_at=_unix_to_timestamp(started_at_unix),
        ),
    )


async def _start_container_preview(
    request: StartDevServerRequest,
    *,
    target_dir: Path,
    registry: DevServerRegistry,
) -> StartDevServerOutcome:
    """Model B preview: discover entry points + spawn a VM-host relay forwarding
    ``request.port`` → the container's primary entry. The stack is brought up in
    the BACKGROUND (non-blocking) so a first-time image pull can NEVER exceed the
    orchestrator's dispatch budget — the original cause of an orphan relay with
    no state row (the activity timed out while the agent kept working).

    Discovery reads ``docker compose config`` (declared published web ports) — it
    does NOT require the stack to be running and never pulls, so it's fast and
    works whether or not the worker already raised the stack. The relay tolerates
    its target being down until the background bring-up (or the worker) finishes;
    the browser simply retries. The relay subprocess is tracked in the SAME
    registry as a host-mode dev server, so Stop / GetStatus / reconciliation are
    identical.
    """
    name = wc.container_name_for(request.task_id)
    project_path = str(target_dir)

    # Discover FIRST (config-based, fast, no pull) so the response is bounded.
    raw = await wc.discover_entrypoints(name, project_path=project_path)
    entrypoints = _parse_entrypoints(raw)
    if not entrypoints:
        return StartDevServerOutcome(
            StartDevServerResponse(),
            error=(
                "no web entry points discovered in the task container — publish "
                "a web port in docker-compose.yml, or declare one in "
                ".council/workspace.yml"
            ),
        )

    container_host = await wc.container_ip(name)
    if not container_host:
        return StartDevServerOutcome(
            StartDevServerResponse(),
            error=f"could not resolve the IP of task container {name!r}",
        )

    primary = _primary_entrypoint(entrypoints)
    argv = relay_argv(
        listen_host="0.0.0.0",  # noqa: S104 — reachable from Council as vm_host:port
        listen_port=request.port,
        target_host=container_host,
        target_port=primary.port,
    )

    started_at_unix = time.time()
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=project_path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    except OSError as exc:
        return StartDevServerOutcome(
            StartDevServerResponse(),
            error=f"failed to spawn preview relay: {exc}",
        )

    handle = _ProcessHandle(
        proc=proc,
        port=request.port,
        started_at_unix=started_at_unix,
        container_host=container_host,
        entrypoints=entrypoints,
    )
    assert proc.stdout is not None  # noqa: S101 — PIPEd above
    assert proc.stderr is not None  # noqa: S101 — PIPEd above
    handle.pump_tasks = [
        asyncio.create_task(
            _pump_to_log(proc.stdout, task_id=request.task_id, stream_label="relay-out"),
        ),
        asyncio.create_task(
            _pump_to_log(proc.stderr, task_id=request.task_id, stream_label="relay-err"),
        ),
        # Bring the stack up in the BACKGROUND — `docker compose up` + a
        # first-time image pull can take far longer than the dispatch budget, so
        # blocking the RPC on it is what created the orphan-relay bug. The worker
        # usually raised the stack already (idempotent no-op here); when it
        # hasn't, the relay just 502s until this finishes. Tracked here so Stop
        # cancels it.
        asyncio.create_task(
            _bring_stack_up(name, project_path=project_path, task_id=request.task_id),
        ),
    ]
    registry.put(request.task_id, handle)

    logger.info(
        "StartDevServer: container preview relay spawned",
        task_id=request.task_id, port=request.port, pid=proc.pid,
        container_host=container_host, primary_service=primary.service,
        primary_port=primary.port, entrypoints=len(entrypoints),
    )

    return StartDevServerOutcome(
        StartDevServerResponse(
            port=request.port,
            pid=proc.pid,
            started_at=_unix_to_timestamp(started_at_unix),
            container_host=container_host,
            entrypoints=entrypoints,
        ),
    )


async def stop_dev_server(
    request: StopDevServerRequest,
    *,
    registry: DevServerRegistry,
) -> StopDevServerOutcome:
    """SIGTERM (then SIGKILL after grace) the task's dev-server process group."""
    task_id_err = validate_task_id(request.task_id)
    if task_id_err is not None:
        return StopDevServerOutcome(
            StopDevServerResponse(), error=task_id_err,
        )

    handle = registry.get(request.task_id)
    if handle is None:
        # Idempotent — the agent never knew about this task (restarted,
        # never started, or already Stop'd).  Council UI surfaces this
        # as "already stopped".
        logger.info(
            "StopDevServer: no handle registered, returning was_running=false",
            task_id=request.task_id,
        )
        return StopDevServerOutcome(StopDevServerResponse(was_running=False))

    if handle.exit_code is not None:
        # Process already exited.  Pop the entry so a fresh Start can
        # take the slot, return ``was_running=False`` with the cached
        # exit code so the operator sees what happened.
        registry.pop(request.task_id)
        await _cancel_pumps(handle.pump_tasks)
        logger.info(
            "StopDevServer: handle exited before Stop",
            task_id=request.task_id, exit_code=handle.exit_code,
        )
        return StopDevServerOutcome(
            StopDevServerResponse(
                was_running=False, exit_code=handle.exit_code,
            ),
        )

    await _terminate_process_group(handle.proc)
    rc = handle.proc.returncode
    if rc is None:
        # Defence-in-depth: terminate path waits on the subprocess; if
        # we reach here the process is still alive (uninterruptible
        # kernel state).  Cap with -1 so the caller has a sentinel.
        rc = -1
    handle.exit_code = _normalise_exit_code(rc)
    await _cancel_pumps(handle.pump_tasks)
    registry.pop(request.task_id)

    logger.info(
        "StopDevServer: terminated",
        task_id=request.task_id, exit_code=handle.exit_code, pid=handle.proc.pid,
    )
    return StopDevServerOutcome(
        StopDevServerResponse(was_running=True, exit_code=handle.exit_code),
    )


async def get_dev_server_status(
    request: GetDevServerStatusRequest,
    *,
    registry: DevServerRegistry,
) -> GetDevServerStatusOutcome:
    """Snapshot the registry entry for ``task_id``."""
    task_id_err = validate_task_id(request.task_id)
    if task_id_err is not None:
        return GetDevServerStatusOutcome(
            GetDevServerStatusResponse(), error=task_id_err,
        )

    handle = registry.get(request.task_id)
    if handle is None:
        return GetDevServerStatusOutcome(
            GetDevServerStatusResponse(status=DevServerStatus.NOT_FOUND),
        )

    # Poll the subprocess.  ``returncode`` is None while alive; non-None
    # the first time it's read after the process exits (no busy waiting
    # needed — Python's subprocess machinery has already reaped it via
    # the asyncio child watcher).
    if handle.exit_code is None:
        rc = handle.proc.returncode
        if rc is not None:
            handle.exit_code = _normalise_exit_code(rc)

    if handle.exit_code is None:
        status = DevServerStatus.RUNNING
        exit_code = 0
    elif handle.exit_code == 0:
        status = DevServerStatus.STOPPED
        exit_code = 0
    else:
        status = DevServerStatus.CRASHED
        exit_code = handle.exit_code

    return GetDevServerStatusOutcome(
        GetDevServerStatusResponse(
            status=status,
            pid=handle.proc.pid,
            port=handle.port,
            exit_code=exit_code,
            started_at=_unix_to_timestamp(handle.started_at_unix),
            container_host=handle.container_host,
            entrypoints=handle.entrypoints,
        ),
    )


# --------------------------------------------------------------------------- #
# Helpers                                                                      #
# --------------------------------------------------------------------------- #


async def _bring_stack_up(name: str, *, project_path: str, task_id: str) -> None:
    """Best-effort, non-blocking ``workspace-env up`` for a Model B preview.

    Run as a background task (NOT awaited by the Start RPC) so a first-time image
    pull can't blow the orchestrator's dispatch timeout. Idempotent — a no-op
    when the worker already raised the stack. Failures are logged, never raised
    (the relay + state row already exist; the preview just 502s until up).
    """
    try:
        ok = await wc.workspace_env_up(name, project_path=project_path)
        logger.info(
            "StartDevServer: background stack bring-up finished",
            task_id=task_id, ok=ok,
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — background, never propagate
        logger.warning(
            "StartDevServer: background stack bring-up failed",
            task_id=task_id, error=str(exc),
        )


def _parse_entrypoints(raw: Sequence[object]) -> list[DevServerEntrypoint]:
    """Convert discovery JSON dicts → proto ``DevServerEntrypoint`` messages.

    Skips entries without a usable integer port (the relay target). Tolerant of
    missing optional keys (name/path/primary) — discovery always sets them, but
    a hand-authored ``.council/workspace.yml`` might not.
    """
    out: list[DevServerEntrypoint] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            port = int(item.get("port"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if port <= 0:
            continue
        out.append(
            DevServerEntrypoint(
                service=str(item.get("service", "")),
                port=port,
                name=str(item.get("name", "")),
                path=str(item.get("path", "/")) or "/",
                primary=bool(item.get("primary", False)),
            ),
        )
    return out


def _primary_entrypoint(entrypoints: list[DevServerEntrypoint]) -> DevServerEntrypoint:
    """The entry the preview route is fronted to: the ``primary`` one, else the
    first. Caller guarantees a non-empty list."""
    for e in entrypoints:
        if e.primary:
            return e
    return entrypoints[0]


def _build_env(*, extra: Mapping[str, str], port: int) -> dict[str, str]:
    """Construct the subprocess env: forwarded baseline + caller extras + PORT.

    Forwarded keys are the minimum set that lets `python`, `npm`,
    `node`, `cargo`, `go`, etc. find their interpreters + locale.
    Operator-owned (PATH / HOME / USER / LANG) cannot be overridden by
    the caller — those changes would persist past one dev-server cycle
    and surprise the next call; the agent is the trust boundary here.

    ``PORT`` env is set so common dev frameworks (Next.js, Express,
    Flask, Django runserver via env-driven port flag, etc.) bind on
    the requested port without needing a CLI flag.  Caller-supplied
    ``PORT`` in ``extra`` is honored as an override — operator may
    have a non-standard server that wants the env removed; explicit
    wins implicit.
    """
    spawn_env: dict[str, str] = {
        "PORT": str(port),
    }
    for key in ("PATH", "HOME", "USER", "LANG", "LC_ALL", "TERM"):
        value = os.environ.get(key)
        if value:
            spawn_env[key] = value
    # Caller overrides go last so they win.
    for k, v in extra.items():
        spawn_env[k] = v
    return spawn_env


def _unix_to_timestamp(unix_seconds: float) -> Timestamp:
    """Convert a Python float unix timestamp to the proto Timestamp shape."""
    seconds = int(unix_seconds)
    nanos = int((unix_seconds - seconds) * 1e9)
    return Timestamp(seconds=seconds, nanos=nanos)


def _normalise_exit_code(rc: int) -> int:
    """Mirror :func:`exec._normalise_exit_code` semantics.

    Subprocess vocabulary: ``rc < 0`` means signalled by ``-rc``.
    Translate to shell convention (``128 + signal``) so the UI can
    render "exited with 137 (SIGKILL)" without a sign-flip surprise.
    """
    if rc < 0:
        return 128 + (-rc)
    return rc


async def _cancel_pumps(tasks: list[asyncio.Task[None]]) -> None:
    """Cancel + drain background log-pump tasks."""
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def _pump_to_log(
    stream: asyncio.StreamReader, *, task_id: str, stream_label: str,
) -> None:
    """Drain a subprocess pipe into structlog at INFO level.

    Keeps the subprocess from blocking on full PIPE buffers.  UI-side
    log streaming is deferred — for the foundation cut the agent's own
    ``docker logs`` output is enough for ops to see what the dev
    server is saying.
    """
    while True:
        try:
            raw = await stream.readline()
        except (asyncio.LimitOverrunError, ValueError):
            # Very long line — drop forward to LF or EOF.  Same shape
            # as :func:`exec._drain_until_newline`.
            raw = await stream.read(64 * 1024)
        if not raw:
            return
        text = raw.decode("utf-8", errors="replace").rstrip("\n").rstrip("\r")
        logger.info(
            "DevServer log",
            task_id=task_id, stream=stream_label, line=text,
        )


async def _terminate_process_group(proc: asyncio.subprocess.Process) -> None:
    """SIGTERM the subprocess's process group, then SIGKILL after a grace period.

    Mirror of :func:`exec._terminate_process_group`.  Kept duplicated
    rather than extracted into a shared utility because the two
    handlers have slightly different log labels and ownership models;
    the helper would have to grow knobs that obscure its purpose.
    """
    pid = proc.pid
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except PermissionError as exc:  # pragma: no cover — agent owns its children
        logger.warning("DevServer: SIGTERM denied", pid=pid, error=str(exc))

    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(proc.wait(), timeout=_SIGKILL_GRACE_SECONDS)
        return

    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    except PermissionError as exc:  # pragma: no cover
        logger.warning("DevServer: SIGKILL denied", pid=pid, error=str(exc))

    try:
        await asyncio.wait_for(proc.wait(), timeout=_SIGKILL_GRACE_SECONDS)
    except TimeoutError:  # pragma: no cover — uninterruptible kernel state
        logger.error("DevServer: process did not exit after SIGKILL", pid=pid)
