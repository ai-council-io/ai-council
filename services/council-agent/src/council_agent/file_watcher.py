"""Filesystem-driven push channel for task workspaces (T-WD-010, ADR-034).

The agent already serves Council-initiated ``GetDiff`` (pull channel)
on demand.  This module is the missing PUSH half: an async daemon that
notices file changes inside any ``<work_dir>/task-*/`` directory and
fires ``AgentRpcRequest.task_diff_changed`` so Council's
task-workspace-service can invalidate caches + fan out to UI clients
without waiting for the next polling cycle.

Design choices (each reverses a previously-tempting alternative):

* **Reactive + periodic, not pure-polling.**  ``watchfiles.awatch``
  gives sub-second latency on real edits; a 5-second tick covers
  edge cases the OS doesn't notify about (e.g. a brand-new task dir
  appearing while the watcher is mid-cycle).
* **Identity diff, not raw event count.**  Multiple file edits in a
  500ms window produce one ``TaskDiffChangedRequest`` because they
  collapse to the same ``working_tree_hash``.  Cuts cross-network
  noise during interactive editing.
* **Dispatcher provided lazily.**  ``StreamClient`` rebuilds the
  per-session ``AgentRpcDispatcher`` on every reconnect, so the
  watcher stores a callable that returns the current one rather
  than capturing a stale reference.
* **Failure-tolerant per-task.**  A corrupt repo, a disappeared
  directory, or an unreachable Council never tears down the watcher
  — the offending task is logged + skipped for that cycle.  Next
  iteration retries from a clean slate.
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

import structlog
from ai_council_proto.ai_council.agent.v1 import TaskDiffChangedRequest
from watchfiles import Change, awatch

from council_agent.agent_rpc_dispatcher import (
    AgentRpcDispatcher,
    AgentRpcError,
    AgentRpcTimeoutError,
)
from council_agent.git_identity import (
    DiffIdentity,
    GitIdentityError,
    compute_stand_identity,
)
from council_agent.work_dir_layout import stand_task_id_of

logger = structlog.get_logger(__name__)


# Provider returns the live AgentRpcDispatcher OR None when the
# stream is mid-reconnect.  None ⇒ skip emit; the next cycle retries.
DispatcherProvider = Callable[[], AgentRpcDispatcher | None]


# Time budget defaults.  Tuned for interactive editing — a typist's
# keystroke pause settles within 500ms, the periodic tick covers
# OS notifications the watcher misses (e.g. a fresh task-dir created
# right after a scan), and the per-emit timeout matches Council's
# baseline RPC budget.
_DEBOUNCE_SECONDS = 0.5
_PERIODIC_SCAN_SECONDS = 5.0
_EMIT_TIMEOUT_SECONDS = 5.0


def _task_id_from_dir(task_dir: Path) -> str:
    """Recover the task_id from a ``task-<uuid>`` STAND directory name.

    Read through ``work_dir_layout`` rather than by cutting the prefix here, and only the stand
    counts. A task's private home is a sibling named ``task-<id>.claude`` (ADR-084), so cutting
    the prefix yielded ``<id>.claude`` — an id nothing in Council can answer about, emitted on
    every turn, because the home is what a turn writes into. Anything that is not a stand yields
    the empty string, which ``_is_valid_task_id`` already refuses.
    """
    return stand_task_id_of(task_dir.name) or ""


def _is_valid_task_id(task_id: str) -> bool:
    """Cheap structural check — must be non-empty.

    L3 (2026-05-02 review) — the watcher previously emitted empty
    task_ids downstream, where task-workspace-service rejected them
    with INVALID_ARGUMENT (caught by the agent's fail-open path but
    polluted logs every cycle).  Filter at the source instead.
    """
    return bool(task_id)


class FileWatcher:
    """Watches every ``<work_dir>/task-*/`` directory for diff changes.

    The watcher is single-coroutine: ``run`` blocks until ``stop_event``
    is set or an unrecoverable exception bubbles out.  Production
    embeds it as a sibling task to ``StreamClient.run`` so a graceful
    shutdown stops both halves simultaneously (T-WD-010 main wiring).
    """

    def __init__(
        self,
        *,
        work_dir: Path,
        dispatcher_provider: DispatcherProvider,
        debounce_seconds: float = _DEBOUNCE_SECONDS,
        periodic_scan_seconds: float = _PERIODIC_SCAN_SECONDS,
        emit_timeout_seconds: float = _EMIT_TIMEOUT_SECONDS,
    ) -> None:
        self._work_dir = work_dir
        self._dispatcher_provider = dispatcher_provider
        self._debounce_seconds = debounce_seconds
        self._periodic_scan_seconds = periodic_scan_seconds
        self._emit_timeout_seconds = emit_timeout_seconds
        # task_id → last-known identity.  An entry is created on the
        # first scan that finds the dir; subsequent scans only emit
        # when the identity differs.  Entries stay around after the
        # task dir disappears (cheap memory; cleared on next bounce).
        self._last_identity: dict[str, DiffIdentity] = {}

    async def run(self, *, stop_event: asyncio.Event) -> None:
        """Main loop — periodic scan + reactive watchfiles loop in parallel.

        Returns when ``stop_event`` is set.  Cancellation propagates to
        both inner loops so the awaitable resolves promptly.
        """
        if not self._work_dir.exists():
            logger.warning(
                "file_watcher: work_dir does not exist; sleeping until shutdown",
                work_dir=str(self._work_dir),
            )
            await stop_event.wait()
            return

        logger.info(
            "file_watcher: starting",
            work_dir=str(self._work_dir),
            debounce_seconds=self._debounce_seconds,
            periodic_scan_seconds=self._periodic_scan_seconds,
        )

        # Initial scan seeds ``_last_identity`` so we don't fire a
        # spurious "changed" event for tasks that already exist with
        # a stable working tree at startup.
        await self._scan_all()

        periodic_task = asyncio.create_task(
            self._periodic_loop(stop_event), name="file_watcher.periodic",
        )
        reactive_task = asyncio.create_task(
            self._reactive_loop(stop_event), name="file_watcher.reactive",
        )
        try:
            await stop_event.wait()
        finally:
            for task in (periodic_task, reactive_task):
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            logger.info("file_watcher: stopped")

    # ------------------------------------------------------------------
    # Internal — periodic + reactive cycles
    # ------------------------------------------------------------------

    async def _periodic_loop(self, stop_event: asyncio.Event) -> None:
        """Tick every ``_periodic_scan_seconds`` and re-scan every task.

        Catches state the OS doesn't notify about: brand-new task dirs
        added after the watcher started, or files modified by tools
        that bypass inotify (rare but possible — e.g. atomic-rename
        editors on certain filesystems).
        """
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=self._periodic_scan_seconds,
                )
                # stop_event fired → outer loop exits on next check.
                return
            except TimeoutError:
                # Normal tick — fall through to scan.
                pass
            try:
                await self._scan_all()
            except Exception as exc:  # noqa: BLE001
                # Same reason as the reactive loop: a scan that raises here ends
                # the task, and its exception resurfaces when `run` awaits it,
                # taking the agent's TaskGroup down. A missed tick is cheap; the
                # next one is seconds away.
                logger.warning(
                    "file_watcher: periodic scan failed; will retry next tick",
                    error=str(exc), error_type=type(exc).__name__,
                )

    async def _reactive_loop(self, stop_event: asyncio.Event) -> None:
        """Subscribe to filesystem changes via :func:`watchfiles.awatch`.

        Each batch of changes maps to a set of affected task dirs; we
        recompute identity for each one rather than for every changed
        file (one ``git status`` per task is cheaper than per-file
        accounting and stays consistent with the periodic path).
        """
        try:
            async for changes in awatch(
                self._work_dir,
                stop_event=stop_event,
                debounce=int(self._debounce_seconds * 1000),
                recursive=True,
                # Setting up the inotify watches walks the whole tree, and a
                # directory this process cannot enter aborts the walk — the
                # constructor raises before a single change is delivered. A build
                # running as root inside a task container leaves exactly such
                # directories in the worktree, so ONE of them stopped the agent
                # watching ANY task. Skipping what it cannot read is the only
                # sensible reading of "watch this tree".
                ignore_permission_denied=True,
            ):
                affected = self._affected_task_dirs(changes)
                for task_dir in affected:
                    try:
                        await self._scan_one(task_dir)
                    except Exception as exc:  # noqa: BLE001 — per-stand isolation
                        logger.warning(
                            "file_watcher: reactive scan failed for one stand; "
                            "others continue",
                            task_id=_task_id_from_dir(task_dir), error=str(exc),
                        )
        except Exception as exc:  # noqa: BLE001
            # A file watcher is an optimisation — Council still gets the diff
            # when it asks. Letting one die is a degradation; letting it kill the
            # agent is an outage, and that is what used to happen: the exception
            # left this task, surfaced when `run` awaited it, and took down the
            # top-level TaskGroup in main.py with the whole process. Observed
            # 2026-07-31 — one unreadable directory, agent dead.
            #
            # ``RuntimeError`` alone was caught here before, for the watched root
            # vanishing. The category is "the watcher failed", not any one class.
            logger.warning(
                "file_watcher: reactive loop crashed — periodic scanning continues",
                error=str(exc), error_type=type(exc).__name__,
                work_dir=str(self._work_dir),
            )

    def _affected_task_dirs(
        self, changes: set[tuple[Change, str]],
    ) -> set[Path]:
        """Map a batch of (Change, path) tuples to the task dirs they touched.

        A change at any depth inside ``<work_dir>/task-<id>/...`` is
        attributed to that task dir; changes outside any task-* sibling
        are silently ignored.
        """
        affected: set[Path] = set()
        for _change, raw_path in changes:
            path = Path(raw_path)
            try:
                relative = path.relative_to(self._work_dir)
            except ValueError:
                # Outside the watched root — shouldn't happen given
                # awatch's contract, but defend anyway.
                continue
            parts = relative.parts
            # Only a STAND's tree is a task's diff. A write into the task's home
            # (``task-<id>.claude``, a sibling — ADR-084) is the agent's own plans and todos,
            # which the home exists to keep OUT of what a person reviews.
            if not parts or stand_task_id_of(parts[0]) is None:
                continue
            affected.add(self._work_dir / parts[0])
        return affected

    # ------------------------------------------------------------------
    # Per-task identity check + emit
    # ------------------------------------------------------------------

    async def _scan_all(self) -> None:
        """Walk every ``task-*`` dir and emit on identity change.

        Catches the case where a task dir was created/removed since
        the last scan.  Disappeared dirs are dropped from the
        registry so a re-created dir starts fresh on the next cycle.
        """
        seen: set[str] = set()
        for task_dir in self._work_dir.glob("task-*"):
            if not task_dir.is_dir():
                continue
            seen.add(_task_id_from_dir(task_dir))
            try:
                await self._scan_one(task_dir)
            except Exception as exc:  # noqa: BLE001 — per-stand isolation
                # The loop watches every task on the VM, so an exception that
                # escapes one stand stops change detection for all of them —
                # silently, since the loop just ends. Observed 2026-07-31: a
                # root-owned directory in one stand raised PermissionError out of
                # the identity probe and killed the watcher.
                logger.warning(
                    "file_watcher: scan failed for one stand; others continue",
                    task_id=_task_id_from_dir(task_dir), error=str(exc),
                )

        # Drop registry entries for tasks whose dirs vanished.  Next
        # appearance of the same task_id starts with no baseline → first
        # identity is treated as the seed (no spurious emit).
        for stale_id in list(self._last_identity.keys() - seen):
            self._last_identity.pop(stale_id, None)

    async def _scan_one(self, task_dir: Path) -> None:
        """Recompute identity for a single task dir; emit on change.

        Failure modes:
          * Dir disappeared between glob + git → log + drop entry.
          * Git failure (corrupt repo, missing .git) → log + skip; next
            scan retries from a clean slate.
          * Dispatcher unavailable / emit failure → log + KEEP last
            identity unchanged so the next cycle retries the emit.
        """
        if not task_dir.exists():
            self._last_identity.pop(_task_id_from_dir(task_dir), None)
            return

        task_id = _task_id_from_dir(task_dir)
        if not _is_valid_task_id(task_id):
            # Malformed dir name (e.g. ``task-`` with empty suffix or
            # a non-task-prefixed sibling that slipped past the glob).
            # Skip silently — emitting an empty task_id downstream
            # only generates noise.
            return
        try:
            identity = await compute_stand_identity(task_dir)
        except GitIdentityError as exc:
            logger.debug(
                "file_watcher: git identity failed; skipping this cycle",
                task_id=task_id, error=str(exc),
            )
            return

        previous = self._last_identity.get(task_id)
        if previous == identity:
            return

        # Update the registry BEFORE emitting so a transient dispatch
        # failure doesn't loop forever on the same identity.  Trade-off:
        # if the emit fails, we lose this one notification — the next
        # change re-emits.  Council compensates with its own polling
        # path on the watcher channel.
        self._last_identity[task_id] = identity

        # First scan for this task ⇒ silent seed.  Without this the
        # watcher would fire a "changed" emit on every agent restart
        # for every task that already exists, which would flood
        # Council and fan out to UIs as a fake invalidation per task.
        if previous is None:
            return

        await self._emit(task_id, identity)

    async def _emit(self, task_id: str, identity: DiffIdentity) -> None:
        """Send the ``TaskDiffChangedRequest`` over the live dispatcher.

        Silent on routine misses (no dispatcher, transient timeout) so
        the watcher doesn't spam logs on long reconnect cycles.
        Keeps a structured log line for unexpected errors so an
        operator can find correlation IDs in Council's logs.
        """
        dispatcher = self._dispatcher_provider()
        if dispatcher is None:
            logger.debug(
                "file_watcher: no dispatcher (stream reconnecting); skipping emit",
                task_id=task_id,
            )
            return

        # at_unix_nanos is wall-clock unix nanoseconds — Council uses
        # it for UI ordering and debounce diagnostics.  Monotonic
        # event-loop time would be wrong here (it's process uptime,
        # not unix epoch) and ``Timestamp`` is the wrong proto type;
        # the field is ``int64 at_unix_nanos`` per the proto.
        try:
            await dispatcher.call(
                task_diff_changed=TaskDiffChangedRequest(
                    task_id=task_id,
                    head_sha=identity.head_sha,
                    working_tree_hash=identity.working_tree_hash,
                    at_unix_nanos=time.time_ns(),
                ),
                timeout=self._emit_timeout_seconds,
            )
            logger.info(
                "file_watcher: task_diff_changed emitted",
                task_id=task_id,
                head_sha=identity.head_sha,
                working_tree_hash=identity.working_tree_hash,
            )
        except (AgentRpcTimeoutError, AgentRpcError) as exc:
            logger.warning(
                "file_watcher: emit failed",
                task_id=task_id, error=str(exc),
            )
        except Exception:
            # Defensive: any unexpected exception MUST NOT escape and
            # tear down the loop.  Logged with traceback so an
            # operator can investigate.
            logger.exception(
                "file_watcher: unexpected emit error",
                task_id=task_id,
            )


__all__ = ["FileWatcher"]
