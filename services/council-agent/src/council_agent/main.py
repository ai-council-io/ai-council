"""Entry point for the council-agent daemon (T3.5.a, extended in T3.5.b).

Boot sequence:
    1. Load env-driven ``Settings`` (fail fast on missing JWT, bad
       host:port, etc — T3.5.a).
    2. Configure structlog.
    3. Install SIGINT/SIGTERM handlers that flip ``stop_event``.
    4. Run the reverse-connect ``StreamClient`` loop until the event
       fires or the JWT is rejected fatally.

Exit codes (systemd contract):
    0 — clean shutdown via signal
    2 — config / boot failure
    3 — stream rejected by Council (fatal, e.g. revoked JWT)
    1 — unexpected exception bubbled out of the event loop
"""
from __future__ import annotations

import asyncio
import contextlib
import signal
import sys

import structlog
from ai_council_proto.ai_council.agent.v1 import CouncilAgentServiceStub

from council_agent import __version__, workspace_container
from council_agent.client import StreamClient, StreamRejectedError
from council_agent.config import Settings
from council_agent.dispatcher import RpcDispatcher
from council_agent.file_watcher import FileWatcher
from council_agent.grpc_client import create_stub
from council_agent.hooks_package import PackageSource, council_origin, hooks_api_url, keep_hooks_package
from council_agent.mcp_config import (
    ShippedBrowser,
    conventions_hooks_dir,
    reconcile_hooks_config,
    reconcile_mcp_config,
    reconcile_shipped_browser,
)
from council_agent.toolkit_update import read_installed_bundle_id, write_exit_marker

logger = structlog.get_logger(__name__)

EXIT_OK = 0
EXIT_UNEXPECTED = 1
EXIT_CONFIG = 2
EXIT_REJECTED = 3


def _configure_logging(level: str) -> None:
    """Set up structlog with ISO timestamps + stdout rendering.

    Matches the rendering shape used by the other Python services so
    Council-side log aggregators see the same key set regardless of
    which process emitted the line.
    """
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.dev.ConsoleRenderer(colors=sys.stdout.isatty()),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            _log_level_to_int(level),
        ),
        cache_logger_on_first_use=True,
    )


_LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}


def _log_level_to_int(level: str) -> int:
    return _LEVELS.get(level.upper(), 20)


def _default_stub_factory(settings: Settings):  # noqa: ANN202 — return shape lives in client.StubFactory
    """Production stub factory: dials Council via the vendored helper.

    Closure captures the ``council_host`` so each reconnect gets a
    fresh channel (grpclib doesn't recover from H2 goaway cleanly on
    the same Channel instance).
    """

    def factory():  # noqa: ANN202
        # timeout=None: ControlChannel is the agent's one RPC and it is a
        # BIDI STREAM held open for the life of the session. A stub-level
        # deadline would tear the reverse connection down mid-session — and
        # this is the only place "no deadline" can be said at all, because
        # betterproto reads a per-call None as "inherit the stub default".
        stub, channel = create_stub(
            CouncilAgentServiceStub, settings.council_host, timeout=None,
        )
        return stub, channel

    return factory


def _reconcile_own_config(settings: Settings) -> None:
    """Bring the files the agent owns in line with what it runs with, before the first turn."""
    # The agent owns its MCP config (see Settings.mcp_config_path), so the
    # credential in it is derived from the JWT systemd just handed us — not
    # whatever the installer stamped in months ago. Without this a VM
    # provisioned before mcp-server required Authorization silently loses the
    # knowledge base on every workspace turn.
    changed = reconcile_mcp_config(
        settings.mcp_config_path,
        council_host=settings.council_host,
        jwt_token=settings.jwt_token.get_secret_value(),
    )
    if changed:
        logger.info(
            "mcp config reconciled", path=str(settings.mcp_config_path), change=changed,
        )

    # An install that ships the browser (the Council host's host-runtime) names it in two
    # settings, and then the browser tool's entry is the agent's too (RN-5.4).
    if settings.browser_mcp_command:
        shipped = ShippedBrowser(command=settings.browser_mcp_command, executable=settings.browser_executable)
        browser_changed = reconcile_shipped_browser(settings.mcp_config_path, shipped)
        if browser_changed:
            logger.info(
                "mcp config reconciled", path=str(settings.mcp_config_path), change=browser_changed,
            )

    # Same install-time-state trap, one file over: the convention hooks' REST
    # base was stamped at provisioning and nothing has re-checked it since.
    hooks_config = conventions_hooks_dir() / "config.json"
    hooks_changed = reconcile_hooks_config(hooks_config, jwt_token=settings.jwt_token.get_secret_value())
    if hooks_changed:
        logger.info(
            "hooks config reconciled", path=str(hooks_config), change=hooks_changed,
        )


