"""Per-task workspace container lifecycle (Model B).

A thin async wrapper over the ``docker`` CLI (no docker SDK dependency — same
philosophy as the rest of council-agent) that manages ONE sysbox system-container
per task: the worker (`claude`) runs INSIDE it via ``docker exec`` (see
``claude_bridge.claude_code_runner.ExecTarget``), and the worker's own
``docker compose up`` uses the container's inner dockerd — isolated per task.

Lifecycle, mirroring the worktree's:
  * ``ensure_task_container`` — idempotent create/start, called from the
    dispatcher's ``_setup_task_session`` (on CloneRepo).
  * ``wait_inner_dockerd_ready`` — block until the inner dockerd answers, so the
    worker's first ``docker compose`` doesn't race a not-yet-up daemon.
  * ``teardown_task_container`` — ``docker rm -f`` on DeleteTask; removing the
    container reaps every stack the worker brought up (no port/volume leak).
  * ``list_orphan_task_containers`` — label-filtered enumeration for
    restart-recovery + the reconciliation backstop.

All commands go through the module-level ``_docker`` seam, which tests
monkeypatch so the unit suite needs no real docker.
"""
from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import os
import shutil
import stat
from pathlib import Path

import structlog

from council_agent.hooks_package import PROGRAM_DIR
from council_agent.task_id_validation import validate_task_id
from council_agent.work_dir_layout import task_home_path

logger = structlog.get_logger(__name__)

# Path the discovery module is baked to in the workspace image (Dockerfile COPY).
_DISCOVERY_IN_CONTAINER = "/usr/local/lib/workspace/workspace_discovery.py"

# Container name + label derive deterministically from the task id, matching the
# ``task-<id>`` convention used for the worktree dir and the lifecycle workflow.
_NAME_PREFIX = "task-"
_LABEL_KEY = "ai-council.task"

# Inner dockerd readiness poll (the base image boots systemd → docker.service;
# the spike measured ~10s). Bounded so a wedged container surfaces, not hangs.
_READY_TIMEOUT_SECONDS = 90.0
_READY_POLL_INTERVAL_SECONDS = 2.0
# A single docker CLI call should be fast; generous cap for image pulls on first run.
_DOCKER_TIMEOUT_SECONDS = 600.0
# The Council-reachability probe runs on the stand-setup path, so it is short:
# it answers a yes/no question and must never become part of the task's latency.
_PROBE_TIMEOUT_SECONDS = 5.0
# Raising a cold compose stack is not "a docker CLI call". It pulls and BUILDS —
# tens of minutes on a fresh stand, which is the whole reason the warm-up exists.
# Capping it at the generic 600s made the warm-up cut its own work off mid-pull and
# report `ok=False`, i.e. report a failure that was only a deadline. Observed
# 2026-08-01 (task 6422e11a): killed at exactly 600.0s with images still arriving.
#
# Long, but not unbounded — a wedged bring-up must still surface rather than hold a
# task slot forever.
_STACK_UP_TIMEOUT_SECONDS = 3600.0
# Bringing a stack UP pulls and builds; taking it down only stops containers,
# so it gets a normal bound rather than the hour `up` needs.
_STACK_DOWN_TIMEOUT_SECONDS = 300.0


def container_name_for(task_id: str) -> str:
    """The deterministic container name for a task (``task-<id>``)."""
    return f"{_NAME_PREFIX}{task_id}"


def _task_id_from_name(name: str) -> str:
    return name[len(_NAME_PREFIX):] if name.startswith(_NAME_PREFIX) else name


async def _docker(*args: str, timeout: float = _DOCKER_TIMEOUT_SECONDS) -> tuple[int, str, str]:
    """Run ``docker <args>`` and return ``(returncode, stdout, stderr)``.

    Never raises on a non-zero exit (callers branch on the code); raises only on
    a spawn failure or the timeout backstop. Monkeypatched in tests.
    """
    proc = await asyncio.create_subprocess_exec(
        "docker", *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.DEVNULL,
    )
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        raise
    return proc.returncode or 0, out_b.decode(errors="replace"), err_b.decode(errors="replace")


