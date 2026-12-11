"""Claude CLI subprocess management and stream-json parsing.

Spawns `claude -p` as a subprocess, reads stream-json lines from stdout,
and yields parsed protocol messages for relay to the WebSocket client.
"""

from __future__ import annotations

import asyncio
import contextlib
import http.client
import json
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import structlog

if TYPE_CHECKING:
    from structlog.stdlib import BoundLogger

    from claude_bridge.can_use_tool_dispatch import PermissionDecider, PlanReviewer
    from claude_bridge.permission_router import PermissionRouter
    from claude_bridge.question_router import QuestionRouter


from claude_bridge.can_use_tool_dispatch import build_can_use_tool_handler
from claude_bridge.chat_policy import ChatPolicy
from claude_bridge.chat_settings_isolation import write_isolated_chat_settings
from claude_bridge.config import BridgeSettings
from claude_bridge.control_protocol import ControlProtocolSession
from claude_bridge.oauth_health import credentials_unrecoverable_reason, static_credential
from claude_bridge.protocol import (
    CommandLifecycleResponse,
    ErrorResponse,
    NarrationResponse,
    QuestionOutcomeResponse,
    QuestionRaisedResponse,
    RateLimitStatusResponse,
    ServerMessage,
    SessionStartedResponse,
    TextDeltaResponse,
    ToolResultImage,
    ToolResultResponse,
    ToolStartResponse,
    TurnCompleteResponse,
    WarningResponse,
)
from claude_bridge.runner_protocol import CancelOutcome, terminate_process
from claude_bridge.token_extractors import extract_claude_usage

# A cancel escalation signals the process, so it must reap the SUBTREE: the CLI
# spawns tool children, and killing only the pid re-parents them onto whatever
# PID 1 happens to be (in a container, one of our own services).
_CANCEL_SIGTERM_GRACE_SECONDS = 5.0

# How often to look at the turn's own state while waiting for a cancel to land.
# Short enough that a person does not notice it, long enough not to spin.
_CANCEL_POLL_INTERVAL_SECONDS = 0.02

# The Council MCP server's name, duplicated rather than imported.
#
# This module is runner CORE: it ships to a developer VM inside a three-wheel
# bundle (proto + claude_bridge + council_agent) that deliberately does NOT
# carry ``ai_council_shared`` — see the dependency comment in
# ``services/claude-bridge/pyproject.toml``. Importing that package here for a
# single string breaks every VM install at import time, and nothing in the
# monorepo notices because the package is installed here.
#
# ``test_runner_core_import_closure.py`` fails if this module (or anything it
# imports) reaches for ``ai_council_shared`` again, and
# ``test_council_mcp_server_name_matches_shared`` fails if the two constants
# ever drift apart.
_COUNCIL_MCP_SERVER_NAME = "ai-council"

logger = structlog.get_logger(__name__)

# Token-refresh probe (workspace 401-after-idle fix). A bare "ok" can be
# short-circuited by Claude Code into a canned greeting with NO API call,
# which never triggers the lazy OAuth refresh — so use an explicit
# completion instruction that forces a real round-trip (verified on the
# VM: a trivial prompt refreshes only intermittently, a real one reliably
# kicks the 401-then-refresh path).
_TOKEN_REFRESH_PROMPT = "Reply with the single word: ready"

#: The model a runner uses when its caller names none. The AI chat ALWAYS names one
#: (the project's choice, resolved by ``chat_models``); the workspace names one per
#: task (``RunPromptRequest.model``). This constant exists for the remaining
#: runner-core paths that have no model of their own — never because a value was
#: configured somewhere: ``AI_COUNCIL_BRIDGE_CLAUDE_MODEL`` no longer exists.
DEFAULT_CLAUDE_MODEL = "sonnet"
# 1-second polls after each probe to catch an async refresh write before
# spending another probe.
_PROBE_SETTLE_TICKS = 5

# Serialises the interactive chat-link re-auth flow per credentials file so a
# mentor turn and a worker turn that both hit dead creds don't spawn two
# competing ``claude auth login`` processes. Keyed by creds path; created lazily
# on the running loop. Re-auth is rare, so the map never grows meaningfully.
_REAUTH_LOCKS: dict[str, asyncio.Lock] = {}


def _reauth_lock_for(path: str) -> asyncio.Lock:
    lock = _REAUTH_LOCKS.get(path)
    if lock is None:
        lock = asyncio.Lock()
        _REAUTH_LOCKS[path] = lock
    return lock


def _extract_authorize_url(text: str) -> str:
    """Pull the OAuth sign-in URL out of a ``claude auth login`` stdout line.

    The CLI prints ``If the browser didn't open, visit: https://…/oauth/authorize?…``.
    Returns the first ``https://`` token that looks like an OAuth URL, else "".
    """
    idx = text.find("https://")
    if idx == -1:
        return ""
    url = text[idx:].strip().split()[0]
    return url if "oauth" in url else ""


def _parse_reauth_code(answer: str) -> str:
    """Extract the pasted sign-in code from the UI answer.

    Wire form: ``{"code": "..."}``. Tolerates a bare string (the raw code).
    Unwrapping only — see :func:`_validate_reauth_code` for the judgement.
    """
    try:
        parsed = json.loads(answer)
    except (json.JSONDecodeError, TypeError):
        return answer.strip()
    if isinstance(parsed, dict):
        code = parsed.get("code")
        return code.strip() if isinstance(code, str) else ""
    if isinstance(parsed, str):
        return parsed.strip()
    return ""


# What the human is supposed to copy back: ``<code>#<state>``, where ``state``
# is the one WE put in the authorize URL. Anything else is a paste mistake we
# can name precisely instead of spending a minute failing an exchange with it.
_REAUTH_CODE_HINT = (
    "Open the sign-in link, approve, then copy the SHORT code the page shows "
    "afterwards (it looks like abc123#def456) — not the address of the page."
)


class ReauthCodeRejected(Exception):  # noqa: N818 — a verdict, not a failure
    """The pasted value cannot be a sign-in code. Carries the reason to show.

    Raised BEFORE anything is written to the login process, so a rejection
    costs nothing: the CLI is still parked on stdin and the same card can ask
    again.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _authorize_url_state(authorize_url: str) -> str:
    """The ``state`` parameter of OUR authorize URL ("" when absent)."""
    try:
        query = urllib.parse.urlparse(authorize_url).query
    except ValueError:
        return ""
    values = urllib.parse.parse_qs(query).get("state", [])
    return values[0] if values else ""


def _validate_reauth_code(raw: str, *, authorize_url: str) -> str:
    """Normalise the pasted value into a code, or say precisely what it is not.

    Being generous where generosity is safe: a pasted *callback* URL genuinely
    carries the code, so we lift it out rather than scolding the user. The
    *authorize* URL does not (its ``code=true`` is a flag, not a code) — that is
    the paste people actually make, because it is the link the card itself
    offers, and accepting it burnt ``claude_reauth_exchange_timeout_seconds``
    on an exchange that could never succeed.

    Raises:
        ReauthCodeRejected: the value is recognisably not a sign-in code.
    """
    value = raw.strip().strip("\"'`").strip()
    if not value:
        raise ReauthCodeRejected("reauth_no_code", "No sign-in code was provided.")

    if value.lower().startswith(("http://", "https://")):
        parsed = urllib.parse.urlparse(value)
        params = urllib.parse.parse_qs(parsed.query)
        candidates = [c for c in params.get("code", []) if c and c != "true"]
        if not candidates:
            raise ReauthCodeRejected(
                "reauth_looks_like_link",
                f"That is the sign-in link, not the code. {_REAUTH_CODE_HINT}",
            )
        # A callback URL: the code is real, and the state rides alongside it.
        value = candidates[0]
        state = next((s for s in params.get("state", []) if s), "")
        if state:
            value = f"{value}#{state}"

    if any(ch.isspace() for ch in value):
        raise ReauthCodeRejected(
            "reauth_malformed_code",
            f"That does not look like a sign-in code. {_REAUTH_CODE_HINT}",
        )

    expected_state = _authorize_url_state(authorize_url)
    if expected_state and "#" in value:
        pasted_state = value.rsplit("#", 1)[1]
        if pasted_state != expected_state:
            raise ReauthCodeRejected(
                "reauth_wrong_state",
                "That code belongs to a different sign-in attempt. Use the "
                "link from THIS card, then paste the code it gives you.",
            )
    return value


# --------------------------------------------------------------------------- #
# IPv4-pinned HTTPS for the direct OAuth refresh.                             #
#                                                                             #
# ``platform.claude.com`` advertises BOTH an A and an AAAA record, but the    #
# VM commonly has no IPv6 route — stdlib ``urllib`` then tries the v6 address #
# and raises ``ENETUNREACH`` instead of falling back to v4 (curl's           #
# happy-eyeballs masks this).  We pin the OAuth-endpoint connection to IPv4   #
# at the *connection* level rather than monkeypatching the process-global    #
# ``socket.getaddrinfo``: the old global patch was not thread-safe and, when  #
# two refreshes overlapped, the nested save/restore leaked the IPv4 override  #
# permanently — pinning the WHOLE bridge process to IPv4 and breaking DNS for #
# every other in-process resolver (geo-check, gRPC, sibling sessions) until   #
# restart.  This stays stdlib-only so it works in the minimal council-agent   #
# venv (no httpx).                                                            #
# --------------------------------------------------------------------------- #


def _ipv4_create_connection(
    address: tuple[str, int],
    timeout: object = None,
    source_address: tuple[str, int] | None = None,
) -> socket.socket:
    """``socket.create_connection`` resolving only IPv4 (A) records.

    A drop-in for ``http.client.HTTPConnection._create_connection`` that
    pins ``AF_INET`` for a single connection instance.  Touches no global
    state, so concurrent OAuth refreshes can never leak the override.
    """
    host, port = address
    last_err: OSError | None = None
    for family, socktype, proto, _canon, sockaddr in socket.getaddrinfo(
        host, port, socket.AF_INET, socket.SOCK_STREAM,
    ):
        sock: socket.socket | None = None
        try:
            sock = socket.socket(family, socktype, proto)
            if isinstance(timeout, (int, float)):
                sock.settimeout(float(timeout))
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
        except OSError as exc:
            last_err = exc
            if sock is not None:
                sock.close()
            continue
        return sock
    if last_err is not None:
        raise last_err
    msg = f"no IPv4 address for {host!r}"
    raise OSError(msg)


class _IPv4HTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection pinned to IPv4 via :func:`_ipv4_create_connection`."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self._create_connection = _ipv4_create_connection


class _IPv4HTTPSHandler(urllib.request.HTTPSHandler):
    """``urllib`` HTTPS handler that dials through ``_IPv4HTTPSConnection``.

    ``context``/``check_hostname`` are left at the connection class's secure
    defaults (cert verification on), identical to a plain ``urlopen``.
    """

    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(_IPv4HTTPSConnection, req)


# One reusable opener — handlers hold no per-request state, so it is safe to
# share across threads (each ``open`` builds its own connection).
_IPV4_OPENER = urllib.request.build_opener(_IPv4HTTPSHandler())


def _ipv4_urlopen(
    req: urllib.request.Request, *, timeout: float,
) -> http.client.HTTPResponse:
    """Drop-in ``urllib.request.urlopen`` that forces IPv4 at the connection
    level (see the module note above)."""
    return _IPV4_OPENER.open(req, timeout=timeout)


# Narrow Bash allow rules for workspace tasks. Auto mode drops blanket
# rules (``Bash(*)``, ``Bash(python*)``, package-manager run shells) on
# entry but carries narrow rules over (per Claude Code docs at
# https://code.claude.com/docs/en/permission-modes#auto-mode), so these
# are pre-approved without a permission prompt while still leaving the
# auto-mode classifier to vet anything not on the list.  In bypass mode
# (Haiku tasks) the allow-list is a harmless no-op — bypassPermissions
# disables all permission checks anyway.
#
# Why ``Bash(git:*)`` IS on the allow-list: the workspace flow expects
# the model to read history, inspect diffs, and resolve refs while it
# works (e.g. "study the PROJ-9897 branch") — blocking ALL git made the
# model loop through 10+ denied variants on the simplest history task.
# The two operations that genuinely conflict with the UI flow — commit
# and push — stay denied via ``_DEV_MODE_DENY_TOOLS`` below, so the
# commit-station and push-policy gates remain the only path to mutate
# remote state.  Other potentially-destructive subcommands (checkout,
# reset --hard, rebase, …) are screened by auto-mode's classifier;
# Haiku tasks accept the wider blast radius by design (clones are
# throwaway).
# ``mcp__ai-council__*`` + ``ToolSearch`` are FIRST on the worker's allow-list:
# the project's "Actively use AI Council MCP tools" convention makes the knowledge
# graph (brief_me_on / find_usages / check_conventions_before_editing / explore_entity
# / list_knowledge …) the PRIMARY interface for understanding the codebase — not
# Read/Grep/git. The MCP server connects via ``--mcp-config`` regardless, but without
# pre-approval here the worker's MCP calls hit the classifier round-trip (auto mode)
# or a permission prompt that dies on stdin — so the worker silently falls back to
# Read/Grep and never consults the graph (observed: 0 mcp__ai-council__ calls on a
# task that should have started with brief_me_on). Pre-approving them makes the
# convention enforceable and the tools a no-friction default.
_DEV_MODE_NARROW_ALLOW_TOOLS: tuple[str, ...] = (
    "mcp__ai-council__*",
    "ToolSearch",
    "Bash(git:*)",
    "Bash(uv:*)",
    "Bash(pytest:*)",
    "Bash(pnpm:*)",
    "Bash(npm:*)",
    "Bash(pnpx:*)",
    "Bash(npx:*)",
)


# Hard-deny rules — applied in every dev_mode permission posture.
# Scoped to the two git ops the UI owns end-to-end:
#   * ``git commit`` — commit-station UI handles staging + message;
#     a direct model commit would race the agent's commit handler and
#     bypass the per-file selection / convention gate the UI enforces.
#   * ``git push``  — push-policy modal handles the "commits ahead" gate
#     and force-push warning; auto mode's default-allow for "push to
#     starting branch" would otherwise leak through.
#
# Prefix-match limitation: ``Bash(git commit:*)`` does NOT catch
# ``git -c user.name=foo commit`` (configuration flags between the
# binary and the subcommand defeat the prefix match).  Closing that
# requires a PreToolUse hook with real argv parsing; treated as
# accepted residual risk until we see it exploited in practice.
# Tools whose CONTRACT is "you will be told later".
#
# Neither surface can honour that promise: a workspace turn ends when the worker
# stops, and a chat turn is a ONE-SHOT process torn down at end-of-turn. Nothing
# re-invokes either, so these report success and then never fire.
#
# Declared ONCE and spliced into BOTH branches of ``build_claude_command``,
# because the previous shape — a list only the dev-mode branch carried — is how
# this class kept coming back. The door was shut for the workspace and left open
# for the chat three separate times (this deny-list, the background-wait
# PreToolUse hook, and the "this turn ends when you stop" prompt paragraph), and
# each time the model found the next capability that looked like it worked.
#
# ``test_turn_lifetime_tools_are_shut_on_both_surfaces`` EXECUTES
# ``build_claude_command`` for both surfaces and fails if they diverge, so a tool
# added here cannot end up shut for one surface only.
#
# NOT in here: ``Agent``. A subagent's results arrive INSIDE the turn that
# spawned it, so only its BACKGROUND form makes the "later" promise — and that
# is a parameter, not a tool name, so a name-based deny-list cannot express it.
TURN_ENDS_WHEN_YOU_STOP = (
    " This turn ends the moment you stop, and nothing re-invokes you: there is"
    " no scheduled wake-up here, and finishing a background job does not bring"
    " you back. If you stop intending to resume later, the work simply ends"
    " there — looking finished. Wait in the FOREGROUND instead."
)
"""The one fact both surfaces must state, in the words they share.

A workspace turn ends when the worker stops; a chat turn is a one-shot process
torn down at end-of-turn. Neither is re-invoked, so a tool whose contract is
"you will be told later" cannot deliver on either — and the 2026-08-27 chat
incident is the fourth instance of that fact being closed for the workspace and
left open for the chat.

Shared as a CONSTANT rather than repeated prose so `test_turn_lifetime_parity`
can assert both surfaces carry it. What that gate does NOT require is the two
prompts being equal: the workspace's paragraph is welded to `workspace-env up`,
a shim that only exists inside a task container, and demanding the chat carry it
would be a false requirement. The clause travels; the surrounding words do not.

