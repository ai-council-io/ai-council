"""Tests for session lifecycle management."""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

import jwt
import pytest
from claude_bridge.auth import AuthInfo
from claude_bridge.chat_policy import ANALYST, OPERATOR, FriendlyProject
from claude_bridge.config import BridgeSettings
from claude_bridge.project_resolver import ResolvedProject
from claude_bridge.session_manager import SessionManager

# SessionManager.register mints a per-session MCP token, and shared.auth now
# refuses to sign with an empty secret (an HS256 key of "" is forgeable by
# anyone). BridgeSettings still defaults jwt_secret to "", so every fixture that
# reaches register() has to supply one — as a real deployment must.
TEST_JWT_SECRET = "a-test-secret-that-is-at-least-32-bytes"


@pytest.fixture
def settings() -> BridgeSettings:
    # 3 is the hard backstop for tests; per-user defaults to 3 here so the
    # legacy at-capacity test still exercises the global limit path.
    return BridgeSettings(
        max_concurrent_sessions=3,
        max_sessions_per_user=3,
        session_idle_timeout_minutes=1,
        jwt_secret=TEST_JWT_SECRET,
    )


@pytest.fixture
def manager(settings: BridgeSettings) -> SessionManager:
    return SessionManager(settings)


@pytest.fixture
def auth() -> AuthInfo:
    return AuthInfo(user_id="user-1", email="test@example.com")


def make_project(project_id: str = "proj-1", name: str = "test-project") -> ResolvedProject:
    return ResolvedProject(project_id=project_id, project_name=name, project_path="/tmp")


@pytest.fixture
def project() -> ResolvedProject:
    return make_project()