async def _container_state(name: str) -> str | None:
    """``running`` / ``exited`` / … from ``docker inspect``, or ``None`` if absent."""
    rc, out, _ = await _docker(
        "inspect", "-f", "{{.State.Status}}", name, timeout=30.0,
    )
    if rc != 0:
        return None  # no such container
    return out.strip() or None


async def ensure_task_container(
    task_id: str,
    *,
    image: str,
    mounts: list[tuple[str, str, bool]],
    extra_hosts: list[str] | None = None,
    labels: dict[str, str] | None = None,
    cpus: str = "",
    memory: str = "",
    pids_limit: int = 0,
) -> str:
    """Idempotently create+start the task's sysbox container; return its name.

    ``mounts`` is a list of ``(host_src, container_dst, read_only)``. Re-entrant:
    a running container is reused; a stopped one is started; only an absent one
    is created. The worktree should be mounted at the SAME absolute path it has
    on the host so ``ExecTarget``'s ``--workdir`` needs no remapping.

    ``extra_hosts`` are ``name:address`` entries (see
    :func:`workspace_egress.container_host_entries`) that carry the VM host's own
    name resolution for Council into the container. Like ``mounts``, they are
    fixed at CREATE time — a container that already exists keeps the entries it
    was born with, which is why the caller probes reachability afterwards instead
    of assuming a reused stand is configured like a fresh one.
    """
    err = validate_task_id(task_id)
    if err is not None:
        msg = f"refusing to start workspace container: {err}"
        raise ValueError(msg)
    name = container_name_for(task_id)

    state = await _container_state(name)
    if state == "running":
        # Running is not the same as usable. A container whose inner docker store
        # was destroyed keeps reporting "running" while every build inside it
        # fails, and returning here is what left task 55ece313 blocked across
        # turns on 2026-08-10 with no way out.
        #
        # Recreating costs the inner image cache and nothing else — the worktree is
        # a bind mount from the VM and survives — so a cold rebuild is strictly
        # better than a stand that can never build again.
        if await inner_docker_healthy(name):
            return name
        logger.warning(
            "workspace container is running but its inner docker is unusable — "
            "recreating",
            task_id=task_id, name=name,
        )
        await teardown_task_container(name)
        state = None
    if state is not None:
        # Exists but not running (exited/created) — start it.
        rc, _, serr = await _docker("start", name, timeout=60.0)
        if rc != 0:
            msg = f"docker start {name} failed: {serr.strip()}"
            raise RuntimeError(msg)
        return name

    argv: list[str] = [
        "run", "-d", "--runtime=sysbox-runc", "--name", name,
        "--label", f"{_LABEL_KEY}={task_id}",
    ]
    for key, value in (labels or {}).items():
        argv += ["--label", f"{key}={value}"]
    for entry in extra_hosts or ():
        argv += ["--add-host", entry]
    for src, dst, read_only in mounts:
        argv += ["-v", f"{src}:{dst}{':ro' if read_only else ''}"]
    if cpus:
        argv += ["--cpus", cpus]
    if memory:
        argv += ["--memory", memory]
    if pids_limit:
        argv += ["--pids-limit", str(pids_limit)]
    argv.append(image)

    rc, _, serr = await _docker(*argv)
    if rc != 0:
        msg = f"docker run for {name} failed: {serr.strip()}"
        raise RuntimeError(msg)
    logger.info("workspace container started", task_id=task_id, name=name, image=image)
    return name


