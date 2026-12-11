"""The agent's copy of the convention hooks, kept equal to what Council serves.

A task's ``.claude/settings.json`` points its hooks at ``~/.claude/hooks/ai-council-conventions``
(``claude_bridge.task_settings``), and the hooks talk to the Council that served them. So the package
follows Council, not the agent's own runtime: a hook newer than its gateway is refused by the gateway
(which rejects a query parameter it does not know), and an older one misses what the gateway learned.

The installers used to put the package there once. ``council-agent-update.sh`` replaces the runtime,
the reaper and itself and never this, so a VM updated from the UI kept the hooks of the day it was
enrolled. The agent owns the package now, for the reason it owns ``mcp.json``
(``council_agent.mcp_config``): what an update installs on the next start is the code that heals it,
with no second update and no root.

What this does NOT do:

- touch a package somebody else owns. A link to a checkout (``start-council-agent.sh``) would be
  written through into the developer's working tree, and a state file means ``install-hooks.sh`` and
  its self-update keep it;
- replace the package directory. It is synced file by file, each by rename, because a task container
  has that directory bind-mounted and would keep a deleted one
  (``council_agent.workspace_container.build_mounts``). Between two files a hook may meet one of each
  version; that window is milliseconds at the rare moment a release lands, and what a hook meets then
  is what a self-updating client meets too;
- register anything. Registration stays per task;
- report to Council. A package that cannot be fetched is in this agent's log and, on the Council
  host, in the installation's own check; the Developer VMs page does not show it;
- run on Windows: the hook program is chosen by ``os.uname``, which Windows lacks. The agent runs on
  Linux hosts and VMs.

The archive also carries the hook program (``council-hooks/``, HK-2): a build per platform and the
table they were built from. Only this machine's build is kept, at ``ai-council-bin/``: of the lines
matching it, in the table's order, the first build that answers ``version`` — the glibc build, else the
static musl one — by the rule ``scripts/install-hooks.sh`` applies (``platforms_of``). No hook runs on
the program yet, so a machine it cannot serve keeps its hooks and says why, per build, in the log.
"""
from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import json
import os
import shutil
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import structlog

from council_agent.workspace_egress import host_of, is_loopback_host

logger = structlog.get_logger(__name__)

#: The digest of the archive this package was unpacked from. `scripts/claude_wiring.py` reads it for
#: the installation's check of the service user, and a test holds the two spellings equal.
MARKER = ".ai-council-hooks-package"
CONVENTIONS = "ai-council-conventions"
_STATE_FILE = ".ai-council-hooks-state.json"
_CONFIG = "config.json"
#: A file every release has, read as "the package is really there": a marker alone outlives a
#: package somebody removed by hand. The hooks' config, which the program reads too, so it stays
#: while hooks move onto the program; until 2026-11-24 it was `context.sh`, and an agent of before
#: still checks that name, so the package keeps `context.sh` (a stub) until no such agent is left.
_WITNESS = "config.json"
#: The unpacking directory lives under the package's root, so a killed agent leaves it there.
_UNPACK_PREFIX = ".hooks-unpack-"
_DIGEST_PATH = "/agent/ai-council-hooks.tar.gz.sha256"
_ARCHIVE_PATH = "/agent/ai-council-hooks.tar.gz"
_API_PORT_ON_THIS_HOST = 8000
_CONFIG_MODE = 0o600
#: The hook program's builds in the archive, and where this machine's build is kept.
BUILDS = "ai-council-builds"
PROGRAM_DIR = "ai-council-bin"
_PLATFORMS = "platforms.txt"
_PROGRAM_ANSWER_S = 10

KEPT = "kept"
INSTALLED = "installed"
UPDATED = "updated"
OWNED_ELSEWHERE = "owned elsewhere"

#: How often a running agent asks whether Council serves a new package. One small GET: a Council
#: upgrade reconnects the agent without restarting it, and a new release should reach it unasked.
CHECK_EVERY_S = 300.0
#: How soon after a failed attempt. Short, because the usual cause is Council itself restarting.
RETRY_AFTER_FAILURE_S = 30.0


@dataclass(frozen=True)
class PackageSource:
    """Where the package comes from and what a first install writes into its config."""

    origin: str
    api_url: str
    token: str


class _RefusedError(Exception):
    """A step that could not be done; its text is the outcome a reader gets."""


@dataclass(frozen=True)
class ProgramOutcome:
    """The hook program this package keeps: the platform whose build it kept, or why it kept none."""

    platform: str = ""
    reason: str = ""