async def _sweep_orphans(dispatcher: RpcDispatcher, stop_event: asyncio.Event) -> None:
    """Sweep for the agent's whole life, not just its first second.

    A stand that outlives its task holds tens of GB of inner docker storage, and reaping only at
    startup means a daemon that stays up for days never reaps at all — measured 2026-07-31: one task
    in the database, four containers alive, the disk full mid-task. Stops with its siblings; never
    signals shutdown itself, because a failing sweep must not take the agent down with it.
    """
    try:
        await dispatcher.run_orphan_sweep(stop_event=stop_event)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("orphan sweep stopped", exc_info=True)
        await stop_event.wait()


async def _keep_hooks(settings: Settings, stop_event: asyncio.Event) -> None:
    """Keep the hook package equal to what Council serves (``council_agent.hooks_package``)."""
    package = conventions_hooks_dir()
    origin = council_origin(settings.council_origin, settings.council_host, package / "config.json")
    source = PackageSource(origin, hooks_api_url(origin), settings.jwt_token.get_secret_value())
    await keep_hooks_package(package.parent, source, stop_event)


async def _run(settings: Settings) -> int:
    """Async entry point — runs under ``asyncio.run`` from ``main``."""
    stop_event = asyncio.Event()
    _reconcile_own_config(settings)

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        # Not every platform supports add_signal_handler (Windows),
        # but council-agent targets Linux VMs, so we don't silently
        # skip; we fail loudly if the platform can't stop cleanly.
        loop.add_signal_handler(sig, stop_event.set)

    # Model B — sysbox is the DEFAULT, but only if this VM is actually
    # provisioned (sysbox-runc registered + workspace image built). If not, fall
    # back to host so an unprovisioned VM still runs tasks — instead of failing
    # every one. Operators force a mode with AI_COUNCIL_AGENT_WORKSPACE_CONTAINER_MODE.
    effective_mode = settings.workspace_container_mode
    if effective_mode != "host":
        if await workspace_container.sysbox_runtime_available(settings.workspace_image):
            logger.info(
                "workspace mode: sysbox (runtime + image present)",
                image=settings.workspace_image,
            )
        else:
            logger.warning(
                "workspace mode 'sysbox' requested but the sysbox runtime/image "
                "is not present on this VM — falling back to host. Re-run "
                "install-council-agent.sh to provision sysbox.",
                requested=effective_mode, image=settings.workspace_image,
            )
            effective_mode = "host"

    dispatcher = RpcDispatcher(
        work_dir=settings.work_dir,
        # T-VMU — where the UpdateToolkit handler drops its request file
        # for the root updater, and the bundle id echoed back to Council.
        update_dir=settings.update_dir,
        bundle_id=settings.bundle_id,
        mentor_live=settings.mentor_live,
        mcp_config_path=str(settings.mcp_config_path),
        # Model B — resolved effective mode (sysbox default, host fallback).
        workspace_container_mode=effective_mode,
        workspace_image=settings.workspace_image,
        workspace_container_cpus=settings.workspace_container_cpus,
        workspace_container_memory=settings.workspace_container_memory,
        workspace_container_pids_limit=settings.workspace_container_pids_limit,
    )
    client = StreamClient(
        settings=settings,
        # betterproto's ``CouncilAgentServiceStub.control_channel`` is
        # an ``async def`` whose body ``yield``s, which pyright types
        # differently from our narrow ``_StubLike`` Protocol. The
        # runtime call shape (``stub.control_channel(iter, metadata=
        # ...)`` returning an async iterator) matches — the mismatch
        # is purely in how pyright renders async-generator signatures
        # across Protocol boundaries.
        stub_factory=_default_stub_factory(settings),  # pyright: ignore[reportArgumentType]
        inbound_handler=dispatcher.handle,
    )
    # Late-bind the agent-RPC dispatcher provider — the StreamClient
    # owns the per-session AgentRpcDispatcher and rebuilds it on each
    # reconnect.  Push (T8.3.2) reads the current one through this
    # closure; a stale capture would silently break push after a
    # reconnect.
    dispatcher.set_agent_rpc_dispatcher_provider(
        lambda: client.current_dispatcher,
    )

    # T7.2.c recovery — re-spawn permission servers for task stands
    # already on disk (lost across an agent restart).  Runs BEFORE the
    # stream comes up so the first run_prompt for a pre-existing task
    # lands on a live socket, not a dead one.  See knowledge entry
    # ``council-agent-restart-loses-permission-servers``.
    await dispatcher.recover_task_sessions_on_startup()

    # T-WD-010 — push channel.  The watcher is the second half of the
    # task-diff RPC: ``GetDiff`` is the pull side (Council → agent on
    # demand), ``FileWatcher`` is the push side (agent → Council on
    # filesystem change).  It runs concurrently with ``client.run``;
    # both stop on the same ``stop_event`` so SIGTERM tears the agent
    # down cleanly in a single pass.
    file_watcher = FileWatcher(
        work_dir=settings.work_dir,
        dispatcher_provider=lambda: client.current_dispatcher,
    )

    # Shutdown semantics: either sibling exiting (clean stream
    # shutdown OR file_watcher giving up) flips ``stop_event`` so the
    # other one also stops.  Without this, a clean ``client.run``
    # return would leave the watcher stuck on its own
    # ``stop_event.wait()``, hanging the daemon.
    async def _stream_then_signal() -> None:
        try:
            await client.run(stop_event=stop_event)
        finally:
            stop_event.set()

    async def _watcher_then_signal() -> None:
        try:
            await file_watcher.run(stop_event=stop_event)
        finally:
            stop_event.set()

    rejected_reason: BaseException | None = None
    try:
        async with asyncio.TaskGroup() as group:
            group.create_task(_stream_then_signal(), name="stream")
            group.create_task(_watcher_then_signal(), name="file_watcher")
            group.create_task(_sweep_orphans(dispatcher, stop_event), name="orphan_sweep")
            group.create_task(_keep_hooks(settings, stop_event), name="hooks_package")
    except* StreamRejectedError as eg:
        # TaskGroup wraps siblings in an ExceptionGroup.  Promote the
        # canonical reason from the first rejection so the exit code
        # contract (3 = fatal) still holds.  ``return`` is illegal
        # inside ``except*`` in Python 3.12, so we stash the reason
        # and resolve the exit code below.
        rejected_reason = next(iter(eg.exceptions))

    if rejected_reason is not None:
        logger.error(
            "stream rejected by Council (fatal)",
            reason=str(rejected_reason),
        )
        return EXIT_REJECTED

    # Close persistent per-task control-protocol sessions so their long-lived
    # claude processes don't orphan past the agent.
    with contextlib.suppress(Exception):
        await dispatcher.aclose_all_task_runners()
    logger.info("council-agent shutting down")
    return EXIT_OK


