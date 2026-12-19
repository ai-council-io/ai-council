"""Incremental history repair for the managed branch mirror."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import suppress
from dataclasses import asdict, dataclass
from time import time
from typing import TYPE_CHECKING

from ai_council_shared import disk_space
from ai_council_shared.work_allowance import bounded_timeout

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)

_HISTORY_STATE = "ai-council-history.json"
_DEPTH_STEP = 64
_FETCH_SECONDS = 40.0
_MIN_FETCH_SECONDS = 10.0
_MIN_FREE_BYTES = 5 * 1024**3
_MAX_FETCH_DISK_GROWTH = 256 * 1024**2
_PRIORITY_HEADS = 4
_ROTATING_HEADS = 4
_MAX_FAILURES = 3
_RETRY_PAUSE_SECONDS = 24 * 3600


@dataclass(frozen=True)
class _Progress:
    next_head: int = 0
    failures: int = 0
    retry_at: float = 0


def _progress(path: Path) -> _Progress:
    try:
        return _Progress(**json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return _Progress()
    except (OSError, ValueError, TypeError):
        logger.warning("could not read clone history progress at %s", path, exc_info=True)
        return _Progress()


def fetch_depth_args(repo: Path, depth: int) -> list[str]:
    """A later absolute depth fetch would put back boundaries removed by repair."""
    if depth <= 0 or (repo / ".git" / _HISTORY_STATE).exists():
        return []
    return [f"--depth={depth}"]


def _heads(names: list[str], priority: list[str], offset: int) -> list[str]:
    if not names:
        return []
    available = set(names)
    first = list(dict.fromkeys(name for name in priority if name in available))[:_PRIORITY_HEADS]
    rotated = [names[(offset + step) % len(names)] for step in range(min(_ROTATING_HEADS, len(names)))]
    return list(dict.fromkeys([*first, *rotated]))


@dataclass(frozen=True)
class HistoryFetch:
    priority: list[str]
    username: str
    token: str


async def deepen_managed_clone(repo: Path, request: HistoryFetch) -> str:
    """Spend at most one bounded fetch; return the reason if the attempt failed."""
    from orchestrator_service.activities.clone_repo import CloneBusyError, clone_writer  # noqa: PLC0415

    if repo.is_symlink() or not (repo / ".git" / "shallow").is_file():
        return ""
    if bounded_timeout(_FETCH_SECONDS) < _MIN_FETCH_SECONDS:
        return ""
    try:
        async with clone_writer(repo, wait=bounded_timeout(1.0)):
            return await _deepen_locked(repo, request)
    except CloneBusyError:
        return ""
    except OSError as exc:
        return f"could not deepen clone history: {exc}"


async def _deepen_locked(repo: Path, request: HistoryFetch) -> str:
    from orchestrator_service.activities.clone_repo import _list_mirrored_heads, _write_record  # noqa: PLC0415

    if not (repo / ".git" / "shallow").is_file():
        return ""
    path = repo / ".git" / _HISTORY_STATE
    progress = _progress(path)
    if progress.retry_at > time() or disk_space.measure(repo).available < _MIN_FREE_BYTES:
        return ""
    mirrored, failure = await _list_mirrored_heads(repo)
    if not mirrored:
        return failure
    # Persist the attempt before starting git, including if the worker is cancelled.
    failures = progress.failures % _MAX_FAILURES + 1
    retry_at = time() + _RETRY_PAUSE_SECONDS if failures == _MAX_FAILURES else 0
    _write_record(repo, path, asdict(_Progress(progress.next_head, failures, retry_at)))
    if not path.exists():
        return "could not record clone history progress"
    chosen = _heads(sorted(mirrored), request.priority, progress.next_head)
    rc, error = await _fetch_with_disk_guard(repo, request, chosen)
    if rc:
        return f"could not deepen clone history: {error}"
    _write_record(repo, path, asdict(_Progress(progress.next_head + _ROTATING_HEADS)))
    return ""


async def _fetch(repo: Path, request: HistoryFetch, heads: list[str]) -> tuple[int, str]:
    from orchestrator_service.activities.clone_repo import (  # noqa: PLC0415
        _git_argv,
        _resolve_remote_url,
        _run_subprocess,
        _subprocess_env,
    )

    argv = _git_argv(
        ["-C", str(repo), "fetch", f"--deepen={_DEPTH_STEP}", "--no-tags", "--no-write-fetch-head",
         "--refmap=", "origin", *(f"refs/heads/{name}" for name in heads)],
        git_username=request.username, git_token=request.token,
        insteadof_url=await _resolve_remote_url(repo, "origin"),
    )
    return await _run_subprocess(
        argv, env=_subprocess_env(request.username, request.token), timeout=_FETCH_SECONDS,
    )


async def _fetch_with_disk_guard(repo: Path, request: HistoryFetch, heads: list[str]) -> tuple[int, str]:
    before = disk_space.measure(repo).available
    floor = max(_MIN_FREE_BYTES, before - _MAX_FETCH_DISK_GROWTH)
    task = asyncio.create_task(_fetch(repo, request, heads))
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=0.25)
            if disk_space.measure(repo).available < floor:
                return -1, "history fetch exhausted its disk allowance"
        return task.result()
    finally:
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
