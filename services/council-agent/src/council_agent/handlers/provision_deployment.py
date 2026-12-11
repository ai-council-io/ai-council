"""``ProvisionDeployment`` op handler — hand the stand its environment.

A worker in a fresh clone cannot run the project, because the things every
developer receives out of band are by definition absent from the repository: a
gitignored ``.env``, a licence key, a certificate. Observed on a live task
(2026-07-29) the worker hit a licence gate and spent the rest of its turn
simulating a backend — intercepting ``fetch``, then ``XHR`` — instead of
verifying its work. A requirement the environment cannot satisfy pushes an agent
into faking it.

So Council places those items into the stand BEFORE the worker starts. The worker
is never asked to obtain them and there is deliberately no tool that returns a
secret value: a worker that reads an injected instruction in a code comment would
call one in good faith, and with no such API there is nothing to exfiltrate
through.

Keeping a placed secret out of a commit — and out of the diff
--------------------------------------------------------------

Both are irreversible once they reach a forge, so neither is left to discipline:

* a file with no known destination is staged **outside the worktree**, where git
  cannot reach it — nothing to ignore, nothing to forget;
* every file placed **inside** the worktree is written to ``.git/info/exclude``,
  which is per-clone and never itself committed. That covers ``git add -A`` AND
  ``git ls-files --others --exclude-standard`` — the latter matters because
  ``GetDiff`` expands untracked file CONTENTS, so without it a licence key would
  render in the Files pane and travel through the API;
* a target that is a **tracked** file is refused: ``exclude`` does not apply to
  tracked paths, and overwriting committed code with secret content is never what
  anyone means;
* a target that escapes the stand is refused outright.

Refusals are per-item. One misconfigured entry must not cost the worker its whole
environment — it is reported and the rest is placed.
"""
from __future__ import annotations

import asyncio
import contextlib
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    ProvisionDeploymentRequest,
    ProvisionDeploymentResponse,
)

from council_agent.task_id_validation import validate_task_id

logger = structlog.get_logger(__name__)

# Sibling of the task stands, never inside one: an item whose destination nobody
# has established yet lives here until a run proves where it belongs.
STAGING_DIRNAME = ".deployment-staging"

# Marker bracketing our block in ``.git/info/exclude`` so repeated provisioning
# rewrites its own entries instead of appending duplicates forever.
_EXCLUDE_BEGIN = "# >>> ai-council stand artifacts >>>"
_EXCLUDE_END = "# <<< ai-council stand artifacts <<<"

# Paths the STAND's own tooling drops into the worktree, which are not the
# project's content and must never reach its diff or a commit.
#
# Measured 2026-07-29 on a real task: `git status` in the stand showed `.council/`
# and `.pnpm-store/` next to the two files the worker had actually written, and the
# user — who builds this same project locally and sees neither — read the extra
# rows as Council corrupting the checkout. Both are ours in effect:
#
#   .council/       `workspace-env` writes .env-urls.json here after `up`.
#   .pnpm-store/    pnpm's store lives under $HOME, which in a stand is on a
#                   DIFFERENT filesystem from the bind-mounted worktree, so it
#                   cannot hardlink and falls back to a store at the repo root.
#
# Written up front, before either exists: an exclude pattern does not require its
# path to be present, and the alternative is chasing each artifact after the fact.
# ``.git/info/exclude`` and not ``.gitignore`` on purpose — the project's ignore
# file is the project's, and our stand's layout is no business of its history.
_STAND_ARTIFACTS: tuple[str, ...] = (".council/", ".pnpm-store/")


# Background bring-ups keep a strong reference here: asyncio only holds a WEAK one,
# so a task nobody stores can be garbage-collected mid-flight and the stack would
# silently never start.
_WARMING: set[asyncio.Task[None]] = set()