def platforms_of(table: str, sysname: str, machine: str) -> list[str]:
    """The platforms the table names for `uname -s` = `sysname` and `uname -m` = `machine`, in its
    order: every line whose two comma lists of globs both match. `scripts/install-hooks.sh` applies
    the same rule; a test holds the two to one answer on the same cases."""
    found = []
    for line in table.splitlines():
        fields = line.split()
        if len(fields) < 4 or fields[0].startswith("#"):
            continue
        if _matches_any(fields[2], sysname) and _matches_any(fields[3], machine):
            found.append(fields[0])
    return found


def _matches_any(globs: str, value: str) -> bool:
    return any(fnmatch.fnmatchcase(value, glob) for glob in globs.split(","))


async def _answers_version(program: Path) -> str:
    """Why `program version` did not answer, "" when it did. Like `_curl`, a process that can be
    stopped; the program starts no children."""
    try:
        proc = await asyncio.create_subprocess_exec(
            str(program), "version", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
    except OSError as exc:
        return f"does not start here: {exc}"
    try:
        output, _ = await asyncio.wait_for(proc.communicate(), timeout=_PROGRAM_ANSWER_S)
    except TimeoutError:
        return f"did not answer 'version' in {_PROGRAM_ANSWER_S} s"
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode == 0:
        return ""
    return f"answered 'version' with exit {proc.returncode}: {output.decode(errors='replace').strip()}"


async def _keep_own_program(unpacked: Path) -> ProgramOutcome:
    """Leave in `unpacked` only this machine's build, at PROGRAM_DIR, and only if it answers."""
    builds = unpacked / BUILDS
    try:
        return await _choose_program(builds, unpacked / PROGRAM_DIR)
    finally:
        shutil.rmtree(builds, ignore_errors=True)


async def _choose_program(builds: Path, destination: Path) -> ProgramOutcome:
    table = builds / _PLATFORMS
    if not table.is_file():
        return ProgramOutcome(reason="the archive carries no build of the hook program")
    system = os.uname()
    tried = platforms_of(table.read_text(encoding="utf-8"), system.sysname, system.machine)
    if not tried:
        return ProgramOutcome(reason=f"there is no build for this platform ({system.sysname} {system.machine})")
    reasons = []
    destination.mkdir()
    for platform in tried:
        failed = await _keep_if_it_answers(builds / platform, destination, platform)
        if not failed:
            return ProgramOutcome(platform=platform)
        reasons.append(failed)
    shutil.rmtree(destination)
    return ProgramOutcome(reason="; ".join(reasons))


async def _keep_if_it_answers(platform_dir: Path, destination: Path, platform: str) -> str:
    """Move the build of `platform` into `destination`; why it was not kept, "" when it answered."""
    found = sorted(platform_dir.glob("council-hooks*"))
    if not found:
        return f"the archive names {platform} and carries no build of it"
    program = destination / found[0].name
    os.replace(found[0], program)
    program.chmod(0o755)
    failed = await _answers_version(program)
    if failed:
        program.unlink()
        return f"the {platform} build {failed}"
    return ""


async def _curl(url: str, target: Path, *, limit_s: int) -> str:
    """Download through `curl`, the road the installers take, so the machine's trusted CAs and proxy
    apply the same way. Returns why it failed, "" on success.

    A process rather than a thread, because a process can be stopped: cancelling this kills the
    download. A thread would hold the agent's exit for as long as `curl` runs, past systemd's 30 s,
    and the kill that follows costs the exit marker `council-agent-boot-guard.sh` judges a release by.
    `curl` starts no children, so killing it leaves nothing behind.
    """
    try:
        proc = await asyncio.create_subprocess_exec(
            "curl", "-fsSL", "--connect-timeout", "5", "--max-time", str(limit_s), "-o", str(target), url,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        return str(exc)
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=limit_s + 5)
    except TimeoutError:
        return f"curl did not finish in {limit_s + 5} s"
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    return "" if proc.returncode == 0 else (stderr.decode(errors="replace").strip() or f"curl exited {proc.returncode}")


async def _served_digest(origin: str, scratch: Path) -> str:
    target = scratch / "digest"
    failed = await _curl(f"{origin}{_DIGEST_PATH}", target, limit_s=20)
    digest = "" if failed else target.read_text(encoding="utf-8", errors="replace").strip()
    if not digest:
        raise _RefusedError(f"could not read what Council serves at {origin}{_DIGEST_PATH}: {failed or 'empty answer'}")
    return digest


async def _unpacked(origin: str, digest: str, scratch: Path) -> Path:
    """The archive of this digest, unpacked and judged whole before anything is touched."""
    archive = scratch / "hooks.tar.gz"
    failed = await _curl(f"{origin}{_ARCHIVE_PATH}", archive, limit_s=120)
    if failed:
        raise _RefusedError(f"could not download {origin}{_ARCHIVE_PATH}: {failed}")
    actual = hashlib.sha256(archive.read_bytes()).hexdigest()
    if actual != digest:
        raise _RefusedError(f"the archive's sha256 is {actual[:12]}, Council advertised {digest[:12]}")
    unpacked = scratch / "unpacked"
    unpacked.mkdir()
    try:
        with tarfile.open(archive) as tar:
            tar.extractall(unpacked, filter="data")
    except (tarfile.TarError, OSError) as exc:
        raise _RefusedError(f"could not unpack the archive: {exc}") from exc
    if not (unpacked / CONVENTIONS / _WITNESS).is_file():
        raise _RefusedError(f"the archive holds no {CONVENTIONS}/{_WITNESS}")
    return unpacked


def _merged_config(packaged: Path, installed: Path, *, api_url: str, token: str) -> None:
    """Write into the unpacked copy what `installed` should hold: the keys the machine has, the keys
    a release added, and this agent's token. Written there so the sync moves it in by one rename."""
    doc = _read_object(packaged)
    held = _read_object(installed)
    if held:
        doc.update(held)
    else:
        doc["api_url"] = api_url
    doc["api_token"] = token
    packaged.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    packaged.chmod(_CONFIG_MODE)


def _read_object(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


def _sync(source: Path, target: Path) -> None:
    """Make `target` hold what `source` holds, keeping the directory itself (module docstring)."""
    target.mkdir(exist_ok=True)
    wanted = {entry.name for entry in source.iterdir()}
    for entry in source.iterdir():
        placed = target / entry.name
        if entry.is_dir():
            if placed.is_symlink() or placed.is_file():
                placed.unlink()
            _sync(entry, placed)
        else:
            if placed.is_dir() and not placed.is_symlink():
                shutil.rmtree(placed)
            os.replace(entry, placed)
    for stale in target.iterdir():
        if stale.name not in wanted:
            _remove(stale)


def owned_elsewhere(root: Path) -> bool:
    """Whether the package under `root` is another's to write (module docstring). `council_agent.mcp_config`
    asks too: on a developer's machine everything under the link is a file git tracks."""
    return (root / _STATE_FILE).exists() or (root / CONVENTIONS).is_symlink()


def _held_digest(root: Path) -> str:
    try:
        return (root / MARKER).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


async def _install(root: Path, source: PackageSource, digest: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for debris in root.glob(f"{_UNPACK_PREFIX}*"):
        shutil.rmtree(debris, ignore_errors=True)
    # Under `root`, one filesystem with the target: the sync moves by rename.
    with tempfile.TemporaryDirectory(dir=root, prefix=_UNPACK_PREFIX) as scratch:
        unpacked = await _unpacked(source.origin, digest, Path(scratch))
        program = await _keep_own_program(unpacked)
        # Nothing below awaits, so a stopping agent cannot cut the sync in half. It blocks the loop
        # for the milliseconds a package of small files takes, on the rare check that found a release.
        _merged_config(
            unpacked / CONVENTIONS / _CONFIG, root / CONVENTIONS / _CONFIG,
            api_url=source.api_url, token=source.token,
        )
        for entry in unpacked.iterdir():
            if entry.is_dir():
                _sync(entry, root / entry.name)
            else:
                os.replace(entry, root / entry.name)
        if not program.platform and (root / PROGRAM_DIR).exists():
            # A build that matches no archive must not stay runnable beside the hooks of this one.
            _remove(root / PROGRAM_DIR)
    (root / MARKER).write_text(digest + "\n", encoding="utf-8")
    _log_program(program, root)


def _log_program(program: ProgramOutcome, root: Path) -> None:
    if program.platform:
        logger.info("hook program in place", platform=program.platform, path=str(root / PROGRAM_DIR))
    else:
        logger.warning(
            "hook program not installed — the hooks installed now work without it; hooks that move to "
            "it in later releases will not run on this machine",
            reason=program.reason, root=str(root),
        )


async def reconcile_hooks_package(root: Path, source: PackageSource) -> str:
    """Bring the package under `root` in line with what Council serves; returns what happened.

    One of KEPT, INSTALLED, UPDATED, OWNED_ELSEWHERE, or a sentence saying why it could not, in
    which case what was on disk stays as it was and no version is recorded. Never raises for
    anything the network or the disk does: an agent must start without its hooks.

    `source.api_url` is what a first install writes into the hooks' config; a config that exists
    keeps its own address.
    """
    if owned_elsewhere(root):
        return OWNED_ELSEWHERE
    fresh = not (root / CONVENTIONS).exists()
    try:
        with tempfile.TemporaryDirectory(prefix="ai-council-hooks-") as scratch:
            digest = await _served_digest(source.origin, Path(scratch))
        if _held_digest(root) == digest and (root / CONVENTIONS / _WITNESS).is_file():
            return KEPT
        await _install(root, source, digest)
    except _RefusedError as exc:
        return str(exc)
    except OSError as exc:
        return f"could not write the hook package under {root}: {exc}"
    return INSTALLED if fresh else UPDATED


def council_origin(configured: str, council_host: str, hooks_config: Path) -> str:
    """Where this agent reaches Council's nginx, which serves `/agent/`.

    The installers name it. A VM enrolled before they did has it in the hooks config its installer
    wrote, with the scheme an address alone cannot tell. On a loopback address that config names the
    gateway's own port, while the archive is nginx's, so it means this host's port 80.
    """
    if configured:
        return configured.rstrip("/")
    written = _read_object(hooks_config).get("api_url")
    parts = urlsplit(written) if isinstance(written, str) else None
    if parts is not None and parts.scheme and parts.hostname:
        if is_loopback_host(parts.hostname):
            return f"http://{parts.hostname}"
        return f"{parts.scheme}://{parts.netloc}"
    return f"http://{host_of(council_host) or council_host}"


def hooks_api_url(origin: str) -> str:
    """The REST base a first install gives the hooks. On this host the gateway's own published port,
    which needs no ui container; anywhere else the origin, because a release binds that port to
    loopback."""
    host = urlsplit(origin).hostname or ""
    return f"http://{host}:{_API_PORT_ON_THIS_HOST}" if is_loopback_host(host) else origin


def _log_outcome(outcome: str, root: Path, origin: str) -> None:
    if outcome in (INSTALLED, UPDATED):
        logger.info("hook package brought up to date", outcome=outcome, root=str(root), origin=origin)
    elif outcome not in (KEPT, OWNED_ELSEWHERE):
        logger.error(
            "hook package could not be brought up to date — tasks run on what is on disk, or without "
            "convention hooks if nothing is",
            reason=outcome, root=str(root), origin=origin,
        )


async def _check_unless_stopped(root: Path, source: PackageSource, stop_event: asyncio.Event) -> str | None:
    """The check's outcome, or None when the agent stopped first, which cancels the check."""
    check = asyncio.create_task(reconcile_hooks_package(root, source))
    stopping = asyncio.create_task(stop_event.wait())
    try:
        await asyncio.wait({check, stopping}, return_when=asyncio.FIRST_COMPLETED)
        return check.result() if check.done() else None
    except Exception as exc:  # noqa: BLE001 — a hook package is worth a log line, not an outage
        logger.warning("hook package check failed", exc_info=True)
        return f"could not check the hook package: {exc}"
    finally:
        for task in (check, stopping):
            task.cancel()
        await asyncio.gather(check, stopping, return_exceptions=True)


async def keep_hooks_package(
    root: Path, source: PackageSource, stop_event: asyncio.Event, *, every_s: float = CHECK_EVERY_S,
) -> None:
    """For the agent's whole life: check now, then every `every_s`, sooner after a failure.

    Stops with the agent and never takes it down: a hook package is worth a log line, not an outage.
    The same failure repeated is logged once.
    """
    said = ""
    while not stop_event.is_set():
        outcome = await _check_unless_stopped(root, source, stop_event)
        if outcome is None:
            return
        if outcome != said or outcome in (INSTALLED, UPDATED):
            _log_outcome(outcome, root, source.origin)
            said = outcome
        if outcome == OWNED_ELSEWHERE:
            return
        healthy = outcome in (KEPT, INSTALLED, UPDATED)
        pause = every_s if healthy else min(every_s, RETRY_AFTER_FAILURE_S)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=pause)
        except TimeoutError:
            continue
