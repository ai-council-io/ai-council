"""RpcRequest dispatch for the council-agent daemon (T3.5.c + T4.3..T4.6).

Council sends ``CouncilMessage.rpc_request`` frames over the reverse-
connect stream; the agent must reply with exactly one terminal
``AgentMessage.rpc_response`` per ``request_id`` (contract in proto
file-level doc, T3.4). Streaming ops (Exec) interleave additional
``ExecLogLine`` frames with the same ``request_id`` before the
terminal RpcResponse.

T3.5.c shipped the **routing skeleton** with stubbed handlers. All ops now
have real implementations (see ``handlers/`` — clone_repo / delete_task / exec /
get_diff / start_dev_server / stop_dev_server / get_dev_server_status /
get_work_tree_snapshot / suggest_commit_message / commit / push / run_prompt /
cancel_turn / answer_permission / answer_question / copy_attachment /
fetch_local_bundle). The legacy VM-side ``run_task_analysis`` /
``get_task_analysis_report`` ops were removed in T11.5.c.3.b — task-local
analysis runs on Council (ADR-027 amended, option C) via
``get_work_tree_snapshot``.

Design:

  * Op handlers are pluggable: the dispatcher composes each op's body
    with the proto envelope (matching response branch + request_id +
    error). Per-op modules under ``handlers/`` keep the routing layer
    free of subprocess / filesystem concerns.
  * Stateful dependencies (``work_dir`` for clones, future task
    registries) are injected at construction so P4 successors can wire
    in additional state without changing the ``StreamClient`` seam.
  * Unknown ops (future Council version + older agent) produce a
    visible error response rather than crashing — so the in-flight
    request_id gets terminated and Council's UI doesn't show a hung
    op forever.
  * Non-rpc_request frames (hello_ack, whatever Council may add later)
    are silently ignored at DEBUG level.  Post-handshake hello_ack
    would be an oddity but not worth disconnecting over.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    BundleChunk,
    CloneRepoResponse,
    CouncilMessage,
    DeleteTaskRequest,
    FetchLocalBundleResponse,
    FilterLiveTasksRequest,
    RpcRequest,
    RpcResponse,
)
from claude_bridge.claude_code_runner import ExecTarget

from council_agent import work_dir_layout as layout
from council_agent import workspace_container as wc
from council_agent import workspace_egress
from council_agent.agent_rpc_dispatcher import AgentRpcDispatcher, AgentRpcError
from council_agent.client import _current_oneof
from council_agent.fetch_push_credential import NoActiveStreamError
from council_agent.handlers.answer_permission import (
    answer_permission as answer_permission_handler,
)
from council_agent.handlers.answer_question import (
    answer_question as answer_question_handler,
)
from council_agent.handlers.cancel_turn import cancel_turn as cancel_turn_handler
from council_agent.handlers.clone_repo import clone_repo as clone_repo_handler
from council_agent.handlers.commit import commit_as_owner as commit_handler
from council_agent.handlers.copy_attachment import (
    copy_attachment as copy_attachment_handler,
)
from council_agent.handlers.delete_task import CONDEMNED_DIRNAME
from council_agent.handlers.delete_task import delete_task as delete_task_handler
from council_agent.handlers.dev_server import (
    DevServerRegistry,
)
from council_agent.handlers.dev_server import (
    get_dev_server_status as get_dev_server_status_handler,
)
from council_agent.handlers.dev_server import (
    start_dev_server as start_dev_server_handler,
)
from council_agent.handlers.dev_server import (
    stop_dev_server as stop_dev_server_handler,
)
from council_agent.handlers.exec import exec_command as exec_handler
from council_agent.handlers.fetch_local_bundle import (
    fetch_local_bundle as fetch_local_bundle_handler,
)
from council_agent.handlers.get_diff import get_diff as get_diff_handler
from council_agent.handlers.interject import interject as interject_handler
from council_agent.handlers.provision_deployment import (
    provision_deployment as provision_deployment_handler,
)
from council_agent.handlers.push import push as push_handler
from council_agent.handlers.run_precommit_check import (
    run_precommit_check as run_precommit_check_handler,
)
from council_agent.handlers.run_prompt import (
    run_prompt as run_prompt_handler,
)
from council_agent.handlers.suggest_commit_message import (
    suggest_commit_message as suggest_commit_message_handler,
)
from council_agent.handlers.update_toolkit import (
    update_toolkit as update_toolkit_handler,
)
from council_agent.handlers.work_tree_snapshot import (
    get_work_tree_snapshot as get_work_tree_snapshot_handler,
)
from council_agent.mcp_config import SERVER_KEY, conventions_hooks_dir, task_mcp_config, with_the_image_browser
from council_agent.mentor_supervisor import MentorSupervisorHolder
from council_agent.runner_factory import build_runner_for_workspace
from council_agent.task_id_validation import validate_task_id
from council_agent.task_identity import TaskIdentities, TaskProcess, refuse_turn
from council_agent.turn.context import (
    DeferralNoticeRegistry,
    HumanDirectiveRegistry,
    LegsStartedRegistry,
    RunnerRegistry,
)

if TYPE_CHECKING:
    from claude_bridge.config import BridgeSettings
    from claude_bridge.runner_protocol import Runner

    from council_agent.control_protocol_callbacks import MentorTriage

logger = structlog.get_logger(__name__)


SendCallback = Callable[[AgentMessage], Awaitable[None]]


# Returns the active session's AgentRpcDispatcher, or None when the
# stream is between sessions (Push must surface that as an error
# rather than crashing — the helper does so via NoActiveStreamError).
AgentRpcDispatcherProvider = Callable[[], AgentRpcDispatcher | None]


# Default work-dir base — matches the systemd unit's StateDirectory.
# Tests inject their own; production wires in via Settings.work_dir.
_DEFAULT_WORK_DIR = Path("/var/lib/council-agent/dev")

# Default update-request dir (T-VMU) — sibling of work_dir under the
# agent's one writable tree.  The root-owned council-agent-update.path
# unit watches ``request.json`` here.  Tests inject their own.
_DEFAULT_UPDATE_DIR = Path("/var/lib/council-agent/update")

# The stand's name is composed by ``work_dir_layout`` — one author for the layout, because a
# task's HOME is a sibling whose name starts with the stand's (ADR-084), and a listing that
# spells the prefix itself reads the home as a stand with a broken id.
#: The container copy of mcp.json embeds the VM-agent JWT, exactly like its
#: source — so it gets the source's permissions, not the umask's.
_CONTAINER_MCP_MODE = 0o640

# How long a stand must have sat untouched before the sweep will ask about it.
# A stand is created before its task row is committed, so a young one Council
# cannot vouch for is normal, not orphaned; an hour is far past any clone.
_STAND_RECLAIM_MIN_AGE_SECONDS = 3600.0

# The reclaim question is a small round-trip on an already-open stream; a tight
# bound keeps a wedged Council from stalling the sweep loop for a quarter hour.
_STAND_RECLAIM_ASK_TIMEOUT_SECONDS = 15.0

# Where the agent remembers when each task last had a turn.
#
# Beside the stands, never inside one: a stand IS a worktree, so a marker in it
# would surface in `git status` and travel through GetDiff into the user's Files
# pane. `.condemned` already set this convention, and the name does not collide
# with the sweep's `task-` prefix scan.
TURNS_DIRNAME = ".turns"

# When a stand's image cache may be reclaimed to relieve disk pressure.
#
# A fraction alone is useless on a small disk and wasteful on a large one; an
# absolute floor alone waves through 4 % free on a 200 GB disk. Whichever is
# LARGER wins, so both failure modes are covered. 6 GiB is a little over one
# stack's worth of images — enough for the stand that is about to run.
_CACHE_RECLAIM_MIN_FREE_BYTES = 6 * 1024**3
_CACHE_RECLAIM_MIN_FREE_FRACTION = 0.15

# A user working through a task pauses between turns; reclaiming in that gap
# would make every pause cost a cold start.
_CACHE_RECLAIM_MIN_IDLE_SECONDS = 1800.0


def record_stand_turn(work_dir: Path, task_id: str) -> None:
    """Stamp "this task just had a turn" for the pressure reclaim to read.

    The marker's MTIME is the whole payload — the file stays empty. Durable on
    purpose: an in-memory timestamp would make every stand look equally cold
    after an agent restart, and the coldest-first choice would then be a coin
    toss between a task from March and one from ten minutes ago.

    Best-effort. A stand whose marker cannot be written falls back to its
    directory age, which is the same fallback a pre-existing stand gets; failing
    a turn over bookkeeping would be absurd.
    """
    if validate_task_id(task_id) is not None:
        return
    with contextlib.suppress(OSError):
        turns = work_dir / TURNS_DIRNAME
        turns.mkdir(parents=True, exist_ok=True)
        (turns / task_id).touch()


class _CacheReclaimer(Protocol):
    """The three collaborators the pressure reclaim needs.

    Declared structurally so the decision can be tested without docker, a disk,
    or a whole dispatcher.
    """

    async def _task_containers_on_host(self) -> list[str]: ...

    def _turn_in_flight(self, task_id: str) -> bool: ...

    async def _drop_task_container(self, task_id: str) -> bool: ...


async def reclaim_cold_stand_caches(
    reclaimer: _CacheReclaimer,
    *,
    work_dir: Path,
    disk_usage: Callable[[Path], tuple[int, int]] | None = None,
    min_free_bytes: int = _CACHE_RECLAIM_MIN_FREE_BYTES,
    min_free_fraction: float = _CACHE_RECLAIM_MIN_FREE_FRACTION,
    min_idle_seconds: float = _CACHE_RECLAIM_MIN_IDLE_SECONDS,
) -> str | None:
    """Under disk pressure, drop the coldest stand's container. Returns its id.

    The gap this closes: on 2026-08-10 a live task could not start its stack for
    want of 2.3 GB while a task finished two days earlier held a 15 GB image
    store. Every component was behaving correctly — the root reaper refuses a
    store whose container exists, the orphan sweep refuses a stand whose task is
    alive — and no path existed from "the disk is full" back to "this cache is
    disposable".

    What makes this safe is WHAT is dropped. The container and its inner store
    are a CACHE: ``ensure_container_for_turn`` rebuilds it on the next turn, and
    the images come off the VM's local registry mirror. The worktree, the task
    and the session history are untouched, so returning to the task costs a cold
    start and loses nothing. That is why the trigger is pressure and not status —
    nothing here has to decide when a user is finished with a task, which is a
    question this product deliberately never answers (see
    ``reclaim_stands_without_tasks``: a stand lives while its task row lives).

    ONE per pass, deliberately. The agent cannot free these bytes —
    ``/var/lib/sysbox`` is root-only, which is why the root reaper exists — so
    ``docker rm`` only makes the store an orphan and free space does not move
    within this pass. A loop that re-measured to decide whether to keep going
    would see no improvement and drop every cache on the host under one pressure
    reading. The next sweep re-reads a disk the root timer has had its turn on.
    """
    usage = disk_usage if disk_usage is not None else _filesystem_free
    try:
        total, free = usage(work_dir)
    except OSError:
        # Failing to MEASURE pressure must never read AS pressure.
        logger.warning("cache reclaim: could not read disk usage", exc_info=True)
        return None

    floor = max(min_free_bytes, int(total * min_free_fraction))
    if free >= floor:
        return None

    try:
        containers = await reclaimer._task_containers_on_host()  # noqa: SLF001
    except Exception:  # noqa: BLE001 — a sweep must never take the agent down
        logger.warning("cache reclaim: could not list containers", exc_info=True)
        return None

    now = time.time()
    coldest: tuple[float, str] | None = None
    for task_id in containers:
        stand = layout.stand_path(work_dir, task_id)
        # A container without a stand belongs to reap_orphan_task_containers,
        # which removes it regardless of pressure. One owner per case.
        if not stand.is_dir():
            continue
        # An in-flight turn refutes idleness however old the marker looks, and
        # removing the container under one kills the worker mid-sentence.
        if reclaimer._turn_in_flight(task_id):  # noqa: SLF001
            continue
        idle = now - _last_turn_at(work_dir, task_id, stand)
        if idle < min_idle_seconds:
            continue
        if coldest is None or idle > coldest[0]:
            coldest = (idle, task_id)

    if coldest is None:
        logger.info(
            "cache reclaim: under pressure with nothing eligible",
            free_gib=round(free / 1024**3, 1),
            floor_gib=round(floor / 1024**3, 1),
            containers=len(containers),
        )
        return None

    idle_s, task_id = coldest
    if not await reclaimer._drop_task_container(task_id):  # noqa: SLF001
        return None
    logger.info(
        "cache reclaim: dropped the coldest stand's container",
        task_id=task_id,
        idle_days=round(idle_s / 86400.0, 1),
        free_gib=round(free / 1024**3, 1),
        floor_gib=round(floor / 1024**3, 1),
        # Said explicitly because it is counter-intuitive and will otherwise be
        # read as "space freed": the store is now an ORPHAN, and the root timer
        # is what turns that into free bytes.
        note="store is now orphaned; the root reaper frees the bytes",
    )
    return task_id


def _filesystem_free(path: Path) -> tuple[int, int]:
    """``(total, free)`` for the filesystem holding ``path``, in bytes."""
    usage = shutil.disk_usage(path)
    return usage.total, usage.free


def _hooks_api_url(conventions_dir: str) -> str:
    """The Council REST base the convention hooks are configured with, or "".

    Reads the installed hooks ``config.json``. Never raises — a VM without the hook package simply
    has no such URL.
    """
    try:
        data = json.loads((Path(conventions_dir) / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    api_url = data.get("api_url") if isinstance(data, dict) else None
    return api_url if isinstance(api_url, str) else ""


def _mcp_url_in(config_path: str) -> str:
    """The ``ai-council`` endpoint out of an MCP config file, or "". Never raises."""
    try:
        doc = json.loads(Path(config_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    servers = doc.get("mcpServers") if isinstance(doc, dict) else None
    entry = servers.get(SERVER_KEY) if isinstance(servers, dict) else None
    url = entry.get("url") if isinstance(entry, dict) else None
    return url if isinstance(url, str) else ""


def _task_hook_urls(conventions_dir: str, agent_mcp_config: str, *, sysbox: bool) -> tuple[str, str]:
    """Where a task's hooks reach Council: the REST base and the MCP endpoint; "" stamps nothing.

    The MCP endpoint is the one this agent registered for its worker, loopback-rewritten inside a
    Model B container exactly as the worker's own copy is (`_render_container_mcp`): the hooks have
    the project rules rendered there (HK-1.2), and their config.json ``mcp_url`` is the Council
    host's default, which a task on a VM cannot reach. The REST base is stamped only inside a
    container, and only when the rewrite changed it: the hooks' own config.json names the right
    host otherwise. Never raises.
    """
    mcp_url = _mcp_url_in(agent_mcp_config) if agent_mcp_config else ""
    if not sysbox:
        return "", mcp_url
    api_url = _hooks_api_url(conventions_dir)
    rewritten = workspace_egress.rewrite_localhost(api_url) if api_url else ""
    return (rewritten if rewritten != api_url else ""), workspace_egress.rewrite_localhost(mcp_url)


def _last_turn_at(work_dir: Path, task_id: str, stand: Path) -> float:
    """When this task last had a turn, as an epoch time.

    Falls back to the stand's own mtime when no marker exists — stands predating
    the marker, and stands whose first turn has not run yet. Treating a missing
    marker as infinitely idle would reap a stand cloned a minute ago.
    """
    marker = work_dir / TURNS_DIRNAME / task_id
    for candidate in (marker, stand):
        try:
            return candidate.stat().st_mtime
        except OSError:
            continue
    # Neither could be read: claim it is brand new rather than ancient, so an
    # unreadable stat can never be the reason a cache is destroyed.
    return time.time()


def _read_existing_project_name(stand_path: Path) -> str:
    """Read ``env.AI_COUNCIL_PROJECT_NAME`` from a stand's existing
    ``.claude/settings.json``, or "" if absent/unreadable.

    Lets startup recovery (which has no project_name) preserve the project
    identity a prior clone/fetch wrote, so a restart doesn't strand the
    convention hooks without a resolvable project.
    """
    settings = stand_path / ".claude" / "settings.json"
    try:
        if settings.is_file():
            data = json.loads(settings.read_text(encoding="utf-8"))
            env = data.get("env")
            if isinstance(env, dict):
                name = env.get("AI_COUNCIL_PROJECT_NAME", "")
                return name if isinstance(name, str) else ""
    except (OSError, ValueError):
        pass
    return ""


class _StandReclaimer(Protocol):
    """The two collaborators the reclaim sweep needs.

    Declared structurally so the sweep can be tested without building a whole
    dispatcher — and so the reading of it stays obvious: it asks a question and
    it condemns, nothing else.
    """

    async def _ask_council_which_tasks_live(
        self, task_ids: list[str],
    ) -> set[str]: ...

    async def _condemn_stand(self, task_id: str) -> None: ...


class _StackStopper(Protocol):
    """What stopping a finished task's stack needs, and nothing else."""

    async def _ask_council_which_tasks_finished(
        self, task_ids: list[str],
    ) -> set[str]: ...

    async def _running_stack_size(self, task_id: str) -> int: ...

    async def _stop_task_stack(self, task_id: str) -> bool: ...


