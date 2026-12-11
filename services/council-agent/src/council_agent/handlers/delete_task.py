"""``DeleteTask`` op handler (T4.4, ADR-025).

Replaces the T3.5.c stub. Recursively removes the task's stand
directory at ``<work_dir>/task-<task_id>``. Idempotent: a second
DeleteTask for the same task — or a DeleteTask for a task this agent
never knew about (e.g. agent restarted between create and delete) —
reports ``existed=false`` rather than erroring.

Counterpart to :func:`council_agent.handlers.clone_repo.clone_repo`:
that handler creates ``<work_dir>/task-<task_id>``, this one removes
it. The DB row deletion is the orchestrator's job (state-service
``DeleteTask`` RPC, T4.2.a) — by the time api-gateway dispatches this
op the row is typically already marked for deletion or has been
removed.

Path-traversal guard
--------------------

``task_id`` is interpolated into a filesystem path. A malicious or
buggy upstream that sent ``task_id="../../etc"`` could otherwise rm
arbitrary directories. The handler enforces a strict character whitelist
(letters, digits, hyphen, underscore) so the resolved target stays
under ``work_dir`` by construction. Real task ids are uuid4 hex strings
(see ``state_service.models.Task.id``); the whitelist accepts everything
shaped like that without any false positives in practice.
"""
from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    DeleteTaskRequest,
    DeleteTaskResponse,
)

from council_agent.task_id_validation import validate_task_id
from council_agent.work_dir_layout import stand_path, task_home_path

logger = structlog.get_logger(__name__)


@dataclass
class DeleteTaskOutcome:
    """Internal handler return type — dispatcher wraps into RpcResponse.

    Two-field shape mirrors :class:`CloneRepoOutcome` so the dispatcher
    has a uniform per-op contract.
    """

    response: DeleteTaskResponse
    error: str = ""


# Where a failed removal is remembered.
#
# Council's DeleteTask IS the signal that a stand is condemned — the agent gets
# it, acts on it, and until now forgot it the moment `rmtree` failed. The task row
# was gone, the directory stayed, and nothing ever tried again: the orphan sweep
# keys on the worktree being ABSENT, and here it is present. On the next agent
# restart, recovery then treated that directory as a live stand.
#
# A marker outside the condemned tree (not inside it — that tree is what we are
# trying to delete, and it may be half-gone) turns the one-shot signal into a
# standing instruction that survives a restart. Both sweeps read it: the agent's
# for a transient failure, the root timer's for the root-owned case the
# unprivileged agent can never fix by itself.
CONDEMNED_DIRNAME = ".condemned"


def mark_condemned(work_dir: Path, task_id: str) -> None:
    """Record that Council asked for this stand and the removal did not finish."""
    try:
        marker_dir = work_dir / CONDEMNED_DIRNAME
        marker_dir.mkdir(parents=True, exist_ok=True)
        (marker_dir / task_id).write_text("")
    except OSError:
        # Best-effort: a stand we cannot mark is no worse off than before, and a
        # delete must not fail because its bookkeeping did.
        logger.warning(
            "DeleteTask: could not record the condemned stand — it will not be "
            "retried automatically",
            task_id=task_id,
        )


async def delete_task(
    request: DeleteTaskRequest,
    *,
    work_dir: Path,
) -> DeleteTaskOutcome:
    """Remove BOTH directories a task owns; idempotent.

    The stand (``task-<id>``) and, beside it, the task's private agent home
    (``task-<id>.claude`` — ADR-084: plans, projects, todos). Until 2026-09-14 only the stand was
    removed, so a deleted task's session files stayed on the VM with nothing left to name them —
    disk nobody reclaims, and a person's notes nobody meant to keep.

    ``existed`` therefore answers "did the agent hold anything for this task", which is the
    question Council's UI puts to it: either directory counts.
    """
    task_id_err = validate_task_id(request.task_id)
    if task_id_err is not None:
        return DeleteTaskOutcome(DeleteTaskResponse(), error=task_id_err)

    stand = stand_path(work_dir, request.task_id).resolve()
    home = task_home_path(work_dir, request.task_id).resolve()

    # Defence-in-depth: even with the regex guard above, refuse to act
    # on anything that didn't resolve under work_dir (handles symlink
    # tricks where ``work_dir`` itself contains a link pointing outside).
    work_dir_resolved = work_dir.resolve()
    for target_dir in (stand, home):
        try:
            target_dir.relative_to(work_dir_resolved)
        except ValueError:
            return DeleteTaskOutcome(
                DeleteTaskResponse(),
                error=(
                    f"refusing to delete: target path {target_dir} resolved "
                    f"outside work_dir {work_dir_resolved}"
                ),
            )

    if not stand.exists() and not home.exists():
        # Idempotent: agent had no knowledge of this task. Council UI
        # surfaces this as "already cleaned" — not an error per the
        # proto's ``existed`` semantics.
        logger.info(
            "DeleteTask: target absent, returning existed=false",
            task_id=request.task_id, target_dir=str(stand),
        )
        return DeleteTaskOutcome(DeleteTaskResponse(existed=False))

    for target_dir in (stand, home):
        if not target_dir.exists():
            continue
        refusal = _remove_or_condemn(target_dir, work_dir=work_dir, task_id=request.task_id)
        if refusal is not None:
            return refusal

    logger.info(
        "DeleteTask: removed",
        task_id=request.task_id, target_dir=str(stand),
    )
    return DeleteTaskOutcome(DeleteTaskResponse(existed=True))


def _remove_or_condemn(
    target_dir: Path, *, work_dir: Path, task_id: str,
) -> DeleteTaskOutcome | None:
    """Remove one of the task's two directories; ``None`` when it is gone.

    Both go through this, so the home inherits the stand's care: a failure marks the task
    condemned for the retry sweeps instead of being logged and forgotten.
    """
    # Single-shot rm -rf via shutil. ``ignore_errors=False`` so a real
    # filesystem failure (permission, fs corruption) surfaces as an
    # error response — Council should know if the cleanup didn't
    # actually happen, so the operator can investigate.
    try:
        shutil.rmtree(target_dir)
    except PermissionError as exc:
        # The known cause, named rather than left as a traceback: Model B runs the
        # worker as root inside the container, so whatever it created (a pnpm
        # store, a Playwright profile, git objects) is root-owned on the host and
        # this unprivileged process cannot unlink it. Reaching here means the
        # in-container reclaim did not run or did not finish — see
        # ``workspace_container.reclaim_stand_from_inside``.
        mark_condemned(work_dir, task_id)
        logger.warning(
            "DeleteTask: stand NOT reclaimed — root-owned files remain, disk "
            "will not be freed until they are removed with privilege",
            task_id=task_id, target_dir=str(target_dir),
            blocked_on=str(getattr(exc, "filename", "") or exc),
        )
        return DeleteTaskOutcome(
            DeleteTaskResponse(),
            error=(
                f"could not remove {target_dir}: it still holds files created by "
                f"the worker as root inside its container (blocked on "
                f"{getattr(exc, 'filename', '') or exc}). The task row is gone but "
                f"the disk is not reclaimed."
            ),
        )
    except OSError as exc:
        mark_condemned(work_dir, task_id)
        logger.exception(
            "DeleteTask: rmtree failed",
            task_id=task_id, target_dir=str(target_dir),
        )
        return DeleteTaskOutcome(
            DeleteTaskResponse(),
            error=f"failed to remove {target_dir}: {exc}",
        )
    return None