async def inner_docker_healthy(name: str) -> bool:
    """Whether the stand's inner docker can actually BUILD, not merely answer.

    The naive probe — ``docker info`` — is useless here, and so is checking that the
    data root exists. Both were measured against a REAL wedge (2026-08-10, and
    reproduced live on 2026-08-11 by deleting the sysbox store under a running
    container):

        docker info            → succeeded, reported "Images: 3"
        docker images -q       → 0 lines
        touch /var/lib/docker/ → worked
        docker pull hello-world → hung until killed

    So the daemon was alive, its data root was writable, and it was LYING: its
    metadata claimed images the store could no longer produce. Neither liveness nor
    the directory's existence separates that from health.

    The discriminator is the INCONSISTENCY. A daemon that claims images while
    listing none has lost its store. Stated as an inequality on purpose:
    ``info`` counts intermediate layers too, so it may legitimately exceed the
    listing — but it can never legitimately claim images when the listing is empty.
    A brand-new stand reports 0 and lists 0, which is consistent and healthy.

    False positives here cost the image cache (the container gets recreated), so the
    rule is deliberately the narrow one rather than "anything surprising".
    """
    rc, info, _ = await _docker("exec", name, "docker", "info", timeout=30.0)
    if rc != 0:
        return False

    claimed = 0
    for line in info.splitlines():
        stripped = line.strip()
        if stripped.startswith("Images:"):
            with contextlib.suppress(ValueError):
                claimed = int(stripped.split(":", 1)[1].strip())
            break
    if claimed <= 0:
        # Nothing claimed, nothing to contradict — a fresh stand looks exactly
        # like this, and a store cannot be proven broken by an empty inventory.
        return True

    rc, listed, _ = await _docker(
        "exec", name, "docker", "images", "-q", timeout=30.0,
    )
    if rc != 0:
        return False
    if [ln for ln in listed.splitlines() if ln.strip()]:
        return True
    logger.warning(
        "inner docker claims images it cannot list — its store is gone",
        name=name, claimed=claimed,
    )
    return False


async def wait_inner_dockerd_ready(
    name: str,
    *,
    timeout: float = _READY_TIMEOUT_SECONDS,
    interval: float = _READY_POLL_INTERVAL_SECONDS,
) -> bool:
    """Poll ``docker exec <name> docker info`` until the inner dockerd answers.

    Returns True once ready, False on timeout. Never raises — the caller decides
    whether a not-ready container is fatal (it usually retries on the next turn).
    """
    loop = asyncio.get_event_loop()
    deadline = loop.time() + timeout
    while True:
        rc, _, _ = await _docker("exec", name, "docker", "info", timeout=30.0)
        if rc == 0:
            return True
        if loop.time() >= deadline:
            logger.warning("inner dockerd not ready before timeout", name=name)
            return False
        await asyncio.sleep(interval)


async def probe_url_from_container(
    name: str, url: str, *, timeout: float = _PROBE_TIMEOUT_SECONDS,
) -> str:
    """Reach ``url`` from INSIDE the container; return the HTTP status, or "".

    ANY status counts as reachable — the MCP endpoint answers a bare GET with
    ``406 Not Acceptable`` (streamable-http wants ``Accept: text/event-stream``),
    and a 401 means Council answered too. What this separates is "Council
    answered" from "the container never got there": a DNS miss, a refused
    connection or an unroutable address all yield ``""``.

    Deliberately thin — it asks a question, it does not fix anything. Never
    raises: a probe that failed to run must not cost the task its stand.
    """
    try:
        rc, out, _ = await _docker(
            "exec", name, "curl", "--silent", "--output", "/dev/null",
            "--max-time", str(int(timeout)), "--write-out", "%{http_code}", url,
            timeout=timeout + 10.0,
        )
    except (OSError, TimeoutError):
        return ""
    code = out.strip()
    # curl prints 000 when it never got an HTTP response at all.
    if rc != 0 or not code or code == "000":
        return ""
    return code


async def sysbox_runtime_available(image: str) -> bool:
    """True iff this VM can actually run a Model B task container right now:
    the ``sysbox-runc`` runtime is registered with docker AND the workspace
    ``image`` is present.

    Lets the agent default to sysbox mode safely — a VM that isn't provisioned
    (no runtime / no image) degrades to host instead of failing every task. Never
    raises; any docker error → not available.
    """
    try:
        rc, out, _ = await _docker(
            "info", "--format", "{{json .Runtimes}}", timeout=30.0,
        )
    except (OSError, TimeoutError):
        return False
    if rc != 0 or "sysbox-runc" not in out:
        return False
    rc, _, _ = await _docker("image", "inspect", image, timeout=30.0)
    return rc == 0