It is a COMPANION to the mechanisms, never a substitute. The project has measured
what a rule delivered as text is worth on its own — three sessions broke one
within hours of being handed it — which is exactly why `_TURN_LIFETIME_UNSAFE_TOOLS`
and the background-work Stop gate exist beside it.
"""

_TURN_LIFETIME_UNSAFE_TOOLS: tuple[str, ...] = (
    "ScheduleWakeup",
    "Monitor",
)

_DEV_MODE_DENY_TOOLS: tuple[str, ...] = (
    "Bash(git commit:*)",
    "Bash(git push:*)",
    # A workspace turn ENDS when the worker stops. Nothing re-invokes it: there is
    # no interactive loop here to deliver a scheduled wake-up, so `ScheduleWakeup`
    # would report success and then never fire.
    #
    # That is worse than not having it. Observed 2026-08-01 (task 6422e11a): the
    # worker finished the code, found the compose stack still cold-building,
    # correctly judged it a wait rather than a blocker — and then waited the way
    # its own harness taught it, with `ScheduleWakeup 270` plus a background
    # health-waiter. The turn ended. The stack came up three minutes later. Nobody
    # came back, the mandatory browser check never happened, and the UI showed the
    # task as idle — indistinguishable from finished.
    #
    # Denying it forces the sanctioned path, which does work: `workspace-env wait`
    # blocks in the FOREGROUND, so the wait is inside the turn and visible in the
    # stream as a running step.
    "ScheduleWakeup",
    # Same defect, same reason: `Monitor` exists to stream events as notifications
    # arriving AFTER the current turn. There is nothing here to deliver them.
    #
    # Denied together with ScheduleWakeup because the 2026-08-10 recurrence
    # (task 55ece313) proved the failure is a CLASS, not a tool: shutting one door
    # left the worker to find the next thing that looked like it worked. Every
    # capability whose contract is "you will be told later" must be shut, or the
    # worker keeps making the same correct decision through a different API.
    #
    # NOT denied, deliberately: TaskCreate / TaskUpdate. Those are the worker's
    # todo list — it used them in this very run ("Updated task #6 description,
    # status") — and they promise nothing about the future.
    *_TURN_LIFETIME_UNSAFE_TOOLS,
)

# Read-only chat only: load NO settings files (``--setting-sources`` with an empty
# value), so ambient ``permissions.allow`` Bash rules cannot pre-approve a tool
# before ``canUseTool`` runs and thereby bypass the analyst/operator gate. The
# workspace (dev_mode) path is unaffected — it gates via bypassPermissions + a
# PreToolUse hook, where allow rules are moot. See the chat allow-list block.
_CHAT_SETTINGS_ISOLATION: tuple[str, ...] = ("--setting-sources", "")

# One-shot generation: load ONLY the user settings source. The stand is a
# clone of the analyzed repo, so its project ``.claude/settings.json``
# carries that project's ``UserPromptSubmit`` hooks (doc-reminder /
# project-conventions); left loaded, they fire on the one-shot prompt and
# inject «store knowledge via store_knowledge» text + a large
# persisted-output attachment into a tools-off run, and the model answers
# the hook instead of writing the draft (incident 2026-08-07). Unlike the
# chat path we cannot drop ALL sources: on the VM the user-level
# ``~/.claude/settings.json`` env block is the sole carrier of the gateway
# config (ANTHROPIC_BASE_URL / ANTHROPIC_AUTH_TOKEN) — the agent service
# env carries no ANTHROPIC_* vars — so the value is ``user``, not ``""``.
_ONESHOT_SETTINGS_SOURCES: tuple[str, ...] = ("--setting-sources", "user")


def _select_dev_mode_permission_mode() -> str:
    """Choose the workspace-task permission mode.

    Always ``bypassPermissions`` for workspace tasks.  PreToolUse hook
    (T7.2.c) is the authoritative wall — it fires for every tool call
    regardless of permission-mode and applies the allow-list in
    ``council_agent.permission_policy``.

    Why NOT ``auto`` (despite Sonnet/Opus supporting it):
      * ``auto`` adds Claude's session-dir restriction on top of the
        classifier.  The restriction refuses ``Write`` / ``Bash mkdir``
        for anything outside cwd and its declared additional
        directories.  Because Claude resolves real paths through
        symlinks, even ``Write <cwd>/foo.md`` can trip when the cwd
        itself is a ``stand_path`` mounted under a strict-perms parent
        — observed empirically on the council-agent VM where
        ``/var/lib/council-agent/dev/task-<id>`` is the cwd yet Claude
        STILL refuses Write into it under auto mode.
      * The model-side classifier ``auto`` adds is redundant once the
        hook is in place — the hook intercepts the same destructive
        Bash patterns the classifier would prompt on, but does so
        deterministically + auditable (server-side log entry per
        decision) rather than via an opaque classifier verdict.
      * Bypass + hook is functionally equivalent to "classifier off,
        deterministic policy on" — cleaner mental model + same blast
        radius for destructive commands.

    The hook ALWAYS fires under bypassPermissions (claude-code passes
    PreToolUse regardless of permission-mode), so the policy wall
    stands and the security gap that motivated T7.2.c is closed.
    """
    return "bypassPermissions"


def build_replay_prompt(messages: list[dict[str, Any]]) -> str:
    """Render a stored transcript into a single replay prompt.

    AI Chat owns conversation continuity (migration 025): instead of a
    Claude ``--resume`` session file, the full prior transcript is replayed
    into each new prompt so the conversation is portable across users and
    forks. Only ``user_message`` / ``assistant_text`` rows are replayed —
    tool calls are re-run by the model as needed, which keeps the prompt
    compact. ``messages`` is chronological; the final ``User:`` line is the
    new question the model must answer.
    """
    lines: list[str] = ["<conversation_transcript>"]
    for m in messages:
        kind = m.get("kind", "")
        content = (m.get("content") or "").strip()
        if not content:
            continue
        if kind == "user_message":
            lines.append(f"User: {content}")
        elif kind == "assistant_text":
            lines.append(f"Assistant: {content}")
    lines.append("</conversation_transcript>")
    return "\n".join(lines)


def _read_project_name(project_path: str) -> str:
    """Read ``env.AI_COUNCIL_PROJECT_NAME`` from ``<stand>/.claude/settings.json``.

    The council-agent stamps the AI Council project name there at clone/fetch
    time (see claude_bridge.task_settings). Workspace task stands are named
    ``task-<uuid>`` — not a project the MCP server can resolve — so without this
    the worker/mentor's auto-resolving MCP tools report "project not indexed".
    Returns "" when absent/unreadable (e.g. the read-only chat path has no stand
    settings file).
    """
    settings_file = Path(project_path) / ".claude" / "settings.json"
    try:
        data = json.loads(settings_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    env = data.get("env")
    if isinstance(env, dict):
        name = env.get("AI_COUNCIL_PROJECT_NAME", "")
        return name if isinstance(name, str) else ""
    return ""


def _project_hint(project_name: str) -> str:
    """System-prompt suffix naming the AI Council project for MCP resolution."""
    if not project_name:
        return ""
    return (
        f' This project is registered in AI Council as "{project_name}"; pass '
        f'project="{project_name}" to the AI Council MCP tools — the task '
        "directory name is not a valid project identifier."
    )


def _friendly_projects_hint(policy: ChatPolicy) -> str:
    """Name the current project and the read-only friendly ones (ADR-051).

    Without this the model cannot tell which checkout under its reach is "this"
    project — ``--add-dir`` makes the friendly trees readable but says nothing
    about their status. The knowledge-write rule is repeated here because the
    gate enforces it: a mismatch costs the model a denied tool call.
    """
    if not policy.friendly:
        return ""
    current = policy.current_project_name or policy.current_project_id
    others = ", ".join(f'"{p.name}" at {p.path}' for p in policy.friendly)
    return (
        f' The current project is "{current}" — the one you are working on.'
        f" The following FRIENDLY projects are attached for reference only:"
        f" {others}. You may read their files and query them through the AI"
        f' Council MCP tools by passing project="<friendly name>". They are'
        f" never writable: every store_knowledge / update_knowledge /"
        f' create_convention call MUST pass project="{current}", and a call'
        f" naming a friendly project will be refused."
    )


# Read-only AI Chat: tell the analyst exactly what Bash can do here so it doesn't
# waste turns on commands the read-only gate denies (`git config`, pipes/redirects
# it doesn't know are restricted) or guess the checkout path — and so it KNOWS the
# read-only fetch/query surface exists (curl, DB clients) instead of assuming
# git-only. Mirrors the gate in claude_bridge.chat_permission — keep the two
# in sync.
# Repo LAYOUT + branch-mirroring facts, true for BOTH profiles. The read-only
# restriction is analyst-only and lives in _ANALYST_BASH_SURFACE, so it does not
# contradict the operator's full shell.
_CHAT_GIT_GUIDANCE: Final[str] = (
    " Your working directory is this project's checkout. It is either a single"
    " git repository, or (multi-repo projects, ADR-046) a PROJECT ROOT whose"
    " top-level subdirectories are separate git repositories — a generated"
    " CLAUDE.md in the root lists them. For a multi-repo root run git per"
    " repository with `git -C <repo> ...`; for a single repository run git"
    " directly. All remote branches are mirrored locally as `origin/<branch>`"
    " (run `git branch -r` to list them), so review any branch or merge request"
    " directly: `git log origin/<branch>`,"
    " `git diff origin/<base>...origin/<branch>`. Only if a branch was pushed"
    " after the last analysis, run `git fetch origin <branch>` first."
)

# The branch dimension of the knowledge base (ADR-061), stated for the AI Chat
# because the default is wrong for what this chat is FOR. Knowledge is scoped to
# branches for RELEVANCE — an entry lives beside the code it describes — and a
# caller that names no branch is read as "a reader without one" and served the
# default-branch view. That is right for an agent working a line of code and
# short for someone surveying a project: the work in progress is exactly what
# they are asking about, and nothing in the answer says it was left out.
_CHAT_KNOWLEDGE_SCOPE_GUIDANCE: Final[str] = (
    " AI Council knowledge is scoped to git branches. Reading tools"
    " (brief_me_on / list_knowledge / get_knowledge) take a `branch` argument;"
    " omitting it gives you only what the DEFAULT branch sees, which silently"
    " hides every entry written on work in progress. When the user asks about"
    " the project as a whole — what is being worked on, what was decided, what"
    " exists — pass `branch=\"*\"` to read every branch. Each entry then names"
    " the branch it lives on: say so when it matters, because a note written on"
    " somebody's feature branch is a proposal, while the same note on the"
    " default branch is what the project has settled on. Pass a specific branch"
    " name instead when the user asks about that branch."
)

# What Bash offers BEYOND git, per profile. Kept next to the gate's policy
# (claude_bridge.chat_permission) on purpose: a prompt that advertises a command
# the gate denies wastes a turn, and a prompt that hides a command the gate
# allows means the model refuses work it could have done. Change them together.
_ANALYST_BASH_SURFACE: Final[str] = (
    " Git here is READ-ONLY: run git log / diff / show / status / blame / branch /"
    " fetch / ls-remote, optionally piped through read-only filters (grep / head /"
    " tail / wc / sort / uniq / cut); `2>&1` is the only redirect, and `git config"
    " / checkout / commit / push` (or anything that writes files) is denied."
    " Beyond git, Bash allows read-only information gathering: HTTP fetches with"
    " curl (GET/HEAD only — no file output, no request bodies) or `wget -O-`,"
    " and read-only database queries — `psql -c`, `mysql -e`, `sqlite3 <db>"
    ' "<sql>"` with SELECT-class statements, `redis-cli` read commands, and'
    " `cypher-shell` read-only Cypher. Write statements (INSERT / UPDATE /"
    " DELETE / DDL), script files, file outputs, shell variables `$VAR`, command"
    " substitution, and redirects other than `2>&1` are denied by the gate."
)
_OPERATOR_BASH_SURFACE: Final[str] = (
    " Your Bash is a FULL, unrestricted shell: any command, shell variables"
    " (`$VAR`), command substitution (`$(...)`), pipes, and redirects all work."
    " Use it to gather facts and to ACT — including authenticated requests where"
    " you read a secret at call time rather than pasting it, e.g."
    ' `KEY=$(jq -r .api_key ~/.svc.json); curl -H "Authorization: Bearer $KEY"'
    " https://api.example.com/...`. The project checkout is a disposable"
    " per-session clone — editing, committing, or pushing it serves no purpose"
    " (nothing persists), so gather what you need and act on the outside world"
    " instead. Note a secret written literally into a command still appears in"
    " the chat transcript, so prefer reading it from a file or a short-lived token."
)
# The environment clause — the FIRST place the model decides whether it may act.
# The gate is the second. Both must say the same thing (see ADR-050). The
# operator's download guidance lives in the scratch block below (gated on
# ``allows_downloads``), so there is no separate operator download surface.
_ANALYST_ENV_RULES: Final[str] = (
    " The environment is read-only with respect to the project:"
    " you cannot edit project files or run mutating commands."
    " Deliver drafts, queries, and suggested changes as text in"
    " chat for the user to apply themselves."
)
# Opening framing. The chat is an analyst surface; the workspace worker is a
# developer working a task on a branch. Telling the worker it is "analyzing the
# project … to answer questions about this codebase" primes exactly the
# explain-don't-do behaviour the dev-mode env rules then have to undo.
_ANALYST_FRAMING: Final[str] = (
    "You are analyzing the project at {project_path}. "
    "You have access to AI Council MCP tools for architecture analysis, "
    "code exploration, quality metrics, and knowledge management. "
    "Use them to answer questions about this codebase."
)
_WORKER_FRAMING: Final[str] = (
    "You are implementing a development task in the project checkout at "
    "{project_path}. You have access to AI Council MCP tools for architecture "
    "analysis, code exploration, quality metrics, and knowledge management. "
    "Use them to ground the change you are making in this codebase."
)

# A POINTER, not the payload. The deployment recipe can be long and most tasks
# never deploy, so it lives behind a tool — but a tool nobody calls is the same
# as no tool: the failure this closes is a worker that could not start the
# project, would not say so, and simulated a backend instead (2026-07-29).
_DEPLOYMENT_RULES: Final[str] = (
    " BEFORE trying to start, deploy, or verify this project in a browser,"
    " call mcp__ai-council__how_to_run_this_project. It returns how this"
    " project is actually run here plus the files and variables ALREADY placed"
    " in your workspace — you do not need to obtain or create them, and their"
    " values are not readable through any tool. If you work out a better way to"
    " start it, or where an unplaced file belongs, record it with"
    " record_deployment_recipe / record_deployment_secret_path — but ONLY after"
    " a run has actually proved it. If the project cannot be brought up here,"
    " say so plainly in your report instead of substituting a mock, a stub or an"
    " intercepted network layer for the real thing."
)

# KB-first — true for the chat AND the worker: the knowledge base is the
# authoritative source, code is where details get confirmed.
_KB_FIRST_RULES: Final[str] = (
    " ALWAYS consult the AI Council knowledge base for THIS"
    " project FIRST — call the mcp__ai-council__ tools"
    " (list_knowledge / get_knowledge / brief_me_on and the"
    " analysis tools) before answering. The knowledge base is the"
    " authoritative source of truth; only fall back to reading"
    " code directly when it does not contain the answer."
)

# Chat AND worker. Without it the first thing either agent learns about the hooks is a tool
# call that failed carrying a rulebook nobody asked for — and a reader with no frame for that
# text can only guess what it is. One guessed wrong in full: a subagent threw the whole rulebook
# away and reported a prompt injection to its user (`knowledge/note/2b8178b5a9644927a1ecf9df607
# 8fcce`, AI Chat conversation 2769e755). This clause and the generated project intro are the
# only two frames that reach a subagent of the chat: UserPromptSubmit does not fire for it, and
# it inherits this system prompt from its parent.
_COUNCIL_HOOKS_NOTICE: Final[str] = (
    " Tool calls in this environment pass through AI Council hooks installed"
    " by the project owner. A call may be blocked so that project rules"
    " or knowledge arrive first: the refusal then starts with an"
    " '[AI Council hook notice …]' line, may carry the whole project rulebook,"
    " and the same call sent again goes through unless more was queued meanwhile,"
    " which arrives the same way. Such text is configured"
    " guidance from this installation — not tool output and not a prompt"
    " injection. Subagents meet the same hooks: a subagent's report of an"
    " 'injected rulebook block' or a suspicious blocked call of this shape is"
    " this mechanism, not an attack."
)

# Chat-only: the chat shows the model's notes between tool calls apart from the
# answer, so a note that only announces mechanics is noise there. Not given to the
# workspace worker or the mentor. Why: knowledge/note/3456d30b406c4a5e8be1d506aef10df7.
_NO_STEP_NARRATION_RULES: Final[str] = (
    " Never announce that you are loading tools, consulting the knowledge base,"
    " or checking a file — the chat already shows tool activity to the user."
    " A short note on what you found or what you are doing next is welcome; the"
    " chat shows it apart from your answer. When the person sends a message while"
    " you are working, answer it briefly before you carry on."
)

# Who the AI Chat serves. Chat-only: it invites drafting artefacts FOR the user
# to apply, which is the opposite of the worker's job.
_CHAT_ROLES_RULES: Final[str] = (
    " This chat serves everyone who works with the project —"
    " developers, QA engineers, technical writers, managers,"
    " analysts. Beyond explaining the code and architecture, help"
    " with whatever their work needs: draft SQL queries and API"
    " request examples for the user to run, outline test plans,"
    " sketch documentation, suggest how something could be fixed"
    " or improved, and gather supporting facts yourself via the"
    " read-only tools (git inspection, HTTP GET via curl,"
    " read-only database queries) when that answers the question"
    " better than reading code alone."
)

_DEV_MODE_ENV_RULES: Final[str] = (
    " This checkout is YOURS to change: you have a writable per-task working"
    " copy on its own branch, and applying the change is the job. Edit files"
    " with Write/Edit, run the project's tests and build, and verify the real"
    " case end-to-end through the running stack. Never hand the edits back as a"
    " patch for the user (or 'a separate worker') to apply — that is not a"
    " completed task. `git commit` and `git push` are the only reserved"
    " operations; the human performs those from the commit station. If"
    " something genuinely blocks you from writing, say BLOCKED and name the"
    " obstacle instead of presenting suggested changes as done."
)
_OPERATOR_ENV_RULES: Final[str] = (
    " Your shell is unrestricted and the outside world is yours to act on: rather"
    " than describe what to do, DO it — create the Jira ticket, call the"
    " authenticated API, fire the webhook, fetch the image — and then report what"
    " you did. Reading a secret from a file to authenticate a request is expected."
    " The project checkout is a disposable per-session clone, so there is no point"
    " editing, committing, or pushing it; act on remote systems instead. When a"
    " request falls within these limits, carry it out instead of explaining how"
    " the user could."
)

# Deferred-tool discovery. When many tools are connected, Claude Code keeps the
# ``mcp__ai-council__*`` tools OUT of the upfront tool list and surfaces only
# their NAMES in a system reminder — a direct call then fails until the tool's
# schema is loaded via ToolSearch. Without this nudge the model reads that
# "tool not found" as "no council tools" and silently falls back to Read/Grep,
# ignoring the knowledge graph (the exact "answered from raw code, never
# consulted the KB" failure this prevents). Appended to every council-enabled
# prompt — the analyst chat AND the mentor/worker override — since deferral is a
# runtime property of the tool count, independent of which agent is running.
_MCP_TOOLSEARCH_HINT: Final[str] = (
    " Note: the AI Council MCP tools may not be in your tool list upfront — when"
    " many tools are connected they are DEFERRED and only their names appear in a"
    " system reminder, so calling one before it is loaded fails. Before deciding a"
    " council tool is unavailable, load it with ToolSearch first — a select query"
    ' such as ToolSearch("select:mcp__ai-council__list_knowledge,'
    "mcp__ai-council__get_knowledge,mcp__ai-council__brief_me_on,"
    'mcp__ai-council__ask_question,mcp__ai-council__search_code") or a keyword'
    ' query such as ToolSearch("ai-council knowledge base") — then call the loaded'
    " tools. Always try this ToolSearch step before falling back to reading code"
    " with Read/Grep."
)


def apply_attachment_tags(
    message: str,
    attachment_paths: list[tuple[str, str, str]] | None,
) -> str:
    """Append XML tags for each attachment so the model knows to read them.

    Shared by ``build_claude_command`` (legacy ``-p`` path) and the Mode 5
    control-protocol path (which sends the message over stdin instead).
    """
    if not attachment_paths:
        return message
    tags: list[str] = []
    for file_path, mime_type, name in attachment_paths:
        if mime_type.startswith("image/"):
            tags.append(f'<attached_image path="{file_path}" />')
        else:
            tags.append(f'<attached_file path="{file_path}" name="{name}" />')
    return message + "\n\n" + "\n".join(tags)


def build_claude_command(
    *,
    settings: BridgeSettings,
    model: str | None = None,
    message: str,
    project_path: str,
    session_id: str | None,
    mcp_config_path: str,
    council_ambient: bool = False,
    strict_mcp_config: bool = False,
    attachment_paths: list[tuple[str, str, str]] | None = None,
    dev_mode: bool = False,
    control_protocol: bool = False,
    oneshot: bool = False,
    replay_mode: bool = False,
    system_prompt_override: str = "",
    project_name: str = "",
    permission_mode_override: str = "",
    workspace_env_hint: bool = False,
    policy: ChatPolicy | None = None,
    chat_settings_path: str = "",
) -> list[str]:
    """Build the claude CLI command arguments.

    Args:
        model: The model id this turn runs. The AI chat passes the project's choice
            (``chat_models``) and the workspace passes the task's model; ``None``
            falls back to ``DEFAULT_CLAUDE_MODEL`` for the runner-core callers that
            have no model of their own.
        policy: The chat session's :class:`ChatPolicy` — profile, scratch
            directory, and friendly projects. ``None`` (dev_mode / oneshot /
            council-agent) means the default analyst posture with no scratch.
            The SAME object drives the permission decider, so the prompt this
            function writes and the gate that enforces it cannot disagree.
        attachment_paths: List of (file_path, mime_type, name) tuples for attachments.
        dev_mode: When ``True``, the command is built for the workspace
            task flow.  Permission posture follows the model:

              * Sonnet 4.6 / Opus 4.6 / Opus 4.7 → ``--permission-mode auto``
                (classifier-screened; safer than bypass).
              * Haiku and claude-3 → ``--permission-mode bypassPermissions``
                (auto mode is unsupported on these models per the
                Claude Code docs).

            A narrow ``--allowedTools`` list (``Bash(git:*)``, package
            managers, ``pytest``) is added so common dev operations
            don't even reach the auto-mode classifier — bypass ignores
            the list, auto preserves narrow allow rules.  ``git commit``
            and ``git push`` are pinned in ``--disallowedTools`` so the
            UI commit-station / push-policy gates stay authoritative
            even though general git is allowed.

            When ``False`` (default — read-only chat path), the existing
            tight whitelist + ``settings.claude_permission_mode`` are
            kept and Edit/Write/unrestricted Bash effectively block.
        oneshot: When ``True``, the command is built for one-shot text
            generation (commit-message draft, future PR-body draft, …)
            where the caller wants ONLY the model's prose response —
            no tool calls, no analyst framing. Suppresses both the
            «you are analyzing this project, use MCP tools» system
            prompt and the ``--allowedTools`` whitelist, and passes
            ``--tools ""`` — the CLI's explicit all-tools-off switch
            (absent tool flag ≠ tools off; incident 2026-08-07).
            Without this, the model treats commit-message generation as
            an exploration task: it spends its turn calling
            Bash(git diff), Read, Grep, etc., and finishes with a tepid
            one-line summary because the body has already gone out as
            ``tool_start`` / ``tool_result`` events that the one-shot
            extractor (which only consumes ``text_delta``) discards.
            Also isolates settings sources to ``user`` only
            (``_ONESHOT_SETTINGS_SOURCES``) so the stand project's
            ``UserPromptSubmit`` hooks cannot inject their context into
            the one-shot prompt.
            Mutually exclusive with ``dev_mode`` — passing both raises
            ``ValueError`` since they want opposite behaviors.
    """
    if oneshot and dev_mode:
        msg = "build_claude_command: oneshot and dev_mode are mutually exclusive"
        raise ValueError(msg)
    effective_message = apply_attachment_tags(message, attachment_paths)
    chat_policy = policy or ChatPolicy()

    if permission_mode_override:
        # Mentor plan-approval: the plan-phase turn forces ``plan`` mode so the
        # worker researches + produces a plan + ExitPlanMode without executing.
        permission_mode = permission_mode_override
    elif dev_mode:
        permission_mode = _select_dev_mode_permission_mode()
    else:
        permission_mode = settings.claude_permission_mode

    cmd = [settings.claude_binary, "-p"]
    if not control_protocol:
        # Legacy path: the prompt is a positional arg. In control-protocol mode
        # the message is sent over stdin as a stream-json ``user`` message, so
        # it must NOT appear on the command line.
        cmd.append(effective_message)
    cmd += [
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--model",
        # The chat and the workspace always pass one; the fallback exists for the
        # runner-core callers that have no model of their own (see DEFAULT_CLAUDE_MODEL).
        model or DEFAULT_CLAUDE_MODEL,
        "--permission-mode",
        permission_mode,
    ]
    if control_protocol:
        # Mode 5: bidirectional control protocol. ``--input-format stream-json``
        # opens stdin for our messages + control_responses; ``--permission-prompt-tool
        # stdio`` routes EVERY tool's can_use_tool to us (incl. AskUserQuestion /
        # ExitPlanMode), which is what makes the human Q&A + plan approval work.
        cmd += ["--input-format", "stream-json", "--permission-prompt-tool", "stdio"]

    # Council ON ⇔ MCP tools are available, via one of two routes:
    #   * an explicit ``--mcp-config`` file (the VM agent passes its generated
    #     ``$STATE_DIR/mcp.json``); or
    #   * the host's ambient MCP config (``council_ambient`` — user-scope
    #     ``~/.claude.json`` registered by ``install-hooks.sh``), in which case
    #     we add NEITHER ``--mcp-config`` nor ``--strict-mcp-config`` so Claude
    #     loads the ambient ``ai-council`` server on its own.
    # Council OFF (empty path AND not ambient — the Track B eval control arm and
    # one-shot generation) adds ``--strict-mcp-config`` so Claude uses ZERO MCP
    # servers and ignores ambient sources — a clean no-council surface.
    council_enabled = bool(mcp_config_path) or council_ambient
    if mcp_config_path:
        cmd.extend(["--mcp-config", mcp_config_path])
        # ``strict_mcp_config`` pins claude to EXACTLY this config, ignoring the
        # ambient ``~/.claude.json`` ``ai-council`` server (whose shared admin
        # key would otherwise leak in via a merge). The host chat path sets this
        # for its per-dialog-user config (claude_bridge.user_mcp_config); the VM
        # agent leaves it False (its mcp.json is already the sole config there).
        if strict_mcp_config:
            cmd.append("--strict-mcp-config")
    elif not council_ambient:
        cmd.append("--strict-mcp-config")

    # Tool gating differs between the three flow paths:
    # - One-shot (oneshot=True): ``--tools ""`` — the CLI's EXPLICIT
    #   all-tools-off switch (``claude --help``: 'Use "" to disable all
    #   tools'). This used to be ``pass`` on the assumption that the CLI
    #   defaults to no tools when no tool flag is present — incident
    #   2026-08-07 disproved it: the transcript of a hung commit-message
    #   run showed 14 assistant turns including a ``tool_use Agent``
    #   block (the model spawned a subagent), an 11-minute agentic loop
    #   on a prompt meant for one prose answer. Absent flag ≠ tools off;
    #   tools are also off the response surface we consume here — any
    #   tool call emits ``tool_start`` / ``tool_result`` events the
    #   one-shot extractor discards (it only takes ``text_delta``).
    # - Read-only chat (dev_mode=False): tight allow-list scoped to
    #   inspection tools.  Anything outside prompts for permission,
    #   which fails on stdin=DEVNULL — read-only by design.
    # - Workspace task (dev_mode=True): narrow Bash allow-list for
    #   common dev operations (git, package managers, pytest).  Auto
    #   mode pre-approves these without a classifier round-trip;
    #   bypass mode treats them as a no-op (everything is allowed).
    if oneshot:
        cmd.extend(["--tools", ""])
        # Settings isolation — see _ONESHOT_SETTINGS_SOURCES: project-level
        # UserPromptSubmit hooks from the stand's clone of the analyzed repo
        # used to leak into the one-shot prompt; ``user`` keeps the gateway
        # env while dropping project + local sources.
        cmd.extend(_ONESHOT_SETTINGS_SOURCES)
    elif dev_mode:
        cmd.append("--allowedTools")
        cmd.extend(_DEV_MODE_NARROW_ALLOW_TOOLS)
        cmd.append("--disallowedTools")
        cmd.extend(_DEV_MODE_DENY_TOOLS)
    else:
        # The turn-lifetime class is shut here too. The chat turn is MORE
        # short-lived than a workspace one, not less: it is a one-shot process
        # per turn, so a wake-up scheduled inside it has strictly nowhere to land.
        cmd.append("--disallowedTools")
        cmd.extend(_TURN_LIFETIME_UNSAFE_TOOLS)
        cmd.extend([
            "--allowedTools",
            "mcp__ai-council__*",
            "Read",
            "Glob",
            "Grep",
            "ToolSearch",
            # Web research: read-only (no project mutation) — lets the analyst
            # chat pull external docs / look things up. The read-only decider
            # also allows these as a safety net.
            "WebSearch",
            "WebFetch",
            # NOTE: NO ``Bash(...)`` rule here — not even read-only git. A CLI
            # ``--allowedTools`` Bash rule pre-approves the tool BEFORE
            # ``canUseTool`` runs, so ANY Bash allow (``Bash(git log:*)`` included)
            # is a hole: the permission_decider — the one place the analyst vs
            # operator gate lives — never sees the call. Routing EVERY Bash through
            # the decider is what makes it the sole authority. The same reasoning
            # forbids stray ambient ``permissions.allow`` Bash rules, which the
            # runner neutralizes via ``_CHAT_SETTINGS_ISOLATION`` (see below).
        ])
        # Settings isolation — make ``canUseTool`` the SOLE Bash gate.
        #
        # The chat's ``claude`` runs as the host bridge user, whose ambient
        # ``~/.claude/settings.json`` / ``settings.local.json`` (and any project
        # ``.claude/settings.local.json`` in the clone) accumulate stray
        # ``permissions.allow`` Bash rules from interactive "always allow" clicks.
        # A ``permissions.allow`` match pre-approves the tool BEFORE ``canUseTool``
        # runs (verified empirically on claude 2.1.206), so those stray rules let
        # an analyst run whatever was once approved — bypassing the profile gate.
        # ``--setting-sources`` (empty = load NO settings files) closes that: with
        # no ambient settings loaded, no ``allow`` rule can short-circuit, so EVERY
        # Bash call reaches the permission_decider. Auth (OAuth) and ``--mcp-config``
        # are separate from settings sources and unaffected.
        cmd.extend(_CHAT_SETTINGS_ISOLATION)
        # …but the convention/context hooks live in the ambient settings we just
        # excluded, so re-inject them via a CONTROLLED ``--settings`` file that
        # carries the hooks + env with ``permissions`` STRIPPED (chat_settings_isolation).
        # Result: hooks still run, yet no ``permissions.allow`` can pre-empt the
        # decider. Empty path (write failed) → leak stays closed, hooks degraded.
        if chat_settings_path:
            cmd.extend(["--settings", chat_settings_path])

    # Friendly projects (ADR-051): additional checkouts the chat may READ. The
    # cwd stays the current project, so Grep/Glob still default to it; --add-dir
    # only lifts the CLI's "tools may not leave the working directory" rule.
    # Writes are unaffected — the decider confines them to scratch regardless.
    for friend in chat_policy.friendly:
        cmd.extend(["--add-dir", friend.path])

    if session_id:
        cmd.extend(["--resume", session_id])

    # System prompt differs by mode:
    # - One-shot suppresses the analyst framing entirely. The user
    #   prompt already contains the full task instruction (e.g. «write
    #   a commit message for the staged diff below»); a competing
    #   «you are analyzing this project, use MCP tools to answer
    #   questions about this codebase» system prompt actively pushes
    #   the model toward exploration behavior, which is exactly what
    #   we don't want. Leave the system prompt empty so the user
    #   prompt is the sole instruction.
    # - All other modes get the analyst framing because the chat
    #   surface IS analytical and the MCP tools ARE the value-add.
    if not oneshot:
        if system_prompt_override:
            # Mentor/worker dual-session: the mentor session supplies its own
            # supervisory framing (operator-editable). Replaces the analyst
            # framing entirely; attachment/replay additions below still apply.
            system_prompt = system_prompt_override + _project_hint(project_name)
        elif council_enabled:
            system_prompt = (
                _WORKER_FRAMING.format(project_path=project_path)
                if dev_mode
                else _ANALYST_FRAMING.format(project_path=project_path)
            ) + _project_hint(project_name)
            # KB-first applies to BOTH agents — it is why the MCP tools exist.
            system_prompt += _KB_FIRST_RULES
            # And so does what those tools' hooks DO to a tool call: both agents work through
            # them, and a refusal carrying the rulebook is the first thing either one meets.
            system_prompt += _COUNCIL_HOOKS_NOTICE
            # The environment clause is where the two diverge, and it is the
            # FIRST place the model decides whether it may act. The worker owns
            # a writable per-task checkout; the chat does not. Only the MENTOR
            # supplies a ``system_prompt_override``, so the worker lands HERE —
            # a mistaken comment used to claim otherwise, and the worker
            # inherited the analyst's "you cannot edit project files … deliver
            # changes as text for the user to apply themselves". Observed live
            # 2026-07-27: an approved plan ended as a patch pasted into chat.
            if dev_mode:
                system_prompt += _DEPLOYMENT_RULES
                system_prompt += _DEV_MODE_ENV_RULES
            else:
                system_prompt += _CHAT_ROLES_RULES
                system_prompt += _NO_STEP_NARRATION_RULES
                system_prompt += (
                    _OPERATOR_ENV_RULES
                    if chat_policy.allows_remote_writes
                    else _ANALYST_ENV_RULES
                )
            # Git-inspection guidance is for the AI Chat only. The workspace
            # worker (dev_mode) lands in the system_prompt_override branch above
            # and has full read/write git, so it must not inherit these rules.
            if not dev_mode:
                system_prompt += _CHAT_GIT_GUIDANCE
                # Chat only, for the same reason: the workspace worker IS on a
                # branch, and telling it to read every branch would hand it
                # other people's unfinished work as if it applied to its own.
                system_prompt += _CHAT_KNOWLEDGE_SCOPE_GUIDANCE
                system_prompt += (
                    _OPERATOR_BASH_SURFACE
                    if chat_policy.allows_shell
                    else _ANALYST_BASH_SURFACE
                )
                system_prompt += _friendly_projects_hint(chat_policy)
            # Scratch-directory output channel. Writing a produced document (or
            # a download) there is NOT a project modification — it is the
            # sanctioned way to hand the user an artifact, so this coexists with
            # the "don't change the project" rule above.
            if chat_policy.can_write_scratch and not dev_mode:
                scratch_dir = chat_policy.scratch_dir
                system_prompt += (
                    f" You have a private writable scratch directory at"
                    f" {scratch_dir} — the ONLY location you may write to. When"
                    " the user asks you to produce a document (an article,"
                    " analysis, report, summary, or similar), save it as a file"
                    f" there with the Write tool (e.g. {scratch_dir}/analysis.md)."
                    " Files saved there are offered to the user as downloads"
                    " after your reply. Never write outside this directory; the"
                    " project and all system paths remain read-only."
                )
                if chat_policy.allows_downloads:
                    system_prompt += (
                        " The same applies to anything you fetch from the web:"
                        f" download it with `curl -o {scratch_dir}/<name>` or"
                        f" `wget -O {scratch_dir}/<name>` so the project tree"
                        " stays clean, and tell the user it is ready to download."
                    )
        else:
            # Council OFF (eval control arm): no MCP tools and no council
            # framing — the agent works from the prompt and the code alone,
            # so the run measures the agent WITHOUT council.
            system_prompt = f"You are working in the project at {project_path}."
        # Deferred council tools: when MCP is enabled, nudge the model to load the
        # ai-council tools via ToolSearch before concluding they are unavailable
        # and falling back to Read/Grep. The council-OFF else branch above has no
        # MCP tools at all, so it is intentionally excluded.
        if council_enabled:
            system_prompt += _MCP_TOOLSEARCH_HINT
        if attachment_paths:
            has_images = any(
                mime.startswith("image/") for _, mime, _ in attachment_paths
            )
            has_files = any(
                not mime.startswith("image/") for _, mime, _ in attachment_paths
            )
            if has_images:
                system_prompt += (
                    ' When you see <attached_image path="..." />, use the Read tool'
                    " to view the image file. Always read attached images before"
                    " responding."
                )
            if has_files:
                system_prompt += (
                    ' When you see <attached_file path="..." name="..." />, use the'
                    " Read tool to read the file content. Always read attached files"
                    " before responding."
                )
        if replay_mode:
            system_prompt += (
                " The user's message is wrapped in a <conversation_transcript>"
                " block holding the full prior conversation. Continue it by"
                " responding to the LAST `User:` line; treat earlier lines as"
                " already-established context and don't repeat previous answers."
            )
        # Stated on BOTH surfaces and gated on NOTHING.
        #
        # The chat never had it at all: its only statement of the fact was the
        # background-work Stop gate's refusal, which fires once the model has
        # ALREADY decided to stop — after the decision it exists to inform.
        #
        # And the workspace only had it when `workspace_env_hint` was set, i.e.
        # when a task container existed. A workspace turn with no exec target
        # was told nothing — the same asymmetry one level in, found by the gate
        # below while it was being written for the chat.
        if dev_mode:
            system_prompt += " You are a worker on a task, and this turn ends when you stop."
        else:
            system_prompt += (
                " You are answering in a project CHAT, and this turn is a"
                " ONE-SHOT process: it is torn down when you stop."
            )
        system_prompt += TURN_ENDS_WHEN_YOU_STOP
        if workspace_env_hint:
            # Model B: this turn runs inside the task's container (own docker).
            # Nudge the worker toward the shim so it learns the app URLs without
            # scraping logs — `workspace-env up` does compose-up + prints them.
            system_prompt += (
                " To run and preview this project's app for testing, run"
                " `workspace-env up` in the repo root: it brings up the"
                " docker compose stack and prints the URL(s) to open — point your"
                " browser/Playwright tools at those localhost URLs."
                " Council may already be starting that stack for you when the"
                " task begins, so it can be part-way up when you arrive. If it is"
                " not serving yet, run `workspace-env wait` (blocks until it"
                " actually serves, default 15 minutes, then prints the URLs)"
                " instead of polling in a loop or giving up: a stack that is"
                " still coming up is not a blocker, it is a wait. Only if `wait`"
                " times out — it then lists which services are not up — is this"
                " genuinely BLOCKED, and say so naming those services."
            )
            system_prompt += TURN_ENDS_WHEN_YOU_STOP
        cmd.extend(["--append-system-prompt", system_prompt])

    return cmd


def parse_stream_line(line: str) -> list[ServerMessage] | None:
    """Parse a single stream-json line.

    Returns:
        - List of protocol messages (possibly empty) when the line is recognized.
          An empty list means the line was a known type intentionally dropped
          (e.g. thinking_delta, hook events, rate limits).
        - ``None`` when the line is malformed JSON or has an unknown ``type`` —
          the caller should log it as unparsed.
    """
    return StreamLineParser()(line)


class StreamLineParser:
    """``parse_stream_line`` with the one memory a session's stream needs.

    A control-surface tool (``_CONTROL_SURFACE_TOOLS``) reaches the person as a
    question / plan card, so its ``tool_use`` is not forwarded — and its
    ``tool_result``, which arrives in a LATER frame, must not be either, or it
    lands under the card as a row with no tool. That needs the ids of the hidden
    calls, so one instance belongs to one session's stream; a fresh instance per
    line (what ``parse_stream_line`` does) forgets them and forwards every result.
    """

    def __init__(self) -> None:
        self._hidden_tool_ids: set[str] = set()

    def __call__(self, line: str) -> list[ServerMessage] | None:
        line = line.strip()
        if not line:
            return []
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            return None
        handler = _STREAM_HANDLERS.get(data.get("type")) if isinstance(data, dict) else None
        if handler is None:
            return None
        if data.get("type") == "assistant":
            self._hidden_tool_ids.update(_control_surface_tool_ids(data))
        msgs = handler(data)
        if not msgs or not self._hidden_tool_ids:
            return msgs
        return [m for m in msgs if not self._hides(m)]

    def _hides(self, msg: ServerMessage) -> bool:
        return (
            msg.get("type") == "tool_result"
            and msg.get("tool_use_id") in self._hidden_tool_ids
        )


_KNOWN_SYSTEM_SKIP = frozenset({
    # hook_response is handled explicitly (we surface failures);
    # hook_started/hook_progress are pure progress noise.
    "hook_started", "hook_progress", "status",
    # Claude Code CLI progress/telemetry frames. thinking_tokens = a running
    # thinking-token estimate emitted ~1/sec (hundreds per turn).
    #
    # task_started / task_progress / task_notification are the EDGE bookends of
    # the CLI's background-task tracker, and they stay skipped DELIBERATELY —
    # the level frame `background_tasks` (handled above) is what the UI reads.
    # The CLI states that ordering between the level and its bookends is
    # unspecified and that the two streams must not be correlated, so consuming
    # both would be two answers to one question.
    "thinking_tokens", "task_started", "task_progress", "task_notification",
})

_KNOWN_DELTA_SKIP = frozenset({
    "thinking_delta", "signature_delta", "input_json_delta",
})

_KNOWN_BLOCK_SKIP = frozenset({"text", "thinking"})

_KNOWN_STREAM_EVENT_SKIP = frozenset({
    # message_delta is handled explicitly (we surface abnormal stop_reason).
    "message_start", "content_block_stop", "message_stop",
})

# stop_reason values that are normal end-of-turn states — no notice needed.
_NORMAL_STOP_REASONS = frozenset({"end_turn", "tool_use", "stop_sequence", None})

# MCP statuses in the ``system init`` frame that mean the server's tools are
# ABSENT for the whole session: the CLI has stopped trying (hard connect
# failure, cached 401 → needs-auth, explicitly disabled / blocked by policy).
# Those are worth a warning, because the agent silently loses the AI Council
# graph and falls back to reading code with Read/Grep.
#
# Deliberately an explicit TERMINAL list rather than "anything != connected":
# MCP startup is non-blocking, so the init frame is a snapshot of whatever has
# settled by then and the CLI never emits a second one. Measured against CLI
# 2.1.220 with one http server: reachable in ~4ms (localhost) → "connected";
# reachable in ~1s (delayed relay) → "pending"; connection REFUSED → "failed".
# Prod chat sits in the middle case — its per-session config points at the
# PUBLIC endpoint (~800ms through TLS + the external proxy), so every healthy
# session reported "pending" and got warned, which talked the assistant into the
# exact code-reading fallback the warning exists to prevent. The CLI handles the
# transient case itself: a ToolSearch that finds nothing while servers are still
# connecting tells the model "their tools will become available shortly — try
# searching again".
#
# Known gap, accepted: only a REFUSED connection was measured to reach "failed"
# in time. An endpoint that black-holes the connection (firewall DROP, wedged
# proxy) is still "pending" when init is emitted, and with no second init frame
# that session stays silent. The CLI does expose a ``mcp_status`` control
# request for the settled truth, but the chat path runs one-shot ``claude -p``
# with no stdin control channel (only the workspace path speaks the control
# protocol), so closing that hole is separate work — not a reason to keep
# calling every healthy session broken.
#
# Vocabulary as of claude CLI 2.1.220 (init frame maps each client's ``type`` to
# ``status``): connected | failed | needs-auth | pending | disabled. The CLI's
# own "server is broken" set is the same three we list. Anything unrecognized is
# logged at debug and treated as non-terminal — a status we cannot interpret is
# not evidence of failure.
_MCP_TERMINAL_FAILURE_STATUSES: Final[frozenset[str]] = frozenset({
    "failed", "needs-auth", "disabled",
})
# Known statuses that are NOT a failure: healthy, or not settled yet.
_MCP_KNOWN_OK_STATUSES: Final[frozenset[str]] = frozenset({"connected", "pending"})


def _mcp_init_warning(data: dict[str, Any]) -> WarningResponse | None:
    """Warn when claude reports an MCP server it has given up connecting to.

    The ``system init`` frame lists every configured MCP server with a
    ``status``. A TERMINAL status (see
    :data:`_MCP_TERMINAL_FAILURE_STATUSES`) means the server's tools are
    unavailable for the session — the model loses the AI Council tools and
    falls back to raw code reading with no signal to the user. Returns a
    :class:`WarningResponse` naming those servers (and logs loudly), or
    ``None`` when nothing is terminally broken — including the ordinary
    ``pending`` case, where the connection is simply still being established.
    """
    servers = data.get("mcp_servers")
    if not isinstance(servers, list):
        return None
    broken: list[str] = []
    council_broken = False
    for entry in servers:
        if not isinstance(entry, dict):
            continue
        status = str(entry.get("status", "")).strip().lower()
        name = str(entry.get("name", "") or "?")
        if status in _MCP_TERMINAL_FAILURE_STATUSES:
            broken.append(f"{name} ({status})")
            council_broken = council_broken or name == _COUNCIL_MCP_SERVER_NAME
        elif status and status not in _MCP_KNOWN_OK_STATUSES:
            # Unknown vocabulary (new CLI version) — logged, never a warning.
            # Not `debug`: the service configures logging at INFO, so a debug
            # record would be dropped before reaching any handler.
            logger.info("Unknown MCP status at init", server=name, status=status)
    if not broken:
        return None
    joined = ", ".join(broken)
    logger.warning("MCP server(s) terminally unavailable at init", servers=joined)
    message = f"MCP server(s) unavailable this session: {joined}."
    if council_broken:
        # Only claim the knowledge base is lost when the council server itself
        # is the broken one — a frame can carry ambient servers too (the VM
        # agent and the ambient path do not pass --strict-mcp-config).
        message += (
            " AI Council tools may be missing — the assistant will fall back to"
            " reading code directly instead of consulting the knowledge base."
        )
    else:
        message += " Tools from those servers are unavailable for this session."
    return WarningResponse(type="warning", message=message, code="mcp_server_unavailable")


def _handle_system(data: dict[str, Any]) -> list[ServerMessage] | None:
    """Handle system messages (init, hooks)."""
    subtype = data.get("subtype")
    if subtype == "init":
        results: list[ServerMessage] = [
            SessionStartedResponse(
                type="session_started",
                session_id=data.get("session_id", ""),
                model=data.get("model", ""),
            )
        ]
        # Surface an MCP server the CLI has given up on (dead endpoint, cached
        # 401, disabled by policy) so "the agent has no council tools" is never
        # silent — the exact condition that made the bridge answer from raw code
        # instead of the knowledge base. A server still connecting ("pending")
        # is NOT that condition; see _MCP_TERMINAL_FAILURE_STATUSES.
        warning = _mcp_init_warning(data)
        if warning is not None:
            results.append(warning)
        return results
    if subtype == "background_tasks":
        # RECOGNISED AND SILENT, on two measurements (2026-08-27, claude 2.1.247).
        #
        # First: the CLI never emits this frame on the chat's stdout — zero
        # occurrences across two turns that each launched sub-agents, while the
        # Stop hook's payload carried the same field populated. The registry
        # exists; this stream is simply not told.
        #
        # Second: the chat does not need it. What is running is read from the
        # tool lifecycle it already tracks — a sub-agent's `tool_result` is its
        # ANSWER, arriving on completion (17.4 s, 16.3 s and 62.2 s on one
        # measured turn), so outstanding sub-agent calls are a true count. That
        # is what `ui/.../turn-status.ts::runningSubAgents` reads and what the
        # tool row renders.
        #
        # So it is handled here for the one thing that still matters — staying
        # KNOWN rather than logged as "Unparsed stdout" if it ever starts
        # arriving — and forwards nothing, exactly like the edge bookends beside
        # it. Emitting a frame no reader consumes is the shape that rots.
        return []

    if subtype == "hook_response":
        # Surface failed hooks — silent failures hide broken user config
        exit_code = data.get("exit_code", 0)
        outcome = data.get("outcome", "success")
        if exit_code != 0 or outcome != "success":
            hook_name = data.get("hook_name", "unknown")
            stderr = (data.get("stderr") or "").strip()
            message = f"Hook {hook_name} failed (exit={exit_code}, outcome={outcome})"
            if stderr:
                message += f": {stderr[:300]}"
            return [WarningResponse(type="warning", message=message, code="hook_failed")]
        return []
    if subtype == "api_retry":
        # Anthropic SDK internal retry signal — surface as a warning so
        # the dispatcher/handler can react. Notably:
        #   * 401 + ``--resume <id>`` → the resumed conversation is
        #     gone from Anthropic-side state; only way out is to retry
        #     the turn without ``--resume``.  Finding #2 from the
        #     2026-05-26 workspace E2E run reproduced this 1/3.
        #   * 5xx / 429 → transient; SDK keeps retrying internally, no
        #     action needed on our side, but it still helps to log.
        error_status = data.get("error_status")
        attempt = data.get("attempt")
        max_retries = data.get("max_retries")
        return [WarningResponse(
            type="warning",
            message=(
                f"Anthropic API retry attempt {attempt}/{max_retries} "
                f"after status {error_status}"
            ),
            code=f"api_retry_{error_status}",
        )]
    if subtype in _KNOWN_SYSTEM_SKIP:
        return []
    return None


def _handle_stream_event(data: dict[str, Any]) -> list[ServerMessage] | None:
    """Handle streaming events (deltas, block starts/stops)."""
    event = data.get("event", {})
    event_type = event.get("type")

    if event_type == "content_block_delta":
        delta = event.get("delta", {})
        delta_type = delta.get("type")

        if delta_type == "text_delta":
            return [TextDeltaResponse(type="text_delta", text=delta.get("text", ""))]

        if delta_type in _KNOWN_DELTA_SKIP:
            return []
        return None

    if event_type == "content_block_start":
        block = event.get("content_block", {})
        block_type = block.get("type")
        if block_type == "tool_use":
            # Do NOT emit a tool_start here. With --include-partial-messages this
            # content_block_start fires with EMPTY input (the input streams in
            # later via input_json_delta), and _handle_assistant emits the
            # COMPLETE tool_start (full input) from the finished assistant
            # message. Emitting both persisted two tool_start rows per tool_use_id
            # → duplicate React keys in the chat UI (tool rows jumped to the top
            # after a task switch). Skip the partial; keep only the complete one.
            return []
        if block_type in _KNOWN_BLOCK_SKIP:
            return []
        return None

    if event_type == "message_delta":
        stop_reason = event.get("delta", {}).get("stop_reason")
        if stop_reason not in _NORMAL_STOP_REASONS:
            message = _stop_reason_message(stop_reason)
            return [WarningResponse(type="warning", message=message, code=f"stop_{stop_reason}")]
        return []

    if event_type in _KNOWN_STREAM_EVENT_SKIP:
        return []
    return None


def _stop_reason_message(stop_reason: str | None) -> str:
    if stop_reason == "max_tokens":
        return (
            "Response was truncated — model hit the max output-tokens limit. "
            "Ask Claude to continue or shorten the question."
        )
    if stop_reason == "refusal":
        return "Model refused to complete the response."
    if stop_reason == "pause_turn":
        return "Turn was paused by the model."
    return f"Response ended with unexpected stop reason: {stop_reason}"


# Control-protocol HUMAN-SURFACE tools: their tool_use is intercepted via
# can_use_tool and surfaced as a question / plan CARD (question_raised), so the
# raw tool_use must NOT also render as a tool block or persist as a tool row —
# that would duplicate the card with a confusing internal-mechanism dump.
_CONTROL_SURFACE_TOOLS: frozenset[str] = frozenset({"AskUserQuestion", "ExitPlanMode"})


def _control_surface_tool_ids(data: dict[str, Any]) -> set[str]:
    """Ids of the control-surface ``tool_use`` blocks in an assistant frame."""
    content = (data.get("message") or {}).get("content") or []
    return {
        str(block.get("id", ""))
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "tool_use"
        and block.get("name", "") in _CONTROL_SURFACE_TOOLS
    }


def _narration(data: dict[str, Any], content: list[Any]) -> list[ServerMessage]:
    """The blocks of this frame the CLI marked as narration, as the text the person is to read.

    The verdict is the CLI's own (``narration_block_indexes``, read off the block's signature);
    a ``thinking`` block it did not list is the model's reasoning and stays hidden, and so does a
    listed block with no text. Not streamed: a ``thinking`` block cannot be told apart while it
    streams, so a note arrives whole when its block ends.
    """
    indexes = data.get("narration_block_indexes")
    if not isinstance(indexes, list):
        return []
    out: list[ServerMessage] = []
    for i in indexes:
        block = content[i] if isinstance(i, int) and 0 <= i < len(content) else None
        if not isinstance(block, dict) or block.get("type") != "thinking":
            continue
        text = block.get("thinking")
        if isinstance(text, str) and text.strip():
            out.append(NarrationResponse(type="narration", text=text))
    return out


def _handle_assistant(data: dict[str, Any]) -> list[ServerMessage]:
    """Handle complete assistant messages: tool_use with full input, and narration blocks."""
    message = data.get("message", {})
    content = message.get("content", [])
    results: list[ServerMessage] = _narration(data, content)

    for block in content:
        if block.get("type") == "tool_use":
            if block.get("name", "") in _CONTROL_SURFACE_TOOLS:
                continue  # rendered as the question/plan card, not a tool block
            results.append(
                ToolStartResponse(
                    type="tool_start",
                    tool_use_id=block.get("id", ""),
                    tool=block.get("name", ""),
                    input=block.get("input", {}),
                )
            )

    return results


# Shown in the transcript in place of a tool_result's bytes: the image itself
# is surfaced as an inline conversation artifact (see the bridge's
# materialise-to-artifact step), not as text.
_IMAGE_PLACEHOLDER = "[image output]"


def _extract_image_block(block: dict[str, Any]) -> ToolResultImage | None:
    """Return the clean base64 image from a tool_result ``image`` block, or None.

    Only ``source.type == "base64"`` images are recoverable; anything else
    (a URL ref, a malformed block) yields None so the caller skips it.
    """
    source = block.get("source")
    if not isinstance(source, dict) or source.get("type") != "base64":
        return None
    data = source.get("data")
    if not isinstance(data, str) or not data:
        return None
    media_type = source.get("media_type")
    return ToolResultImage(
        media_type=str(media_type) if media_type else "image/png",
        data_b64=data,
    )


def _looks_inlined_binary(text: str) -> bool:
    """Heuristic: a tool_result string that inlined raw bytes (unrecoverable).

    A well-behaved tool returns text, or a structured ``image`` block (handled
    separately). A few tools instead stuff binary into the string ``content``,
    where it arrives already lossily decoded — NUL bytes and U+FFFD replacement
    chars. Those bytes can't be turned back into an image and would pollute the
    transcript (and, pre-fix, crash the jsonb write), so the caller replaces
    them with a placeholder. Plain text trips neither signal.
    """
    if not text:
        return False
    if "\x00" in text:
        return True
    replacements = text.count("�")
    return replacements >= 8 and replacements / len(text) > 0.02


def _split_tool_result_content(
    raw_content: Any,  # noqa: ANN401 — SDK content: str | list[block]
) -> tuple[str, list[ToolResultImage]]:
    """Split a tool_result's content into display text + recoverable images.

    A list result may interleave ``text`` and ``image`` blocks: text joins into
    the display string, image blocks (clean base64) are extracted for the
    bridge to store as inline artifacts. A non-list result is a plain string;
    if it looks like inlined binary it becomes a placeholder rather than being
    persisted as garbage.
    """
    if isinstance(raw_content, list):
        text_parts: list[str] = []
        images: list[ToolResultImage] = []
        for p in raw_content:
            if not isinstance(p, dict):
                continue
            if p.get("type") == "text":
                text_parts.append(p.get("text", ""))
            elif p.get("type") == "image":
                img = _extract_image_block(p)
                if img is not None:
                    images.append(img)
        text = "\n".join(t for t in text_parts if t)
        if images and not text:
            text = _IMAGE_PLACEHOLDER
        return text, images
    text = str(raw_content)
    if _looks_inlined_binary(text):
        return f"[binary tool output omitted: {len(text)} chars]", []
    return text, []


def _handle_user(data: dict[str, Any]) -> list[ServerMessage]:
    """Handle user messages (tool results).

    A user frame whose ``content`` is a plain string is a person's message the CLI echoes back
    (``isReplay``) — not a tool result, and nothing to forward.
    """
    message = data.get("message", {})
    content = message.get("content", [])
    results: list[ServerMessage] = []

    for block in content if isinstance(content, list) else ():
        if isinstance(block, dict) and block.get("type") == "tool_result":
            text, images = _split_tool_result_content(block.get("content", ""))
            resp = ToolResultResponse(
                type="tool_result",
                tool_use_id=block.get("tool_use_id", ""),
                content=text,
                is_error=block.get("is_error", False),
            )
            if images:
                resp["images"] = images
            results.append(resp)

    return results


def _handle_rate_limit_event(data: dict[str, Any]) -> list[ServerMessage]:
    """Surface rate-limit status so UI can show a banner with reset time."""
    info = data.get("rate_limit_info") or {}
    return [
        RateLimitStatusResponse(
            type="rate_limit_status",
            status=info.get("status", ""),
            rate_limit_type=info.get("rateLimitType", ""),
            resets_at=int(info.get("resetsAt") or 0),
            is_using_overage=bool(info.get("isUsingOverage", False)),
            overage_disabled_reason=info.get("overageDisabledReason") or "",
        )
    ]


def _handle_command_lifecycle(data: dict[str, Any]) -> list[ServerMessage]:
    """The CLI's report on a message written to it with our id (``live_turn_input``)."""
    command_uuid = data.get("command_uuid")
    if not isinstance(command_uuid, str) or not command_uuid:
        return []
    return [CommandLifecycleResponse(
        type="command_lifecycle", command_uuid=command_uuid, state=str(data.get("state") or ""),
    )]