def _warm_stack(task_id: str, task_dir: Path) -> None:
    """Start the project's compose stack in the background. Never blocks, never raises.

    The worker used to be the first thing that tried to raise the stack, on its
    own turn, with a human watching. On a cold stand that is tens of minutes of
    pulling and building, which is longer than a turn is willing to wait —
    observed 2026-07-30: the worker finished the code, ran the tests, reached the
    browser check, found the stack still coming up and reported BLOCKED. Honest,
    and useless: what the user saw was an aborted task.

    Starting here moves that clock to CLONE time, while the human is still typing
    the prompt. `workspace-env up` is idempotent, so the worker raising it again
    later costs nothing — and a stand with no compose file exits immediately.

    Deliberately fire-and-forget: provisioning must return inside its dispatch
    budget, and a stack that fails to come up is the worker's problem to report,
    not a reason to fail the placement of files that are already on disk.
    """
    from council_agent import workspace_container as wc

    async def _run() -> None:
        try:
            ok = await wc.workspace_env_up(
                f"task-{task_id}", project_path=str(task_dir),
            )
            logger.info("provision: stack warm-up finished", task_id=task_id, ok=ok)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — background, never propagate
            logger.warning(
                "provision: stack warm-up failed", task_id=task_id, error=str(exc),
            )

    with contextlib.suppress(RuntimeError):  # no running loop (sync test call)
        handle = asyncio.get_running_loop().create_task(_run())
        _WARMING.add(handle)
        handle.add_done_callback(_WARMING.discard)
        logger.info("provision: warming the project stack", task_id=task_id)


@dataclass
class ProvisionDeploymentOutcome:
    """Internal handler return type — dispatcher wraps into RpcResponse."""

    response: ProvisionDeploymentResponse
    error: str = ""


@dataclass
class _Plan:
    placed: list[str] = field(default_factory=list)
    staged: list[str] = field(default_factory=list)
    exported: list[str] = field(default_factory=list)
    refusals: list[str] = field(default_factory=list)


def _resolve_inside(task_dir: Path, rel: str) -> Path | None:
    """Resolve ``rel`` under ``task_dir``, or ``None`` if it escapes.

    Absolute paths and ``..`` traversal both land outside and are rejected the
    same way — this handler writes attacker-influenced paths, so the check is
    positional, not textual.
    """
    if not rel or Path(rel).is_absolute():
        return None
    candidate = (task_dir / rel).resolve()
    try:
        candidate.relative_to(task_dir.resolve())
    except ValueError:
        return None
    return candidate