async def container_ip(name: str) -> str:
    """The task container's IP on the VM's docker bridge, or "" if not found.

    Reachable from the VM host (the relay target) but NOT from a remote Council
    — that's why the human preview goes through a VM-host relay, not a direct
    Caddy dial of this IP.
    """
    rc, out, _ = await _docker(
        "inspect", "-f",
        "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
        name, timeout=30.0,
    )
    if rc != 0:
        return ""
    return out.strip()


async def workspace_env_up(name: str, *, project_path: str) -> bool:
    """Bring the task's compose stack up inside the container (``workspace-env up``).

    Idempotent (compose up -d). Returns True on success. The baked shim runs
    ``docker compose up -d --wait`` then writes ``.council/.env-urls.json``; we
    read the entry points separately via :func:`discover_entrypoints` for a clean
    machine contract. Timed by :data:`_STACK_UP_TIMEOUT_SECONDS`, not the generic
    docker cap — a first ``up`` pulls AND builds.
    """
    rc, _, serr = await _docker(
        "exec", "--workdir", project_path, name, "workspace-env", "up",
        timeout=_STACK_UP_TIMEOUT_SECONDS,
    )
    if rc != 0:
        logger.warning(
            "workspace-env up failed", name=name, error=serr.strip()[:500],
        )
        return False
    return True


async def workspace_env_down(name: str, *, project_path: str) -> bool:
    """Stop the task's compose stack inside the container (``workspace-env down``).

    For a task that is FINISHED. The container and the stand survive on purpose:
    the stand holds the diff the user may still want, and the container holds the
    inner image store that makes the next ``workspace-env up`` fast. Only the
    running stack goes, and 2026-08-10 is why — one finished task left 25
    containers running for hours.

    Idempotent (``compose down`` on an already-down stack is a no-op) and
    best-effort: a stack that will not stop is not worth failing a sweep over.
    """
    rc, _, serr = await _docker(
        "exec", "--workdir", project_path, name, "workspace-env", "down",
        timeout=_STACK_DOWN_TIMEOUT_SECONDS,
    )
    if rc != 0:
        logger.warning(
            "workspace-env down failed", name=name, error=serr.strip()[:500],
        )
        return False
    return True


async def running_stack_size(name: str) -> int:
    """How many containers the stand's INNER docker is running right now.

    Asked before stopping anything so a quarter-hourly sweep does not exec
    ``compose down`` into every finished stand forever — and so the log line only
    appears when something actually came down. 0 on any failure: a stand whose
    dockerd cannot answer has nothing we can stop anyway.
    """
    rc, out, _ = await _docker("exec", name, "docker", "ps", "-q", timeout=30.0)
    if rc != 0:
        return 0
    return len([line for line in out.splitlines() if line.strip()])


async def discover_entrypoints(name: str, *, project_path: str) -> list[dict]:
    """Run the baked discovery module in the container; return its JSON entries.

    Each entry is ``{service, port, name, path, primary, url}`` (see
    ``workspace_discovery``). ``port`` is what the worker's compose published
    INSIDE the container — reachable from the VM host at ``<container_ip>:<port>``.
    Returns [] on any failure (stack not up, image missing the module, bad JSON).
    """
    rc, out, serr = await _docker(
        "exec", name, "python3", _DISCOVERY_IN_CONTAINER, project_path,
        timeout=60.0,
    )
    if rc != 0:
        logger.warning(
            "discovery exec failed", name=name, error=serr.strip()[:500],
        )
        return []
    try:
        data = json.loads(out)
    except ValueError:
        logger.warning("discovery output was not JSON", name=name)
        return []
    return data if isinstance(data, list) else []