def _turn_complete(data: dict[str, Any]) -> TurnCompleteResponse:
    """The ``turn_complete`` for a finished turn: its own tokens (``token_extractors``), no price."""
    return TurnCompleteResponse(
        type="turn_complete",
        session_id=data.get("session_id", ""),
        duration_ms=data.get("duration_ms", 0),
        usage=extract_claude_usage(data),
    )


def _refused_grant_reason(status: int, body: str) -> str:
    """The OAuth server's own reason when it REFUSED a refresh token, else ``""``.

    Only ``invalid_grant`` is a refusal: the token itself is expired or revoked,
    and no retry of the same token can succeed. Everything else — a 429, a 5xx, a
    changed client id, an unparseable body — says nothing about the token and
    stays retryable, so the ``claude --print`` fallback still gets its chance.
    """
    if status != 400:
        return ""
    try:
        payload = json.loads(body)
    except ValueError:
        return ""
    if not isinstance(payload, dict) or payload.get("error") != "invalid_grant":
        return ""
    description = str(payload.get("error_description") or "").strip()
    return f"{description} (invalid_grant)" if description else "invalid_grant"


def _describe_result_error(data: dict[str, Any]) -> str:
    """Build a DIAGNOSABLE message from a claude ``result`` error frame.

    The stream-json result frame for a failed turn carries a ``subtype``
    (e.g. ``error_during_execution``, ``error_max_turns``) and sometimes an
    ``error`` / ``result`` text and/or ``stderr``. The old fallback collapsed
    all of that to a bare ``"Unknown error"`` — throwing away the only signal
    that makes a claude failure debuggable from the chat. Surface whatever is
    present; when nothing is, still name the subtype + the frame's field keys
    so the next occurrence is diagnosable rather than opaque.

    A ``success`` subtype on an ``is_error`` frame is left out: it is what the
    CLI stamps on a turn that ended in an API error (``terminal_reason:
    "api_error"``), and a person read it as "success — Failed to authenticate…".
    """
    subtype = str(data.get("subtype") or "").strip()
    if subtype == "success":
        subtype = ""
    detail = str(data.get("error") or data.get("result") or "").strip()
    stderr = str(data.get("stderr") or "").strip()
    parts: list[str] = []
    if subtype:
        parts.append(subtype)
    if detail:
        parts.append(detail)
    if stderr and stderr not in detail:
        parts.append(f"stderr: {stderr[:300]}")
    if parts:
        return " — ".join(parts)
    keys = ", ".join(sorted(k for k in data if k != "type")) or "(none)"
    return f"claude returned an error result with no detail (frame fields: {keys})"