def main() -> int:
    """Entry point used by the ``council-agent`` console script.

    Returns the exit code.  Using an explicit return over ``sys.exit``
    keeps ``python -m council_agent`` testable without resorting to
    ``pytest.raises(SystemExit)``.
    """
    # T-VMU — ``--version`` prints the running toolkit bundle id (read
    # from this venv's ``BUNDLE_ID``).  The root updater's pre-swap smoke
    # test runs ``council-agent --version`` on the freshly-built green
    # venv and checks the new bundle id appears BEFORE making it live, so
    # a broken bundle never reaches the running symlink.
    if "--version" in sys.argv[1:]:
        bundle_id = read_installed_bundle_id()
        print(f"council-agent {__version__} (bundle {bundle_id or 'unknown'})")
        return EXIT_OK

    try:
        settings = Settings()  # pyright: ignore[reportCallIssue]
    except Exception as exc:  # noqa: BLE001 — config surface is the boundary
        # Print to stderr AND return non-zero.  At this point logging
        # isn't configured yet (we need settings to know the log level)
        # so plain print is the safest channel.
        print(f"council-agent: failed to load config: {exc}", file=sys.stderr)
        return EXIT_CONFIG

    _configure_logging(settings.log_level)

    host, port = settings.council_address
    logger.info(
        "council-agent starting",
        version=__version__,
        vm_name=settings.vm_name,
        council_host=host,
        council_port=port,
        heartbeat_interval_seconds=settings.heartbeat_interval_seconds,
    )

    try:
        rc = asyncio.run(_run(settings))
    except KeyboardInterrupt:
        # Rare: asyncio.run re-raises KeyboardInterrupt even after our
        # signal handler flipped stop_event, e.g. if Ctrl+C lands
        # between events.  Treat as clean shutdown.
        logger.info("council-agent interrupted")
        rc = EXIT_OK
    except Exception:  # noqa: BLE001 — final boundary
        logger.exception("council-agent crashed")
        rc = EXIT_UNEXPECTED

    # T-VMU — record the exit code so the root updater's health gate + the
    # boot-guard can tell an auth/config rejection (3 = revoked JWT, 2 =
    # bad config) from a code crash, and NOT falsely roll back a healthy
    # bundle for a fault a revert can't fix.  Best-effort.
    write_exit_marker(settings.health_dir, rc)
    return rc


if __name__ == "__main__":  # pragma: no cover — delegated to __main__.py
    sys.exit(main())