async def stop_finished_task_stacks(
    stopper: _StackStopper, *, task_ids: list[str],
) -> int:
    """Stop the compose stack of every task Council reports terminal. Returns how many.

    The gap: on 2026-08-10 task 55ece313 finished its turn and left 25 containers
    running inside its stand — the whole ai-council stack the worker had brought up
    to verify in a browser. Nothing tore it down.
    ``reclaim_stands_without_tasks`` only acts once the task ROW is gone, and the
    disk-pressure cache reclaim only drops a container when space runs short, so a
    finished task's RUNTIME simply kept running.

    What this deliberately does NOT do:

    * not remove the stand — "a stand lives while its task row lives; deletion is
      the user's explicit signal" is a decision, and the diff is still worth
      reading after the task is done;
    * not remove the container — that drops the inner image store with it, turning
      a revisit into a cold rebuild;
    * not touch a task that is still working — stopping the stack a worker is
      verifying against would break the very check it is running.

    So: ``workspace-env down`` and nothing else. Reversible, and the next turn's
    ``up`` is fast because every image is still local.

    Council is asked because status is Council's to know, and the answer rides the
    ``filter_live_tasks`` op that this sweep already sends — no new round trip. It
    is deliberately NOT driven from ``task_lifecycle``: that is a long-lived
    Temporal workflow where adding an activity to a live path zombifies every
    in-flight execution unless gated, and this needs no such risk.
    """
    if not task_ids:
        return 0
    try:
        finished = await stopper._ask_council_which_tasks_finished(  # noqa: SLF001
            task_ids,
        )
    except Exception:  # noqa: BLE001 — same posture as the orphan sweep
        logger.warning(
            "stack teardown: could not ask Council which tasks are finished — "
            "stopping nothing this pass",
            candidates=len(task_ids), exc_info=True,
        )
        return 0

    stopped = 0
    for task_id in sorted(finished):
        # Cheap probe first: without it a quarter-hourly sweep would exec
        # ``compose down`` into every finished stand forever, and the log line
        # would appear on passes where nothing changed.
        try:
            running = await stopper._running_stack_size(task_id)  # noqa: SLF001
        except Exception:  # noqa: BLE001 — one bad stand must not stop the rest
            logger.warning(
                "stack teardown: could not size the stack",
                task_id=task_id, exc_info=True,
            )
            continue
        if running <= 0:
            continue
        try:
            if await stopper._stop_task_stack(task_id):  # noqa: SLF001
                stopped += 1
                logger.info(
                    "stack teardown: stopped a finished task's stack",
                    task_id=task_id, containers=running,
                )
        except Exception:  # noqa: BLE001
            logger.warning(
                "stack teardown: failed for one stand",
                task_id=task_id, exc_info=True,
            )
    return stopped