async def reclaim_stand_from_inside(
    task_id: str, stand_path: str, *, timeout: float = 300.0,
) -> bool:
    """Empty the task's stand from INSIDE its own container, before removing it.

    Model B runs the worker as root inside the container while the stand is
    bind-mounted in, so everything the worker creates — a pnpm content-addressable
    store, a Playwright profile, a git object written by an in-container ``git`` —
    lands on the host owned by root. The agent process is unprivileged
    (``council-agent``), so its ``shutil.rmtree`` cannot unlink any of it and the
    directory leaks. Measured 2026-07-27 while clearing 36 tasks: four stands
    survived deletion, 1.2 GB total, up to 56 148 root-owned files each — and the
    reconciliation sweep documented as the "durable backstop" is the same
    unprivileged rmtree, so it cannot back this stop either.

    Deleting from inside needs no host privilege: the container's root owns those
    files by construction, and path parity (:func:`build_mounts`) means the host
    path IS the in-container path. The caller then removes the container and the
    handler's rmtree disposes of an empty directory.

    Contents only — ``-mindepth 1`` leaves the mount point itself, because
    unlinking a bind-mount target from inside is not something to rely on.

    Returns True when the stand came back empty. Never raises: an unreclaimed
    stand costs disk, and must never block the user's delete.
    """
    err = validate_task_id(task_id)
    if err is not None:
        logger.warning("reclaim refused: %s", err)
        return False
    # Defence-in-depth against ever passing an arbitrary path to a root shell:
    # the only acceptable target is the stand this task_id names.
    expected_suffix = f"/{_NAME_PREFIX}{task_id}"
    if not stand_path.startswith("/") or not stand_path.endswith(expected_suffix):
        logger.warning(
            "reclaim refused: stand path does not match its task",
            task_id=task_id, stand_path=stand_path,
        )
        return False

    name = container_name_for(task_id)
    if await _container_state(name) is None:
        # Host mode, or the container is already gone. The caller's rmtree is
        # then the only cleanup — and is enough whenever nothing ran as root.
        return False
    try:
        rc, _, serr = await _docker(
            "exec", name, "find", stand_path, "-mindepth", "1", "-delete",
            timeout=timeout,
        )
    except (TimeoutError, OSError) as exc:
        logger.warning(
            "in-container stand reclaim did not finish — the host rmtree will "
            "try, and will fail on anything the worker created as root",
            task_id=task_id, error=str(exc),
        )
        return False
    if rc != 0:
        logger.warning(
            "in-container stand reclaim reported errors",
            task_id=task_id, error=serr.strip()[:500],
        )
        return False
    logger.info("stand reclaimed from inside its container", task_id=task_id)
    return True


async def teardown_task_container(name: str) -> bool:
    """``docker rm -f <name>``; idempotent. Returns True if a container was removed.

    Removing the container reaps the inner dockerd and every stack the worker
    brought up — the per-task cleanup win. Never raises (best-effort teardown).
    """
    rc, _, serr = await _docker("rm", "-f", name, timeout=120.0)
    if rc == 0:
        logger.info("workspace container removed", name=name)
        return True
    # "No such container" is the idempotent no-op; anything else is logged.
    if "no such container" not in serr.lower():
        logger.warning("docker rm -f failed", name=name, error=serr.strip())
    return False


async def list_orphan_task_containers() -> list[str]:
    """Task ids of every workspace container currently on the host (by label).

    Used by restart-recovery + the reconciliation backstop to find containers
    whose task no longer exists.
    """
    rc, out, _ = await _docker(
        "ps", "-a", "--filter", f"label={_LABEL_KEY}",
        "--format", "{{.Names}}", timeout=30.0,
    )
    if rc != 0:
        return []
    return [
        _task_id_from_name(line.strip())
        for line in out.splitlines()
        if line.strip()
    ]


