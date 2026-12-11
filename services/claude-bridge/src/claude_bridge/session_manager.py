"""Session lifecycle management for WebSocket connections."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from claude_bridge.auth import AuthInfo
from claude_bridge.chat_permission import build_permission_decider
from claude_bridge.chat_policy import ANALYST, ChatPolicy, ChatProfile, FriendlyProject
from claude_bridge.claude_code_runner import ClaudeCodeRunner
from claude_bridge.config import BridgeSettings
from claude_bridge.project_resolver import ResolvedProject
from claude_bridge.question_router import QuestionRouter
from claude_bridge.scratch_harvester import ScratchHarvester
from claude_bridge.turn_lifecycle import SESSION_EXPIRED
from claude_bridge.user_mcp_config import (
    cleanup_user_mcp_config,
    config_path_for,
    dialog_hook_environment,
    write_user_mcp_config,
)

if TYPE_CHECKING:
    from structlog.stdlib import BoundLogger
    from websockets.asyncio.server import ServerConnection

logger = structlog.get_logger(__name__)


@dataclass
class BridgeSession:
    """State for a single WebSocket connection."""

    session_id: str
    auth: AuthInfo
    project: ResolvedProject
    remote_ip: str = "unknown"
    log: BoundLogger | None = None  # structlog bound logger with user context
    claude_session_id: str | None = None
    runner: ClaudeCodeRunner | None = None
    ws: ServerConnection | None = None  # For eviction: close WS on dedup/LRU
    created_at: float = field(default_factory=time.monotonic)
    last_activity: float = field(default_factory=time.monotonic)
    session_invalidated: bool = False  # Set when stale --resume detected; ignore client session_id
    # Per-session writable scratch dir (read-only AI Chat artifact output) and
    # its harvester. Empty / None when scratch is disabled. The dir is wiped on
    # unregister — its durable copy lives as conversation artifacts.
    scratch_dir: str = ""
    harvester: ScratchHarvester | None = None
    # Path of this session's rendered per-dialog-user MCP config (empty when
    # Council MCP is disabled). Passed to ``claude`` via ``--mcp-config`` and
    # re-minted with a fresh user-scoped token before every turn (main.py), so
    # the MCP calls are attributed to THIS user — not the shared admin key. The
    # file is deleted on unregister.
    mcp_config_path: str = ""
    # Profile + scratch + friendly projects for this session. One object drives
    # BOTH the permission decider and the system prompt, so they cannot disagree.
    policy: ChatPolicy = field(default_factory=ChatPolicy)
    # Set when this session's WebSocket is gone: the turn may still be running
    # (turn_lifecycle.TurnRegistry), and the session is then released when the
    # turn ends rather than with the socket.
    socket_closed: bool = False
    # Why the running turn was stopped from outside, written into its terminal
    # row by the turn itself ("" = it was not stopped). One runner drives one
    # turn, so it belongs to the session rather than to a conversation.
    turn_stop_reason: str = ""

    def touch(self) -> None:
        """Update last activity timestamp."""
        self.last_activity = time.monotonic()

    @property
    def is_idle(self) -> bool:
        """Check if session has been idle longer than threshold."""
        return False  # Checked externally with configurable timeout


class SessionManager:
    """Manages concurrent bridge sessions."""

    def __init__(self, settings: BridgeSettings) -> None:
        self._settings = settings
        self._sessions: dict[str, BridgeSession] = {}
        self._connections_by_ip: dict[str, int] = {}
        self._cleanup_task: asyncio.Task | None = None
        # Whether THIS session is running a turn right now. Set by the bridge
        # (turn_lifecycle.TurnRegistry): a working turn has no inbound frames, so
        # the idle sweep would otherwise read it as an abandoned session and
        # kill the runner mid-answer.
        self._live_turn: Callable[[BridgeSession], bool] = lambda _session: False

    def set_live_turn_predicate(self, predicate: Callable[[BridgeSession], bool]) -> None:
        """Tell the sweep which sessions have a turn that must not be swept."""
        self._live_turn = predicate

    @property
    def active_count(self) -> int:
        return len(self._sessions)

    def is_at_capacity(self) -> bool:
        return self.active_count >= self._settings.max_concurrent_sessions

    # -- Per-IP connection tracking (all connections, not just registered) --

    def track_connection(self, ip: str) -> None:
        """Increment connection count for an IP (call on WebSocket accept)."""
        self._connections_by_ip[ip] = self._connections_by_ip.get(ip, 0) + 1

    def release_connection(self, ip: str) -> None:
        """Decrement connection count for an IP (call on WebSocket close)."""
        count = self._connections_by_ip.get(ip, 0) - 1
        if count <= 0:
            self._connections_by_ip.pop(ip, None)
        else:
            self._connections_by_ip[ip] = count

    def connection_count_by_ip(self, ip: str) -> int:
        """Count ALL active connections (including unauthenticated) from an IP."""
        return self._connections_by_ip.get(ip, 0)

    def is_ip_at_limit(self, ip: str, limit: int) -> bool:
        """Check if an IP has reached the connection limit."""
        return self.connection_count_by_ip(ip) >= limit

    # -- Per-user session tracking --

    def sessions_for_user(self, user_id: str) -> list[BridgeSession]:
        """Return all active sessions for a given user, oldest first."""
        return sorted(
            (s for s in self._sessions.values() if s.auth.user_id == user_id),
            key=lambda s: s.created_at,
        )

    async def _evict(self, session: BridgeSession, reason: str, code: str) -> None:
        """Forcibly close a session's WebSocket and clean up state.

        Sends a server error with *code* so the client can render a clean
        banner instead of treating it like a processing failure.
        """
        (session.log or logger).info(
            "Evicting session", reason=reason, ws_id=session.session_id,
        )
        ws = session.ws
        if ws is not None:
            payload: dict[str, Any] = {"type": "error", "message": reason, "code": code}
            # Best-effort: WS may already be dead; close-path must not mask eviction.
            with contextlib.suppress(Exception):
                await ws.send(json.dumps(payload))
            with contextlib.suppress(Exception):
                await ws.close()
        # Drop from registry now so the evicted handler's finally is a no-op
        # and per-user accounting reflects the eviction immediately.
        self._sessions.pop(session.session_id, None)
        if session.runner:
            # Name the cause for the turn's own terminal row, and unblock a
            # turn parked on a question before interrupting it.
            session.turn_stop_reason = SESSION_EXPIRED
            with contextlib.suppress(Exception):
                session.runner.resolve_pending_questions("")
            with contextlib.suppress(Exception):
                await session.runner.cancel()

    async def register(
        self,
        ws_id: str,
        auth: AuthInfo,
        project: ResolvedProject,
        *,
        remote_ip: str = "unknown",
        log: BoundLogger | None = None,
        ws: ServerConnection | None = None,
        profile: ChatProfile = ANALYST,
        friendly: tuple[FriendlyProject, ...] = (),
    ) -> BridgeSession:
        """Register a new session for an authenticated WebSocket connection.

        ``profile`` and ``friendly`` are resolved by the caller (main.py) from
        the user's RBAC grants and the project's friendships — both need the
        caller's token, which the session manager deliberately does not hold.

        Two layers of admission, applied in order:

        1. If the user already owns ``max_sessions_per_user`` sessions,
           evict their oldest session (LRU).  Reconnects never fail —
           the user's *oldest* slot is freed instead.
        2. Only then check the global ``max_concurrent_sessions``
           backstop; raising here is a server-wide safety net, not a
           per-user quota.

        Note: previous revisions deduplicated by ``(user_id, project_id)``
        and evicted the older same-project session with
        ``session_superseded``.  That design solved ghost-reconnect storms
        from tab reloads but made intentional multi-tab work on the same
        project impossible: opening the project in a second tab killed
        the first with a fatal banner, and clicking Retry there killed
        the second back — pinpoint-able as the multi-tab cluster in the
        2026-05 audit.  Per-user LRU plus the existing
        ``session_idle_timeout_minutes`` cleanup is enough to keep ghost
        reconnects bounded without breaking the intentional flow; if
        ghosts become a problem again, tighten the idle timeout rather
        than reinstating same-project dedup.
        """
        # Step 1: enforce per-user limit (LRU eviction)
        user_sessions = self.sessions_for_user(auth.user_id)
        while len(user_sessions) >= self._settings.max_sessions_per_user:
            await self._evict(
                user_sessions[0],
                f"Per-user session limit ({self._settings.max_sessions_per_user}) reached — oldest session evicted",
                "user_limit",
            )
            user_sessions = self.sessions_for_user(auth.user_id)

        # Step 2: global backstop
        if self.is_at_capacity():
            msg = f"Maximum concurrent sessions ({self._settings.max_concurrent_sessions}) reached"
            raise RuntimeError(msg)

        bound_log = log or logger.bind(
            ws_id=ws_id, user=auth.email, project=project.project_name,
        )

        # Per-session writable scratch dir for the read-only AI Chat: the
        # analyst can write produced documents (articles/analyses/reports) there
        # and nowhere else. Isolated per (user, session); wiped on unregister.
        scratch_dir, harvester = self._provision_scratch(auth.user_id, ws_id)
        policy = ChatPolicy(
            profile=profile,
            scratch_dir=scratch_dir,
            allowed_internal_hosts=frozenset(
                self._settings.operator_allowed_internal_hosts,
            ),
            current_project_id=project.project_id,
            current_project_name=project.project_name,
            friendly=friendly,
        )
        if profile != ANALYST and not scratch_dir:
            # Remote mutations still work; only the download channel is gone.
            # Degrading the whole profile here would take the "create a ticket"
            # use-case down with a missing directory, which is not the intent.
            bound_log.warning(
                "Operator chat profile without a scratch directory — downloads "
                "are unavailable this session",
            )
        decider = build_permission_decider(policy)

        # Per-dialog-user MCP config: when Council MCP is enabled, render a
        # config whose ``ai-council`` server carries a token minted for THIS
        # user (role + active company), and spawn claude with it + the runner's
        # ``strict_mcp_config`` so the ambient shared-admin server is ignored.
        # This is what scopes the AI Chat's MCP tool calls to the projects the
        # dialog user may actually see. Written now (initial token) and re-minted
        # before every turn in main.py; deleted on unregister.
        mcp_enabled = self._settings.council_mcp
        mcp_config_path = ""
        if mcp_enabled:
            # Deterministic path so a transient write failure never permanently
            # disables MCP for the session — main.py re-mints (rewrites) before
            # every turn. Initial write is best-effort (result ignored).
            mcp_config_path = str(config_path_for(self._settings, auth.user_id, ws_id))
            write_user_mcp_config(auth, self._settings, ws_id)

        session = BridgeSession(
            session_id=ws_id,
            auth=auth,
            project=project,
            remote_ip=remote_ip,
            log=bound_log,
            scratch_dir=scratch_dir,
            harvester=harvester,
            mcp_config_path=mcp_config_path,
            # Interactive chat runner: the question_router + read-only
            # permission_decider make it run each turn over the bidirectional
            # control protocol (one-shot, replay context — dev_mode stays False),
            # so the model can ask the human AskUserQuestion clarifications while
            # the read-only decider keeps the chat strictly read-only (plus the
            # scratch dir, when enabled).
            #
            # ``council_ambient=False`` + ``strict_mcp_config``: Council MCP is
            # delivered via the per-user ``--mcp-config`` above, NOT the ambient
            # ~/.claude.json (whose shared admin key would expose every project).
            # Strict pins claude to the per-user config so the ambient server is
            # ignored. When MCP is disabled, both stay effectively off.
            runner=ClaudeCodeRunner(
                self._settings,
                log=bound_log,
                council_ambient=False,
                strict_mcp_config=mcp_enabled,
                question_router=QuestionRouter(),
                permission_decider=decider,
                policy=policy,
                # The hooks of this chat's claude speak as the dialog — its user's token and
                # its ws_id — so the branch they measure is filed where the dialog's own
                # knowledge write looks for it. Only with per-user MCP: without a token minted
                # for the user there is no dialog identity to hand them.
                child_environment=(
                    (lambda: dialog_hook_environment(auth, self._settings, ws_id))
                    if mcp_enabled else None
                ),
            ),
            ws=ws,
            policy=policy,
        )
        self._sessions[ws_id] = session
        bound_log.info(
            "Session registered",
            remote_ip=remote_ip,
            user_sessions=len(self.sessions_for_user(auth.user_id)),
            chat_profile=profile,
            friendly_projects=len(friendly),
        )
        return session

    def _provision_scratch(
        self, user_id: str, ws_id: str,
    ) -> tuple[str, ScratchHarvester | None]:
        """Create the per-session scratch dir + harvester (or no-op when off).

        Returns ``("", None)`` when scratch is disabled or the directory cannot
        be created — the session then stays strictly read-only rather than
        failing to register. Path is ``<scratch_root>/<user_id>/<ws_id>`` so a
        user's sessions are isolated from each other and from other users.
        """
        if not self._settings.scratch_enabled:
            return "", None
        scratch_dir = str(Path(self._settings.scratch_root) / user_id / ws_id)
        try:
            Path(scratch_dir).mkdir(parents=True, mode=0o700, exist_ok=True)
        except OSError as exc:
            logger.warning(
                "scratch dir provisioning failed (%s) — chat stays read-only: %s",
                scratch_dir, exc,
            )
            return "", None
        harvester = ScratchHarvester(
            scratch_dir,
            max_file_bytes=self._settings.scratch_max_file_bytes,
            max_files_per_turn=self._settings.scratch_max_files_per_turn,
        )
        return scratch_dir, harvester

    def get(self, ws_id: str) -> BridgeSession | None:
        return self._sessions.get(ws_id)

    async def unregister(self, ws_id: str, *, reason: str = "") -> None:
        """Remove a session, cancelling any active subprocess.

        ``reason`` is why it is going away (an eviction, an expired session, a
        shutdown). It is recorded on the session so the turn — which writes its
        own terminal row — can name it. A turn parked on a question is
        unblocked first: its future would otherwise never be resolved, and the
        interrupt alone would not wake it.

        Temp files are NOT deleted here — they must survive WebSocket
        reconnects because ``--resume`` restores the Claude conversation
        which may still reference attachment paths from earlier turns.
        Orphaned files are cleaned by :meth:`cleanup_stale_attachments`.
        """
        session = self._sessions.pop(ws_id, None)
        if session:
            if reason:
                session.turn_stop_reason = reason
            if session.runner:
                session.runner.resolve_pending_questions("")
                await session.runner.cancel()
            # Wipe the ephemeral scratch dir — the durable copy of anything the
            # user wanted lives as conversation artifacts in state-service.
            if session.scratch_dir:
                shutil.rmtree(session.scratch_dir, ignore_errors=True)
            # Delete the rendered per-user MCP config (it holds a bearer token).
            if session.mcp_config_path:
                cleanup_user_mcp_config(
                    self._settings, session.auth.user_id, session.session_id,
                )
            (session.log or logger).info("Session unregistered")
        else:
            logger.info("Session unregistered (no session found)", ws_id=ws_id)

    def clear_claude_session(self, ws_id: str) -> None:
        """Clear the Claude session ID for a fresh conversation."""
        session = self._sessions.get(ws_id)
        if session:
            session.claude_session_id = None
            (session.log or logger).info("Claude session cleared")

    async def cleanup_stale(self) -> int:
        """Remove sessions idle longer than the configured timeout.

        A session running a turn is NOT idle: a working turn sends nothing to
        the bridge (the person is not typing), and its own runner watchdog is
        what decides it has gone silent. So the sweep skips those, and remains
        the backstop for the one case that has no watchdog — a turn parked on a
        human question (`has_live_unparked_turn` reports those as not busy).

        Returns the number of sessions cleaned up.
        """
        timeout = self._settings.session_idle_timeout_minutes * 60
        now = time.monotonic()
        stale = [
            ws_id
            for ws_id, session in self._sessions.items()
            if (now - session.last_activity) > timeout and not self._live_turn(session)
        ]
        for ws_id in stale:
            await self.unregister(ws_id, reason=SESSION_EXPIRED)
        if stale:
            logger.info("Cleaned up %d stale sessions", len(stale))
        return len(stale)

    def cleanup_stale_attachments(self, max_age_seconds: int) -> int:
        """Remove attachment files older than *max_age_seconds*.

        Returns the number of files removed.

        The directory comes from settings and is NOT named here. This method
        ``unlink``s what it finds, and it used to carry its own copy of the
        literal that :meth:`BridgeServer._save_attachment` wrote to — two
        copies of one path is how a sweep ends up emptying a directory nobody
        writes to while the real one grows without bound.
        """
        att_dir = self._settings.attachments_dir
        if not os.path.isdir(att_dir):
            return 0
        now = time.time()
        removed = 0
        for name in os.listdir(att_dir):
            path = os.path.join(att_dir, name)
            try:
                if now - os.path.getmtime(path) > max_age_seconds:
                    os.unlink(path)
                    removed += 1
            except OSError:
                pass
        return removed

    async def start_periodic_cleanup(self, interval: float = 60.0) -> None:
        """Start a background task that periodically cleans stale sessions and old attachments."""
        attachment_max_age = self._settings.session_idle_timeout_minutes * 60

        async def _loop() -> None:
            while True:
                await asyncio.sleep(interval)
                await self.cleanup_stale()
                removed = self.cleanup_stale_attachments(attachment_max_age)
                if removed:
                    logger.info("Cleaned up %d stale attachment files", removed)

        self._cleanup_task = asyncio.create_task(_loop())

    async def stop_periodic_cleanup(self) -> None:
        """Stop the periodic cleanup task."""
        if self._cleanup_task:
            self._cleanup_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._cleanup_task
            self._cleanup_task = None

    async def shutdown(self) -> None:
        """Shut down all sessions and cleanup tasks."""
        await self.stop_periodic_cleanup()
        for ws_id in list(self._sessions):
            await self.unregister(ws_id)