async def reclaim_stands_without_tasks(
    dispatcher: _StandReclaimer,
    *,
    work_dir: Path,
    min_age_seconds: float = _STAND_RECLAIM_MIN_AGE_SECONDS,
) -> int:
    """Condemn stands whose task no longer exists anywhere in Council.

    The gap this closes: ``DELETE /api/v1/tasks/{id}`` fires a BEST-EFFORT
    ``DeleteTask`` and then drops the row. When that dispatch does not land —
    agent offline, VM down, dispatch error — the directory stays and nothing
    remembers it is owed, because the row Council would have asked about is
    gone. The delete handler names ``task_lifecycle_reconciliation`` as the
    durable backstop; that sweep reclaims orphaned Temporal WORKFLOWS, not
    worktrees. Observed on council-vm-laptop: 31 stands, 2.2 GB, beside a sweep
    logging ``condemned_finished=0 reclaimed=0`` every quarter hour.

    Neither side can decide this alone — the agent knows what is on its disk,
    Council knows what still exists — so the agent asks and Council answers.

    Three properties this must have, and each is a test:

    * **Fail closed.** No answer, a failed call, a partial reply: reclaim
      nothing. Deleting a user's work because a question went unanswered is
      worse than the leak it fixes.
    * **Never race a fresh stand.** A stand exists before its task row is
      committed and before Council can vouch for it, so anything younger than
      ``min_age_seconds`` is neither asked about nor touched.
    * **One removal path.** Condemning goes through ``delete_task`` exactly as
      Council's own request does, so a root-owned leftover still lands in
      ``.condemned`` for the root timer instead of being silently skipped.
    * **Read the disk through one parser.** ``work_dir_layout.tasks_on_disk``, never a prefix
      test here. A task's private home is a SIBLING of its stand (``task-<id>.claude``,
      ADR-084), so ``startswith("task-")`` accepts it and yields the id ``<id>.claude`` — which
      Council cannot answer about. Measured on production 2026-09-14: state-service refused the
      malformed UUID 2344 times, the answer failed 586 times, and because an unanswered question
      reclaims nothing, **this sweep had reclaimed nothing on that VM since 2026-09-11**.

    Returns how many stands were reclaimed.
    """
    cutoff = time.time() - min_age_seconds
    candidates = [
        task.task_id
        for task in layout.tasks_on_disk(work_dir)
        if task.newest_mtime() <= cutoff
    ]
    if not candidates:
        return 0

    try:
        live = await dispatcher._ask_council_which_tasks_live(candidates)  # noqa: SLF001
    except Exception:  # noqa: BLE001 — fail closed, try again next sweep
        logger.warning(
            "stand reclaim: could not ask Council which tasks are live — "
            "reclaiming nothing this pass",
            candidates=len(candidates), exc_info=True,
        )
        return 0

    reclaimed = 0
    for task_id in candidates:
        if task_id in live:
            continue
        try:
            await dispatcher._condemn_stand(task_id)  # noqa: SLF001
        except Exception:  # noqa: BLE001 — one bad stand must not stop the rest
            logger.warning(
                "stand reclaim: failed for one stand",
                task_id=task_id, exc_info=True,
            )
            continue
        reclaimed += 1
        logger.info(
            "stand reclaim: condemned a stand whose task no longer exists",
            task_id=task_id,
        )
    return reclaimed