class TestSessionManager:
    """Test session lifecycle operations."""

    async def test_register_creates_session(
        self, manager: SessionManager, auth: AuthInfo, project: ResolvedProject,
    ) -> None:
        session = await manager.register("ws-1", auth, project)
        assert session.session_id == "ws-1"
        assert session.auth.user_id == "user-1"
        assert session.project.project_name == "test-project"
        assert session.runner is not None
        assert manager.active_count == 1

    async def test_register_at_capacity_raises(
        self, manager: SessionManager, auth: AuthInfo,
    ) -> None:
        # Different projects to bypass dedup; each user can hold up to
        # max_sessions_per_user=3, so ws-4 must trip the global backstop.
        # Different users ensures per-user LRU does not evict.
        await manager.register("ws-1", AuthInfo(user_id="u1", email="a"), make_project("p1"))
        await manager.register("ws-2", AuthInfo(user_id="u2", email="b"), make_project("p2"))
        await manager.register("ws-3", AuthInfo(user_id="u3", email="c"), make_project("p3"))

        with pytest.raises(RuntimeError, match="Maximum concurrent sessions"):
            await manager.register("ws-4", AuthInfo(user_id="u4", email="d"), make_project("p4"))

    async def test_get_returns_session(
        self, manager: SessionManager, auth: AuthInfo, project: ResolvedProject,
    ) -> None:
        await manager.register("ws-1", auth, project)
        session = manager.get("ws-1")
        assert session is not None
        assert session.session_id == "ws-1"

    def test_get_returns_none_for_unknown(self, manager: SessionManager) -> None:
        assert manager.get("unknown") is None

    async def test_unregister_removes_session(
        self, manager: SessionManager, auth: AuthInfo, project: ResolvedProject,
    ) -> None:
        await manager.register("ws-1", auth, project)
        assert manager.active_count == 1
        await manager.unregister("ws-1")
        assert manager.active_count == 0
        assert manager.get("ws-1") is None

    async def test_unregister_unknown_noop(self, manager: SessionManager) -> None:
        await manager.unregister("unknown")  # Should not raise

    async def test_clear_claude_session(
        self, manager: SessionManager, auth: AuthInfo, project: ResolvedProject,
    ) -> None:
        session = await manager.register("ws-1", auth, project)
        session.claude_session_id = "claude-sess-123"
        manager.clear_claude_session("ws-1")
        assert session.claude_session_id is None

    async def test_is_at_capacity(
        self, manager: SessionManager,
    ) -> None:
        assert not manager.is_at_capacity()
        await manager.register("ws-1", AuthInfo(user_id="u1", email="a"), make_project("p1"))
        await manager.register("ws-2", AuthInfo(user_id="u2", email="b"), make_project("p2"))
        assert not manager.is_at_capacity()
        await manager.register("ws-3", AuthInfo(user_id="u3", email="c"), make_project("p3"))
        assert manager.is_at_capacity()

    async def test_cleanup_stale_removes_idle_sessions(
        self, manager: SessionManager, auth: AuthInfo, project: ResolvedProject,
    ) -> None:
        session = await manager.register("ws-1", auth, project)
        # Make session appear idle (1 minute timeout, set last_activity far in the past)
        session.last_activity = time.monotonic() - 120  # 2 minutes ago

        cleaned = await manager.cleanup_stale()
        assert cleaned == 1
        assert manager.active_count == 0

    async def test_cleanup_stale_keeps_active_sessions(
        self, manager: SessionManager, auth: AuthInfo, project: ResolvedProject,
    ) -> None:
        await manager.register("ws-1", auth, project)
        # Session is fresh — should not be cleaned
        cleaned = await manager.cleanup_stale()
        assert cleaned == 0
        assert manager.active_count == 1

    async def test_shutdown_clears_all(
        self, manager: SessionManager, auth: AuthInfo,
    ) -> None:
        await manager.register("ws-1", auth, make_project("p1"))
        await manager.register("ws-2", auth, make_project("p2"))
        await manager.shutdown()
        assert manager.active_count == 0

    async def test_touch_updates_activity(
        self, manager: SessionManager, auth: AuthInfo, project: ResolvedProject,
    ) -> None:
        session = await manager.register("ws-1", auth, project)
        old_activity = session.last_activity
        time.sleep(0.01)
        session.touch()
        assert session.last_activity > old_activity

    async def test_unregister_does_not_delete_temp_files(
        self, manager: SessionManager, auth: AuthInfo, project: ResolvedProject,
    ) -> None:
        """Temp files must survive WebSocket disconnects.

        ``--resume`` restores the Claude conversation which may reference
        attachment paths from earlier turns.  Deleting on disconnect
        breaks resumed sessions.
        """
        await manager.register("ws-1", auth, project)

        tmp_dir = tempfile.mkdtemp(prefix="claude-bridge-test-")
        path = os.path.join(tmp_dir, "att.png")
        with open(path, "wb") as f:
            f.write(b"fake attachment data")

        await manager.unregister("ws-1")

        # File must still exist after unregister
        assert os.path.exists(path)

        # Cleanup
        os.unlink(path)
        os.rmdir(tmp_dir)

    def test_cleanup_stale_attachments_removes_old_files(self, tmp_path: Path) -> None:
        # The directory is NOT a parameter of the sweep: it reads
        # ``settings.attachments_dir``, the same field ``_save_attachment``
        # writes to, so the two cannot drift onto different paths.
        att_dir = tmp_path / "attachments"
        att_dir.mkdir()
        old_path = att_dir / "old.png"
        new_path = att_dir / "new.png"
        old_path.write_bytes(b"old data")
        new_path.write_bytes(b"new data")

        # Make old file appear stale
        old_mtime = time.time() - 7200  # 2 hours ago
        os.utime(old_path, (old_mtime, old_mtime))

        manager = SessionManager(BridgeSettings(attachments_dir=str(att_dir)))

        removed = manager.cleanup_stale_attachments(3600)
        assert removed == 1
        assert not old_path.exists()
        assert new_path.exists()

    def test_cleanup_stale_attachments_nonexistent_dir(self, tmp_path: Path) -> None:
        manager = SessionManager(
            BridgeSettings(attachments_dir=str(tmp_path / "never-created")),
        )
        assert manager.cleanup_stale_attachments(3600) == 0