def _tracked_paths(task_dir: Path) -> set[str]:
    """Repo-relative paths git has under version control."""
    try:
        out = subprocess.run(  # noqa: S603
            ["git", "ls-files"],  # noqa: S607
            cwd=task_dir, capture_output=True, text=True, check=True, timeout=60,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        # Cannot enumerate → treat nothing as tracked. The exclude write below
        # still protects untracked placements, and refusing everything would
        # strand the worker over a transient git hiccup.
        logger.warning("provision: could not list tracked files", task_dir=str(task_dir))
        return set()
    return {line for line in out.splitlines() if line}


def _write_exclude(task_dir: Path, paths: list[str]) -> None:
    """Replace our block in ``.git/info/exclude`` with ``paths``.

    Best-effort by design: the files are already on disk and useful. A failure
    here costs the commit/diff guard for this stand, which is logged loudly —
    it must never leave the worker without its environment.
    """
    info_dir = task_dir / ".git" / "info"
    exclude = info_dir / "exclude"
    try:
        info_dir.mkdir(parents=True, exist_ok=True)
        existing = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        before, _, rest = existing.partition(_EXCLUDE_BEGIN)
        _, _, after = rest.partition(_EXCLUDE_END)
        block = ""
        if paths:
            body = "\n".join(f"/{p}" for p in paths)
            block = f"{_EXCLUDE_BEGIN}\n{body}\n{_EXCLUDE_END}\n"
        exclude.write_text(before.rstrip("\n") + ("\n" if before.strip() else "")
                           + block + after.lstrip("\n"), encoding="utf-8")
    except OSError:
        logger.exception(
            "provision: could not update .git/info/exclude — placed secrets are "
            "NOT protected from commit or diff in this stand",
            task_dir=str(task_dir),
        )


async def provision_deployment(
    request: ProvisionDeploymentRequest,
    *,
    work_dir: Path,
) -> ProvisionDeploymentOutcome:
    """Materialise a project's deployment items into ``<work_dir>/task-<id>``."""
    task_id_err = validate_task_id(request.task_id)
    if task_id_err is not None:
        return ProvisionDeploymentOutcome(
            ProvisionDeploymentResponse(), error=task_id_err,
        )

    task_dir = (work_dir / f"task-{request.task_id}").resolve()
    if not task_dir.is_dir():
        return ProvisionDeploymentOutcome(
            ProvisionDeploymentResponse(),
            error=(
                f"task stand {task_dir} does not exist — provisioning runs after "
                f"CloneRepo, not before it"
            ),
        )

    plan = _Plan()
    if not request.items:
        # The common case for a project nobody has configured. Not a failure —
        # but the stand still needs its own artifacts kept out of the project's
        # diff, and those have nothing to do with whether secrets exist. Writing
        # the excludes only alongside a placement is how every UNCONFIGURED
        # project kept showing `.council/` and `.pnpm-store/` as changes.
        _write_exclude(task_dir, list(_STAND_ARTIFACTS))
        if request.warm_stack:
            _warm_stack(request.task_id, task_dir)
        return ProvisionDeploymentOutcome(ProvisionDeploymentResponse())

    tracked = _tracked_paths(task_dir)
    staging_dir = work_dir / STAGING_DIRNAME / f"task-{request.task_id}"

    for item in request.items:
        if item.kind == "variable":
            if not item.name:
                plan.refusals.append("a variable with no name was skipped")
                continue
            # The VALUE is not carried in the response — it would land in
            # Council's logs and in the agent's own journal.
            plan.exported.append(item.name)
            continue

        if item.kind != "file":
            plan.refusals.append(f"{item.name or '?'}: unknown kind {item.kind!r}")
            continue

        if not item.target_path:
            # Nobody knows where this belongs yet: park it where an agent can
            # read it and git cannot see it.
            try:
                staging_dir.mkdir(parents=True, exist_ok=True)
                (staging_dir / (item.name or "unnamed")).write_text(
                    item.value, encoding="utf-8",
                )
            except OSError as exc:
                plan.refusals.append(f"{item.name}: could not stage ({exc})")
                continue
            plan.staged.append(item.name or "unnamed")
            continue

        if item.target_path in tracked:
            plan.refusals.append(
                f"{item.target_path}: refusing to overwrite a tracked file — "
                f"git-ignore cannot hide it, so it would be committed",
            )
            continue

        dest = _resolve_inside(task_dir, item.target_path)
        if dest is None:
            plan.refusals.append(
                f"{item.target_path}: refusing a path outside the task stand",
            )
            continue

        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(item.value, encoding="utf-8")
            dest.chmod(0o600)
        except OSError as exc:
            plan.refusals.append(f"{item.target_path}: could not write ({exc})")
            continue
        plan.placed.append(item.target_path)

    _write_exclude(task_dir, [*_STAND_ARTIFACTS, *plan.placed])

    # After the files land: the stack must start with its environment in place.
    if request.warm_stack:
        _warm_stack(request.task_id, task_dir)

    logger.info(
        "ProvisionDeployment: complete",
        task_id=request.task_id,
        placed=len(plan.placed),
        staged=len(plan.staged),
        exported=len(plan.exported),
        refused=len(plan.refusals),
    )
    return ProvisionDeploymentOutcome(
        ProvisionDeploymentResponse(
            placed_paths=plan.placed,
            staged_names=plan.staged,
            exported_variables=plan.exported,
            refusals=plan.refusals,
        ),
    )
