"""``Push`` op handler (T8.3.2, ADR-024 §4 Gitpod pattern).

Pushes the task branch to a forge remote using a JIT-minted credential.

Flow per invocation:

  1. Validate inputs (task_id whitelist + path-traversal containment,
     non-empty remote / branch / provider / provider_repo_id, task
     directory exists).
  2. Read the local HEAD SHA — that's what we're attempting to publish.
     Fail loud if the working clone has no HEAD (corrupted or never
     committed-to repo).
  3. Mint a short-lived push credential via the agent-initiated
     ``RequestPushCredential`` op (T8.3.0/T8.3.1).  The
     ``fetch_push_credential`` helper handles the wire format; we just
     pass it the active dispatcher and the forge identity.
  4. Resolve the remote's RAW configured URL(s) and pin them to
     themselves, so an ambient ``insteadOf`` / ``pushInsteadOf``
     rewrite cannot re-route an ADR-025 HTTPS push to SSH.  Naming a
     remote instead of a URL does NOT avoid the rewrite — git resolves
     the name to a URL and rewrites that.
  5. Run ``git -c credential.helper='!f(){...};f' push <remote>
     <branch>`` with the username/token in the subprocess env (NOT
     argv).  Same pattern as CloneRepo: token never lands on argv,
     never lands in ``.git/config``, never lands on disk.  When the
     subprocess exits the env vars vanish with it — no explicit
     cache-drop step is needed.
  6. On success, return ``PushResponse{pushed_sha, remote_ref}``.
     ``remote_ref`` is the canonical ``refs/heads/<branch>`` form so
     the UI can render ``Pushed to refs/heads/feat-foo`` without
     re-deriving it.

Errors surfaced via ``PushOutcome.error``:

  * Validation — empty/whitespace task_id, disallowed task_id chars,
    missing task directory, empty remote/branch/provider/provider_repo_id.
  * No active stream — agent is between reconnects (no ControlChannel,
    so RequestPushCredential can't ride).  Operator/UI retries once the
    stream re-establishes.
  * Council-side credential mint failure (forge unreachable, user not
    connected to the forge, repo not in installation scope) — surfaced as
    AgentRpcError, message preserved verbatim.
  * git push failure — non-zero exit (rejected push, non-fast-forward,
    network blip, protected-branch backstop fired forge-side).  Stderr
    captured into the error string for UI surface, and logged here so
    the reason survives even when an upper hop swallows it.
  * git push failure that is PERMANENT — an SSH host-key / publickey
    error, which can only mean something re-routed the HTTPS push to
    SSH.  Marked ``(non-retryable — SSH host-key/auth failure)`` and
    carries the remedy, so Council answers 409 rather than a 503 the
    operator reads as "press retry".

Protected-branch policy is NOT enforced at this layer — see PushRequest
file-level doc.  This handler trusts Council's pre-check (T8.3.4 +
T8.3.3) and just runs the push; forge-side pre-receive is the final
backstop.
"""
from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass
from pathlib import Path

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    PushRequest,
    PushResponse,
)

# Import the dispatcher type lazily for typing only — avoids tightening
# the runtime import surface (the dispatcher is constructed by the
# StreamClient and handed in as ``agent_rpc_dispatcher`` per call).
from council_agent.agent_rpc_dispatcher import (
    AgentRpcDispatcher,
    AgentRpcError,
    AgentRpcTimeoutError,
)
from council_agent.fetch_push_credential import (
    NoActiveStreamError,
    fetch_push_credential,
)
from council_agent.git_http import (
    INSTEADOF_REMEDY_HINT,
    credential_helper_args,
    identity_url_rewrite_args,
    is_permanent_remote_error,
    resilient_git_http_args,
)
from council_agent.task_id_validation import validate_task_id

logger = structlog.get_logger(__name__)

# Repository-name gate for the multi-repo subdir mode (mirrors CloneRepo's).
_PUSH_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


# Hard cap for git subprocess output. Real ``git push`` output is
# small (~few KiB on success or rejection); the cap protects against
# pathological remote-side hooks that flood stderr.
_MAX_OUTPUT_BYTES = 64 * 1024


@dataclass
class PushOutcome:
    """Internal handler return type — dispatcher wraps into RpcResponse."""

    response: PushResponse
    error: str = ""


def _make_outcome(error: str) -> PushOutcome:
    """Failure outcome with empty response payload + the given error."""
    return PushOutcome(PushResponse(), error=error)


