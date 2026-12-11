"""``CloneRepo`` op handler (T4.3, ADR-025).

Replaces the T3.5.c stub. Spawns ``git clone`` against the requested
``canonical_url`` + ``branch`` into ``<work_dir>/task-<task_id>/`` and
reports the resolved ``stand_path`` + ``head_sha`` back to Council.

Credential handling
-------------------

For private repos the workflow passes ``git_username`` + ``git_token``
(short-lived OAuth token minted by forge-service). The handler injects
them via a one-line credential helper that reads from environment
variables — never from argv, never from disk:

    git -c credential.helper='!f(){ echo username=$AI_..._USER;
                                    echo password=$AI_..._TOKEN; }; f' clone ...

The env vars live only inside the subprocess's address space (we copy
``os.environ`` and add them to the child's env, leaving the parent's
environment untouched). After the subprocess exits the variables are
gone with it. This deliberately avoids:

* token in ``argv`` (visible in ``ps``)
* token in ``.git/config`` (would persist after clone — comes from
  embedding creds in the URL like ``https://oauth2:TOKEN@host/...``)
* token in a file on disk (a config or askpass script)

For public repos the workflow passes empty ``git_username``/``git_token``
and the handler skips the credential helper entirely.

Idempotency
-----------

Temporal may retry the dispatch on transport blips. If the target
directory already contains a populated git repo we treat the operation
as a no-op and return the existing HEAD SHA. This avoids a second
clone (which would fail on the existing directory) without doing any
URL/branch reconciliation — a real "wrong repo lives at this path"
scenario only happens via operator error and is best surfaced loudly
by the URL/branch check in T4.5 ``Exec`` workflows.

If the directory exists but is NOT a git repo, the handler returns an
error rather than silently overwriting — destroying user data on the
basis of an "I think this is mine" guess is the wrong default.

SSH URLs
--------

Refused. The agent does not manage SSH keys (ADR-025: forge tokens
flow through OAuth/HTTPS only). A clear error is better than a
``git clone`` that hangs on a passphrase prompt.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    CloneRepoRequest,
    CloneRepoResponse,
    RepoCloneResult,
)

from council_agent.git_http import (
    INSTEADOF_REMEDY_HINT,
    credential_helper_args,
    identity_url_rewrite_args,
    is_permanent_remote_error,
    resilient_git_http_args,
)
from council_agent.intro_files import write_intro_files
from council_agent.task_id_validation import validate_task_id

logger = structlog.get_logger(__name__)


# Default shallow-clone depth when the request leaves it unset (proto
# default is 0; workflow normally sends 1). 0 means "full history" per
# the proto doc — translated here to "no --depth flag at all" so git
# does its native default behaviour.
_DEFAULT_DEPTH = 1

# In-handler retry for ``git clone`` against an unstable network (self-hosted
# forges over flaky links — e.g. a production forge showing ConnectTimeout). A
# transient clone failure returns a SUCCESSFUL RPC carrying an error payload,
# so Temporal's activity-level retry never kicks in — the workflow would
# abandon the task on the first blip. We retry here, with exponential backoff,
# ONLY for network-class failures (auth / not-found / bad-ref are permanent and
# retrying just wastes time).
_CLONE_MAX_ATTEMPTS = 3
_CLONE_RETRY_BASE_DELAY_SECONDS = 2.0

# Substrings (case-insensitive) in ``git clone`` stderr that mark a transient
# network/transport failure worth retrying. Kept deliberately broad — a false
# positive only costs one extra attempt + backoff, while a false negative
# abandons the task on a blip.
_TRANSIENT_CLONE_PATTERNS = (
    "could not resolve host",
    "couldn't resolve host",
    "connection timed out",
    "connection reset",
    "connection refused",
    "failed to connect",
    "could not read from remote repository",
    "unable to access",
    "operation timed out",
    "timed out",
    "network is unreachable",
    "temporary failure in name resolution",
    "rpc failed",
    "early eof",
    "the remote end hung up",
    "gnutls_handshake",
    "ssl_connect",
    "error in the http2 framing layer",
    "http/2",
    "502",
    "503",
    "504",
)


def _is_transient_clone_error(stderr: str) -> bool:
    """True when ``git clone`` stderr looks like a retryable network blip."""
    low = stderr.lower()
    return any(pat in low for pat in _TRANSIENT_CLONE_PATTERNS)


# The permanent-failure classifier and the per-invocation ``insteadOf``
# neutraliser both live in ``council_agent.git_http`` — the same rule has to
# hold for EVERY remote git operation the agent runs (clone here, push in
# ``handlers/push.py``), and keeping a private copy per handler is exactly how
# push ended up unprotected while clone was immune (incident 2026-08-21).


# ``git clone --branch X`` when X doesn't exist on the remote. The requested
# branch is usually the project's stored ``default_branch`` auto-filled into the
# task — which drifts (repo uses ``master`` while the row says ``main``, or vice
# versa). Rather than abandon the task, we detect the remote's ACTUAL default
# branch and retry the clone against it (logged).
_BRANCH_NOT_FOUND_PATTERNS = (
    "remote branch",          # "Remote branch main not found in upstream origin"
    "could not find remote branch",
)


def _is_branch_not_found(stderr: str) -> bool:
    low = stderr.lower()
    return "not found" in low and any(p in low for p in _BRANCH_NOT_FOUND_PATTERNS)


async def _detect_default_branch(
    url: str, *, env: dict[str, str], creds_args: list[str],
) -> str:
    """Resolve the remote's default branch via ``ls-remote --symref HEAD``.

    Returns the branch name (e.g. ``master``) or "" when it can't be determined.
    Uses the same credential prefix as the clone so private repos resolve.
    """
    proc = await asyncio.create_subprocess_exec(
        "git", *creds_args, *identity_url_rewrite_args(url), *resilient_git_http_args(),
        "ls-remote", "--symref", url, "HEAD",
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out_bytes, _ = await proc.communicate()
    if proc.returncode != 0:
        return ""
    # Line shape: ``ref: refs/heads/master\tHEAD``
    for line in out_bytes.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if line.startswith("ref:") and "refs/heads/" in line:
            ref = line.split("refs/heads/", 1)[1].split()[0].split("\t")[0]
            return ref.strip()
    return ""


@dataclass
class CloneRepoOutcome:
    """Internal handler return type — dispatcher wraps into RpcResponse.

    Two-field shape because the proto's response oneof always carries a
    ``CloneRepoResponse`` body even when ``error`` is non-empty (Council
    side dispatches on op type without tracking the request → response
    correspondence separately).
    """

    response: CloneRepoResponse
    error: str = ""


async def _clone_into(
    *,
    task_id: str,
    target_dir: Path,
    canonical_url: str,
    branch: str,
    base_branch: str,
    git_username: str,
    git_token: str,
    depth_req: int,
) -> tuple[str, str, str]:
    """Clone one repository into ``target_dir``; create the task branch.

    Returns ``(head_sha, base_branch_used, error)``. ``base_branch_used``
    is the branch the clone actually diverged from (requested base, or the
    remote default after the branch-not-found fallback); empty on the
    legacy existing-branch path and the idempotent short-circuit.
    """
    # Idempotent re-clone: existing populated repo → just report HEAD.
    if target_dir.exists():
        if not (target_dir / ".git").exists():
            return "", "", (
                f"target directory exists and is not a git repo: {target_dir}"
                " — refuse to overwrite (call DeleteTask first)"
            )
        head_sha = await _git_head_sha(target_dir)
        if head_sha:
            logger.info(
                "CloneRepo: target already populated, returning current HEAD",
                task_id=task_id,
                stand_path=str(target_dir),
                head_sha=head_sha,
            )
            return head_sha, "", ""
        # Has ``.git`` but no readable HEAD — debris of a clone interrupted
        # mid-fetch (the agent was restarted, or the network dropped between
        # ref-negotiation and object transfer). For a Council-managed
        # ``task-<id>`` stand this is never user data, so clear it and fall
        # through to a fresh clone. This is what lets a clone self-heal from an
        # interrupted prior attempt instead of poisoning every retry with
        # "rev-parse failed".
        logger.warning(
            "CloneRepo: clearing partial/interrupted prior clone, re-cloning",
            task_id=task_id,
            target_dir=str(target_dir),
        )
        shutil.rmtree(target_dir, ignore_errors=True)

    target_dir.parent.mkdir(parents=True, exist_ok=True)

    # Build env for credential helper. Copy parent env so PATH etc. propagate
    # to the subprocess; add the auth vars only when both username + token
    # are present (a public repo clone passes empty strings).
    env = os.environ.copy()
    use_creds = bool(git_username) and bool(git_token)
    if use_creds:
        env["AI_COUNCIL_GIT_USERNAME"] = git_username
        env["AI_COUNCIL_GIT_TOKEN"] = git_token

    # Credential prefix (``-c credential.helper=...``) reused by both the clone
    # and the default-branch detection. The helper reads from env, never argv,
    # so tokens never appear in ``ps`` output.
    creds_args = credential_helper_args(git_username, git_token)

    depth = depth_req if depth_req > 0 else _DEFAULT_DEPTH
    # New feature branch flow: clone the base, then ``checkout -b`` the
    # feature locally.  When base_branch is empty (or equal to branch),
    # we keep the legacy single-clone path so existing callers that
    # target a branch that already exists on the remote stay green.
    new_branch_mode = bool(
        base_branch and base_branch != branch,
    )
    clone_branch = base_branch if new_branch_mode else branch

    https_args = identity_url_rewrite_args(canonical_url)

    def _clone_argv(branch: str) -> list[str]:
        argv = ["git", *creds_args, *https_args, *resilient_git_http_args(), "clone"]
        if depth > 0:
            argv.append(f"--depth={depth}")
        argv.extend([f"--branch={branch}", canonical_url, str(target_dir)])
        return argv

    logger.info(
        "CloneRepo: spawning git clone",
        task_id=task_id,
        canonical_url=canonical_url,
        branch=branch,
        clone_branch=clone_branch,
        new_branch_mode=new_branch_mode,
        depth=depth,
        target_dir=str(target_dir),
        with_creds=use_creds,
    )

    # Retry the clone on transient network failures (unstable forge link).
    # Each failed attempt cleans up the partial tree so the next attempt — and
    # the "is this a git repo?" check — starts from a clean slate.
    returncode: int | None = None
    stderr_text = ""
    fellback = False  # guard: detect+retry the remote default branch only once
    for attempt in range(1, _CLONE_MAX_ATTEMPTS + 1):
        proc = await asyncio.create_subprocess_exec(
            *_clone_argv(clone_branch),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr_bytes = await proc.communicate()
        stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip()
        returncode = proc.returncode
        if returncode == 0:
            break

        # Best-effort cleanup: a failed clone may leave a partial directory
        # tree behind which would then trip the "not a git repo" check on the
        # next attempt.
        if target_dir.exists():
            shutil.rmtree(target_dir, ignore_errors=True)

        # Permanent SSH host-key / public-key failure — the clone reached an
        # SSH endpoint despite us forcing HTTPS. Retrying cannot fix it; fail
        # fast with an actionable message instead of masking it behind the
        # transient "could not read from remote repository" co-symptom.
        if is_permanent_remote_error(stderr_text):
            logger.error(
                "CloneRepo: permanent SSH/auth failure — not retrying",
                task_id=task_id,
                canonical_url=canonical_url,
                stderr_excerpt=_tail(stderr_text, 5),
            )
            return "", "", (
                f"git clone failed (exit={returncode}) (non-retryable — "
                f"SSH host-key/auth failure): {_tail(stderr_text, 10)}. "
                f"{INSTEADOF_REMEDY_HINT}"
            )

        # Requested branch doesn't exist on the remote — almost always a stale
        # ``default_branch`` auto-filled into the task (repo moved main↔master).
        # Detect the remote's ACTUAL default branch and retry against it once,
        # rather than abandoning the task on a recoverable mismatch.
        if not fellback and _is_branch_not_found(stderr_text):
            default_branch = await _detect_default_branch(
                canonical_url, env=env, creds_args=creds_args,
            )
            if default_branch and default_branch != clone_branch:
                logger.warning(
                    "CloneRepo: requested branch absent on remote — "
                    "falling back to the remote default branch",
                    task_id=task_id,
                    requested_branch=clone_branch,
                    default_branch=default_branch,
                )
                clone_branch = default_branch
                fellback = True
                continue  # retry immediately with the real default branch

        transient = _is_transient_clone_error(stderr_text)
        if attempt < _CLONE_MAX_ATTEMPTS and transient:
            delay = _CLONE_RETRY_BASE_DELAY_SECONDS * (2 ** (attempt - 1))
            logger.warning(
                "CloneRepo: transient git clone failure — retrying",
                task_id=task_id,
                attempt=attempt,
                max_attempts=_CLONE_MAX_ATTEMPTS,
                delay_seconds=delay,
                stderr_excerpt=_tail(stderr_text, 5),
            )
            await asyncio.sleep(delay)
            continue

        # We only reach here on a permanent failure (auth / not-found /
        # bad-ref) or after exhausting attempts on a transient one.
        # Truncate stderr to keep the error envelope small — Council UI
        # surfaces the first ~10 lines, the rest goes to agent logs.
        excerpt = _tail(stderr_text, 20)
        suffix = (
            f" (after {_CLONE_MAX_ATTEMPTS} attempts)"
            if transient
            else " (non-retryable)"
        )
        return "", "", f"git clone failed (exit={returncode}){suffix}: {excerpt}"

    # If we're in new-branch mode the clone landed on the base branch;
    # carve out the requested feature branch locally so the task's
    # working tree HEAD already points at it.  No push happens here —
    # the workspace push station (T8.3) is responsible for first publish.
    if new_branch_mode:
        checkout_proc = await asyncio.create_subprocess_exec(
            "git", "checkout", "-b", branch,
            cwd=str(target_dir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, ck_stderr = await checkout_proc.communicate()
        if checkout_proc.returncode != 0:
            # Leave the cloned base directory in place for diagnostics
            # but surface the checkout failure — workflow will mark
            # the task abandoned and the user can retry with a clean
            # branch name.
            err = ck_stderr.decode("utf-8", errors="replace").strip()
            return "", clone_branch, (
                f"git checkout -b {branch} failed "
                f"(exit={checkout_proc.returncode}): {_tail(err, 10)}"
            )

    # Keep Council-internal scratch + standard build noise out of the
    # task's git surface so they never leak into the file-tree, the
    # diff, or a commit.  Uses ``.git/info/exclude`` (local-only, never
    # committed) rather than touching the user's tracked ``.gitignore``.
    write_council_excludes(target_dir)

    head_sha = await _git_head_sha(target_dir)
    if not head_sha:
        # The clone succeeded but rev-parse couldn't read HEAD — only
        # plausible if a concurrent rm wiped the dir mid-flight. Don't
        # silently return an empty SHA; surface the anomaly.
        return "", clone_branch, (
            "git clone succeeded but HEAD SHA could not be resolved"
        )

    logger.info(
        "CloneRepo: success",
        task_id=task_id, stand_path=str(target_dir), head_sha=head_sha,
    )
    return head_sha, clone_branch, ""


async def clone_repo(
    request: CloneRepoRequest,
    *,
    work_dir: Path,
) -> CloneRepoOutcome:
    """Run ``git clone`` for one task; return path + HEAD SHA or an error."""
    task_id_err = validate_task_id(request.task_id)
    if task_id_err is not None:
        return CloneRepoOutcome(CloneRepoResponse(), error=task_id_err)
    if request.repos:
        # ADR-046 (M5.1): multi-repo mode — the stand is a container of
        # repositories; the legacy scalar fields are ignored.
        return await _clone_multi(request, work_dir=work_dir)
    if not request.canonical_url:
        return CloneRepoOutcome(CloneRepoResponse(), error="canonical_url is required")
    if not request.branch:
        return CloneRepoOutcome(CloneRepoResponse(), error="branch is required")
    if _is_ssh_url(request.canonical_url):
        return CloneRepoOutcome(
            CloneRepoResponse(),
            error=(
                "ssh URLs are not supported by council-agent — "
                "use the HTTPS clone URL via forge-service GetPushCredential"
            ),
        )

    target_dir = (work_dir / f"task-{request.task_id}").resolve()

    # Defence-in-depth: even with the regex guard above, refuse to act on
    # anything that didn't resolve under work_dir (handles symlink tricks
    # where work_dir itself contains a link pointing outside). Same
    # post-resolve containment check the other handlers apply.
    work_dir_resolved = work_dir.resolve()
    try:
        target_dir.relative_to(work_dir_resolved)
    except ValueError:
        return CloneRepoOutcome(
            CloneRepoResponse(),
            error=(
                f"refusing to clone: target path {target_dir} resolved "
                f"outside work_dir {work_dir_resolved}"
            ),
        )

    single_head, single_base_used, single_err = await _clone_into(
        task_id=request.task_id,
        target_dir=target_dir,
        canonical_url=request.canonical_url,
        branch=request.branch,
        base_branch=request.base_branch,
        git_username=request.git_username,
        git_token=request.git_token,
        depth_req=request.depth,
    )
    if single_err:
        return CloneRepoOutcome(CloneRepoResponse(), error=single_err)
    return CloneRepoOutcome(
        CloneRepoResponse(stand_path=str(target_dir), head_sha=single_head),
    )


# Patterns Council appends to ``.git/info/exclude`` after every clone.
# All are Council-created scratch or universal build noise that must
# never reach the user's commit surface:
#   * ``.claude/`` — per-task settings.json (AI Council convention hooks +
#     project env). Written at clone time; committing it would carry
#     VM-specific hook paths into the user's repo.
#   * ``.attachments/`` — chat-attachment staging dir (copy_attachment.py).
#   * ``__pycache__/`` + ``*.pyc`` — Python build noise the AI runner
#     generates while exercising the project.
# Local-only exclude (``.git/info/exclude``) keeps them out of
# ``git status`` / the workspace diff / commits.  It only affects
# UNtracked paths, so a project that legitimately tracks ``.claude/``
# content is unaffected (tracked files ignore exclude rules).
_COUNCIL_EXCLUDE_PATTERNS = (
    "# --- AI Council workspace-internal (auto-added; never committed) ---",
    ".claude/",
    ".attachments/",
    "__pycache__/",
    "*.pyc",
)
_COUNCIL_EXCLUDE_MARKER = "# --- AI Council workspace-internal"


def write_council_excludes(target_dir: Path) -> None:
    """Append Council-internal ignore patterns to ``.git/info/exclude``.

    Best-effort + idempotent: if the marker line is already present we
    leave the file untouched (re-clone / replay safety).  Any IO error
    is logged but never fails the clone — a missing exclude only means
    cosmetic noise in the file-tree, not a broken task.
    """
    exclude_path = target_dir / ".git" / "info" / "exclude"
    try:
        existing = (
            exclude_path.read_text(encoding="utf-8")
            if exclude_path.exists()
            else ""
        )
        if _COUNCIL_EXCLUDE_MARKER in existing:
            return
        exclude_path.parent.mkdir(parents=True, exist_ok=True)
        block = "\n".join(_COUNCIL_EXCLUDE_PATTERNS)
        prefix = "" if existing.endswith("\n") or not existing else "\n"
        with exclude_path.open("a", encoding="utf-8") as fh:
            fh.write(f"{prefix}{block}\n")
    except OSError as exc:
        logger.warning(
            "could not write .git/info/exclude — "
            "Council-internal dirs may show in file-tree",
            target_dir=str(target_dir), error=str(exc),
        )


def _is_ssh_url(url: str) -> bool:
    """Return True for the two ssh URL shapes git understands.

    * ``ssh://user@host/path`` — explicit scheme.
    * ``user@host:path`` — scp-like shorthand. Approximate via the
      "no scheme + has ``@`` + first ``:`` precedes the first ``/``"
      heuristic so we don't false-positive on URLs like
      ``https://user:tok@host/path`` (which has ``@`` but a real scheme).
    """
    lowered = url.strip().lower()
    if lowered.startswith("ssh://"):
        return True
    if "://" in lowered:
        return False
    if "@" not in url:
        return False
    head = url.split("/", 1)[0]
    return ":" in head


async def _git_head_sha(repo: Path) -> str:
    """Return the repo's current HEAD SHA, or empty string on failure."""
    proc = await asyncio.create_subprocess_exec(
        "git", "-C", str(repo), "rev-parse", "HEAD",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout_bytes, _ = await proc.communicate()
    if proc.returncode != 0:
        return ""
    return stdout_bytes.decode("utf-8", errors="replace").strip()


def _tail(text: str, max_lines: int) -> str:
    """Return at most ``max_lines`` trailing lines of ``text``."""
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text
    return "\n".join(lines[-max_lines:])


_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


async def _clone_multi(
    request: CloneRepoRequest, *, work_dir: Path,
) -> CloneRepoOutcome:
    """Prepare a multi-repo task stand (ADR-046, M5.1).

    ``<work_dir>/task-<id>/`` becomes a CONTAINER directory; every forge
    spec clones into ``<stand>/<name>`` and gets the task branch. Local
    specs are NOT handled here — the workflow dispatches a per-repo
    ``FetchLocalBundle`` for those (the agent cannot reach the Council
    host's working trees). Any repo failing fails the whole prepare
    (mirrors the analysis root's all-or-nothing contract); per-repo
    outcomes ride in ``repo_results`` for diagnostics.
    """
    stand = (work_dir / f"task-{request.task_id}").resolve()
    try:
        stand.relative_to(work_dir.resolve())
    except ValueError:
        return CloneRepoOutcome(
            CloneRepoResponse(),
            error=f"refusing to clone: stand {stand} resolved outside work_dir",
        )
    stand.mkdir(parents=True, exist_ok=True)

    results: list[RepoCloneResult] = []
    errors: list[str] = []
    first_head = ""
    for spec in request.repos:
        name = spec.name or ""
        if not _REPO_NAME_RE.match(name) or name in (".", ".."):
            errors.append(f"{name or '<empty>'}: invalid repository name")
            results.append(RepoCloneResult(
                name=name, error="invalid repository name"))
            continue
        if (spec.kind or "forge") == "local":
            # Dispatched separately via FetchLocalBundle(repo_name=...).
            errors.append(
                f"{name}: local repos are not cloneable by the agent — "
                "the workflow must dispatch FetchLocalBundle for them"
            )
            results.append(RepoCloneResult(
                name=name,
                error="local repo must arrive via FetchLocalBundle",
            ))
            continue
        if _is_ssh_url(spec.canonical_url):
            errors.append(f"{name}: ssh URLs are not supported")
            results.append(RepoCloneResult(
                name=name, error="ssh URLs are not supported"))
            continue
        target = (stand / name).resolve()
        try:
            target.relative_to(stand)
        except ValueError:
            errors.append(f"{name}: resolves outside the stand")
            results.append(RepoCloneResult(
                name=name, error="resolves outside the stand"))
            continue
        head_sha, base_used, err = await _clone_into(
            task_id=request.task_id,
            target_dir=target,
            canonical_url=spec.canonical_url,
            branch=spec.branch or request.branch,
            base_branch=spec.base_branch,
            git_username=spec.git_username,
            git_token=spec.git_token,
            depth_req=spec.depth,
        )
        results.append(RepoCloneResult(
            name=name, head_sha=head_sha,
            base_branch_used=base_used, error=err,
        ))
        if err:
            errors.append(f"{name}: {err}")
        elif not first_head:
            first_head = head_sha

    response = CloneRepoResponse(
        stand_path=str(stand),
        head_sha=first_head,
        repo_results=results,
    )
    if errors:
        return CloneRepoOutcome(response, error="; ".join(errors))
    # M5.3: Council-composed project intro at the stand root — the
    # worker's cwd auto-loads it (CLAUDE.md / AGENTS.md / GEMINI.md).
    write_intro_files(stand, request.intro_markdown)
    logger.info(
        "CloneRepo: multi-repo stand prepared",
        task_id=request.task_id, stand_path=str(stand), repos=len(results),
    )
    return CloneRepoOutcome(response)