class TestPerIpLimiting:
    """Test per-IP connection tracking (all connections, not just registered)."""

    def test_connection_count_initially_zero(self, manager: SessionManager) -> None:
        assert manager.connection_count_by_ip("1.2.3.4") == 0

    def test_track_connection_increments(self, manager: SessionManager) -> None:
        manager.track_connection("1.2.3.4")
        assert manager.connection_count_by_ip("1.2.3.4") == 1
        manager.track_connection("1.2.3.4")
        assert manager.connection_count_by_ip("1.2.3.4") == 2

    def test_track_connection_per_ip(self, manager: SessionManager) -> None:
        manager.track_connection("1.2.3.4")
        manager.track_connection("5.6.7.8")
        assert manager.connection_count_by_ip("1.2.3.4") == 1
        assert manager.connection_count_by_ip("5.6.7.8") == 1

    def test_release_connection_decrements(self, manager: SessionManager) -> None:
        manager.track_connection("1.2.3.4")
        manager.track_connection("1.2.3.4")
        manager.release_connection("1.2.3.4")
        assert manager.connection_count_by_ip("1.2.3.4") == 1

    def test_release_connection_cleans_up_at_zero(self, manager: SessionManager) -> None:
        manager.track_connection("1.2.3.4")
        manager.release_connection("1.2.3.4")
        assert manager.connection_count_by_ip("1.2.3.4") == 0
        assert "1.2.3.4" not in manager._connections_by_ip

    def test_release_unknown_ip_no_error(self, manager: SessionManager) -> None:
        manager.release_connection("1.2.3.4")  # Should not raise
        assert manager.connection_count_by_ip("1.2.3.4") == 0

    def test_is_ip_at_limit(self, manager: SessionManager) -> None:
        assert not manager.is_ip_at_limit("1.2.3.4", limit=2)
        manager.track_connection("1.2.3.4")
        assert not manager.is_ip_at_limit("1.2.3.4", limit=2)
        manager.track_connection("1.2.3.4")
        assert manager.is_ip_at_limit("1.2.3.4", limit=2)

    async def test_register_stores_remote_ip(
        self, manager: SessionManager, auth: AuthInfo, project: ResolvedProject,
    ) -> None:
        session = await manager.register("ws-1", auth, project, remote_ip="10.0.0.1")
        assert session.remote_ip == "10.0.0.1"

    async def test_default_remote_ip(
        self, manager: SessionManager, auth: AuthInfo, project: ResolvedProject,
    ) -> None:
        session = await manager.register("ws-1", auth, project)
        assert session.remote_ip == "unknown"