class RpcDispatcher:
    """Routes ``rpc_request`` frames to per-op handlers.

    State-bearing dependencies (``work_dir`` for CloneRepo, future task
    registries for Exec/GetDiff) are constructor-injected so tests can
    point at a temporary dir without monkey-patching module globals.

    ``agent_rpc_dispatcher_provider`` is a lazy lookup for the current
    session's ``AgentRpcDispatcher`` — needed by Push (T8.3.2) so its
    handler can issue agent-initiated ``RequestPushCredential`` ops via
    the same ControlChannel.  Lazy because the StreamClient owns the
    dispatcher and rebuilds it on each reconnect; capturing a stale
    instance at dispatcher-construction time would silently break
    push-after-reconnect.  Tests pass a closure returning a fake
    dispatcher; production wires it to ``StreamClient.current_dispatcher``.
    """

    def __init__(
        self,
        *,
        work_dir: Path | None = None,
        agent_rpc_dispatcher_provider: AgentRpcDispatcherProvider | None = None,
        update_dir: Path | None = None,
        bundle_id: str = "",
        mentor_live: bool = False,
        mcp_config_path: str = "",
        workspace_container_mode: str = "host",
        workspace_image: str = "",
        workspace_container_cpus: str = "",
        workspace_container_memory: str = "",
        workspace_container_pids_limit: int = 0,
    ) -> None:
        self._work_dir = work_dir or _DEFAULT_WORK_DIR
        # Model B — when "sysbox", each task runs inside its own sysbox container
        # and the worker is execed inside it. "host" (default) = unchanged.
        self._sysbox = workspace_container_mode == "sysbox"
        self._workspace_image = workspace_image
        self._workspace_cpus = workspace_container_cpus
        self._workspace_memory = workspace_container_memory
        self._workspace_pids_limit = workspace_container_pids_limit
        # Live mentor supervision (off by default). When on, each task gets a
        # MentorSupervisorHolder (its .decide is injected into the control
        # protocol's permission decider) and run_prompt attaches a per-turn
        # supervisor that gates mutating actions.
        self._mentor_live = mentor_live
        # The MCP config path THIS agent owns (the file it actually wrote). When
        # set + present, it overrides the orchestrator-sent ``mcp_config_path`` on
        # RunPrompt so the agent's real path is authoritative — no out-of-band env
        # export needed to keep host-dev and the orchestrator in agreement. The identities hold it:
        # whom each task acts as (RN-3.1) — its owner, asked of Council when its claude starts,
        # never this machine. The provider is late-bound (``set_agent_rpc_dispatcher_provider``).
        self._identities = TaskIdentities(agent_rpc_dispatcher_provider, mcp_config_path, self._work_dir)
        # T-VMU — toolkit self-update.  ``update_dir`` is the agent-
        # writable directory the UpdateToolkit handler drops its request
        # file into for the root-owned updater to pick up; ``bundle_id``
        # is the content id of the running venv, echoed back to Council
        # in the UpdateToolkit response so it can detect an immediate
        # no-op (already at target).
        self._update_dir = update_dir or _DEFAULT_UPDATE_DIR
        self._bundle_id = bundle_id
        self._agent_rpc_dispatcher_provider = agent_rpc_dispatcher_provider
        # task_id → MentorSupervisorHolder (only when mentor_live). Created
        # per-task (clone / lazily on first turn); its ``.decide`` is injected
        # into the control protocol's permission decider via the runner factory,
        # and run_prompt sets/clears the per-turn ``.supervisor``.
        self._mentor_holders: dict[str, MentorSupervisorHolder] = {}
        # Approach A — PERSISTENT per-task runner. The claude-code runner holds a
        # long-lived control-protocol session (one claude process spanning all the
        # task's turns, no respawn / no --resume). Created lazily on the first turn
        # (get_or_create_task_runner), closed in _teardown_task_session. The
        # per-task lock serialises concurrent run_prompt RPCs on the SAME task so
        # two turns never drive the one session at once.
        self._task_runners: dict[str, Runner] = {}
        self._task_runner_locks: dict[str, asyncio.Lock] = {}
        # Per-task clone lock: serialises CloneRepo ops on the SAME task so a
        # retried/duplicate dispatch can't ``rmtree`` + re-clone over a clone
        # that's still writing — which deletes its in-flight ``tmp_pack`` and
        # fails the other with "could not open tmp_pack: No such file /
        # fetch-pack: invalid index-pack output". The waiter then sees the
        # populated stand and returns its HEAD idempotently.
        self._task_clone_locks: dict[str, asyncio.Lock] = {}
        # P6.5 — workspace chat run_prompt op life-cycle.  Keyed by the
        # original RunPromptRequest's request_id (same id api-gateway
        # subscribes via StreamPromptEvents); value = the active
        # :class:`Runner` instance.  Concurrent CancelTurn /
        # AnswerPermission / AnswerQuestion frames look up here and
        # delegate to the runner.  Dropped automatically by the
        # run_prompt handler's ``finally`` block on turn end.
        self._runner_registry: RunnerRegistry = {}
        # What the human said while a turn was between runner legs, keyed the
        # same way.  Drained by the run_prompt review-steer loop ahead of any
        # mentor correction; dropped with the turn by its ``finally``.
        self._human_directives: HumanDirectiveRegistry = {}
        # Turns that have reached their runner legs, keyed the same way. It is
        # what lets ``interject`` tell "the mentor is mid-review, hold it" from
        # "this turn is parked in a gate and may never run a leg", where holding
        # is a promise nobody can keep. Added by the run_prompt handler once
        # past every early-return gate; discarded with the turn.
        self._legs_started: LegsStartedRegistry = set()
        # Prompts that have already said why they are waiting, so a turn
        # re-offered every 30 s explains itself once instead of thirty times.
        self._deferral_notices: DeferralNoticeRegistry = set()
        # ADR-033 — chunk queues for in-flight ``FetchLocalBundle`` ops,
        # keyed by request_id.  The dispatcher routes inbound
        # ``CouncilMessage.bundle_chunk`` frames into the matching queue;
        # the handler (running as a background task — see
        # ``_bundle_handler_tasks`` below) drains it.  Cleaned up by the
        # handler task's ``finally`` so queues never leak past op end.
        # Each queue is bounded so a slow / wedged handler exerts
        # backpressure end-to-end through HTTP/2 flow control rather
        # than buffering the entire bundle in agent RAM (queues are
        # created in ``_spawn_bundle_handler`` with maxsize set there).
        self._bundle_chunk_queues: dict[str, asyncio.Queue[BundleChunk]] = {}
        # Strong references to running handler tasks — without these,
        # ``asyncio.create_task`` results may be garbage-collected
        # mid-flight (Python's task-tracking is weak by default).
        self._bundle_handler_tasks: dict[str, asyncio.Task[None]] = {}
        # Catch-all set for fire-and-forget tasks that don't fit the
        # per-request_id pattern (e.g. the duplicate-request error
        # response in ``_spawn_bundle_handler``).  ``add_done_callback``
        # discards entries on completion so the set bounded.
        self._fire_and_forget_tasks: set[asyncio.Task[None]] = set()
        # T10.4.a — P10 dev-server preview registry.  In-memory PID
        # tracking keyed by task_id.  Does NOT survive an agent
        # restart by design — T10.4.c orchestrator reconciliation
        # loop is the durable source of truth (state-service
        # ``dev_server`` table).  GetDevServerStatus → NOT_FOUND after
        # an agent restart is the orchestrator's signal to tear down
        # the corresponding Caddy route + flip the registry row to
        # ``crashed``.
        self._dev_server_registry = DevServerRegistry()

    @property
    def runner_registry(self) -> RunnerRegistry:
        """Read-only view for tests + observability.  Production callers
        do not mutate this directly — handlers manage life-cycle."""
        return self._runner_registry

    def set_agent_rpc_dispatcher_provider(
        self, provider: AgentRpcDispatcherProvider,
    ) -> None:
        """Late-bind the agent-RPC dispatcher provider.

        ``main.py`` constructs the ``RpcDispatcher`` before the
        ``StreamClient`` exists (the dispatcher's ``handle`` method is
        the client's ``inbound_handler``), so the provider closure
        cannot be passed at ctor time.  Setter avoids the chicken-and-
        egg without forcing a wrapper class.
        """
        self._agent_rpc_dispatcher_provider = provider
        self._identities.council = provider

    async def _setup_task_session(
        self, *, task_id: str, stand_path: Path, project_name: str = "",
        start_container: bool = True,
    ) -> None:
        """Per-task setup on clone/fetch: create the mentor holder (when the live
        mentor is on) + write ``.claude/settings.json`` with the AI Council
        convention hooks (+ ``AI_COUNCIL_PROJECT_NAME``).

        Permission gating is the control protocol's job (``can_use_tool``), not a
        PreToolUse hook — so NO permission hook is written (writing one would
        double-gate every tool call). Errors are logged, never raised: a settings
        glitch must not flip the task into ``abandoned``.
        """
        # Live mentor: a per-task holder the run_prompt handler fills with a
        # per-turn supervisor; its .decide is injected into the control protocol's
        # permission decider via the runner factory.
        if self._mentor_live:
            self._mentor_holders.setdefault(task_id, MentorSupervisorHolder(self._identities.acting_as(task_id)))

        # Late import to keep module-level imports cycle-free with
        # claude_bridge.task_settings (it imports nothing from us).
        try:
            from claude_bridge.task_settings import HookEndpoints, write_task_settings_file
        except ImportError as exc:
            logger.warning(
                "convention settings write skipped — claude_bridge unavailable",
                task_id=task_id, error=str(exc),
            )
            return
        try:
            # Recovery / fetch may not carry a project_name — preserve the one a
            # prior clone stamped into settings.json so conventions still resolve.
            if not project_name:
                project_name = _read_existing_project_name(stand_path)
            # AI Council convention hooks live next to this agent's home
            # (~/.claude/hooks/ai-council-conventions), installed by
            # install-council-agent.sh. Missing dir → no hooks (graceful).
            conventions_dir = str(conventions_hooks_dir())
            api_url, mcp_url = _task_hook_urls(conventions_dir, self._identities.agent_mcp_config, sysbox=self._sysbox)
            write_task_settings_file(
                task_dir=stand_path,
                task_id=task_id,
                project_name=project_name,
                conventions_hooks_dir=conventions_dir,
                endpoints=HookEndpoints(api_url=api_url, mcp_url=mcp_url),
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "writing .claude/settings.json failed — conventions disabled",
                task_id=task_id, error=str(exc),
            )

        # Model B: bring up the per-task sysbox container the worker runs inside.
        # Skipped on the recovery path — see reap/recovery notes below.
        if self._sysbox and start_container:
            await self._ensure_workspace_container(task_id, stand_path)

    def _render_container_mcp(self, task_id: str, *, worktree: str) -> str:
        """Render the task's own MCP config into its claude home; return the path, or "".

        "" when this agent has no MCP config, or the task's copy could not be written — the
        container then gets no config mount, and the worker's turn says ``ai-council (failed)``
        rather than dialling Council under another task's name. The copy is this agent's config
        as THIS task's caller (``mcp_config.task_mcp_config``): loopback rewritten to the host
        gateway alias, the browser tool the image's, and the ``ai-council`` entry naming the task
        as its session and the stand as its tree, so a knowledge write finds the branch its hooks reported
        (ADR-098). One copy for the whole VM, as before, gave every task the same anonymous
        caller, and a write from one task read whichever branch any task of the project had
        reported last.

        Mounted OVER the agent's mcp path, so ``--mcp-config`` is unchanged. It carries the
        VM-agent JWT exactly like its source, so it gets the source's mode — the shared copy
        once did not (``write_text`` under the default umask left a world-readable credential
        on every VM, 2026-08-17). The home is writable from inside the container, which is why
        the write goes through ``wc.write_into_task_home``.

        What it does not do: touch the copy the previous agent version rendered beside the
        source (``<mcp.json>.container.json``). A task container created before the upgrade still
        has that file mounted, and a mount source that vanished fails the container's next
        ``docker start``.
        """
        src = self._identities.agent_mcp_config
        if not src or not Path(src).exists():
            return ""
        try:
            source = with_the_image_browser(workspace_egress.rewrite_localhost(Path(src).read_text(encoding="utf-8")))
            text = task_mcp_config(source, task_id=task_id, worktree=worktree, token=self._identities.token_of(task_id))
            path = wc.write_into_task_home(
                wc.task_claude_home(self._work_dir, task_id),
                wc.TASK_MCP_CONFIG_FILENAME,
                text,
                mode=_CONTAINER_MCP_MODE,
            )
        except (OSError, ValueError) as exc:
            logger.warning(
                "could not render the task's MCP config — the worker runs without AI Council",
                task_id=task_id, error=str(exc),
            )
            return ""
        return str(path)

    async def _ensure_workspace_container(
        self, task_id: str, stand_path: Path,
    ) -> None:
        """Best-effort start of the task's sysbox container + readiness wait.

        Never raises: a container failure is logged; the worker turn then surfaces
        the error itself. Mounts are built from whatever exists (worktree always;
        creds / mcp / hooks when present) so a partial setup still gets a usable
        container.
        """
        try:
            worktree = str(stand_path)

            # The task's OWN claude home, plus the host home mounted beside it
            # for credentials alone. Everything else the CLI writes — plans,
            # session files, shell history — stays inside this task. See
            # wc.CLAUDE_HOME_MOUNT for what the shared version cost.
            #
            # Gate on the host DIRECTORY existing, NOT the creds FILE: a
            # container created BEFORE sign-in (fresh VM, or right after the
            # token was cleared) must still pick up the creds that a later
            # HOST-side ``claude auth login`` (chat-link re-auth) writes into
            # it. Gating on the file left such containers unauthenticated
            # forever even after a successful login.
            claude_home = Path.home() / ".claude"
            creds = claude_home / ".credentials.json"
            task_home = ""
            if claude_home.is_dir():
                if not creds.exists():
                    logger.warning(
                        "claude credentials absent at container start — the "
                        "task home links to them anyway; a later host-side "
                        "sign-in lands behind the link",
                        task_id=task_id, path=str(creds),
                    )
                try:
                    task_home = str(await asyncio.to_thread(
                        wc.prepare_task_claude_home,
                        work_dir=self._work_dir,
                        task_id=task_id,
                        host_claude_home=claude_home,
                    ))
                except OSError as exc:
                    # build_mounts falls back to the shared home and says so.
                    logger.warning(
                        "could not prepare the task's private claude home",
                        task_id=task_id, error=str(exc),
                    )
            else:
                logger.warning(
                    "no ~/.claude directory to mount into the task container",
                    task_id=task_id, path=str(claude_home),
                )

            container_mcp = self._render_container_mcp(task_id, worktree=worktree)
            hooks_dir = conventions_hooks_dir()

            # ONE mount builder, shared with the isolation gate leg. Two copies
            # of this list is how an isolation property passes its test and
            # ships broken.
            mounts = wc.build_mounts(
                worktree=worktree,
                claude_home_dir=str(claude_home) if claude_home.is_dir() else "",
                task_claude_home_dir=task_home,
                container_mcp_file=container_mcp,
                mcp_mount_path=self._identities.agent_mcp_config,
                hooks_dir=str(hooks_dir) if hooks_dir.exists() else "",
            )

            # The container inherits neither the host's /etc/hosts nor, in
            # general, its resolver — so a Council NAME the host maps to a LAN
            # address can resolve to something else inside, and the worker's MCP
            # connection dies before a packet leaves the VM. Carry the host's own
            # answers in as --add-host so the worker reaches what the mentor
            # reaches. Resolution is blocking I/O; keep it off the loop.
            mcp_url = _mcp_url_in(container_mcp) if container_mcp else ""
            extra_hosts = await asyncio.to_thread(
                workspace_egress.container_host_entries,
                [mcp_url, _hooks_api_url(str(hooks_dir))],
            )

            name = await wc.ensure_task_container(
                task_id,
                image=self._workspace_image,
                mounts=mounts,
                extra_hosts=extra_hosts,
                cpus=self._workspace_cpus,
                memory=self._workspace_memory,
                pids_limit=self._workspace_pids_limit,
            )
            ready = await wc.wait_inner_dockerd_ready(name)
            if not ready:
                logger.warning(
                    "task container inner dockerd not ready — first compose may wait",
                    task_id=task_id, name=name,
                )
            await self._log_council_reachability(task_id, name, mcp_url)
        except Exception as exc:  # noqa: BLE001 — never flip the task to abandoned
            logger.exception(
                "workspace container setup failed",
                task_id=task_id, error=str(exc),
            )

    @staticmethod
    async def _log_council_reachability(
        task_id: str, name: str, mcp_url: str,
    ) -> None:
        """Say, at stand setup, whether the worker can actually reach Council.

        Without this the failure is one warning line in the task chat
        (``ai-council (failed)`` from the vendor CLI's init frame), and working
        out WHY means correlating the chat, the mcp-server access log and this
        agent's config by hand — the 2026-08-17 investigation did exactly that.
        A stand that cannot reach Council should say so where the stand is built.

        The URL is safe to log: the credential lives in the entry's ``headers``,
        never in the URL. Reports only — a failed probe never blocks the task,
        because a worker with no knowledge base still beats no worker at all.
        """
        if not mcp_url:
            logger.warning(
                "no ai-council MCP endpoint configured for the task container — "
                "the worker will run without the knowledge base",
                task_id=task_id, name=name,
            )
            return
        try:
            code = await wc.probe_url_from_container(name, mcp_url)
        except Exception:  # noqa: BLE001 — diagnosis must never break setup
            logger.warning(
                "could not probe Council reachability from the task container",
                task_id=task_id, name=name, exc_info=True,
            )
            return
        if code:
            logger.info(
                "Council MCP endpoint reachable from the task container",
                task_id=task_id, name=name, url=mcp_url, http_status=code,
            )
            return
        logger.warning(
            "Council MCP endpoint UNREACHABLE from inside the task container — "
            "the worker will start without AI Council tools. The mentor runs on "
            "the VM host and may still reach it: check that this URL resolves "
            "and routes from the container's network namespace",
            task_id=task_id, name=name, url=mcp_url,
        )

    async def _teardown_task_session(
        self, task_id: str, *, reclaim_stand: bool = False,
    ) -> None:
        """Drop the per-task mentor holder + close the persistent runner (on
        delete_task / shutdown). Closing the runner terminates its long-lived
        control-protocol claude process.

        ``reclaim_stand`` is opt-IN and destructive: it empties the task's working
        tree from inside its container. Only the delete path may pass it — a
        shutdown must leave the stand exactly where it is, and defaulting to False
        means a future shutdown caller cannot inherit the destruction by accident.
        """
        self._mentor_holders.pop(task_id, None)
        self._identities.forget(task_id)
        runner = self._task_runners.pop(task_id, None)
        if runner is not None:
            with contextlib.suppress(Exception):
                await runner.close()
        self._task_runner_locks.pop(task_id, None)
        self._task_clone_locks.pop(task_id, None)
        # Model B: remove the task's sysbox container (reaps the inner dockerd +
        # every stack the worker brought up — no port/volume leak). Best-effort.
        if self._sysbox:
            # ORDER MATTERS. The stand must be emptied from INSIDE the container
            # first: the worker runs as root in there, so its pnpm store /
            # Playwright profile / git objects are root-owned on the host and the
            # unprivileged agent can never unlink them. Once the container is
            # gone that privilege is gone with it and the stand leaks forever.
            if reclaim_stand:
                with contextlib.suppress(Exception):
                    await wc.reclaim_stand_from_inside(
                        task_id, str(layout.stand_path(self._work_dir, task_id)),
                    )
            with contextlib.suppress(Exception):
                await wc.teardown_task_container(wc.container_name_for(task_id))

    def get_or_create_task_runner(
        self,
        *,
        task_id: str,
        provider: str,
        model: str,
        settings: BridgeSettings,
        mentor_triage: MentorTriage | None = None,
    ) -> Runner:
        """The persistent runner for a task — built once (approach A), reused for
        every subsequent turn so the control-protocol claude session lives across
        turns. The backend/model are fixed at first creation (the task's config)."""
        existing = self._task_runners.get(task_id)
        if existing is not None:
            return existing
        # Model B: run the worker inside the task's sysbox container.
        exec_target = (
            ExecTarget(container_name=wc.container_name_for(task_id))
            if self._sysbox
            else None
        )
        runner, _router = build_runner_for_workspace(
            provider=provider, model=model, settings=settings, log=logger, mentor_triage=mentor_triage,
            process=TaskProcess(exec_target=exec_target, environment=self._identities.environment_of(task_id)),
        )
        self._task_runners[task_id] = runner
        return runner

    async def reset_task_runner(
        self,
        *,
        task_id: str,
        provider: str,
        model: str,
        settings: BridgeSettings,
        mentor_triage: MentorTriage | None = None,
    ) -> Runner:
        """Drop the task's persistent runner and build a FRESH one.

        Recovers from a stale ``--resume``: after an agent restart the persistent
        runner is rebuilt and reconnects with the task's stored ``session_id``, but
        that session lived in a DIFFERENT environment (the host before the sysbox
        switch, or a prior container instance) and cannot be resumed inside the
        current container — claude exits rc=1 and the control-protocol subprocess
        dies. A dead subprocess can't be revived, so ``run_prompt``'s stale-resume
        retry calls this to discard it and start fresh (no ``--resume``)."""
        old = self._task_runners.pop(task_id, None)
        if old is not None:
            with contextlib.suppress(Exception):
                await old.close()
        return self.get_or_create_task_runner(
            task_id=task_id, provider=provider, model=model,
            settings=settings, mentor_triage=mentor_triage,
        )

    async def ensure_container_for_turn(self, task_id: str) -> None:
        """Bring up the task's container just before it is used.

        Creation used to happen when a stand DIRECTORY was discovered, which is a
        different claim: a directory survives a failed teardown, so every agent
        restart resurrected containers for tasks that no longer existed. Doing it
        here ties the container to work actually arriving for the task — the only
        signal the agent has that Council still knows about it.

        Idempotent (``ensure_task_container`` returns the running one), so the
        common case — the container is already up — costs one docker call.
        """
        stand = layout.stand_path(self._work_dir, task_id)
        # Stamped for the pressure reclaim BEFORE the sysbox check and before the
        # stand test, because "this task is being worked on" is true either way.
        # Recording it only on the container path would make host-mode stands and
        # not-yet-cloned tasks look permanently cold.
        record_stand_turn(self._work_dir, task_id)
        if not self._sysbox:
            return
        if not stand.is_dir():
            return  # nothing cloned yet; the clone path sets the session up
        await self._ensure_workspace_container(task_id, stand)

    def task_runner_lock(self, task_id: str) -> asyncio.Lock:
        """Per-task lock serialising run_prompt turns on the same persistent
        session (one process can run one turn at a time)."""
        lock = self._task_runner_locks.get(task_id)
        if lock is None:
            lock = asyncio.Lock()
            self._task_runner_locks[task_id] = lock
        return lock

    def task_clone_lock(self, task_id: str) -> asyncio.Lock:
        """Per-task lock serialising CloneRepo ops so a retried dispatch can't
        clobber an in-flight clone's working tree."""
        lock = self._task_clone_locks.get(task_id)
        if lock is None:
            lock = asyncio.Lock()
            self._task_clone_locks[task_id] = lock
        return lock

    async def aclose_all_task_runners(self) -> None:
        """Close every persistent task runner on clean shutdown so their
        long-lived control-protocol claude processes don't orphan."""
        runners = list(self._task_runners.values())
        self._task_runners.clear()
        self._task_runner_locks.clear()
        self._task_clone_locks.clear()
        for runner in runners:
            with contextlib.suppress(Exception):
                await runner.close()

    def _mentor_holder_for(self, task_id: str) -> MentorSupervisorHolder | None:
        """Per-task mentor holder, lazily created when the live mentor is on.

        Survives an agent restart that lost the in-memory map: the first
        run_prompt turn after restart re-creates it (run_prompt re-attaches the
        per-turn supervisor each turn anyway).
        """
        if not self._mentor_live:
            return None
        return self._mentor_holders.setdefault(task_id, MentorSupervisorHolder(self._identities.acting_as(task_id)))

    async def recover_task_sessions_on_startup(self) -> None:
        """Re-write ``.claude/settings.json`` (convention hooks) for task stands
        left on disk after an agent restart, so a pre-existing task's worker /
        mentor sessions keep receiving conventions. The mentor holder is recreated
        lazily on the next turn (see :meth:`_mentor_holder_for`).
        """
        await self.finish_condemned_stands()

        tasks = layout.tasks_on_disk(self._work_dir)
        if not tasks and not self._work_dir.exists():
            return  # first-ever boot — clone creates the work dir.

        recovered = 0
        for task in tasks:
            if task.stand is None:
                # A home whose stand is gone is debris for the reclaim sweep, not a session to
                # restore: there is no worktree to write `.claude/settings.json` into.
                continue
            task_id, entry = task.task_id, task.stand
            if (self._work_dir / CONDEMNED_DIRNAME / task_id).exists():
                # Council said delete this and the removal did not finish. The
                # directory is debris, not a stand.
                continue
            try:
                # Restore the session (settings.json + mentor holder) but do NOT
                # start the container. A directory on disk is not evidence that
                # the task still exists — a delete whose teardown failed leaves
                # one behind, and starting a container for it resurrected the
                # stand on EVERY agent restart, forever, with nothing to reap it:
                # the orphan sweep keys on the worktree being gone, and here it
                # is not. Observed 2026-07-31 — a toolkit update brought back
                # three stands whose tasks had been deleted hours earlier.
                #
                # The container is created lazily instead, on the first turn that
                # actually needs it (see ensure_container_for_turn). A stand
                # nobody works on therefore costs nothing but its directory.
                await self._setup_task_session(
                    task_id=task_id, stand_path=entry, start_container=False,
                )
                recovered += 1
            except Exception as exc:  # noqa: BLE001 — per-task isolation
                logger.exception(
                    "task session recovery failed — skipping (others recover)",
                    task_id=task_id, stand_path=str(entry), error=str(exc),
                )
        logger.info(
            "task sessions recovered on startup",
            count=recovered, work_dir=str(self._work_dir),
        )

        await self.reap_orphan_task_containers()

    async def _ask_council_which_tasks_live(self, task_ids: list[str]) -> set[str]:
        """Ask Council which of ``task_ids`` still have a task row.

        Raises when there is nobody to ask (between streams) or the call fails —
        the caller treats that as "reclaim nothing", which is the only safe
        reading of an unanswered question about what to delete.
        """
        dispatcher = (
            self._agent_rpc_dispatcher_provider()
            if self._agent_rpc_dispatcher_provider is not None
            else None
        )
        if dispatcher is None:
            msg = "no active Council stream to ask"
            raise NoActiveStreamError(msg)
        response = await dispatcher.call(
            filter_live_tasks=FilterLiveTasksRequest(task_ids=list(task_ids)),
            timeout=_STAND_RECLAIM_ASK_TIMEOUT_SECONDS,
        )
        payload = response.filter_live_tasks
        if payload is None:
            msg = "Council answered without a filter_live_tasks payload"
            raise AgentRpcError(msg)
        return set(payload.live_task_ids)

    def _stand_task_ids(self) -> list[str]:
        """Task ids this VM holds a stand for, from the disk.

        The disk is the oracle for what exists here — the same reading the orphan
        sweep uses — so a stand nobody remembered still gets asked about.
        """
        return layout.stand_task_ids(self._work_dir)

    async def _ask_council_which_tasks_finished(
        self, task_ids: list[str],
    ) -> set[str]:
        """Ask Council which of ``task_ids`` have reached a terminal status.

        Rides the SAME ``filter_live_tasks`` op as the liveness question — Council
        already fetches each task to answer that, so the status costs no extra
        round trip. Raises on an unanswered question; the caller then stops
        nothing, which is the safe reading.
        """
        dispatcher = (
            self._agent_rpc_dispatcher_provider()
            if self._agent_rpc_dispatcher_provider is not None
            else None
        )
        if dispatcher is None:
            msg = "no active Council stream to ask"
            raise NoActiveStreamError(msg)
        response = await dispatcher.call(
            filter_live_tasks=FilterLiveTasksRequest(task_ids=list(task_ids)),
            timeout=_STAND_RECLAIM_ASK_TIMEOUT_SECONDS,
        )
        payload = response.filter_live_tasks
        if payload is None:
            msg = "Council answered without a filter_live_tasks payload"
            raise AgentRpcError(msg)
        return set(payload.finished_task_ids)

    async def _running_stack_size(self, task_id: str) -> int:
        if not self._sysbox:
            return 0
        return await wc.running_stack_size(wc.container_name_for(task_id))

    async def _stop_task_stack(self, task_id: str) -> bool:
        if not self._sysbox:
            return False
        stand = layout.stand_path(self._work_dir, task_id)
        return await wc.workspace_env_down(
            wc.container_name_for(task_id), project_path=str(stand),
        )

    async def _condemn_stand(self, task_id: str) -> None:
        """Remove one stand through the SAME path Council's own DeleteTask uses.

        Deliberately not a bare ``rmtree``: that is what leaves root-owned
        leftovers behind with nothing recording that they are owed. Reusing the
        handler means a failure lands in ``.condemned`` for the root timer, and
        there is one removal path rather than two that can drift.
        """
        outcome = await delete_task_handler(
            DeleteTaskRequest(task_id=task_id), work_dir=self._work_dir,
        )
        if outcome.error:
            raise OSError(outcome.error)

    async def finish_condemned_stands(self) -> int:
        """Retry removals that ``DeleteTask`` started and could not finish.

        A delete used to be a single attempt: `rmtree` raised, the handler logged
        it, and that was the end of Council's instruction. The task row was gone,
        so nothing would ever ask again — and the leftover directory was then
        indistinguishable from a live stand, which is how a deleted task came back
        on the next agent restart.

        `delete_task` now leaves a marker under ``<work_dir>/.condemned/`` instead,
        which turns that one-shot instruction into a standing one. This runs it
        again on every sweep. Transient causes (a file held open by a process that
        has since exited, a busy mount) clear here; root-owned leftovers cannot —
        an unprivileged agent has no way to remove them — and stay marked for the
        root timer, which reads the same directory.

        Returns how many stands were finally reclaimed.
        """
        marker_dir = self._work_dir / CONDEMNED_DIRNAME
        try:
            markers = sorted(marker_dir.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            return 0
        except OSError:
            logger.warning("condemned-stand list failed", exc_info=True)
            return 0

        reclaimed = 0
        for marker in markers:
            task_id = marker.name
            stand = layout.stand_path(self._work_dir, task_id)
            # The task's private home is a SIBLING of the stand (ADR-084) and is condemned with
            # it: `delete_task` takes both, so the retry must too. Dropping the marker on a stand
            # that is gone while the home stays would leave the home with no instruction anywhere
            # — and the root timer, the only process that can remove a root-owned one, reads
            # exactly these markers.
            home = layout.task_home_path(self._work_dir, task_id)
            if stand.exists() and self._sysbox:
                # A container should already be gone (teardown runs before the
                # handler), but a recovery in between could have brought one back
                # and a live container pins its own storage.
                with contextlib.suppress(Exception):
                    await wc.teardown_task_container(
                        wc.container_name_for(task_id),
                    )
            removed_any = False
            still_there = False
            for target in (stand, home):
                if not target.exists():
                    continue
                try:
                    shutil.rmtree(target)
                except OSError as exc:
                    logger.warning(
                        "condemned stand still not reclaimable — will retry",
                        task_id=task_id, stand_path=str(target), error=str(exc),
                    )
                    still_there = True
                    continue
                removed_any = True
                logger.info(
                    "condemned stand reclaimed on retry",
                    task_id=task_id, stand_path=str(target),
                )
            if still_there:
                continue
            if removed_any:
                reclaimed += 1
            # Both gone — by us just now, or by the root timer between passes.
            # Either way the instruction is carried out; drop the marker so it
            # stops being retried.
            with contextlib.suppress(OSError):
                marker.unlink()
        return reclaimed

    async def reap_orphan_task_containers(self) -> int:
        """Remove task containers whose stand is gone. Returns how many went.

        A stand outliving its task is expensive in a way nothing surfaces: the
        container carries its own inner docker storage, tens of GB of it, under
        /var/lib/sysbox. Measured 2026-07-31 on a laptop VM — one task in the
        database, FOUR containers alive, the oldest two hours past its deletion,
        and the disk at 39/39 GB with `no space left on device` landing in the
        middle of a running task.

        The worktree is the oracle: `delete_task` removes it, so a container
        without one belongs to a task that no longer exists. Cheap enough to
        repeat — two `docker` calls and a stat per container.
        """
        if not self._sysbox:
            return 0
        reaped = 0
        try:
            for task_id in await wc.list_orphan_task_containers():
                if layout.stand_path(self._work_dir, task_id).is_dir():
                    continue
                if await wc.teardown_task_container(wc.container_name_for(task_id)):
                    reaped += 1
                    logger.info(
                        "reaped a task container whose stand is gone",
                        task_id=task_id,
                    )
        except Exception:  # noqa: BLE001 — a sweep must never take the agent down
            logger.warning("orphan container sweep failed", exc_info=True)
        return reaped

    # --- the pressure reclaim's collaborators (see _CacheReclaimer) ----------

    async def _task_containers_on_host(self) -> list[str]:
        return await wc.list_orphan_task_containers()

    def _turn_in_flight(self, task_id: str) -> bool:
        """Whether a turn is running for this task right now.

        The per-task runner lock IS this fact — it is held for exactly the
        duration of a turn — so there is no second bookkeeping to drift.
        """
        lock = self._task_runner_locks.get(task_id)
        return lock is not None and lock.locked()

    async def _drop_task_container(self, task_id: str) -> bool:
        return await wc.teardown_task_container(wc.container_name_for(task_id))

    async def run_orphan_sweep(
        self, *, stop_event: asyncio.Event, interval_s: float = 900.0,
    ) -> None:
        """Keep reaping until shutdown.

        This used to happen ONLY at startup, which reads as covered and is not: an
        agent stays up for days, so a task deleted at 10:00 kept its container —
        and its inner image store — until someone happened to restart the daemon.
        Startup-only recovery is a recovery path, not a garbage collector.

        Waits on ``stop_event`` rather than sleeping: a loop that only sleeps keeps
        a TaskGroup alive after its siblings have finished, which hangs the whole
        shutdown. (Written that way first; the test suite stopped dead on it.)
        """
        while not stop_event.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=interval_s)
            if stop_event.is_set():
                return
            # Speaks on every pass, not only when it finds something. A sweep
            # that is silent when idle is indistinguishable from a sweep that is
            # not running — the exact ambiguity that made the mentor's supervision
            # unverifiable, and one line per quarter-hour costs nothing.
            reaped = await self.reap_orphan_task_containers()
            finished = await self.finish_condemned_stands()
            # The third case, and the one neither of the two above can see: a
            # stand whose task is simply gone from Council. Nobody condemned it,
            # so it has no marker; its container may be long dead, so there is
            # nothing to reap. Only asking Council finds it.
            orphaned = await reclaim_stands_without_tasks(
                self, work_dir=self._work_dir,
            )
            # The fourth case, and the only one keyed on the DISK rather than on
            # what Council knows: every stand here is legitimately alive, and one
            # of them is holding image cache a task that needs to run cannot get.
            # Reclaims a CACHE, never work — see reclaim_cold_stand_caches.
            cache_dropped = (
                await reclaim_cold_stand_caches(self, work_dir=self._work_dir)
                if self._sysbox
                else None
            )
            # The fifth case: the task is alive and FINISHED. Its stand stays (the
            # diff is still worth reading) but the compose stack it left running
            # has no purpose — 25 containers for hours, observed 2026-08-10.
            stacks_stopped = (
                await stop_finished_task_stacks(self, task_ids=self._stand_task_ids())
                if self._sysbox
                else 0
            )
            logger.info(
                "orphan stand sweep",
                reclaimed=reaped,
                condemned_finished=finished,
                stands_without_tasks=orphaned,
                cache_dropped=cache_dropped or "",
                stacks_stopped=stacks_stopped,
            )

    async def handle(self, msg: CouncilMessage, send: SendCallback) -> None:
        """Entry point — the ``StreamClient.inbound_handler`` seam.

        Every ``rpc_request`` produces exactly one outbound
        ``rpc_response``; anything else is ignored with a DEBUG log.

        ADR-033 exception: ``FetchLocalBundle`` is dispatched as a
        background task because its handler awaits chunk frames that
        ride on the same inbound stream this very loop is reading.
        Awaiting the handler inline would deadlock — the loop would
        block waiting for chunks the loop itself is the only consumer
        of.  Spawning lets the loop continue draining ``bundle_chunk``
        frames into the per-request queue while the handler assembles
        them.

        ``bundle_chunk`` frames also fast-return — the dispatcher just
        routes them to the matching queue and never produces a response
        for them directly.
        """
        kind = _current_oneof(msg, "payload")

        if kind == "bundle_chunk":
            chunk = msg.bundle_chunk
            assert chunk is not None  # noqa: S101 — narrowed by oneof
            await self._route_bundle_chunk(chunk)
            return

        if kind != "rpc_request":
            logger.debug("ignoring non-rpc_request frame", kind=kind)
            return

        request = msg.rpc_request
        # The oneof check above guarantees rpc_request is populated.
        assert request is not None  # noqa: S101

        op = _current_oneof(request, "payload")
        if op == "fetch_local_bundle":
            self._spawn_bundle_handler(request, send)
            return

        response = await self._build_response(request, send)
        await send(AgentMessage(rpc_response=response))

    # ------------------------------------------------------------------
    # Bundle-stream plumbing (ADR-033)
    # ------------------------------------------------------------------

    async def _route_bundle_chunk(self, chunk: BundleChunk) -> None:
        """Push an inbound ``BundleChunk`` into the matching handler's queue.

        A chunk for an unknown ``request_id`` is ignored at WARN — most
        plausible cause is a late chunk arriving after the handler
        already errored out (e.g. inter-chunk timeout) and tore down
        its queue.  Council-side dispatch should not produce stray
        chunks otherwise.

        ``await queue.put`` (not ``put_nowait``) provides backpressure:
        a wedged handler stalls this routing call → inbound stream loop
        stalls → gRPC HTTP/2 flow control engages → orchestrator's
        client-stream slows → bundle reads pause.  Bounded queue size
        is set in ``_spawn_bundle_handler``.
        """
        queue = self._bundle_chunk_queues.get(chunk.request_id)
        if queue is None:
            logger.warning(
                "bundle_chunk for unknown request_id — dropping",
                request_id=chunk.request_id,
                eof=chunk.eof,
                has_error=bool(chunk.error),
            )
            return
        await queue.put(chunk)

    def _spawn_bundle_handler(
        self, request: RpcRequest, send: SendCallback,
    ) -> None:
        """Start a ``FetchLocalBundle`` handler as a background task.

        The chunk queue is created here and registered under the
        request_id BEFORE the task starts, so any chunk frame arriving
        after the request frame (the normal ordering) lands in the
        right queue regardless of task-scheduling lag.
        """
        request_id = request.request_id
        if request_id in self._bundle_chunk_queues:
            # Duplicate dispatch — Council should not do this; surface
            # the bug as a clean handler error rather than silently
            # joining the prior queue.  Strong-ref the task in
            # ``_fire_and_forget_tasks`` so Python's GC does not reap
            # it before the queue.put completes.
            async def _send_duplicate_error() -> None:
                await send(
                    AgentMessage(
                        rpc_response=RpcResponse(
                            request_id=request_id,
                            error=(
                                f"FetchLocalBundle: request_id {request_id!r} "
                                "already in flight"
                            ),
                            fetch_local_bundle=FetchLocalBundleResponse(),
                        ),
                    ),
                )

            ff_task = asyncio.create_task(_send_duplicate_error())
            self._fire_and_forget_tasks.add(ff_task)
            ff_task.add_done_callback(self._fire_and_forget_tasks.discard)
            return

        bundle_request = request.fetch_local_bundle
        assert bundle_request is not None  # noqa: S101 — narrowed by oneof
        # 8 chunks × 1 MiB = 8 MiB outstanding per stream.  Producer
        # (Council) sends 1 MiB chunks, consumer (handler) drains as it
        # writes to disk.  Backpressure cap above which the inbound loop
        # blocks until the handler catches up.
        queue: asyncio.Queue[BundleChunk] = asyncio.Queue(maxsize=8)
        self._bundle_chunk_queues[request_id] = queue

        async def _run_handler() -> None:
            try:
                outcome = await fetch_local_bundle_handler(
                    bundle_request,
                    work_dir=self._work_dir,
                    chunk_queue=queue,
                )
                # ADR-033: the local-bundle path is the clone path for
                # local-provider tasks (most workspace tasks). Mirror
                # ``clone_repo`` — set up the mentor holder + write
                # ``.claude/settings.json`` (AI Council convention hooks +
                # ``AI_COUNCIL_PROJECT_NAME`` env) so the worker/mentor sessions
                # receive conventions like console mode.
                if not outcome.error:
                    await self._setup_task_session(
                        task_id=bundle_request.task_id,
                        stand_path=Path(outcome.response.stand_path),
                        project_name=bundle_request.project_name,
                    )
                await send(
                    AgentMessage(
                        rpc_response=RpcResponse(
                            request_id=request_id,
                            error=outcome.error,
                            fetch_local_bundle=outcome.response,
                        ),
                    ),
                )
            except asyncio.CancelledError:
                # Stream tore down mid-handler; do NOT send a response —
                # the session is gone, Council will retry the dispatch.
                raise
            except Exception as exc:  # noqa: BLE001 — handler-boundary
                logger.exception(
                    "FetchLocalBundle handler crashed",
                    request_id=request_id,
                    error=str(exc),
                )
                with contextlib.suppress(Exception):
                    await send(
                        AgentMessage(
                            rpc_response=RpcResponse(
                                request_id=request_id,
                                error=f"FetchLocalBundle handler crashed: {exc}",
                                fetch_local_bundle=FetchLocalBundleResponse(),
                            ),
                        ),
                    )
            finally:
                self._bundle_chunk_queues.pop(request_id, None)
                self._bundle_handler_tasks.pop(request_id, None)

        task = asyncio.create_task(_run_handler())
        self._bundle_handler_tasks[request_id] = task

    # ------------------------------------------------------------------
    # Response building
    # ------------------------------------------------------------------

    async def _build_response(
        self, request: RpcRequest, send: SendCallback,
    ) -> RpcResponse:
        """Produce the ``RpcResponse`` matching ``request`` op branch.

        ``send`` is forwarded so streaming ops (Exec) can emit log
        frames mid-flight before the dispatcher delivers the terminal
        response. Non-streaming ops ignore the parameter.

        Unknown ops (future proto Council is built against) fall
        through to a ``clone_repo`` placeholder response with a
        descriptive error — pydantic-betterproto's oneof requires
        exactly one branch, so we pick a stable default.  Council
        can distinguish "not implemented yet" from "unknown to this
        agent" by substring-matching the error message.
        """
        op = _current_oneof(request, "payload")
        request_id = request.request_id

        match op:
            case "clone_repo":
                # ``_current_oneof`` returned ``"clone_repo"`` so the field
                # is guaranteed populated — assert to satisfy pyright on
                # the oneof's ``CloneRepoRequest | None`` annotation.
                clone_request = request.clone_repo
                assert clone_request is not None  # noqa: S101
                # Serialise clones of the SAME task: a retried/duplicate dispatch
                # must wait, not race the in-flight clone (which would rmtree its
                # tmp_pack mid-fetch). The waiter then hits the idempotent
                # "already populated → return HEAD" fast path.
                async with self.task_clone_lock(clone_request.task_id):
                    outcome = await clone_repo_handler(
                        clone_request, work_dir=self._work_dir,
                    )
                # Set up the mentor holder + write .claude/settings.json (AI
                # Council convention hooks) into the freshly-cloned tree so the
                # next claude subprocess for this task receives conventions.
                # Permission gating is the control protocol's job (no hook).
                if not outcome.error:
                    await self._setup_task_session(
                        task_id=clone_request.task_id,
                        stand_path=Path(outcome.response.stand_path),
                        project_name=clone_request.project_name,
                    )
                return RpcResponse(
                    request_id=request_id,
                    error=outcome.error,
                    clone_repo=outcome.response,
                )
            case "delete_task":
                # See clone_repo above for the oneof-narrow assert pattern.
                delete_request = request.delete_task
                assert delete_request is not None  # noqa: S101
                await self._teardown_task_session(
                    delete_request.task_id, reclaim_stand=True,
                )
                delete_outcome = await delete_task_handler(
                    delete_request, work_dir=self._work_dir,
                )
                return RpcResponse(
                    request_id=request_id,
                    error=delete_outcome.error,
                    delete_task=delete_outcome.response,
                )
            case "exec":
                # Streaming op: handler emits ExecLogLine frames via
                # ``send`` mid-flight; the terminal RpcResponse follows
                # via the dispatcher's own send call below.
                exec_request = request.exec
                assert exec_request is not None  # noqa: S101
                exec_outcome = await exec_handler(
                    exec_request,
                    work_dir=self._work_dir,
                    send=send,
                    request_id=request_id,
                )
                return RpcResponse(
                    request_id=request_id,
                    error=exec_outcome.error,
                    exec=exec_outcome.response,
                )
            case "get_diff":
                # See clone_repo above for the oneof-narrow assert pattern.
                get_diff_request = request.get_diff
                assert get_diff_request is not None  # noqa: S101
                get_diff_outcome = await get_diff_handler(
                    get_diff_request, work_dir=self._work_dir,
                )
                return RpcResponse(
                    request_id=request_id,
                    error=get_diff_outcome.error,
                    get_diff=get_diff_outcome.response,
                )
            case "start_dev_server":
                start_request = request.start_dev_server
                assert start_request is not None  # noqa: S101 — narrowed by oneof
                start_outcome = await start_dev_server_handler(
                    start_request,
                    work_dir=self._work_dir,
                    registry=self._dev_server_registry,
                    sysbox=self._sysbox,
                )
                return RpcResponse(
                    request_id=request_id,
                    error=start_outcome.error,
                    start_dev_server=start_outcome.response,
                )
            case "stop_dev_server":
                stop_request = request.stop_dev_server
                assert stop_request is not None  # noqa: S101 — narrowed by oneof
                stop_outcome = await stop_dev_server_handler(
                    stop_request,
                    registry=self._dev_server_registry,
                )
                return RpcResponse(
                    request_id=request_id,
                    error=stop_outcome.error,
                    stop_dev_server=stop_outcome.response,
                )
            case "get_dev_server_status":
                status_request = request.get_dev_server_status
                assert status_request is not None  # noqa: S101 — narrowed by oneof
                status_outcome = await get_dev_server_status_handler(
                    status_request,
                    registry=self._dev_server_registry,
                )
                return RpcResponse(
                    request_id=request_id,
                    error=status_outcome.error,
                    get_dev_server_status=status_outcome.response,
                )
            case "get_work_tree_snapshot":
                snapshot_request = request.get_work_tree_snapshot
                assert snapshot_request is not None  # noqa: S101 — narrowed by oneof
                snapshot_outcome = await get_work_tree_snapshot_handler(
                    snapshot_request, work_dir=self._work_dir,
                )
                return RpcResponse(
                    request_id=request_id,
                    error=snapshot_outcome.error,
                    get_work_tree_snapshot=snapshot_outcome.response,
                )
            case "suggest_commit_message":
                # See clone_repo above for the oneof-narrow assert pattern.
                suggest_request = request.suggest_commit_message
                assert suggest_request is not None  # noqa: S101
                suggest_outcome = await suggest_commit_message_handler(
                    suggest_request, work_dir=self._work_dir,
                )
                return RpcResponse(
                    request_id=request_id,
                    error=suggest_outcome.error,
                    suggest_commit_message=suggest_outcome.response,
                )
            case "commit":
                # See clone_repo above for the oneof-narrow assert pattern.
                commit_request = request.commit
                assert commit_request is not None  # noqa: S101
                commit_outcome = await commit_handler(
                    commit_request, work_dir=self._work_dir, identities=self._identities,
                )
                return RpcResponse(
                    request_id=request_id,
                    error=commit_outcome.error,
                    commit=commit_outcome.response,
                )
            case "run_pre_commit_check":
                precommit_request = request.run_pre_commit_check
                assert precommit_request is not None  # noqa: S101
                precommit_outcome = await run_precommit_check_handler(
                    precommit_request, work_dir=self._work_dir,
                )
                return RpcResponse(
                    request_id=request_id,
                    error=precommit_outcome.error,
                    run_pre_commit_check=precommit_outcome.response,
                )
            case "push":
                # See clone_repo above for the oneof-narrow assert pattern.
                push_request = request.push
                assert push_request is not None  # noqa: S101
                # Resolve the active session's AgentRpcDispatcher
                # lazily — None when no provider was set or no session
                # is open.  Push's helper raises ``NoActiveStreamError``
                # in that case and we surface it as outcome.error.
                push_outcome = await push_handler(
                    push_request,
                    work_dir=self._work_dir,
                    agent_rpc_dispatcher=(
                        self._agent_rpc_dispatcher_provider()
                        if self._agent_rpc_dispatcher_provider is not None
                        else None
                    ),
                )
                return RpcResponse(
                    request_id=request_id,
                    error=push_outcome.error,
                    push=push_outcome.response,
                )
            case "run_prompt":
                # P6.5 streaming op: the handler emits
                # AgentMessage.prompt_event frames via ``send`` mid-flight
                # for each ServerMessage event from the runner; the
                # terminal RpcResponse we build here closes the op.
                run_prompt_request = request.run_prompt
                assert run_prompt_request is not None  # noqa: S101
                # Approach A: drive the turn under the per-task lock so concurrent
                # RPCs on the same task serialise on the one persistent session,
                # and pass the persistent-runner provider. The turn acts as its task's
                # owner (RN-3.1): the agent owns the MCP config path it is handed, and the
                # identity is asked of Council BEFORE the container renders its copy —
                # without it the turn is refused in words, never run as this machine.
                async with self.task_runner_lock(run_prompt_request.task_id):
                    refusal = await self._identities.prepare_turn(run_prompt_request, in_container=self._sysbox)
                    if refusal:
                        return await refuse_turn(send, request_id, refusal)
                    await self.ensure_container_for_turn(run_prompt_request.task_id)
                    run_prompt_outcome = await run_prompt_handler(
                        run_prompt_request,
                        work_dir=self._work_dir,
                        send=send,
                        request_id=request_id,
                        runner_registry=self._runner_registry,
                        human_directives=self._human_directives,
                        legs_started=self._legs_started,
                        deferral_notices=self._deferral_notices,
                        mentor_holder=self._mentor_holder_for(
                            run_prompt_request.task_id,
                        ),
                        runner_provider=self.get_or_create_task_runner,
                        runner_resetter=self.reset_task_runner,
                    )
                return RpcResponse(
                    request_id=request_id,
                    error=run_prompt_outcome.error,
                    run_prompt=run_prompt_outcome.response,
                )
            case "cancel_turn":
                # Signal-style op routed to the in-flight runner via
                # the registry.  Handler returns ``was_running`` flag.
                cancel_request = request.cancel_turn
                assert cancel_request is not None  # noqa: S101
                cancel_outcome = await cancel_turn_handler(
                    cancel_request,
                    runner_registry=self._runner_registry,
                )
                return RpcResponse(
                    request_id=request_id,
                    error=cancel_outcome.error,
                    cancel_turn=cancel_outcome.response,
                )
            case "interject":
                # The human speaking INTO the running turn — same registry
                # lookup as cancel_turn, opposite intent: redirect the worker
                # without throwing away the turn being redirected.
                interject_request = request.interject
                assert interject_request is not None  # noqa: S101
                interject_outcome = await interject_handler(
                    interject_request,
                    runner_registry=self._runner_registry,
                    human_directives=self._human_directives,
                    legs_started=self._legs_started,
                )
                return RpcResponse(
                    request_id=request_id,
                    error=interject_outcome.error,
                    interject=interject_outcome.response,
                )
            case "answer_permission":
                ap_request = request.answer_permission
                assert ap_request is not None  # noqa: S101
                ap_outcome = await answer_permission_handler(
                    ap_request,
                    runner_registry=self._runner_registry,
                )
                return RpcResponse(
                    request_id=request_id,
                    error=ap_outcome.error,
                    answer_permission=ap_outcome.response,
                )
            case "answer_question":
                aq_request = request.answer_question
                assert aq_request is not None  # noqa: S101
                aq_outcome = await answer_question_handler(
                    aq_request,
                    runner_registry=self._runner_registry,
                )
                return RpcResponse(
                    request_id=request_id,
                    error=aq_outcome.error,
                    answer_question=aq_outcome.response,
                )
            case "copy_attachment":
                # P6.5 — multipart attachment upload (T6.10.h).  Filesystem
                # write only — no subprocess, no streaming, single
                # round-trip.  Bytes arrive verbatim in the request and
                # land inside the task's stand directory.
                copy_request = request.copy_attachment
                assert copy_request is not None  # noqa: S101
                copy_outcome = await copy_attachment_handler(
                    copy_request, work_dir=self._work_dir,
                )
                return RpcResponse(
                    request_id=request_id,
                    error=copy_outcome.error,
                    copy_attachment=copy_outcome.response,
                )
            case "update_toolkit":
                # T-VMU — remote toolkit self-update.  Filesystem write
                # only: the handler drops a request file for the root
                # updater and returns "scheduled".  The actual install +
                # restart happens out-of-process; Council confirms via
                # the post-restart AgentHello.bundle_id.
                update_request = request.update_toolkit
                assert update_request is not None  # noqa: S101
                update_outcome = await update_toolkit_handler(
                    update_request,
                    update_dir=self._update_dir,
                    current_bundle_id=self._bundle_id,
                )
                return RpcResponse(
                    request_id=request_id,
                    error=update_outcome.error,
                    update_toolkit=update_outcome.response,
                )
            case "provision_deployment":
                # Hand the stand the files/variables the project needs to RUN
                # but does not carry in its repo. Dispatched after CloneRepo and
                # before the worker starts: the worker is never asked to obtain
                # them, and there is no tool that would return one.
                provision_request = request.provision_deployment
                assert provision_request is not None  # noqa: S101
                provision_outcome = await provision_deployment_handler(
                    provision_request,
                    work_dir=self._work_dir,
                )
                return RpcResponse(
                    request_id=request_id,
                    error=provision_outcome.error,
                    provision_deployment=provision_outcome.response,
                )
            case _:
                logger.warning(
                    "unknown rpc op — agent version mismatch?",
                    op=op,
                    request_id=request_id,
                )
                return RpcResponse(
                    request_id=request_id,
                    error=f"unknown op {op!r} — agent does not support this request",
                    # Stable placeholder branch so Council still
                    # deserialises the response; the error field is
                    # the real signal.
                    clone_repo=CloneRepoResponse(),
                )