async def push(
    request: PushRequest,
    *,
    work_dir: Path,
    agent_rpc_dispatcher: AgentRpcDispatcher | None,
) -> PushOutcome:
    """Push the task branch to a forge remote with a JIT-minted credential."""
    target_dir, validation_error = _validate_and_resolve_target(request, work_dir)
    if target_dir is None:
        return _make_outcome(validation_error)

    pushed_sha = await _git_head_sha(target_dir)
    if not pushed_sha:
        return _make_outcome(
            f"git rev-parse HEAD failed in {target_dir} — repo missing HEAD?"
        )

    # JIT credential mint via agent-initiated RPC.  Surfaces failures
    # verbatim so the UI can render the Council-side reason.
    logger.info(
        "Push: minting credential",
        task_id=request.task_id,
        provider=request.provider,
        provider_repo_id=request.provider_repo_id,
    )
    try:
        creds = await fetch_push_credential(
            dispatcher=agent_rpc_dispatcher,
            provider=request.provider,
            provider_repo_id=request.provider_repo_id, task_id=request.task_id,
        )
    except NoActiveStreamError as exc:
        return _make_outcome(f"no active ControlChannel session: {exc}")
    except AgentRpcError as exc:
        return _make_outcome(f"credential mint failed: {exc}")
    except AgentRpcTimeoutError as exc:
        return _make_outcome(f"credential mint timed out: {exc}")
    logger.info(
        "Push: credential minted",
        task_id=request.task_id,
        provider=request.provider,
        username_prefix=creds.username[:6] if creds.username else "(empty)",
        token_len=len(creds.token) if creds.token else 0,
    )

    # Build env for the credential helper. Copy parent env so PATH
    # etc. propagate; add auth vars only into the child's address
    # space.  When the subprocess exits the values are gone with it.
    # ``GIT_TERMINAL_PROMPT=0`` defends against ``git`` falling back
    # to an interactive terminal prompt if for any reason our
    # credential helper does not satisfy the request — without it,
    # git on a service-user with no TTY hangs indefinitely waiting
    # for stdin instead of failing fast with a readable error.
    env = os.environ.copy()
    env["AI_COUNCIL_GIT_USERNAME"] = creds.username
    env["AI_COUNCIL_GIT_TOKEN"] = creds.token
    env["GIT_TERMINAL_PROMPT"] = "0"

    # ``credential.helper=`` (empty) BEFORE our shell helper resets the
    # helper chain, so git does NOT try the system credential.helper
    # configs (osxkeychain, libsecret, store, …) first. Without the
    # reset, those helpers can prompt or hang on inaccessible
    # backends (gnome-keyring missing inside a service user, etc.)
    # before our helper ever runs.
    # Naming a REMOTE is not immunity from an ambient ``insteadOf``: git
    # resolves ``remote.<name>.url`` first and rewrites the RESULT, so
    # ``git push origin`` lands on SSH exactly like a bare HTTPS URL would.
    # That assumption is what left this handler unprotected while clone was
    # immune, and on 2026-08-21 it cost three pushes and a 503 that said
    # nothing. Resolve the URLs the push will actually use and pin them.
    remote_urls = await _resolve_remote_urls(target_dir, request.remote)
    if not remote_urls:
        logger.warning(
            "Push: could not resolve the remote's URL — pushing without an "
            "insteadOf pin",
            task_id=request.task_id,
            remote=request.remote,
        )

    args: list[str] = [
        "git",
        # Harden the push against an HTTP/2 reverse proxy resetting large
        # transfers (same forge issue as clone) — postBuffer matters
        # most on the push/request side.
        *resilient_git_http_args(),
        *identity_url_rewrite_args(*remote_urls),
        *credential_helper_args(creds.username, creds.token),
        "push",
        # By NAME, not by URL: pushing to a URL leaves
        # ``refs/remotes/<remote>/<branch>`` untouched, and the workspace's
        # "unpushed commits" count reads exactly that ref (``@{upstream}..HEAD``
        # in ``handlers/get_diff.py``) — the operator would push and still be
        # told they have unpushed work.
        request.remote,
        request.branch,
    ]

    logger.info(
        "Push: spawning git push",
        task_id=request.task_id,
        remote=request.remote,
        branch=request.branch,
        provider=request.provider,
        pushed_sha=pushed_sha[:12],
    )

    proc = await asyncio.create_subprocess_exec(
        *args,
        cwd=str(target_dir),
        env=env,
        # ``stdin=DEVNULL`` so any git step that tries to read from
        # stdin (e.g. an unforeseen credential prompt fallback) gets
        # immediate EOF and fails fast instead of hanging until the
        # outer 60s gateway deadline fires.
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    # Outer timeout — upper bound much shorter than the gateway's 60s
    # deadline so we surface a Council-side error rather than the UI
    # seeing an opaque 504. 30s is generous for a normal push to
    # GitLab/GitHub; anything longer is almost certainly hanging on a
    # credential / network condition we can't recover from in-band.
    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(
            proc.communicate(), timeout=30.0,
        )
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return _make_outcome(
            "git push timed out after 30s — most likely the credential "
            "helper did not satisfy git's request and git was attempting "
            "to prompt for input (no terminal in service-user context). "
            "Verify GIT_TERMINAL_PROMPT=0 is set and the inline helper "
            "is wired correctly."
        )
    stdout_text = _decode_capped(stdout_bytes)
    stderr_text = _decode_capped(stderr_bytes)

    if proc.returncode != 0:
        # ``git push`` writes its diagnostics to stderr (rejection
        # reason, "remote: ..." hook output).  Combine with stdout in
        # case the remote echoed banner text there.
        combined = "\n".join(s for s in (stdout_text, stderr_text) if s).strip()
        excerpt = combined or "<no output>"
        # Log it HERE. Until 2026-08-21 the only place a failed push left its
        # reason was the audit_log payload: the agent returned the string, the
        # rag-service servicer re-raised it without logging, and the operator
        # got a bare 503. Whoever reads `journalctl -u council-agent` next
        # should find the sentence, not its absence.
        logger.error(
            "Push: git push failed",
            task_id=request.task_id,
            remote=request.remote,
            branch=request.branch,
            exit_code=proc.returncode,
            output_excerpt=excerpt[:2000],
        )
        if is_permanent_remote_error(combined):
            # An SSH host-key / publickey failure. Retrying cannot fix it, and
            # the reason is never the network: something re-routed an ADR-025
            # HTTPS push to SSH. Say so, name the remedy, and mark it
            # non-retryable so Council answers 409 instead of a 503 that reads
            # as "try again".
            return _make_outcome(
                f"git push failed (exit {proc.returncode}) (non-retryable — "
                f"SSH host-key/auth failure): {excerpt}. {INSTEADOF_REMEDY_HINT}"
            )
        return _make_outcome(
            f"git push failed (exit {proc.returncode}): {excerpt}"
        )

    remote_ref = f"refs/heads/{request.branch}"
    # The push landed on the forge; now make the LOCAL repository know it.
    # Best-effort by contract — see the helper for why a failure here must
    # never be reported as a failed push.
    tracking_error = await _record_remote_tracking_ref(
        target_dir, request.remote, request.branch, pushed_sha,
    )
    if tracking_error:
        logger.warning(
            "Push: landed, but the remote-tracking ref could not be recorded "
            "— the unpushed count will keep counting these commits until the "
            "next fetch",
            task_id=request.task_id,
            remote=request.remote,
            branch=request.branch,
            reason=tracking_error,
        )
    logger.info(
        "Push: success",
        task_id=request.task_id,
        remote=request.remote,
        branch=request.branch,
        pushed_sha=pushed_sha[:12],
    )
    return PushOutcome(
        PushResponse(pushed_sha=pushed_sha, remote_ref=remote_ref),
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _validate_and_resolve_target(
    request: PushRequest, work_dir: Path,
) -> tuple[Path | None, str]:
    """Check the request and resolve the stand, or return ``(None, reason)``.

    Extracted from ``push`` so the handler reads as the five steps its docstring
    describes. Every branch here is a REFUSAL before anything runs, which is a
    different kind of code from the flow below it — and keeping the two mixed is
    what pushed the handler past its complexity budget.
    """
    task_id_err = validate_task_id(request.task_id)
    if task_id_err is not None:
        return None, task_id_err
    for value, message in (
        (request.remote, "remote is required"),
        (request.branch, "branch is required"),
        (request.provider, "provider is required (the forge the repository lives on)"),
        (request.provider_repo_id, "provider_repo_id is required"),
    ):
        if not value:
            return None, message

    target_dir = (work_dir / f"task-{request.task_id}").resolve()
    if request.repo_name:
        # ADR-046 (M5.4): multi-repo stand — push runs inside the named
        # repository subdirectory.
        if not _PUSH_REPO_NAME_RE.match(request.repo_name):
            return None, f"invalid repo_name: {request.repo_name!r}"
        target_dir = (target_dir / request.repo_name).resolve()

    work_dir_resolved = work_dir.resolve()
    try:
        target_dir.relative_to(work_dir_resolved)
    except ValueError:
        return None, (
            f"refusing to push: target path {target_dir} resolved "
            f"outside work_dir {work_dir_resolved}"
        )
    if not target_dir.exists():
        return None, f"task directory does not exist: {target_dir}"
    if not (target_dir / ".git").exists():
        return None, f"push target is not a git repo: {target_dir}"
    return target_dir, ""


async def _resolve_remote_urls(repo: Path, remote: str) -> list[str]:
    """Return the RAW configured URLs ``git push <remote>`` will resolve.

    Both keys, in the order git consults them: ``remote.<name>.pushurl`` wins
    over ``remote.<name>.url`` when set, and an operator can legitimately have
    either — pinning both costs two ``-c`` flags and removes the question.

    ``git config --get``, deliberately, and NOT ``git remote get-url``: the
    latter reports the URL git has ALREADY rewritten through the ``insteadOf``
    table, i.e. the ``git@host:…`` SSH form on exactly the machine this defence
    exists for. Pinning that would pin the breakage in place.

    Falls back to ``remote`` itself when it is not a configured remote but does
    look like a URL (callers may pass one). Returns ``[]`` when nothing can be
    resolved — the caller pushes unpinned rather than failing, because a
    missing pin is a lost defence, not a broken push.
    """
    urls: list[str] = []
    for key in (f"remote.{remote}.pushurl", f"remote.{remote}.url"):
        value = await _git_config_get(repo, key)
        if value and value not in urls:
            urls.append(value)
    if not urls and ("://" in remote or "@" in remote):
        urls.append(remote)
    return urls


async def _git_config_get(repo: Path, key: str) -> str:
    """Read one git config value from *repo*, or "" when unset/unreadable."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "git", "-C", str(repo), "config", "--get", key,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:  # pragma: no cover — git missing is caught upstream
        return ""
    stdout_bytes, _ = await proc.communicate()
    if proc.returncode != 0:
        return ""
    return stdout_bytes.decode("utf-8", errors="replace").strip()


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


async def _record_remote_tracking_ref(
    repo: Path, remote: str, branch: str, sha: str,
) -> str:
    """Point ``refs/remotes/<remote>/<branch>`` at what was just pushed.

    git updates a remote-tracking ref on push only for refs the remote's FETCH
    refspec maps. ``clone_repo`` clones ``--single-branch``, so that refspec is
    narrowed to the base branch:

        +refs/heads/master:refs/remotes/origin/master

    A task branch is not covered by it, so pushing one leaves the local
    repository holding no record that the push ever happened — permanently,
    however many times the operator pushes. Everything downstream reads that
    ref: ``resolve_unpushed`` finds none and falls to ``branch_absent``, the
    panel keeps saying "branch not on the remote yet", the unpushed count never
    returns to zero, and every commit in the timeline stays ``pushed: false``.

    Measured 2026-08-26 on a two-repo stand: the push succeeded, GitLab had the
    branch, and ``git for-each-ref refs/remotes`` listed only ``origin/master``
    and ``origin/HEAD``. The older ``@{upstream}`` count hid this behind a flat
    ``-1``; it did not avoid it.

    Writing the ref here is exactly what git would have done had the refspec
    covered it — completing the operation, not compensating for it.

    BEST-EFFORT BY CONTRACT. The push has already landed on the forge, so a
    failure to record it locally may NEVER turn a successful push into a
    reported failure: the operator cannot un-push, and telling them it failed
    invites a retry of something that already succeeded. The count stays stale
    until the next fetch instead, and the caller logs that.

    Returns "" on success, or a short reason on failure.
    """
    if not remote or not branch or not sha:
        return "remote, branch and sha are all required"
    ref = f"refs/remotes/{remote}/{branch}"
    try:
        proc = await asyncio.create_subprocess_exec(
            "git", "-C", str(repo), "update-ref", ref, sha,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:  # pragma: no cover — git missing is caught upstream
        return f"could not run git update-ref: {exc}"
    _, stderr_bytes = await proc.communicate()
    if proc.returncode != 0:
        detail = stderr_bytes.decode("utf-8", errors="replace").strip()
        return f"git update-ref exited {proc.returncode}: {detail or '<no output>'}"
    return ""


def _decode_capped(raw: bytes) -> str:
    """Decode UTF-8 with replace and cap to ``_MAX_OUTPUT_BYTES`` chars."""
    text = raw.decode("utf-8", errors="replace")
    if len(text) > _MAX_OUTPUT_BYTES:
        text = text[:_MAX_OUTPUT_BYTES] + "\n[truncated]"
    return text


__all__ = ["PushOutcome", "push"]