# In-container claude home ($HOME=/root in the base image). PER TASK — a
# directory of this task's own, and nothing else's.
#
# It used to be the HOST's ``~/.claude``, mounted rw into every task at once.
# That was deliberate, for a real reason: the agent refreshes the OAuth token on
# the HOST by ATOMIC RENAME (``os.replace`` →
# ``ClaudeCodeRunner._refresh_oauth_token_directly``), which swaps the file's
# INODE, and a single-FILE bind mount pins the inode captured at container-create
# time — the worker then reads the pre-refresh token forever and 401s after
# expiry, a failure no retry can clear. Mounting the DIRECTORY made the worker
# re-resolve the path on every read, so it saw the new inode.
#
# What it also did was hand every task on the VM one shared writable namespace.
# ``plans/``, ``projects/``, ``todos/``, ``history.jsonl`` — all of it common
# ground, and a plan file named after nothing in particular. On 2026-08-21 an
# agent whose session had been lost went looking for context on disk, found a
# plan another task had written 29 seconds earlier, read it as its own, and
# implemented that task's feature in its own clone. Two tasks, one feature,
# built twice and differently.
#
# So the sharing is inverted: everything is per-task by DEFAULT, and exactly one
# thing is shared. New state the vendor CLI invents lands on the isolated side
# without anyone having to remember to add it to a list — which is the only
# version of this that stays true. See ADR-084.
CLAUDE_HOME_MOUNT = "/root/.claude"

# Where the HOST's ``~/.claude`` is mounted (rw) inside the task container: not
# as the agent's home any more, only as the place its credentials live. The
# per-task home links to the file here, and a symlink resolves on every open —
# so the atomic-rename refresh is still observed, exactly as the directory mount
# achieved, without the directory itself being shared.
CLAUDE_HOST_HOME_MOUNT = "/root/.claude-host"

#: Entries copied from the host home into each task's home at container create.
#: Read-mostly configuration — copying keeps them current without making the
#: directory writable in common. Anything NOT named here is per-task, including
#: whatever the CLI invents next.
SHARED_CLAUDE_CONFIG: tuple[str, ...] = (
    "settings.json",
    "models.json",
    "skills",
    "plugins",
    "commands",
)

#: The one genuinely shared file, reached through a symlink into the host mount.
CREDENTIALS_FILENAME = ".credentials.json"

#: The worker's MCP config, rendered per task into the task's home (ADR-098) and mounted over
#: the agent's MCP config path. In the home so it is deleted with the task and adds no name to
#: the work dir, where every name is read as a task's stand or home (ADR-092).
TASK_MCP_CONFIG_FILENAME = "ai-council-mcp.json"


def write_into_task_home(home: Path, name: str, text: str, *, mode: int) -> Path:
    """Write ``text`` to the regular file ``name`` in a task's claude home; return its path.

    What it does not do: replace the file atomically. The write is IN PLACE on purpose — a
    running task container bind-mounts this very file, and a rename would leave that mount on
    the old inode. Nor does it make the home trustworthy: the container's root writes there
    freely, and this function only keeps that from steering ITS write.

    Whatever the worker left under ``name`` is not ours unless it is a regular file this agent
    owns with a single link. A symlink would land the write — and the credential it carries — on
    whatever path it names, as this agent's user; a hard link would do the same into a file of
    the stand, which a person pushes; a FIFO would block the open until a reader came, and the
    agent's event loop with it. So anything else under the name is removed first, and the open
    neither follows a link (``O_NOFOLLOW``) nor waits for a reader (``O_NONBLOCK``) in case one
    is swapped in between; an open that still lands on something else raises ``OSError``.
    """
    if not name or os.sep in name or name in {os.curdir, os.pardir}:
        msg = f"not a file name inside the task home: {name!r}"
        raise ValueError(msg)
    home.mkdir(parents=True, exist_ok=True)
    path = home / name
    with contextlib.suppress(FileNotFoundError):
        if not _is_own_file(path.lstat()):
            path.unlink()
    fd = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
        mode,
    )
    try:
        if not _is_own_file(os.fstat(fd)):
            raise OSError(errno.EPERM, "not a regular file of this agent's own", str(path))
        os.fchmod(fd, mode)  # the open's mode applies only to a file it creates, and under the umask
        data = memoryview(text.encode("utf-8"))
        while data:
            data = data[os.write(fd, data):]
    finally:
        os.close(fd)
    return path


