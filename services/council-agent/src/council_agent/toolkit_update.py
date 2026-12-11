"""Toolkit self-update I/O helpers for the council-agent daemon (T-VMU).

The agent runs under a hardened systemd sandbox (``NoNewPrivileges``,
``ProtectSystem=strict``, venv read-only) and therefore CANNOT update its
own venv or restart itself.  Its sole role in the remote-update flow is:

  * report which bundle it is running (``read_installed_bundle_id``),
  * echo the last root-updater outcome it can see
    (``read_last_update_result``),
  * on receiving an ``UpdateToolkit`` op, atomically drop a request file
    in its one writable directory (``write_update_request``) for the
    root-owned ``council-agent-update.path`` unit to pick up,
  * write a stream-open liveness marker (``write_liveness_marker``) so
    the root updater's post-restart health gate can confirm the NEW code
    actually opened the Council stream before declaring success.

All writes are atomic (temp + ``os.replace``) and confined to paths the
sandbox's ``ReadWritePaths`` whitelists (under ``/var/lib/council-agent``).
Pure stdlib — council-agent stays lean (no ``ai_council_shared`` dep).
"""
from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import structlog

logger = structlog.get_logger(__name__)

# Filenames inside the agent-writable update + health dirs.  The
# root-owned ``council-agent-update.path`` unit watches REQUEST_FILENAME;
# the updater writes RESULT_FILENAME; the agent writes the liveness
# marker.  Fixed names so the systemd path unit + updater agree.
REQUEST_FILENAME = "request.json"
RESULT_FILENAME = "result.json"
LIVENESS_FILENAME = "connected.json"
# Agent process-exit marker.  Lets the root updater + boot-guard tell an
# auth/config rejection (exit 2/3 — not the bundle's fault, a revert can't
# fix it) from a code crash (exit 1), so a healthy bundle is never falsely
# rolled back when e.g. the agent JWT was revoked.
EXIT_FILENAME = "last_exit.json"


@dataclass(frozen=True)
class UpdateResult:
    """The agent's view of the last root-updater outcome (echoed on hello).

    ``status`` is "" when no update has run on this VM yet.  Otherwise one
    of "succeeded" / "failed" / "rolled_back" / "noop".
    """

    status: str = ""
    error: str = ""
    bundle_id: str = ""


def read_installed_bundle_id() -> str:
    """Read the content-derived bundle id of the running venv.

    The installer / root updater writes ``<venv-root>/BUNDLE_ID`` atomically
    with the blue/green venv swap, so this always matches the code actually
    executing.  ``sys.prefix`` is the venv root (resolves through the
    ``.venv -> current -> venvs/bundle-<id>`` symlink chain).  Returns ""
    for a source/editable checkout with no BUNDLE_ID file — the cluster
    then shows the VM's version as "unknown" rather than a wrong value.
    """
    try:
        text = (Path(sys.prefix) / "BUNDLE_ID").read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return text


def read_last_update_result(update_dir: Path) -> UpdateResult:
    """Read the root updater's ``result.json``, or an empty result.

    Read on every ``AgentHello``, not cached at boot: the updater writes its
    verdict while this process runs (a refused update does not swap), and the
    hello is the only road a verdict has to Council. Tolerant of a missing or
    malformed file — returns an empty result rather than raising, so a corrupt
    drop never blocks the handshake.
    """
    path = update_dir / RESULT_FILENAME
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return UpdateResult()
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        logger.warning("toolkit-update: malformed result.json", path=str(path))
        return UpdateResult()
    if not isinstance(data, dict):
        return UpdateResult()
    return UpdateResult(
        status=str(data.get("status", "")),
        error=str(data.get("error", "")),
        bundle_id=str(data.get("bundle_id", "")),
    )


def _atomic_write_json(path: Path, data: dict) -> None:
    """Write ``data`` as JSON to ``path`` atomically (temp + os.replace)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def write_update_request(update_dir: Path, *, target_bundle_id: str) -> Path:
    """Atomically drop the update-request file for the root updater.

    The root-owned ``council-agent-update.path`` unit watches this file
    and fires the privileged updater.  ``target_bundle_id`` is an
    UNTRUSTED hint (logging only) — the root updater always installs
    whatever the manifest at the configured COUNCIL_HOST advertises and
    verifies it by sha256.  Returns the written path.
    """
    # A new run retires the previous verdict. Every hello echoes result.json and
    # state-service folds an echoed failure into the update in flight, so a
    # verdict left from the last run would close THIS update with the old cause
    # the moment the stream reconnects.
    (update_dir / RESULT_FILENAME).unlink(missing_ok=True)
    path = update_dir / REQUEST_FILENAME
    _atomic_write_json(
        path,
        {
            "target_bundle_id": target_bundle_id,
            "requested_at": int(time.time()),
        },
    )
    logger.info(
        "toolkit-update: wrote update request",
        path=str(path),
        target_bundle_id=target_bundle_id or "(unset)",
    )
    return path


def write_exit_marker(health_dir: Path, code: int) -> None:
    """Record the agent's process-exit code (+ nanos) for the updater/boot-guard.

    The root updater's health gate and the boot-guard read this to
    distinguish an AUTH/CONFIG rejection (exit 2 = bad config, 3 = Council
    rejected / revoked JWT — a failure the bundle code is not responsible
    for and a revert cannot fix) from a genuine code crash (exit 1).
    Best-effort: a failure here must never get in the way of shutdown.
    """
    try:
        _atomic_write_json(
            health_dir / EXIT_FILENAME,
            {"code": int(code), "at_unix_nanos": time.time_ns()},
        )
    except OSError as exc:
        logger.warning("toolkit-update: failed to write exit marker", error=str(exc))


def write_liveness_marker(
    health_dir: Path,
    *,
    bundle_id: str,
    agent_version: str,
    stream_id: str,
) -> None:
    """Write the stream-open liveness marker after an accepted handshake.

    The root updater's post-restart health gate reads this to confirm the
    NEW code actually opened the Council stream (``systemctl is-active``
    alone only proves the process didn't crash on boot).  Best-effort —
    a failure here must NOT break the agent, so all OS errors are logged
    and swallowed.
    """
    try:
        _atomic_write_json(
            health_dir / LIVENESS_FILENAME,
            {
                "bundle_id": bundle_id,
                "agent_version": agent_version,
                "stream_id": stream_id,
                "pid": os.getpid(),
                "at_unix_nanos": time.time_ns(),
            },
        )
    except OSError as exc:
        logger.warning("toolkit-update: failed to write liveness marker", error=str(exc))


__all__ = [
    "EXIT_FILENAME",
    "LIVENESS_FILENAME",
    "REQUEST_FILENAME",
    "RESULT_FILENAME",
    "UpdateResult",
    "read_installed_bundle_id",
    "read_last_update_result",
    "write_exit_marker",
    "write_liveness_marker",
    "write_update_request",
]