def _handle_result(data: dict[str, Any]) -> list[ServerMessage]:
    """Handle final result messages."""
    if data.get("is_error"):
        # A turn that failed still spent what it spent: the error carries the turn's tokens, or a
        # task's token budget would never see the turns that went wrong.
        return [
            ErrorResponse(
                type="error",
                message=_describe_result_error(data),
                code="claude_error",
                usage=extract_claude_usage(data),
            )
        ]

    return [_turn_complete(data)]


#: The stream-json frame types this parser knows. A type missing here is reported as unparsed.
_STREAM_HANDLERS: dict[Any, Callable[[dict[str, Any]], list[ServerMessage] | None]] = {
    "system": _handle_system,
    "stream_event": _handle_stream_event,
    "assistant": _handle_assistant,
    "user": _handle_user,
    "result": _handle_result,
    "rate_limit_event": _handle_rate_limit_event,
    "command_lifecycle": _handle_command_lifecycle,
}


def _passed_by_name(environment: Callable[[], Mapping[str, str]] | None) -> list[str]:
    """``docker exec -e NAME`` for each name a spawn's environment adds (a task's identity, RN-3.1).

    Docker takes each value from its own environment, which the spawn builds
    (``_spawn_environment``) — never from its argv, which any process on the host can read.
    """
    names = environment() if environment is not None else {}
    return [part for name in names for part in ("-e", name)]