def _is_own_file(st: os.stat_result) -> bool:
    return stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and st.st_nlink == 1


def task_claude_home(work_dir: Path, task_id: str) -> Path:
    """Host path of a task's private claude home.

    A SIBLING of the stand, never a child of it: anything inside the worktree
    shows up in the task's own ``git status`` and lands in the diff a person
    reviews.

    Composed by ``work_dir_layout`` rather than spelled here, because the same name is what the
    disk LISTINGS must recognise — a second author for it is how ``task-<id>.claude`` came to be
    read as a stand whose id is ``<id>.claude`` (production, 2026-09-14).
    """
    return task_home_path(work_dir, task_id)


def _config_is_stale(src: Path, dst: Path) -> bool:
    """Whether the task's copy of a shared config entry needs refreshing.

    This runs before EVERY turn, so it has to be cheap. ``copy2`` preserves
    mtime, which makes an mtime comparison an accurate "has the operator
    changed this since we copied it" — two stats instead of walking a skills
    tree on the way into every turn.
    """
    try:
        if not dst.exists():
            return True
        return src.stat().st_mtime > dst.stat().st_mtime
    except OSError:
        return True


def prepare_task_claude_home(
    *,
    work_dir: Path,
    task_id: str,
    host_claude_home: Path,
) -> Path:
    """Create (or refresh) this task's claude home; return its host path.

    Idempotent, and safe to call before every turn — which is the point. The
    credentials symlink is RE-ASSERTED on each call: if the in-container CLI
    ever replaces it with a regular file of its own, the divergence lasts at
    most one turn instead of stranding the task on a token that will expire.
    Shared config is re-copied only when the host's copy is newer, so the
    per-turn cost is a handful of stats rather than a tree walk.
    (Under the old shared mount the same write would have corrupted the
    credentials of every task on the VM, so this is strictly the safer failure.)

    The link deliberately points at the IN-CONTAINER path
    (``/root/.claude-host/...``), which does not exist on the host. It is a
    dangling link out here on purpose: host-side readers must keep using the
    real ``~/.claude`` and must not be led into a container path.
    """
    home = task_claude_home(work_dir, task_id)
    home.mkdir(parents=True, exist_ok=True)

    for name in SHARED_CLAUDE_CONFIG:
        src = host_claude_home / name
        dst = home / name
        if not src.exists() or not _config_is_stale(src, dst):
            continue
        try:
            if src.is_dir():
                shutil.copytree(src, dst, dirs_exist_ok=True)
            else:
                shutil.copy2(src, dst)
        except OSError as exc:
            # Configuration is a convenience; a task that starts without the
            # operator's skills still works. A task that cannot start at all
            # because a file could not be copied does not.
            logger.warning(
                "could not seed claude config into the task home",
                task_id=task_id, entry=name, error=str(exc),
            )

    link = home / CREDENTIALS_FILENAME
    target = f"{CLAUDE_HOST_HOME_MOUNT}/{CREDENTIALS_FILENAME}"
    try:
        if link.is_symlink():
            if os.readlink(link) == target:
                return home
            link.unlink()
        elif link.exists():
            # A real file where the link belongs — the in-container CLI wrote
            # its own copy. Drop it: it is a snapshot of a token that the host
            # has already rotated past.
            link.unlink()
        os.symlink(target, link)
    except OSError as exc:
        logger.warning(
            "could not point the task home at the shared credentials",
            task_id=task_id, path=str(link), error=str(exc),
        )
    return home