class _FakeWS:
    """Minimal stand-in for websockets.ServerConnection used in eviction tests."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.closed = False

    async def send(self, data: str) -> None:
        if self.closed:
            raise RuntimeError("send on closed ws")
        self.sent.append(data)

    async def close(self) -> None:
        self.closed = True


class TestPerUserLimitAndDedup:
    """Cover per-user session quota and (user, project) deduplication.

    These limits exist because a per-IP cap — originally sized 3 — was used
    as a stand-in for a user quota and failed the moment a user opened a
    second browser or reloaded the chat page. The real limits are per-user
    LRU + same-project dedup.
    """

    @pytest.fixture
    def tight_manager(self) -> SessionManager:
        # Per-user quota of 2; global backstop is roomier so the tests
        # exercise the per-user path deterministically.
        return SessionManager(BridgeSettings(
            max_concurrent_sessions=10,
            max_sessions_per_user=2,
            session_idle_timeout_minutes=1,
            jwt_secret=TEST_JWT_SECRET,
        ))

    async def test_same_user_project_coexists_with_previous(
        self, tight_manager: SessionManager, auth: AuthInfo, project: ResolvedProject,
    ) -> None:
        """Multiple tabs of the same project must coexist.

        Earlier revisions deduplicated by ``(user_id, project_id)`` and
        evicted the older session with ``session_superseded``.  That
        design solved ghost reconnects but broke intentional multi-tab
        work — the audit named this as the root of the multi-tab cluster.
        After the fix, both sessions stay open up to the per-user LRU
        ceiling; only `max_sessions_per_user` decides eviction.
        """
        old_ws = _FakeWS()
        await tight_manager.register("ws-1", auth, project, ws=old_ws)  # type: ignore[arg-type]
        new_ws = _FakeWS()
        await tight_manager.register("ws-2", auth, project, ws=new_ws)  # type: ignore[arg-type]

        # Both sessions are alive — old one was NOT evicted.
        assert tight_manager.get("ws-1") is not None
        assert tight_manager.get("ws-2") is not None
        assert tight_manager.active_count == 2
        assert old_ws.closed is False
        # No ``session_superseded`` payload landed on the old socket.
        assert not any(
            "session_superseded" in payload for payload in old_ws.sent
        )

    async def test_per_user_limit_evicts_oldest(
        self, tight_manager: SessionManager, auth: AuthInfo,
    ) -> None:
        """Third concurrent session for the same user evicts the oldest (LRU)."""
        ws_a, ws_b, ws_c = _FakeWS(), _FakeWS(), _FakeWS()
        await tight_manager.register("ws-a", auth, make_project("pa"), ws=ws_a)  # type: ignore[arg-type]
        await tight_manager.register("ws-b", auth, make_project("pb"), ws=ws_b)  # type: ignore[arg-type]
        await tight_manager.register("ws-c", auth, make_project("pc"), ws=ws_c)  # type: ignore[arg-type]

        # Oldest (ws-a) evicted; ws-b and ws-c survive.
        assert tight_manager.get("ws-a") is None
        assert tight_manager.get("ws-b") is not None
        assert tight_manager.get("ws-c") is not None
        assert ws_a.closed is True
        assert any("user_limit" in payload for payload in ws_a.sent)

    async def test_different_users_do_not_evict_each_other(
        self, tight_manager: SessionManager,
    ) -> None:
        """Per-user accounting is isolated — one user's sessions do not displace another's."""
        alice = AuthInfo(user_id="alice", email="alice@x")
        bob = AuthInfo(user_id="bob", email="bob@x")

        await tight_manager.register("ws-a1", alice, make_project("pa1"))
        await tight_manager.register("ws-a2", alice, make_project("pa2"))
        await tight_manager.register("ws-b1", bob, make_project("pb1"))
        await tight_manager.register("ws-b2", bob, make_project("pb2"))

        assert tight_manager.active_count == 4
        assert {s.session_id for s in tight_manager.sessions_for_user("alice")} == {"ws-a1", "ws-a2"}
        assert {s.session_id for s in tight_manager.sessions_for_user("bob")} == {"ws-b1", "ws-b2"}

    async def test_repeated_register_caps_at_per_user_lru(
        self, tight_manager: SessionManager, auth: AuthInfo, project: ResolvedProject,
    ) -> None:
        """Repeated register() calls — e.g. genuine tab reloads with stale
        old sockets that linger until idle cleanup — accumulate up to the
        per-user LRU.  Without same-project dedup the per-user cap is the
        only thing that bounds the count, so we verify it deterministically
        does so.  ``max_sessions_per_user=2`` here, so after 5 registers
        only the two newest survive.
        """
        for i in range(5):
            ws = _FakeWS()
            await tight_manager.register(f"ws-{i}", auth, project, ws=ws)  # type: ignore[arg-type]
        alive = tight_manager.sessions_for_user("user-1")
        assert [s.session_id for s in alive] == ["ws-3", "ws-4"]


class TestPerUserMcpConfig:
    """The RBAC scoping fix: each session gets an ai-council MCP config whose
    token is minted for the DIALOG USER, not the shared admin key."""

    @pytest.fixture
    def scoped_settings(self, tmp_path) -> BridgeSettings:  # type: ignore[no-untyped-def]
        return BridgeSettings(
            jwt_secret="a-test-secret-that-is-at-least-32-bytes",
            mcp_config_root=str(tmp_path / "mcp"),
            mcp_server_url="http://gw/mcp",
            council_mcp=True,
        )

    @pytest.fixture
    def scoped_manager(self, scoped_settings: BridgeSettings) -> SessionManager:
        return SessionManager(scoped_settings)

    async def test_register_writes_config_scoped_to_dialog_user(
        self, scoped_manager: SessionManager, scoped_settings: BridgeSettings,
        project: ResolvedProject, monkeypatch,  # type: ignore[no-untyped-def]
    ) -> None:
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(project.project_path) + "/none")
        auth = AuthInfo(
            user_id="analyst-1", email="a@x", role="user", company_id="co-1",
        )
        session = await scoped_manager.register("ws-1", auth, project)

        assert session.mcp_config_path
        doc = json.loads(Path(session.mcp_config_path).read_text())
        header = doc["mcpServers"]["ai-council"]["headers"]["Authorization"]
        claims = jwt.decode(
            header.removeprefix("Bearer "),
            scoped_settings.jwt_secret,
            algorithms=["HS256"],
        )
        # The token is the DIALOG USER's, not admin — this is the whole fix.
        assert claims["sub"] == "analyst-1"
        assert claims["role"] == "user"
        assert claims["company_id"] == "co-1"

    async def test_runner_is_strict_and_not_ambient(
        self, scoped_manager: SessionManager, project: ResolvedProject,
        monkeypatch,  # type: ignore[no-untyped-def]
    ) -> None:
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(project.project_path) + "/none")
        session = await scoped_manager.register(
            "ws-1", AuthInfo(user_id="u", email="e"), project,
        )
        assert session.runner is not None
        # Ambient (shared admin) is OFF; strict pins claude to the per-user config.
        assert session.runner._council_ambient is False
        assert session.runner._strict_mcp_config is True

    async def test_unregister_deletes_config_file(
        self, scoped_manager: SessionManager, project: ResolvedProject,
        monkeypatch,  # type: ignore[no-untyped-def]
    ) -> None:
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(project.project_path) + "/none")
        session = await scoped_manager.register(
            "ws-1", AuthInfo(user_id="u", email="e"), project,
        )
        path = session.mcp_config_path
        assert os.path.exists(path)
        await scoped_manager.unregister("ws-1")
        assert not os.path.exists(path)

    async def test_council_disabled_leaves_no_config(
        self, project: ResolvedProject, tmp_path,  # type: ignore[no-untyped-def]
    ) -> None:
        settings = BridgeSettings(
            jwt_secret="a-test-secret-that-is-at-least-32-bytes",
            mcp_config_root=str(tmp_path / "mcp"),
            council_mcp=False,
        )
        manager = SessionManager(settings)
        session = await manager.register(
            "ws-1", AuthInfo(user_id="u", email="e"), project,
        )
        assert session.mcp_config_path == ""
        assert session.runner is not None
        assert session.runner._strict_mcp_config is False


class TestChatPolicyPlumbing:
    """register() turns (profile, friendly, scratch, project) into ONE ChatPolicy
    that drives both the permission decider and the system prompt (ADR-050)."""

    @pytest.fixture
    def settings(self, tmp_path: Path) -> BridgeSettings:
        return BridgeSettings(
            scratch_enabled=True,
            scratch_root=str(tmp_path / "scratch"),
            operator_allowed_internal_hosts=["localhost:8080"],
            jwt_secret=TEST_JWT_SECRET,
        )

    async def test_default_profile_is_analyst(
        self, manager: SessionManager, auth: AuthInfo, project: ResolvedProject,
    ) -> None:
        session = await manager.register("ws-1", auth, project)
        assert session.policy.profile == ANALYST
        assert session.policy.allows_remote_writes is False

    async def test_operator_profile_reaches_the_policy(
        self, manager: SessionManager, auth: AuthInfo, project: ResolvedProject,
    ) -> None:
        session = await manager.register("ws-1", auth, project, profile=OPERATOR)
        assert session.policy.profile == OPERATOR
        assert session.policy.allows_remote_writes is True

    async def test_policy_carries_the_current_project(
        self, manager: SessionManager, auth: AuthInfo, project: ResolvedProject,
    ) -> None:
        session = await manager.register("ws-1", auth, project)
        assert session.policy.current_project_id == "proj-1"
        assert session.policy.current_project_name == "test-project"

    async def test_friendly_projects_reach_the_policy(
        self, manager: SessionManager, auth: AuthInfo, project: ResolvedProject,
    ) -> None:
        friend = FriendlyProject("proj-2", "other", "/clones/other")
        session = await manager.register("ws-1", auth, project, friendly=(friend,))
        assert session.policy.friendly == (friend,)

    async def test_allowed_internal_hosts_come_from_settings(
        self, settings: BridgeSettings, auth: AuthInfo, project: ResolvedProject,
    ) -> None:
        session = await SessionManager(settings).register(
            "ws-1", auth, project, profile=OPERATOR,
        )
        assert session.policy.allowed_internal_hosts == frozenset({"localhost:8080"})

    async def test_operator_without_scratch_keeps_profile_loses_downloads(
        self, auth: AuthInfo, project: ResolvedProject,
    ) -> None:
        """A missing scratch dir must not take the 'create a ticket' use-case
        down with the 'download a file' one."""
        manager = SessionManager(BridgeSettings(scratch_enabled=False, jwt_secret=TEST_JWT_SECRET))
        session = await manager.register("ws-1", auth, project, profile=OPERATOR)
        assert session.policy.profile == OPERATOR
        assert session.policy.allows_remote_writes is True
        assert session.policy.allows_downloads is False

    async def test_decider_and_prompt_share_one_policy_object(
        self, settings: BridgeSettings, auth: AuthInfo, project: ResolvedProject,
    ) -> None:
        """The runner must hold the SAME policy the decider was built from —
        that identity is what stops the prompt and the gate from drifting."""
        session = await SessionManager(settings).register(
            "ws-1", auth, project, profile=OPERATOR,
        )
        assert session.runner is not None
        assert session.runner._policy is session.policy  # noqa: SLF001