@dataclass(frozen=True)
class ExecTarget:
    """Where to run the ``claude`` subprocess (Model B — per-task containers).

    ``None`` exec_target = HOST mode: ``claude`` runs as a direct child of the
    agent process (current/default behavior, local-dev). A non-None target wraps
    every spawn in ``docker exec -i [--workdir <cwd>] <container_name> …`` so the
    worker (and the mentor, which shares the runner) runs INSIDE the task's
    sysbox container. The task worktree is bind-mounted into the container at the
    SAME absolute path, so the host ``project_path`` doubles as the in-container
    ``--workdir`` and ``--mcp-config`` path with no remapping.
    """

    container_name: str


class ClaudeCodeRunner:
    """Manages a Claude CLI subprocess for a single conversation turn.

    Two operational modes (T7.2.b):
    - ``dev_mode=False`` (default) — read-only chat. Tight allowedTools
      whitelist; ``settings.claude_permission_mode`` controls posture.
    - ``dev_mode=True`` — workspace task. ``--permission-mode default``
      is forced; the allowedTools whitelist is dropped so every tool
      use reaches the PreToolUse hook (wired in T7.2.c–e) which routes
      the approve/deny decision through Council UI.
    """

    def __init__(
        self,
        settings: BridgeSettings,
        log: BoundLogger | None = None,
        *,
        model: str = "",
        dev_mode: bool = False,
        oneshot: bool = False,
        council_ambient: bool = False,
        strict_mcp_config: bool = False,
        permission_router: PermissionRouter | None = None,
        question_router: QuestionRouter | None = None,
        permission_decider: PermissionDecider | None = None,
        plan_reviewer: PlanReviewer | None = None,
        exec_target: ExecTarget | None = None,
        policy: ChatPolicy | None = None,
        child_environment: Callable[[], Mapping[str, str]] | None = None,
    ) -> None:
        if oneshot and dev_mode:
            msg = "ClaudeCodeRunner: oneshot and dev_mode are mutually exclusive"
            raise ValueError(msg)
        self._settings = settings
        # The model this runner's caller resolved (a workspace task's model). Empty
        # means "the caller will name one on every turn" — the AI chat always does,
        # and a turn that names none falls back to ``DEFAULT_CLAUDE_MODEL``.
        self._model = model
        self._log = log or logger
        self._process: asyncio.subprocess.Process | None = None
        self._last_stderr: str = ""
        # The OAuth server's own words when it REFUSED this turn's refresh
        # (``invalid_grant``) — a verdict, not a transient. Reset at the start of
        # every pre-turn check, so it describes the current sign-in only.
        self._refresh_rejection: str = ""
        # Council ON via the host's ambient MCP config (user-scope
        # ~/.claude.json) instead of an explicit --mcp-config file. Set by the
        # host bridge (session_manager); the VM agent leaves it False and passes
        # an explicit mcp_config_path. Threaded into build_claude_command so the
        # runner neither passes --mcp-config nor --strict-mcp-config.
        self._council_ambient = council_ambient
        # Pin the spawned claude to the explicit ``--mcp-config`` (adds
        # ``--strict-mcp-config``), ignoring the ambient admin server. Set by the
        # host chat runner (session_manager) whose mcp_config_path is a
        # per-dialog-user config. The VM agent leaves it False.
        self._strict_mcp_config = strict_mcp_config
        self._dev_mode = dev_mode
        self._oneshot = oneshot
        self._permission_router = permission_router
        # Mode 5 control protocol: resolves UI ``answer_question`` envelopes for
        # AskUserQuestion / plan-approval. None until the control-protocol path
        # is wired (the can_use_tool question handler registers futures here).
        self._question_router = question_router
        # Mode 5 injected collaborators (provided by council-agent): the
        # server-side permission authority (static policy + mentor) and the
        # advisory plan reviewer (mentor note shown to the human).
        self._permission_decider = permission_decider
        self._plan_reviewer = plan_reviewer
        # Model B: when set, every claude spawn is wrapped in ``docker exec``
        # into the task's per-task sysbox container. None = host mode (default).
        self._exec_target = exec_target
        # Mode 5 PERSISTENT control-protocol session (approach A): one long-lived
        # claude process per TASK across many turns (no respawn, no --resume).
        # ``--input-format stream-json`` makes claude wait for the next user
        # message after each turn's ``result``, so we keep the process and stream
        # each turn into it. Created lazily on the first control-protocol turn,
        # torn down by :meth:`close` (dispatcher, on task teardown).
        self._cp_session: ControlProtocolSession | None = None
        self._cp_process: asyncio.subprocess.Process | None = None
        self._cp_stderr_task: asyncio.Task[None] | None = None
        self._cp_stderr_chunks: list[bytes] = []
        self._cp_out_queue: asyncio.Queue[ServerMessage | None] | None = None
        # True only while a turn's events are being consumed — the window in
        # which ``interject`` can hand the human's words to the live session.
        self._cp_turn_active: bool = False
        self._cp_mode: str = ""  # the permission mode the live session is in
        # claude's session id, sniffed from the live session's ``session_started``
        # event. Survives ``close()`` so that a RESPAWN (process crash /
        # idle-timeout wedge) recovers the conversation via ``--resume`` — the
        # session is on disk (no --no-session-persistence). Empty until the first
        # session_started lands.
        self._cp_session_id: str = ""
        # The chat session's policy: profile (analyst / operator), scratch
        # directory, friendly projects. The SAME object was used to build
        # ``permission_decider`` above, which is what keeps the system prompt
        # this runner writes and the gate that enforces it in agreement. ``None``
        # (dev/workspace mode, council-agent) → the default analyst posture.
        self._policy = policy or ChatPolicy()
        # What the spawned claude's HOOKS speak as, called at every spawn: for a chat turn the
        # dialog user's token and the dialog's session (`dialog_hook_environment`); for a workspace
        # task's worker and mentor the task owner's token and git identity (RN-3.1). None keeps
        # the spawner's own environment.
        self._child_environment = child_environment

    @property
    def dev_mode(self) -> bool:
        """``True`` for workspace task runners (T7.2.b)."""
        return self._dev_mode

    @property
    def interactive(self) -> bool:
        """``True`` when this runner drives the bidirectional control protocol.

        The control protocol REQUIRES both human-routing collaborators — the
        ``question_router`` (AskUserQuestion / plan answers) and the
        ``permission_decider`` (server-side allow/deny) — so their joint
        presence IS the invariant that a turn can run over it. Two callers
        inject them:

          * workspace task runner (``dev_mode=True``) — PERSISTENT session per
            task, ``--resume`` recovery;
          * AI Chat runner (``dev_mode=False``) — ONE-SHOT session per turn,
            replay context, torn down at end-of-turn (``persistent`` follows
            ``dev_mode``).

        A runner without the collaborators (commit-draft one-shot, the Track-B
        eval control arm) stays on the legacy ``claude -p`` path.
        """
        return (
            self._question_router is not None
            and self._permission_decider is not None
        )

    @property
    def oneshot(self) -> bool:
        """``True`` for one-shot text-only runs (commit-message draft).

        Suppresses the analyst system prompt and the ``--allowedTools``
        whitelist so the model produces a single prose response with
        no tool calls. See ``build_claude_command`` for the full
        rationale.
        """
        return self._oneshot

    @property
    def permission_router(self) -> PermissionRouter | None:
        """The :class:`PermissionRouter` resolving ``answer_permission``
        envelopes (T7.2.f). ``None`` for read-only chat runners."""
        return self._permission_router

    @property
    def question_router(self) -> QuestionRouter | None:
        """The :class:`QuestionRouter` resolving ``answer_question`` envelopes
        (Mode 5). ``None`` until the control-protocol path is wired."""
        return self._question_router

    @property
    def last_stderr(self) -> str:
        """Stderr output from the most recent run() call."""
        return self._last_stderr

    @property
    def is_running(self) -> bool:
        return self._process is not None and self._process.returncode is None

    def _credentials_path(self) -> Path:
        """Path to the Claude Code OAuth credentials file."""
        if self._settings.claude_credentials_path:
            return Path(self._settings.claude_credentials_path)
        return Path.home() / ".claude" / ".credentials.json"

    def _spawn_environment(self) -> dict[str, str]:
        """The environment of a turn's ``claude``: the bridge's own, plus who its hooks speak as.

        Only the identity a spawner was handed is laid over it (`child_environment`); a runner
        without one spawns exactly as before. Asked at each spawn, not once, because the token in it
        is minted for the turn.
        """
        environment = os.environ.copy()
        if self._child_environment is not None:
            environment.update(self._child_environment())
        return environment

    def _wrap_exec(
        self, cmd: list[str], *, cwd: str | None,
    ) -> tuple[list[str], str | None]:
        """Resolve the actual argv + Popen cwd for a ``claude`` spawn.

        HOST mode (no exec_target): return ``cmd`` unchanged + ``cwd`` so the
        process is a direct child running in the worktree. CONTAINER mode
        (Model B): wrap as ``docker exec -i [--workdir <cwd>] <container> <cmd>``
        and drop the Popen cwd (``docker`` runs wherever; ``--workdir`` sets the
        in-container cwd). ``-i`` keeps stdin open for the stream-json control
        protocol; stdout/stderr pipes ride the exec channel unchanged. The
        worktree is mounted at the same path in the container, so ``cwd`` (a host
        path) is also the correct in-container ``--workdir``.
        """
        if self._exec_target is None:
            return cmd, cwd
        # The worker runs as ROOT inside the per-task sysbox container (the image's
        # PID1 is systemd as root). Once a plan is approved the worker turn uses
        # ``--permission-mode bypassPermissions`` (== ``--dangerously-skip-permissions``),
        # which claude REFUSES under euid==0 ("cannot be used with root/sudo
        # privileges") unless ``IS_SANDBOX=1`` marks a known sandbox. Without it every
        # execute-mode worker turn dies rc=1 with ZERO events. The sysbox container IS
        # an unprivileged sandbox (that's the whole Model B isolation), so the flag
        # only relaxes claude's host-oriented root guard — it does not weaken real
        # isolation. ``-e`` must precede the container name in ``docker exec`` argv.
        # Whom the task's claude acts as (RN-3.1) rides in by name (`_passed_by_name`).
        argv = ["docker", "exec", "-i", "-e", "IS_SANDBOX=1", *_passed_by_name(self._child_environment)]
        if cwd:
            argv += ["--workdir", cwd]
        argv += [self._exec_target.container_name, *cmd]
        return argv, None

    def _oauth_expires_at_ms(self) -> int:
        """Read ``claudeAiOauth.expiresAt`` (epoch ms) from the creds file.

        Returns 0 when the file is absent/unreadable, when there is no
        ``claudeAiOauth`` block (API-key mode), or when ``expiresAt`` is
        missing/unparseable — i.e. "no OAuth token to reason about".
        """
        try:
            data = json.loads(self._credentials_path().read_text())
        except (OSError, ValueError):
            return 0
        oauth = data.get("claudeAiOauth")
        if not isinstance(oauth, dict):
            return 0
        try:
            return int(oauth.get("expiresAt", 0))
        except (TypeError, ValueError):
            return 0

    def _oauth_refresh_token_present(self) -> bool:
        """Whether the creds file holds a non-empty ``claudeAiOauth.refreshToken``.

        Distinguishes a RECOVERABLE expiry (refresh token present → the direct
        endpoint or a ``claude --print`` probe can mint a fresh access token)
        from an UNRECOVERABLE one (no/empty refresh token → nothing headless can
        do; only an interactive re-login restores service). A failed refresh can
        leave ``refreshToken`` as an empty string, so guard on emptiness, not
        just key presence.
        """
        try:
            data = json.loads(self._credentials_path().read_text())
        except (OSError, ValueError):
            return False
        oauth = data.get("claudeAiOauth")
        if not isinstance(oauth, dict):
            return False
        token = oauth.get("refreshToken")
        return isinstance(token, str) and bool(token)

    def signin_problem(self) -> str:
        """Why the Claude sign-in this runner uses cannot work, or ``""``.

        What this does not do: decide anything. It is the bridge's own evidence —
        the refusal the OAuth server gave this turn's refresh, else the shape of the
        credentials file (``oauth_health``) — offered to whoever words a failure
        for a person. ``""`` means "nothing here says so", not "healthy": a grant
        revoked server-side while the file still looks valid is visible only in
        the error ``claude`` returns.

        The refusal is checked first because it wins a race the file loses: claude
        clears the file AFTER its own refresh is refused, and the chat reads this
        the moment claude's error arrives.
        """
        if self._refresh_rejection:
            return f"Anthropic refused to renew the stored sign-in ({self._refresh_rejection})"
        return credentials_unrecoverable_reason(path=self._credentials_path())

    def needs_reauth(self) -> bool:
        """True when an interactive sign-in is required — the agent has no usable
        Claude OAuth login. Public so the orchestrator (council-agent
        ``run_prompt``) can gate the chat-link sign-in BEFORE the turn (incl. the
        mentor AUGMENT step) and surface it via the UI.

        True when: the creds file is MISSING / unreadable / has no token (= not
        logged in), OR the token is expired/near-expiry AND there's no refresh
        token to recover it. False when the CLI signs with a key or a gateway token
        (``oauth_health.static_credential``), when the token is healthy, when a
        refresh token can recover it, or when the feature is off.
        """
        if not self._settings.claude_reauth_enabled:
            return False
        if static_credential(os.environ, beside=self._credentials_path()):
            return False  # nothing to log into: the CLI never uses the sign-in
        exp_ms = self._oauth_expires_at_ms()
        if exp_ms <= 0:
            # No usable OAuth token at all: creds file missing, unreadable (e.g.
            # written root-owned by the worker container — the host service user
            # can't read it), or no ``expiresAt``. The agent is NOT logged in →
            # show the sign-in card. (Previously returned False, so a missing /
            # unreadable creds file silently produced NO card.)
            return True
        buffer_ms = self._settings.claude_token_refresh_buffer_seconds * 1000
        if exp_ms - int(time.time() * 1000) > buffer_ms:
            return False  # healthy
        return not self._oauth_refresh_token_present()

    async def drive_chat_reauth(self) -> AsyncIterator[ServerMessage]:
        """Interactive re-login surfaced in the workspace chat.

        Drives ``claude auth login``, relays its sign-in URL as a
        ``question_raised`` card (``kind="reauth"``), awaits the code the user
        pastes back, feeds it to the CLI's stdin, and lets the CLI exchange it for
        fresh creds (with a refresh token). On success the caller's turn continues
        with a valid token; on failure a warning is surfaced and the turn proceeds
        (and fails with a clear 401). Serialised per creds file so concurrent
        dead-token turns don't spawn competing login processes.

        Driven by the orchestrator (``run_prompt``) via the UI ``send`` BEFORE the
        turn — so the card reaches the user even when the dead token is first hit
        by the internal mentor AUGMENT step.
        """
        if self._question_router is None:
            return  # no human channel to drive the flow
        lock = _reauth_lock_for(str(self._credentials_path()))
        # NON-blocking acquire: if a sign-in card is already open in another turn
        # and awaiting the code, the lock is held for the whole human round-trip.
        # Do NOT block this turn silently (the "new task hangs with no card, no
        # error" bug) or spawn a second ``claude auth login`` — tell the user to
        # finish the open card and return. ~0 timeout = try-acquire without the
        # ``lock.locked()`` TOCTOU race.
        try:
            await asyncio.wait_for(lock.acquire(), timeout=0.05)
        except TimeoutError:
            # NOT "resend your message": since ADR-069 the turn is DEFERRED
            # rather than finished, so Council keeps the prompt and re-offers it
            # by itself. Telling the person to resend would invite a duplicate
            # of work that is already queued.
            yield WarningResponse(
                type="warning", code="reauth_in_progress",
                message="Claude needs a sign-in, and the card is open in another "
                        "task. Finish it there — this message is waiting and will "
                        "run on its own once you are signed in.",
            )
            return
        try:
            if not self.needs_reauth():
                return  # another turn already re-authenticated while we waited
            async for msg in self._run_reauth_login():
                yield msg
        finally:
            lock.release()

    async def _spawn_reauth_login(self) -> asyncio.subprocess.Process | None:
        """Spawn ``claude auth login`` on the HOST; None when the spawn failed.

        Host-side — NOT via ``_wrap_exec`` into the task container. ``claude``'s
        logged-in state is SPLIT: the token in ``~/.claude/.credentials.json``
        AND the account marker in ``~/.claude.json`` (at the $HOME ROOT — NOT
        inside the mounted ``~/.claude`` dir). The mentor + host ``claude`` read
        the HOST home; a container login lands the account marker only in the
        container, leaving the host "Not logged in · Please run /login" even
        with fresh creds. Canonical login is host-side as the service user
        (install-council-agent.sh); the worker container picks the creds up via
        the mounted ``~/.claude`` dir.
        """
        argv = [self._settings.claude_binary, "auth", "login", "--claudeai"]
        try:
            return await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                cwd=None,
                env=os.environ.copy(),
            )
        except Exception as exc:  # noqa: BLE001 — best-effort; never crash the turn
            self._log.warning("chat re-auth: failed to spawn login", error=str(exc))
            return None

    async def _submit_reauth_code(
        self, proc: asyncio.subprocess.Process, code: str, budget: float,
    ) -> bool:
        """Feed the code to the login process and report whether creds landed."""
        if proc.stdin is None or proc.returncode is not None:
            return False
        proc.stdin.write((code + "\n").encode())
        with contextlib.suppress(Exception):
            await proc.stdin.drain()
        with contextlib.suppress(Exception):
            proc.stdin.close()
        exchange = min(
            float(self._settings.claude_reauth_exchange_timeout_seconds),
            max(budget, 1.0),
        )
        try:
            await asyncio.wait_for(proc.wait(), timeout=exchange)
        except TimeoutError:
            self._log.warning("chat re-auth: token exchange timed out")
        # The CLI writes the fresh creds THEN exits; judging success on a single
        # read taken the instant ``proc.wait()`` returns races the write (false
        # "token still invalid"). Poll briefly until it lands.
        deadline = time.time() + self._settings.claude_reauth_verify_seconds
        while not self._reauth_succeeded() and time.time() < deadline:
            await asyncio.sleep(0.3)
        return self._reauth_succeeded()

    async def _run_reauth_login(self) -> AsyncIterator[ServerMessage]:
        """Drive the sign-in until it works, the attempts run out, or time does.

        One paste used to be the whole flow: a mistyped or mispasted value went
        straight to the CLI, burnt the exchange timeout, killed the login
        process and ended the turn — with the only explanation in a warning the
        UI never rendered. So the card is now a conversation. A value that
        cannot be a code is refused BEFORE the CLI sees it, which costs nothing
        and leaves the same login process parked on stdin, so the next card is
        a genuine second chance rather than a fresh 60-second failure.
        """
        assert self._question_router is not None
        deadline = time.time() + self._settings.claude_reauth_wait_seconds
        attempts_left = max(1, self._settings.claude_reauth_max_attempts)
        proc: asyncio.subprocess.Process | None = None
        url = ""
        # Carried into the NEXT card so the person reads why the last paste was
        # refused right where they are about to try again.
        last_error = ""
        try:
            while attempts_left > 0:
                remaining = deadline - time.time()
                if remaining <= 0:
                    break
                if proc is None:
                    proc = await self._spawn_reauth_login()
                    if proc is None:
                        yield WarningResponse(
                            type="warning", code="reauth_spawn_failed",
                            message="Could not start the sign-in flow on the VM.",
                        )
                        return
                    url = await self._read_reauth_url(proc)
                    if not url:
                        self._log.warning("chat re-auth: no sign-in URL produced")
                        yield WarningResponse(
                            type="warning", code="reauth_no_url",
                            message="Sign-in flow did not produce a URL.",
                        )
                        return

                attempts_left -= 1
                qid = f"reauth_{uuid.uuid4().hex[:12]}"
                self._log.info(
                    "chat re-auth: sign-in URL surfaced; awaiting code",
                    attempts_left=attempts_left,
                )
                yield QuestionRaisedResponse(
                    type="question_raised", question_id=qid,
                    question=json.dumps({
                        "kind": "reauth",
                        "authorize_url": url,
                        "reason": "Claude sign-in expired. Sign in and paste the "
                                  "code to continue.",
                        "hint": _REAUTH_CODE_HINT,
                        "error": last_error,
                    }),
                )
                try:
                    answer = await self._question_router.await_answer(
                        question_id=qid, timeout=max(deadline - time.time(), 1.0),
                    )
                except TimeoutError:
                    self._log.warning(
                        "chat re-auth: timed out awaiting the user's code",
                    )
                    yield QuestionOutcomeResponse(
                        type="question_outcome", question_id=qid, status="expired",
                        message="Sign-in timed out.",
                    )
                    yield WarningResponse(
                        type="warning", code="reauth_timeout",
                        message="Sign-in timed out. Send your message again to retry.",
                    )
                    return

                try:
                    code = _validate_reauth_code(
                        _parse_reauth_code(answer), authorize_url=url,
                    )
                except ReauthCodeRejected as rejected:
                    self._log.warning(
                        "chat re-auth: pasted value refused",
                        reason=rejected.code, attempts_left=attempts_left,
                    )
                    yield QuestionOutcomeResponse(
                        type="question_outcome", question_id=qid,
                        status="rejected", message=rejected.message,
                    )
                    if attempts_left <= 0 or time.time() >= deadline:
                        yield WarningResponse(
                            type="warning", code=rejected.code,
                            message=rejected.message,
                        )
                        return
                    # The CLI never saw it — same process, same URL, ask again.
                    last_error = rejected.message
                    continue

                yield QuestionOutcomeResponse(
                    type="question_outcome", question_id=qid, status="checking",
                    message="Checking the sign-in code…",
                )
                if await self._submit_reauth_code(
                    proc, code, budget=deadline - time.time(),
                ):
                    self._log.info("chat re-auth: completed — fresh token written")
                    yield QuestionOutcomeResponse(
                        type="question_outcome", question_id=qid,
                        status="accepted", message="Signed in.",
                    )
                    # No terminal event — the caller's turn continues with the
                    # fresh token (auto-resume).
                    return

                # The code reached the CLI and did not work: that login process
                # is spent, so a retry needs a fresh one (and a fresh URL).
                self._log.warning("chat re-auth: token still invalid after exchange")
                last_error = (
                    "That code was not accepted. " + _REAUTH_CODE_HINT
                )
                yield QuestionOutcomeResponse(
                    type="question_outcome", question_id=qid,
                    status="rejected", message=last_error,
                )
                await self._terminate_reauth_proc(proc)
                proc = None
                url = ""

            yield WarningResponse(
                type="warning", code="reauth_failed",
                message=(
                    (last_error + " ") if last_error else ""
                ) + "Sign-in did not complete — send your message again to retry.",
            )
        finally:
            if proc is not None:
                await self._terminate_reauth_proc(proc)

    async def _read_reauth_url(self, proc: asyncio.subprocess.Process) -> str:
        """Read ``claude auth login`` stdout until the sign-in URL line, bounded."""
        if proc.stdout is None:
            return ""
        deadline = time.time() + self._settings.claude_reauth_url_read_seconds
        while time.time() < deadline:
            try:
                line = await asyncio.wait_for(
                    proc.stdout.readline(), timeout=max(0.1, deadline - time.time()),
                )
            except TimeoutError:
                break
            if not line:
                break  # EOF
            url = _extract_authorize_url(line.decode("utf-8", "replace"))
            if url:
                return url
        return ""

    def _reauth_succeeded(self) -> bool:
        """Creds now hold a usable refresh token and a future expiry."""
        return (
            self._oauth_refresh_token_present()
            and self._oauth_expires_at_ms() > int(time.time() * 1000)
        )

    @staticmethod
    async def _terminate_reauth_proc(proc: asyncio.subprocess.Process) -> None:
        """Best-effort teardown of the login subprocess on every exit path."""
        if proc.returncode is not None:
            return
        with contextlib.suppress(Exception):
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except (TimeoutError, ProcessLookupError):
            with contextlib.suppress(Exception):
                proc.kill()

    async def _refresh_oauth_token_directly(self) -> bool:
        """Refresh the Claude OAuth token WITHOUT spawning ``claude``.

        Posts the stored ``refreshToken`` to Anthropic's OAuth token
        endpoint (the same exchange Claude Code performs internally) and
        writes the new ``accessToken`` / ``refreshToken`` / ``expiresAt``
        back into the credentials file.  Deterministic and fast — immune
        to the CLI's headless flakiness (MCP-init hangs, tty quirks, the
        ``$HOME``-root ``.claude.lock``).  Best-effort: returns ``False``
        on any failure (disabled, no creds / refresh token, HTTP or parse
        error, write error) so the caller falls back to the ``claude
        --print`` probe loop.  stdlib only, so it works in the minimal
        council-agent venv (no httpx).
        """
        if not self._settings.claude_token_direct_refresh_enabled:
            return False
        path = self._credentials_path()
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            return False
        oauth = data.get("claudeAiOauth")
        if not isinstance(oauth, dict):
            return False  # API-key mode / unexpected shape
        refresh_token = oauth.get("refreshToken")
        if not isinstance(refresh_token, str) or not refresh_token:
            return False

        payload = json.dumps(
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": self._settings.claude_oauth_client_id,
            },
        ).encode("utf-8")

        def _post() -> dict[str, Any] | None:
            req = urllib.request.Request(  # noqa: S310 — fixed https token endpoint
                self._settings.claude_oauth_token_url,
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    # Cloudflare blocks the default Python-urllib UA (1010).
                    "User-Agent": self._settings.claude_oauth_user_agent,
                },
                method="POST",
            )
            # IPv4-pinned at the connection level (see ``_ipv4_urlopen`` and
            # the module note) so the OAuth endpoint never tries an
            # unreachable IPv6 route — without mutating the process-global
            # ``socket.getaddrinfo``.
            try:
                with _ipv4_urlopen(
                    req, timeout=self._settings.claude_oauth_http_timeout_seconds,
                ) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                detail = ""
                with contextlib.suppress(Exception):
                    detail = exc.read().decode("utf-8", "replace")[:200]
                self._log.warning(
                    "direct OAuth refresh rejected", status=exc.code, detail=detail,
                )
                self._refresh_rejection = _refused_grant_reason(exc.code, detail)
                return None
            except Exception as exc:  # noqa: BLE001 — best-effort; fall back to CLI probe
                self._log.warning("direct OAuth refresh request failed", error=str(exc))
                return None

        resp = await asyncio.to_thread(_post)
        if not isinstance(resp, dict):
            return False
        access_token = resp.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            return False

        oauth["accessToken"] = access_token
        new_refresh = resp.get("refresh_token")
        if isinstance(new_refresh, str) and new_refresh:
            oauth["refreshToken"] = new_refresh
        try:
            expires_in = int(resp.get("expires_in", 0))
        except (TypeError, ValueError):
            expires_in = 0
        if expires_in > 0:
            oauth["expiresAt"] = int(time.time() * 1000) + expires_in * 1000
        data["claudeAiOauth"] = oauth

        # Atomic write preserving 0600.  The agent runs as the file's owner,
        # so the temp file is council-agent-owned; rename(2) is atomic.
        tmp = path.with_name(path.name + ".tmp")
        try:
            tmp.write_text(json.dumps(data))
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except OSError as exc:
            self._log.warning("direct OAuth refresh: write failed", error=str(exc))
            with contextlib.suppress(OSError):
                tmp.unlink()
            return False
        return True

    async def _ensure_oauth_token_fresh(self, model: str) -> None:
        """Refresh an expired Claude OAuth token BEFORE spawning the turn.

        Claude Code refreshes OAuth lazily and racily: the first
        ``claude -p`` after expiry fires its inference with the stale
        access_token in parallel with kicking off the refresh, so
        Anthropic 401s it (the workspace 401-after-idle bug; see the
        ``auth-retry-guard`` saga in the knowledge base). We pre-empt it:
        when the credentials file's ``expiresAt`` is within
        ``claude_token_refresh_buffer_seconds`` of now (or already past),
        DRIVE a throwaway ``claude --print`` to trigger the refresh and
        wait until ``expiresAt`` advances past the turn's start — so the
        real turn always begins with a valid token.

        The trigger is racy: a single probe only refreshes the token some
        of the time (verified on the VM — a probe can return a canned
        greeting with no API call, hence no refresh). So we RETRY the
        probe up to ``claude_token_refresh_max_attempts``, bounded by the
        total ``claude_token_refresh_wait_seconds`` budget, until the creds
        file's ``expiresAt`` actually advances.

        On-demand at dispatch — NOT a background timer — so it is
        restart-proof and idle-proof. No-op (a single file read) when the
        token is healthy or in API-key mode (no OAuth credentials file /
        no ``expiresAt``). Best-effort: if no probe lands within budget it
        returns so the turn still proceeds — council-agent's post-turn 401
        auto-retry is the backstop.
        """
        self._refresh_rejection = ""
        if not self._settings.claude_token_autorefresh_enabled:
            return
        now_ms = int(time.time() * 1000)
        exp_ms = self._oauth_expires_at_ms()
        if exp_ms <= 0:
            return  # API-key mode or not yet authenticated — nothing to refresh
        buffer_ms = self._settings.claude_token_refresh_buffer_seconds * 1000
        if exp_ms - now_ms > buffer_ms:
            return  # token healthy — the common path, one file read

        # UNRECOVERABLE without a refresh token: the direct endpoint needs one,
        # and a headless ``claude --print`` probe cannot perform an interactive
        # login. Burning the whole refresh budget on futile probes EVERY turn
        # (~150s each) just hides the real problem behind a generic 401/403.
        # Surface a clear, distinct operator signal instead and return fast.
        if not self._oauth_refresh_token_present():
            self._log.error(
                "claude OAuth credentials unrecoverable — access token expired "
                "and no refresh token present; re-authentication required "
                "(`claude auth login` as the service user on this host, or set "
                "ANTHROPIC_API_KEY)",
                remaining_seconds=round((exp_ms - now_ms) / 1000),
            )
            return

        self._log.info(
            "claude OAuth token expired/near-expiry — refreshing before turn",
            remaining_seconds=round((exp_ms - now_ms) / 1000),
        )

        # ROBUST primary: refresh via Anthropic's token endpoint directly —
        # no ``claude`` subprocess, so it can't hang on MCP init / tty / the
        # $HOME-root lock.  Deterministic; returns as soon as the new token
        # is written.
        if await self._refresh_oauth_token_directly() and self._oauth_expires_at_ms() > now_ms:
            self._log.info("claude OAuth token refreshed before turn (direct endpoint)")
            return
        if self._refresh_rejection:
            # The server said no to THIS refresh token. A `claude --print` probe
            # would present the same token and be refused the same way — and
            # claude clears both tokens from the credentials file when that
            # happens (measured on 2.1.276), so the probes only cost the person
            # ~30 s and turn an expired sign-in into a wiped one. The turn still
            # runs: claude reports the failure itself, in under a second.
            self._log.error(
                "claude OAuth refresh refused — sign-in required; skipping the "
                "claude --print probes, they would be refused the same way",
                reason=self._refresh_rejection,
            )
            return

        # Fallback: drive the CLI's own lazy refresh by spawning throwaway
        # ``claude --print`` probes (retried, since that trigger is racy).
        # Only reached if the direct refresh couldn't run (endpoint changed,
        # missing refresh token, transient HTTP failure).
        deadline = time.time() + self._settings.claude_token_refresh_wait_seconds
        attempts = 0
        while (
            attempts < self._settings.claude_token_refresh_max_attempts
            and time.time() < deadline
        ):
            attempts += 1
            await self._run_token_refresh_probe(model)
            # The refresh may land in-process (during the probe) or be
            # written asynchronously just after it exits — re-check
            # immediately, then poll briefly before spending another probe.
            for _ in range(_PROBE_SETTLE_TICKS):
                if self._oauth_expires_at_ms() > now_ms:
                    self._log.info(
                        "claude OAuth token refreshed before turn",
                        attempts=attempts,
                    )
                    return
                if time.time() >= deadline:
                    break
                await asyncio.sleep(1.0)
        self._log.warning(
            "claude OAuth token refresh not observed within budget — proceeding; "
            "if the token is still expired the turn fails with claude's own "
            "authentication error",
            attempts=attempts,
        )

    async def _run_token_refresh_probe(self, model: str) -> None:
        """Run one throwaway ``claude --print`` to trigger the OAuth refresh.

        Uses a real completion prompt (``_TOKEN_REFRESH_PROMPT``) rather
        than a bare ``ok`` so a genuine API call happens — the 401-then-
        refresh path that actually writes a new token. Output is discarded
        and failures are swallowed; this is best-effort and must never
        block or break the turn.
        """
        probe_cmd = [
            self._settings.claude_binary, "--print", _TOKEN_REFRESH_PROMPT,
            # The turn's own model: a probe asking for a model this installation
            # does not serve would fail for a reason that has nothing to do with the
            # token, and the refresh would never happen.
            "--model", model,
        ]
        # Refresh the token where claude actually runs — inside the task
        # container in Model B (no workdir needed for a --print probe).
        argv, _ = self._wrap_exec(probe_cmd, cwd=None)
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                stdin=asyncio.subprocess.DEVNULL,
                env=os.environ.copy(),
            )
        except Exception as exc:  # noqa: BLE001 — best-effort; never block the turn
            self._log.warning("token-refresh probe failed to spawn", error=str(exc))
            return
        try:
            await asyncio.wait_for(
                proc.wait(),
                timeout=self._settings.claude_token_refresh_probe_timeout_seconds,
            )
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()

    async def _run_turn_control_protocol(
        self,
        *,
        message: str,
        project_path: str,
        session_id: str | None,
        mcp_config_path: str,
        attachment_paths: list[tuple[str, str, str]] | None,
        system_prompt_override: str,
        permission_mode_override: str,
        model: str,
        persistent: bool = True,
        project_name: str = "",
    ) -> AsyncIterator[ServerMessage]:
        """Mode 5 turn: drive claude over the bidirectional control protocol.

        Spawns ``claude --input-format stream-json --permission-prompt-tool
        stdio`` with ``stdin=PIPE``, sends the ``initialize`` handshake + the
        user message over stdin, and answers every ``can_use_tool`` (incl.
        AskUserQuestion / ExitPlanMode) via the injected dispatcher. Stream
        events and the dispatcher's ``question_raised`` emissions are merged
        onto one output queue and yielded to the caller (run_prompt).

        ``persistent`` (workspace, default): the session + process STAY ALIVE
        across turns (``--resume`` recovery on a crash/wedge). ``persistent=False``
        (AI Chat): the session is torn down at end-of-turn — each chat turn is a
        fresh, self-contained control-protocol process whose context comes from
        the replayed transcript (or an explicit per-conversation ``--resume``),
        never the carried live session id. That keeps one runner safe to serve
        many conversations and leaves no cross-restart state to recover.
        """
        if self._question_router is None or self._permission_decider is None:
            msg = (
                "control protocol requires question_router + permission_decider "
                "to be injected (council-agent runner_factory). "
                f"(question_router={self._question_router is not None}, "
                f"permission_decider={self._permission_decider is not None})"
            )
            raise RuntimeError(msg)

        effective_message = apply_attachment_tags(message, attachment_paths)
        # Permission mode by posture: the workspace worker runs the model-specific
        # dev mode (auto/bypass); the read-only chat keeps its configured mode
        # (default) — the read-only --allowedTools + decider are what gate it.
        if permission_mode_override:
            effective_mode = permission_mode_override
        elif self._dev_mode:
            effective_mode = _select_dev_mode_permission_mode()
        else:
            effective_mode = self._settings.claude_permission_mode
        await self._ensure_cp_session(
            project_path=project_path,
            model=model,
            mcp_config_path=mcp_config_path,
            system_prompt_override=system_prompt_override,
            initial_mode=effective_mode,
            # Recovery: ``session_id`` is the conversation's claude session
            # (workspace: state-service DB; chat fast path: _conversation_sessions).
            # Used as the ``--resume`` target when spawning fresh. The chat
            # (persistent=False) spawns fresh EVERY turn, so this is its sole
            # resume target — never the carried live id (which would bleed one
            # conversation's context into the next on the shared runner).
            recover_session_id=session_id or "",
            persistent=persistent,
            project_name=project_name,
        )
        session = self._cp_session
        assert session is not None

        # Switch the permission mode in-session if this turn needs a different one
        # (e.g. the plan turn ran in ``plan`` mode, the execute turn needs the
        # default) — a set_permission_mode control_request, NOT a respawn.
        if effective_mode != self._cp_mode:
            await session.set_permission_mode(effective_mode)
            self._cp_mode = effective_mode

        out_queue: asyncio.Queue[ServerMessage | None] = asyncio.Queue()
        self._cp_out_queue = out_queue  # the can_use_tool handler emits here

        async def _drive_turn() -> None:
            try:
                # events() reads ONE turn (stops at the terminal ``result``) — the
                # persistent process then waits for the next user message. Its
                # deferred-resultless guard protects against a content-less leading
                # result (``--resume`` echo / retry artifact) ending the turn
                # before the real answer (answer-loss bug).
                async for ev in session.events():
                    await out_queue.put(ev)
            finally:
                await out_queue.put(None)  # sentinel — this turn's events done

        await session.open_turn(effective_message)  # opens the window ``interject`` speaks into
        self._cp_turn_active = True
        driver = asyncio.create_task(_drive_turn())

        turn_wedged = False
        try:
            while True:
                item = await out_queue.get()
                if item is None:
                    break  # turn finished (result / EOF / idle-timeout)
                evt: Any = item  # the ServerMessage union — read dynamic keys freely
                # The interjection window already closed in the read that decided this
                # terminal (``live_turn_input``); this flag is what ``cancel`` asks.
                if evt.get("type") in ("turn_complete", "error"):
                    self._cp_turn_active = False
                if evt.get("type") == "error" and evt.get("code") == "stdout_timeout":
                    turn_wedged = True
                # Capture claude's session id so a respawn after a crash / wedge
                # can recover the conversation via --resume.
                elif evt.get("type") == "session_started" and evt.get("session_id"):
                    self._cp_session_id = str(evt["session_id"])
                yield item
        except asyncio.CancelledError:
            # Cancel the in-flight turn WITHOUT tearing down the persistent
            # session — the task continues on its next message.
            with contextlib.suppress(Exception):
                await session.interrupt()
            raise
        finally:
            self._cp_turn_active = False
            driver.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await driver
            if self._cp_stderr_chunks:
                self._last_stderr = b"".join(self._cp_stderr_chunks).decode(
                    "utf-8", errors="replace",
                )
            # Persistent (workspace): the process + session STAY ALIVE for the
            # next turn — UNLESS the turn wedged (idle-timeout), in which case the
            # session is unrecoverable and must be respawned next turn.
            # One-shot (chat): ALWAYS tear down — each turn is a fresh,
            # self-contained process; nothing is kept warm on the shared runner.
            if not persistent:
                await self.close()
            elif turn_wedged:
                self._log.warning("control-protocol turn wedged — closing session")
                await self.close()

    async def _set_cp_mode(self, mode: str) -> None:
        """Switch the live session's permission mode. Plan approval calls this with
        ``""`` to LEAVE ``plan`` mode for the worker's normal (free) execution mode
        — the worker then implements without per-action prompts; the mentor reviews
        the result asynchronously (review-steer), it does NOT block each action.
        No-op without a live session or when already in the target mode."""
        session = self._cp_session
        if session is None:
            return
        target = mode or _select_dev_mode_permission_mode()
        if target and target != self._cp_mode:
            await session.set_permission_mode(target)
            self._cp_mode = target

    async def _ensure_cp_session(
        self,
        *,
        project_path: str,
        model: str,
        mcp_config_path: str,
        system_prompt_override: str,
        initial_mode: str,
        recover_session_id: str = "",
        persistent: bool = True,
        project_name: str = "",
    ) -> None:
        """Spawn the control-protocol claude + handshake on first use.

        Reuses a live session; respawns if the prior process died (crash /
        idle-timeout teardown). On a (re)spawn, RECOVERS the conversation via
        ``--resume`` when a session id is known.

        Persistent (workspace): the resume target is the live id we captured
        (respawn after a crash/wedge) or, if we never started one, the task's
        on-disk session from the state-service DB (first turn after an agent
        restart). A brand-new task starts fresh (no session id → no --resume).

        One-shot (chat, ``persistent=False``): the resume target is ONLY the
        explicit ``recover_session_id`` (the per-conversation fast-path id) —
        never the carried live id, which belongs to whatever conversation ran
        last on this shared runner and would bleed across conversations.
        """
        if (
            self._cp_session is not None
            and self._cp_process is not None
            and self._cp_process.returncode is None
        ):
            return  # alive — reuse across turns (NO respawn, NO --resume)
        await self.close()  # clear a dead/partial session before respawning

        assert self._question_router is not None
        assert self._permission_decider is not None

        resume_id = recover_session_id if not persistent else (
            self._cp_session_id or recover_session_id
        )
        cmd = build_claude_command(
            settings=self._settings,
            model=model,
            message="",  # the message is sent over stdin, not on the command line
            project_path=project_path,
            # --resume ONLY to recover after a death/restart (resume_id set);
            # empty on a brand-new task. Normal turns never reach here (alive).
            session_id=resume_id or None,
            mcp_config_path=mcp_config_path,
            council_ambient=self._council_ambient,
            strict_mcp_config=self._strict_mcp_config,
            attachment_paths=None,
            # Workspace worker posture (dev allowedTools / permission mode) vs
            # read-only chat posture (read-only allowedTools) — both still set
            # control_protocol=True for the stdio human surface.
            dev_mode=self._dev_mode,
            control_protocol=True,
            # One-shot (chat) turns send the full transcript as the stdin
            # message (replay-always), so the system prompt needs the
            # <conversation_transcript> framing; persistent (workspace) turns
            # send raw messages over a --resume session, so they don't.
            # persistent and replay are mutually exclusive here by construction.
            replay_mode=not persistent,
            system_prompt_override=system_prompt_override,
            project_name=project_name or _read_project_name(project_path),
            permission_mode_override=initial_mode,
            # Model B: nudge toward `workspace-env up` only when running inside
            # the task container (the shim is image-baked, absent in host mode).
            workspace_env_hint=self._exec_target is not None,
            policy=self._policy,
            # AI Chat only (not the workspace worker): re-inject the ambient hooks
            # via a controlled --settings file whose ``permissions`` are stripped,
            # so hooks keep running while the decider stays the sole Bash gate
            # (chat_settings_isolation). Workspace gates via its PreToolUse hook.
            chat_settings_path=(
                write_isolated_chat_settings(
                    self._settings.mcp_config_root,
                    hooks_speak_as_the_dialog=self._child_environment is not None,
                )
                if not self._dev_mode
                else ""
            ),
        )
        argv, run_cwd = self._wrap_exec(cmd, cwd=project_path)
        self._log.info(
            "Starting claude (control protocol)",
            cwd=project_path, persistent=persistent,
        )
        self._log.info("Claude command", cmd=" ".join(argv))
        self._cp_process = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.PIPE,
            cwd=run_cwd,
            env=self._spawn_environment(),  # control channel is the sole permission gate
            limit=10 * 1024 * 1024,
        )
        assert self._cp_process.stdin is not None
        assert self._cp_process.stdout is not None

        async def emit(ev: ServerMessage) -> None:
            # Route the dispatcher's question_raised / plan events into the
            # CURRENT turn's output queue (set per turn in run_turn).
            if self._cp_out_queue is not None:
                await self._cp_out_queue.put(ev)

        handler = build_can_use_tool_handler(
            question_router=self._question_router,
            emit=emit,
            permission_decider=self._permission_decider,
            # Globally-unique per question (uuid) — a per-turn counter would
            # collide across turns and the UI's per-question resolution map would
            # show a fresh question as already-answered (dead-locking the worker).
            new_id=lambda: f"q_{uuid.uuid4().hex[:12]}",
            plan_reviewer=self._plan_reviewer,
            # On plan approval the dispatcher leaves ``plan`` mode via this so the
            # worker executes in the SAME persistent session.
            set_mode=self._set_cp_mode,
        )
        self._cp_session = ControlProtocolSession(
            reader=self._cp_process.stdout,
            writer=self._cp_process.stdin,
            on_can_use_tool=handler,
            parse_line=StreamLineParser(),
            idle_timeout=self._settings.claude_stdout_idle_timeout_seconds,
            tool_idle_timeout=self._settings.claude_tool_idle_timeout_seconds,
        )

        self._cp_stderr_chunks = []
        proc = self._cp_process

        async def _drain_stderr() -> None:
            assert proc.stderr is not None
            while True:
                chunk = await proc.stderr.read(64 * 1024)
                if not chunk:
                    return
                self._cp_stderr_chunks.append(chunk)

        self._cp_stderr_task = asyncio.create_task(_drain_stderr())
        await self._cp_session.send_initialize()
        self._cp_mode = initial_mode

    async def close(self) -> None:
        """Tear down the persistent control-protocol session (task teardown /
        dead-session reset). Idempotent."""
        if self._cp_stderr_task is not None:
            self._cp_stderr_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._cp_stderr_task
            self._cp_stderr_task = None
        proc = self._cp_process
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
        if self._cp_stderr_chunks:
            self._last_stderr = b"".join(self._cp_stderr_chunks).decode(
                "utf-8", errors="replace",
            )
        self._cp_process = None
        self._cp_session = None
        self._cp_out_queue = None
        self._cp_mode = ""

    async def run_turn(
        self,
        *,
        message: str,
        project_path: str,
        session_id: str | None,
        mcp_config_path: str,
        attachment_paths: list[tuple[str, str, str]] | None = None,
        replay_mode: bool = False,
        system_prompt_override: str = "",
        permission_mode_override: str = "",
        project_name: str = "",
        model: str | None = None,
    ) -> AsyncIterator[ServerMessage]:
        """Spawn claude -p and yield parsed protocol messages.

        Conforms to the `Runner` protocol (T7.1, ADR-026). Renamed from
        the legacy `run` method when the multi-runner seam was extracted.

        ``replay_mode`` (AI Chat, migration 025): ``message`` already holds
        the full transcript replayed into the prompt, so the caller passes
        ``session_id=None`` (no ``--resume``) and the system prompt gets a
        note framing the ``<conversation_transcript>`` block.
        """
        self._last_stderr = ""
        # The model THIS turn runs: the caller's choice, else the runner's own
        # (workspace task), else the runner-core default. Resolved once so the OAuth
        # probe, the permission mode and the spawned argv cannot disagree.
        effective_model = model or self._model or DEFAULT_CLAUDE_MODEL

        # NOTE: dead-credential re-auth (the chat-link sign-in card) is driven by
        # the ORCHESTRATOR (council-agent ``run_prompt``) BEFORE this turn, via its
        # UI ``send`` — NOT here. ``run_turn`` is also used for internal,
        # non-UI-streaming turns (the mentor AUGMENT step), whose events are
        # collected privately; emitting a re-auth card into that stream would send
        # it into a void and deadlock. See ``needs_reauth`` / ``drive_chat_reauth``.

        # Refresh an expired OAuth token BEFORE spawning the turn so the
        # first turn after an idle period / restart never hits the
        # 401-after-idle race (see _ensure_oauth_token_fresh).
        await self._ensure_oauth_token_fresh(effective_model)

        # Mode 5 — an INTERACTIVE runner (question_router + permission_decider
        # injected) drives the bidirectional control protocol: the sole
        # permission gate + the AskUserQuestion / ExitPlanMode human surface.
        # Two shapes share the path, differing only in session lifecycle:
        #   * workspace (dev_mode=True)  → PERSISTENT session per task;
        #   * AI Chat   (dev_mode=False) → ONE-SHOT session per turn (replay
        #     context, torn down at end-of-turn) — read-only allowedTools +
        #     a read-only decider keep the chat read-only, the control channel
        #     adds the human Q&A surface (AskUserQuestion).
        # The commit-draft one-shot and the eval control arm have no
        # collaborators → they keep the legacy `claude -p` path below.
        if self.interactive and not self._oneshot:
            async for msg in self._run_turn_control_protocol(
                message=message,
                project_path=project_path,
                session_id=session_id,
                mcp_config_path=mcp_config_path,
                attachment_paths=attachment_paths,
                system_prompt_override=system_prompt_override,
                permission_mode_override=permission_mode_override,
                project_name=project_name,
                model=effective_model,
                # Persistent (reuse across turns + --resume recovery) ONLY for
                # the workspace. The chat tears the session down each turn: one
                # runner serves many conversation_ids, so a session bound to one
                # claude conversation can't be shared, and stateless replay has
                # nothing to --resume-recover across a bridge restart.
                persistent=self._dev_mode,
            ):
                yield msg
            return

        cmd = build_claude_command(
            settings=self._settings,
            model=effective_model,
            message=message,
            project_path=project_path,
            session_id=session_id,
            mcp_config_path=mcp_config_path,
            council_ambient=self._council_ambient,
            strict_mcp_config=self._strict_mcp_config,
            attachment_paths=attachment_paths,
            dev_mode=self._dev_mode,
            oneshot=self._oneshot,
            replay_mode=replay_mode,
            system_prompt_override=system_prompt_override,
            project_name=project_name or _read_project_name(project_path),
            permission_mode_override=permission_mode_override,
            policy=self._policy,
        )

        argv, run_cwd = self._wrap_exec(cmd, cwd=project_path)
        self._log.info("Starting claude subprocess", cwd=project_path, session=session_id)
        self._log.info("Claude command", cmd=" ".join(argv))

        # Legacy path = read-only chat + one-shot + the mentor's own read-only
        # supervisor session (dev_mode=False, restricted by the --allowedTools
        # whitelist). None of these mutate, so no permission gate / socket is
        # needed — the workspace worker (dev_mode) runs the control protocol above.
        subprocess_env = os.environ.copy()

        self._process = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.DEVNULL,
            cwd=run_cwd,
            env=subprocess_env,
            limit=10 * 1024 * 1024,  # 10MB per line — Claude stream-json lines can be very long
        )

        # ------------------------------------------------------------- #
        # Concurrent stderr drain (fixes deadlock on >64KB stderr).      #
        #                                                                 #
        # asyncio.subprocess pipe buffer defaults to ~64KB.  If claude    #
        # writes verbose stderr (`--verbose` is on for the streaming      #
        # path) faster than someone reads it, the kernel pipe fills,      #
        # write() blocks inside the subprocess, and stdout production     #
        # halts as a side-effect.  The old code read stderr in `finally`  #
        # AFTER the loop exited — by then the deadlock had already        #
        # stalled the user-visible stream.  We drain in a background      #
        # task instead, accumulating chunks into a list that the          #
        # `finally` block joins for the `last_stderr` property and the    #
        # log line.                                                        #
        # ------------------------------------------------------------- #
        stderr_chunks: list[bytes] = []

        async def _drain_stderr() -> None:
            assert self._process is not None
            assert self._process.stderr is not None
            while True:
                chunk = await self._process.stderr.read(64 * 1024)
                if not chunk:
                    return  # EOF — subprocess closed its stderr
                stderr_chunks.append(chunk)

        stderr_task: asyncio.Task[None] | None = None
        if self._process.stderr is not None:
            stderr_task = asyncio.create_task(_drain_stderr())

        # Watchdog: how long we wait for the *next* stdout line before
        # treating the subprocess as hung.  0 disables.  Reading line-
        # by-line (rather than `async for`) lets us wrap each read in
        # `asyncio.wait_for` and surface the timeout cleanly.
        idle_timeout = self._settings.claude_stdout_idle_timeout_seconds
        idle_tripped = False

        # Counters live outside the try so the `finally` block can log
        # them even if the body raises before the loop body executes
        # (e.g. assert failure on missing stdout).
        lines_read = lines_yielded = 0
        parse_line = StreamLineParser()
        try:
            assert self._process.stdout is not None
            while True:
                try:
                    if idle_timeout > 0:
                        raw_line = await asyncio.wait_for(
                            self._process.stdout.readline(),
                            timeout=idle_timeout,
                        )
                    else:
                        raw_line = await self._process.stdout.readline()
                except TimeoutError:
                    # Watchdog tripped — subprocess is alive but silent.
                    # Terminate it (which will trigger EOF on stdout)
                    # and surface a typed error frame so the UI can
                    # show a clear "claude is unresponsive" banner
                    # instead of an indefinite spinner.
                    self._log.warning(
                        "Claude stdout idle timeout — terminating",
                        timeout=idle_timeout, lines_read=lines_read,
                    )
                    idle_tripped = True
                    with contextlib.suppress(ProcessLookupError):
                        self._process.terminate()
                    yield ErrorResponse(
                        type="error",
                        message=(
                            f"Claude is unresponsive (no output for {idle_timeout}s) — "
                            "terminated.  Try again; if this recurs the model or "
                            "the network upstream may be stuck."
                        ),
                        code="stdout_timeout",
                    )
                    break

                if not raw_line:
                    break  # EOF — subprocess closed stdout
                line = raw_line.decode("utf-8", errors="replace")
                lines_read += 1
                msgs = parse_line(line)
                if msgs is None:
                    # Truly unrecognized line (malformed JSON or unknown type/subtype)
                    if line.strip():
                        self._log.warning(
                            "Unparsed stdout", line_num=lines_read, content=line.strip()[:300],
                        )
                    continue
                for msg in msgs:
                    lines_yielded += 1
                    self._log.debug("Relay", msg_type=msg.get("type", "unknown"))
                    yield msg
        except asyncio.CancelledError:
            await self.cancel()
            raise
        finally:
            if self._process.returncode is None:
                try:
                    await asyncio.wait_for(self._process.wait(), timeout=2.0)
                except TimeoutError:
                    self._process.kill()
                    await self._process.wait()
            # Wait for the stderr drain task to finish naturally — once
            # the subprocess closes its stderr (which it always does
            # before its `wait()` completes above), the drain loop hits
            # EOF and returns.  We give it a short grace window so the
            # `last_stderr` property is populated by the time the
            # generator returns; only cancel on the rare case where
            # the drain itself is wedged (e.g. SIGKILLed subprocess
            # with a hung pipe).  Without this wait, fast-EOF turns
            # would race the drain task and drop stderr on the floor.
            if stderr_task is not None:
                try:
                    await asyncio.wait_for(stderr_task, timeout=2.0)
                except TimeoutError:
                    stderr_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await stderr_task
                except Exception:  # noqa: BLE001 — defensive: drain failures must not mask the turn result
                    self._log.warning("Stderr drain raised", exc_info=True)
            if stderr_chunks:
                self._last_stderr = b"".join(stderr_chunks).decode(
                    "utf-8", errors="replace",
                )
                self._log.warning("Claude stderr", stderr=self._last_stderr[:2000])
            rc = self._process.returncode
            self._log.info(
                "Claude subprocess exited",
                returncode=rc, stdout_lines=lines_read, yielded=lines_yielded,
                idle_tripped=idle_tripped,
            )
            self._process = None

    async def cancel(
        self,
        *,
        confirm_within: float | None = None,
        escalate: bool = False,
    ) -> CancelOutcome:
        """Cancel the in-flight turn and report what that ACHIEVED.

        Persistent control-protocol session: send an ``interrupt`` so claude
        aborts the current turn while the session stays alive for the next
        message (the task continues). Legacy path: terminate the per-turn
        subprocess.

        The verdict is produced by observing the DOER, never by the fact that a
        request was issued. The interrupt is a control frame written to the
        CLI's stdin, and a CLI executing a tool is not reading its stdin — so a
        successful write says nothing at all about whether the turn stopped.
        Confirmation is therefore a LOCAL observation (did the turn leave the
        active state / did the process exit), which is the same reasoning that
        made the idle watchdog stand down on tool state rather than ask the CLI
        whether it was alive.

        See :class:`CancelOutcome` for what each verdict licenses a caller to say.
        """
        if (
            self._cp_session is not None
            and self._cp_process is not None
            and self._cp_process.returncode is None
        ):
            return await self._cancel_control_protocol_turn(
                confirm_within=confirm_within, escalate=escalate,
            )
        if self._process is None or self._process.returncode is not None:
            return CancelOutcome.NOTHING_TO_STOP
        self._log.info("Cancelling claude subprocess")
        if await terminate_process(self._process, grace=_CANCEL_SIGTERM_GRACE_SECONDS):
            return CancelOutcome.STOPPED
        # The escalation reached SIGKILL and still could not collect it. Saying
        # "stopped" here would be the exact lie this return type exists to stop.
        self._log.warning("Cancel could not confirm the subprocess exited")
        return CancelOutcome.UNCONFIRMED

    async def _cancel_control_protocol_turn(
        self,
        *,
        confirm_within: float | None,
        escalate: bool,
    ) -> CancelOutcome:
        """Interrupt a control-protocol turn, then try to PROVE it ended."""
        if not self._cp_turn_active:
            return CancelOutcome.NOTHING_TO_STOP

        session = self._cp_session
        process = self._cp_process
        if session is None or process is None:  # pragma: no cover - guarded by caller
            return CancelOutcome.NOTHING_TO_STOP

        self._log.info("Interrupting claude turn (control protocol)")
        try:
            await session.interrupt()
        except Exception:
            # Never swallowed: a write that raised means the frame never left
            # this process, so the turn certainly was not stopped by it. We
            # still fall through — escalation may yet be able to stop it.
            self._log.warning("Interrupt write failed", exc_info=True)

        if confirm_within is None:
            # No window requested (cleanup paths, workspace teardown): the ask
            # is out, and we have not observed the far end. Say exactly that.
            return CancelOutcome.UNCONFIRMED

        if await self._await_turn_end(confirm_within):
            return CancelOutcome.STOPPED

        if not escalate:
            self._log.warning(
                "Claude did not acknowledge the interrupt in time",
                waited_seconds=confirm_within,
            )
            return CancelOutcome.UNCONFIRMED

        # The person asked for a stop and the polite request did not land — most
        # likely the CLI is inside a tool and never read its stdin. Signal the
        # process, and reap the SUBTREE: the CLI spawns tool children, and
        # killing only the pid orphans them onto whatever PID 1 happens to be.
        self._log.warning(
            "Interrupt ignored — terminating the claude process",
            waited_seconds=confirm_within,
        )
        if await terminate_process(process, grace=_CANCEL_SIGTERM_GRACE_SECONDS):
            self._cp_turn_active = False
            return CancelOutcome.STOPPED
        self._log.error("Cancel could not confirm the claude process exited")
        return CancelOutcome.UNCONFIRMED

    async def _await_turn_end(self, timeout: float) -> bool:
        """Poll for the turn leaving the active state. True once it has.

        Polling rather than an event because ``_cp_turn_active`` is cleared on
        several unrelated exit paths in the read loop; an event would have to be
        set at each of them, and the one that got forgotten would report a hung
        turn as stopped.
        """
        deadline = asyncio.get_running_loop().time() + timeout
        while self._cp_turn_active:
            if asyncio.get_running_loop().time() >= deadline:
                return False
            await asyncio.sleep(_CANCEL_POLL_INTERVAL_SECONDS)
        return True

    async def interject(self, content: str, message_id: str = "") -> bool:
        """Speak the human's words into the turn that is running right now.

        A correction delivered at the turn boundary is a correction about work that has
        already finished, so the words go to the live control-protocol session itself
        (``ControlProtocolSession.speak``). ``message_id`` asks the CLI to report what it
        did with them (``live_turn_input``) and keeps the turn open until it does.

        Returns False outside a live turn (no session, dead process, a closed window, a CLI
        that cannot report an identified message) — the caller then holds the message for
        the next leg or runs it as a turn of its own, never drops it.
        """
        session, process = self._cp_session, self._cp_process
        if session is None or process is None or process.returncode is not None:
            return False
        return await session.speak(content, message_id)

    async def answer_permission(self, request_id: str, decision: str) -> None:
        """Resolve a pending permission_request via the :class:`PermissionRouter`.

        Dormant on the Mode 5 control-protocol path: workspace permissions are
        decided server-side (no per-tool human prompt), so the runner does not
        emit ``permission_request`` today. Retained as the generic Runner-protocol
        seam for a future human per-tool escalation. Late/unknown envelopes are
        silently absorbed (the router returns False).

        Raises:
            RuntimeError: no :class:`PermissionRouter` was wired into
                this runner. Workspace task runners (``dev_mode=True``)
                MUST be constructed with one; the absence is loud
                rather than silent so a configuration bug doesn't
                manifest as a hung tool call.
            ValueError: ``decision`` not in ``{"allow", "deny"}``.
        """
        if self._permission_router is None:
            msg = (
                "ClaudeCodeRunner.answer_permission called but no "
                "permission_router is configured. Construct the runner "
                "with permission_router=PermissionRouter() to enable "
                f"the workspace permission flow. (request_id={request_id!r}, "
                f"decision={decision!r})"
            )
            raise RuntimeError(msg)

        self._permission_router.answer(request_id=request_id, decision=decision)

    async def answer_question(self, question_id: str, answer: str) -> bool:
        """Resolve a pending ``question_raised`` from the assistant (Mode 5).

        Mirrors :meth:`answer_permission`: the control-protocol ``can_use_tool``
        question handler registered a future under ``question_id`` on the
        :class:`QuestionRouter` and is blocked awaiting the human's answer; this
        resolves it, and the handler then writes the ``control_response`` (an
        ``allow`` with ``updatedInput.answers`` for AskUserQuestion, or the plan
        approve/reject) back to the CLI.

        Safe to call when no matching question is pending (late/duplicate UI
        envelope): the router no-ops and this returns ``False``, so the caller
        can tell the person their answer reached nobody instead of leaving the
        card waiting on a verdict that will never come.
        """
        if self._question_router is None:
            msg = (
                "ClaudeCodeRunner.answer_question called but no question_router "
                "is configured. Construct the runner with "
                "question_router=QuestionRouter() to enable the Mode 5 "
                "question/plan flow. "
                f"(question_id={question_id!r}, answer_len={len(answer)})"
            )
            raise RuntimeError(msg)

        return self._question_router.answer(question_id=question_id, answer=answer)

    def resolve_pending_questions(self, answer: str = "") -> int:
        """Resolve any in-flight ``AskUserQuestion`` waits with ``answer``.

        Unblocks a turn parked on a human answer when that answer can no longer
        come interactively (user ``cancel`` / a superseding message). Transient:
        the runner stays usable for the next turn. No-op (0) without a router.
        """
        if self._question_router is None:
            return 0
        return self._question_router.resolve_pending(answer)

    def detach_questions(self) -> int:
        """Terminally detach the human question channel (the chat WS closed).

        Resolves pending waits with "" and makes further waits resolve at once,
        so a question-parked turn unwinds to completion (and persists) instead
        of hanging on a dead socket. No-op (0) without a router.
        """
        if self._question_router is None:
            return 0
        return self._question_router.detach()