def _hooks_mounts(hooks_dir: str) -> list[tuple[str, str, bool]]:
    """The hooks package and the hook program beside it (``<hooks root>/ai-council-bin``), each at the
    same path (ro): the task's settings name both by those paths (``claude_bridge.task_settings``).
    No program mount when the agent keeps none there — the task's settings then name no hook on it."""
    if not hooks_dir:
        return []
    program_dir = Path(hooks_dir).parent / PROGRAM_DIR
    program = [(str(program_dir), str(program_dir), True)] if program_dir.is_dir() else []
    return [(hooks_dir, hooks_dir, True), *program]


def build_mounts(
    *,
    worktree: str,
    claude_home_dir: str,
    task_claude_home_dir: str = "",
    container_mcp_file: str,
    mcp_mount_path: str,
    hooks_dir: str,
) -> list[tuple[str, str, bool]]:
    """The standard per-task bind-mount set (host_src, container_dst, read_only).

    Path-parity is the trick: worktree, the mcp path, and the hooks dir are
    mounted at the SAME absolute path they have on the host, so the host
    ``project_path`` doubles as ``--workdir``/``--mcp-config`` and the hook
    command paths in ``.claude/settings.json`` resolve unchanged inside.

    * worktree → SAME path (rw) — host project_path == in-container --workdir;
    * the TASK'S OWN claude home (``task_claude_home_dir``, from
      :func:`prepare_task_claude_home`) → ``/root/.claude`` (rw). Private to
      this task: its plans, its session files, its shell history. Nothing a
      neighbouring task can read or be misled by;
    * the HOST's ``~/.claude`` (``claude_home_dir``) → ``/root/.claude-host``
      (rw), which the per-task home symlinks into for ``.credentials.json``
      alone. The symlink resolves on every open, so the host's atomic-rename
      OAuth refresh is still observed — the property the old shared mount
      existed for, kept without the sharing;
    * the EGRESS-rewritten mcp.json (``container_mcp_file``) → mounted over the
      agent's mcp path (``mcp_mount_path``, ro) so the worker reaches Council at
      ``host.docker.internal`` without changing the ``--mcp-config`` argv;
    * the convention hooks dir → SAME path (ro) so settings.json hook commands
      resolve, and the hook program beside it (``ai-council-bin``) → SAME path (ro)
      when the agent keeps one there.

    ``task_claude_home_dir`` empty falls back to mounting the host home at
    ``/root/.claude`` — the pre-ADR-084 shared behaviour. That path exists only
    for a caller that could not prepare a private home (a disk error), where a
    task that runs with shared state still beats a task that cannot run.
    """
    claude_mounts: list[tuple[str, str, bool]] = []
    if task_claude_home_dir:
        claude_mounts.append((task_claude_home_dir, CLAUDE_HOME_MOUNT, False))
        if claude_home_dir:
            claude_mounts.append(
                (claude_home_dir, CLAUDE_HOST_HOME_MOUNT, False),
            )
    elif claude_home_dir:
        logger.warning(
            "no per-task claude home — falling back to the SHARED host home; "
            "this task can see other tasks' plans and sessions",
            mount=CLAUDE_HOME_MOUNT,
        )
        claude_mounts.append((claude_home_dir, CLAUDE_HOME_MOUNT, False))

    mounts = [
        (worktree, worktree, False),
        *claude_mounts,
    ]
    # Skip what the caller has not got. A stand with no rendered mcp.json or no
    # conventions hooks dir is a degraded stand, not a broken one — but an
    # empty source in a ``-v`` spec is a docker error that takes the whole
    # container down with it.
    if container_mcp_file and mcp_mount_path:
        mounts.append((container_mcp_file, mcp_mount_path, True))
    mounts.extend(_hooks_mounts(hooks_dir))
    # Defensive: shlex-safe — docker -v takes literal paths, but reject embedded
    # colons that would corrupt the volume spec.
    for src, dst, _ro in mounts:
        if ":" in src or ":" in dst:
            msg = f"mount path contains ':' (would corrupt -v spec): {src!r}/{dst!r}"
            raise ValueError(msg)
    return mounts
