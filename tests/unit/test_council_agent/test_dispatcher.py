"""Unit tests for council-agent RpcDispatcher (T3.5.c).

The dispatcher routes inbound ``CouncilMessage.rpc_request`` frames to
per-op handlers.  All ops now have real handlers (exercised in their own
``test_<op>.py`` modules); the remaining dispatcher-level contract tested
here is the routing skeleton's edge behaviour:
  * Non-RpcRequest frames are ignored (logged, no response).
  * Unknown / empty op payload produces a visible error response and does
    not raise (so a newer Council can't crash an older agent's session).
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    CloneRepoRequest,
    CouncilHelloAck,
    CouncilMessage,
    RpcRequest,
)

# ---------------------------------------------------------------------------
# Helpers — capturing sender
# ---------------------------------------------------------------------------


class _Sender:
    """Captures outbound ``AgentMessage`` frames for assertion."""

    def __init__(self) -> None:
        self.sent: list[AgentMessage] = []

    async def __call__(self, msg: AgentMessage) -> None:
        self.sent.append(msg)


# ---------------------------------------------------------------------------
# Non-dispatch cases
# ---------------------------------------------------------------------------


class TestIgnoreNonRpcRequest:
    """Dispatcher silently ignores non-rpc_request frames (post-handshake)."""

    async def test_hello_ack_ignored(self) -> None:
        from council_agent.dispatcher import RpcDispatcher

        disp = RpcDispatcher()
        sender = _Sender()
        # hello_ack normally arrives pre-handshake; seeing it mid-stream
        # is a protocol oddity — dispatcher should not answer.
        await disp.handle(
            CouncilMessage(hello_ack=CouncilHelloAck(accepted=True)),
            sender,
        )
        assert sender.sent == []


# ---------------------------------------------------------------------------
# Per-op dispatch
# ---------------------------------------------------------------------------


@pytest.fixture
def dispatcher():
    from council_agent.dispatcher import RpcDispatcher

    return RpcDispatcher()


# All ops now have real handlers with their own test modules
# (``test_<op>.py`` / ``test_dispatcher_<op>.py``).  The dev-server pair is
# covered in ``test_dev_server.py``; the legacy task-analysis stub pair
# (``run_task_analysis`` / ``get_task_analysis_report``) was removed in
# T11.5.c.3.b (task-local analysis moved to Council, ADR-027 option C), so
# there are no remaining not-implemented stubs to exercise here.


# ---------------------------------------------------------------------------
# Unknown op handling
# ---------------------------------------------------------------------------


class TestUnknownOp:
    """A newly-added op that this agent version doesn't know about.

    Contract: dispatcher must NOT crash the session — it should send
    back a visible error (using a stable fallback response branch so
    Council can still deserialize) and log a warning.
    """

    async def test_empty_request_payload_responds_with_error(
        self,
        dispatcher,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        from council_agent.client import _current_oneof

        sender = _Sender()

        # Simulate "unknown op" by monkey-patching the oneof group
        # attribute.  pydantic-betterproto enforces cardinality at
        # construction, so we construct a valid frame first (clone_repo
        # branch) and then tamper with ``_group_current`` AFTER the
        # model validator has run.  Real-world trigger is a future-
        # version Council that adds a new op field the agent doesn't
        # know — the wire bytes would populate a field the agent's
        # proto-gen doesn't have, and ``_group_current`` would
        # naturally point at a branch the ``match`` doesn't cover.
        request = RpcRequest(
            request_id="req-future",
            clone_repo=CloneRepoRequest(task_id="t"),
        )
        msg = CouncilMessage(rpc_request=request)
        # Tamper after construction so pydantic's validator doesn't fire.
        object.__setattr__(request, "_group_current", {"payload": "future_op_v2"})

        # Should not raise.
        await dispatcher.handle(msg, sender)

        # Dispatcher should still respond so Council sees the in-flight
        # request_id get terminated — leaving it unanswered would show
        # up as a hung op in the Council UI.
        assert len(sender.sent) == 1
        out = sender.sent[0]
        assert _current_oneof(out, "payload") == "rpc_response"
        response = out.rpc_response
        assert response is not None
        assert response.request_id == "req-future"
        assert response.error
        assert "unknown" in response.error.lower()


# ---------------------------------------------------------------------------
# StreamClient integration — handler must receive the sender
# ---------------------------------------------------------------------------


class TestStreamClientHandlerSignature:
    """Regression guard: the handler signature carries a sender callable.

    T3.5.b shipped a (msg,) handler; T3.5.c widens it to (msg, send)
    so a dispatcher can emit response frames without reaching into
    the StreamClient's private state.
    """

    async def test_client_passes_sender_to_handler(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import asyncio

        from council_agent.client import StreamClient

        monkeypatch.setenv("AI_COUNCIL_AGENT_JWT_TOKEN", "t")
        monkeypatch.setenv("AI_COUNCIL_AGENT_HEARTBEAT_INTERVAL_SECONDS", "10")
        from council_agent.config import Settings

        settings = Settings()  # pyright: ignore[reportCallIssue]

        from tests.unit.test_council_agent.test_client import (
            _FakeChannel,
            _FakeControlChannel,
            _FakeStub,
        )

        fake = _FakeControlChannel()
        channel = _FakeChannel()

        received: list[tuple[CouncilMessage, object]] = []

        async def handler(msg: CouncilMessage, send) -> None:  # noqa: ANN001
            received.append((msg, send))
            # Send a response to prove the callback works.
            await send(AgentMessage())  # intentionally empty — test only needs call-site

        client = StreamClient(
            settings=settings,
            stub_factory=lambda: (_FakeStub(fake), channel),
            inbound_handler=handler,
        )

        stop = asyncio.Event()

        await fake.inbound.put(
            CouncilMessage(hello_ack=CouncilHelloAck(accepted=True)),
        )
        await fake.inbound.put(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="r1",
                    clone_repo=CloneRepoRequest(task_id="t1"),
                ),
            ),
        )

        session_task = asyncio.create_task(
            client._run_one_session(stop_event=stop, reconnect_count=0),
        )
        try:
            # Drain hello outbound.
            await asyncio.wait_for(fake.outbound.get(), timeout=0.5)
            # Wait for handler to receive the rpc_request.
            for _ in range(50):
                if received:
                    break
                await asyncio.sleep(0.01)
            assert received, "handler never received the rpc_request"
            assert callable(received[0][1]), "handler must get a sender callable"
        finally:
            await fake.inbound.put(None)
            await asyncio.wait_for(session_task, timeout=1.0)


# ---------------------------------------------------------------------------
# Permission server startup recovery (Finding T7.2.c-recovery)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestTaskSessionStartupRecovery:
    """Across an agent restart, the in-memory mentor-holder map is empty and the
    task stands' ``.claude/settings.json`` must keep their convention hooks.
    ``recover_task_sessions_on_startup`` re-writes settings for each task stand
    still on disk (and the mentor holder is recreated lazily on the next turn).
    """

    async def test_rewrites_settings_for_each_task_stand(
        self, tmp_path,  # noqa: ANN001
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher

        work_dir = tmp_path / "dev"
        work_dir.mkdir()
        (work_dir / "task-aaa111").mkdir()
        (work_dir / "task-bbb222").mkdir()
        # Garbage entries must be ignored by the scanner.
        (work_dir / "not-a-task").mkdir()
        (work_dir / "task-").mkdir()  # empty task_id after prefix
        (work_dir / "task-ccc333.tmp").touch()  # file, not dir

        disp = RpcDispatcher(work_dir=work_dir)
        await disp.recover_task_sessions_on_startup()
        # Each valid stand got a settings.json; garbage stands did not.
        assert (work_dir / "task-aaa111" / ".claude" / "settings.json").exists()
        assert (work_dir / "task-bbb222" / ".claude" / "settings.json").exists()
        assert not (work_dir / "not-a-task" / ".claude").exists()

    async def test_no_op_when_work_dir_missing(self, tmp_path) -> None:  # noqa: ANN001
        from council_agent.dispatcher import RpcDispatcher

        missing = tmp_path / "never_created"
        disp = RpcDispatcher(work_dir=missing)
        # Must not raise — first-ever boot is a valid state.
        await disp.recover_task_sessions_on_startup()


class TestOrphanStandReaping:
    """A stand outliving its task is expensive in a way nothing surfaces.

    Each one carries its own inner docker storage under /var/lib/sysbox — tens of
    GB. Measured 2026-07-31 on a laptop VM: ONE task in the database, FOUR
    containers alive, the oldest two hours past its deletion, disk at 39/39 GB and
    `no space left on device` landing in the middle of a running task.

    The reap existed but ran only at agent startup, which reads as covered and is
    not: a daemon that stays up for days never reaps at all. Startup recovery is a
    recovery path, not a garbage collector.
    """

    async def test_a_container_without_a_stand_is_reaped(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent import workspace_container as wc
        from council_agent.dispatcher import RpcDispatcher

        (tmp_path / "task-alive").mkdir()
        removed: list[str] = []

        async def _list() -> list[str]:
            return ["alive", "deleted"]

        async def _teardown(name: str) -> bool:
            removed.append(name)
            return True

        monkeypatch.setattr(wc, "list_orphan_task_containers", _list)
        monkeypatch.setattr(wc, "teardown_task_container", _teardown)

        d = RpcDispatcher(work_dir=tmp_path, workspace_container_mode="sysbox")
        assert await d.reap_orphan_task_containers() == 1
        # The stand that still exists belongs to a live task and is untouched.
        assert removed == [wc.container_name_for("deleted")]

    async def test_a_docker_failure_never_takes_the_agent_down(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent import workspace_container as wc
        from council_agent.dispatcher import RpcDispatcher

        async def _boom() -> list[str]:
            raise RuntimeError("docker is not answering")

        monkeypatch.setattr(wc, "list_orphan_task_containers", _boom)
        d = RpcDispatcher(work_dir=tmp_path, workspace_container_mode="sysbox")
        assert await d.reap_orphan_task_containers() == 0

    async def test_host_mode_has_no_stands_to_reap(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent import workspace_container as wc
        from council_agent.dispatcher import RpcDispatcher

        async def _unexpected() -> list[str]:
            raise AssertionError("must not ask docker in host mode")

        monkeypatch.setattr(wc, "list_orphan_task_containers", _unexpected)
        d = RpcDispatcher(work_dir=tmp_path)
        assert await d.reap_orphan_task_containers() == 0

    async def test_the_sweep_stops_with_the_agent(self, tmp_path: Path) -> None:
        """Written first as a bare `while True: sleep`, which kept the TaskGroup
        alive after its siblings finished and hung the whole suite."""
        from council_agent.dispatcher import RpcDispatcher

        d = RpcDispatcher(work_dir=tmp_path)
        stop = asyncio.Event()
        stop.set()
        await asyncio.wait_for(
            d.run_orphan_sweep(stop_event=stop, interval_s=3600.0), timeout=2.0,
        )


    async def test_the_sweep_reports_even_an_empty_pass(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A sweep silent when idle cannot be told from one that is not running —
        the same ambiguity that made the mentor's supervision unverifiable."""
        from council_agent import dispatcher as disp_mod
        from council_agent import mentor_supervisor  # noqa: F401  (logger shape)
        from council_agent.dispatcher import RpcDispatcher

        seen: list[dict] = []
        stop = asyncio.Event()

        async def _none() -> list[str]:
            stop.set()  # one pass is enough
            return []

        from council_agent import workspace_container as wc
        monkeypatch.setattr(wc, "list_orphan_task_containers", _none)
        monkeypatch.setattr(
            disp_mod.logger, "info",
            lambda *a, **kw: seen.append({"msg": a[0] if a else "", **kw}),
        )
        d = RpcDispatcher(work_dir=tmp_path, workspace_container_mode="sysbox")
        await asyncio.wait_for(
            d.run_orphan_sweep(stop_event=stop, interval_s=0.01), timeout=3.0,
        )
        assert any(
            e["msg"] == "orphan stand sweep" and e.get("reclaimed") == 0 for e in seen
        )


class TestStandsAreNotResurrected:
    """A directory on disk is not evidence that the task still exists.

    Recovery used to start a container for every `task-*` directory it found. A
    delete whose teardown failed leaves one behind, so every agent restart brought
    the stand back — forever, with nothing able to reap it: the orphan sweep keys
    on the worktree being GONE, and here it is not. Observed 2026-07-31, a toolkit
    update resurrected three stands whose tasks had been deleted hours earlier,
    each carrying its own inner docker store.

    The container is tied to work arriving for the task instead — the only signal
    the agent has that Council still knows about it.
    """

    async def test_recovery_restores_the_session_without_a_container(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher

        (tmp_path / "task-leftover").mkdir()
        started: list[str] = []
        d = RpcDispatcher(work_dir=tmp_path, workspace_container_mode="sysbox")
        monkeypatch.setattr(
            d, "_ensure_workspace_container",
            lambda task_id, stand: started.append(task_id),
        )
        await d.recover_task_sessions_on_startup()
        assert started == []

    async def test_the_first_turn_brings_the_container_up(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher

        (tmp_path / "task-live").mkdir()
        started: list[str] = []
        d = RpcDispatcher(work_dir=tmp_path, workspace_container_mode="sysbox")

        async def _ensure(task_id: str, stand: Path) -> None:
            started.append(task_id)

        monkeypatch.setattr(d, "_ensure_workspace_container", _ensure)
        await d.ensure_container_for_turn("live")
        assert started == ["live"]

    async def test_a_turn_for_an_uncloned_task_starts_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """No worktree means the clone has not run; that path owns the setup."""
        from council_agent.dispatcher import RpcDispatcher

        started: list[str] = []
        d = RpcDispatcher(work_dir=tmp_path, workspace_container_mode="sysbox")

        async def _ensure(task_id: str, stand: Path) -> None:
            started.append(task_id)

        monkeypatch.setattr(d, "_ensure_workspace_container", _ensure)
        await d.ensure_container_for_turn("never-cloned")
        assert started == []

    async def test_host_mode_never_touches_containers(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher

        (tmp_path / "task-live").mkdir()
        d = RpcDispatcher(work_dir=tmp_path)

        async def _unexpected(task_id: str, stand: Path) -> None:
            raise AssertionError("host mode has no container to ensure")

        monkeypatch.setattr(d, "_ensure_workspace_container", _unexpected)
        await d.ensure_container_for_turn("live")


@pytest.mark.asyncio
class TestCondemnedStands:
    """Council's delete signal must survive a failed removal.

    Before this, a `DeleteTask` whose `rmtree` raised was the end of the matter:
    the task row was gone so nothing would ever ask again, and the leftover
    directory was indistinguishable from a live stand. The user put it plainly —
    *when I delete a task there IS a clear signal* — and they were right. The
    signal arrived; the agent spent it on one attempt and forgot it.

    `.condemned/<task_id>` is that signal made durable. Two sweeps read it: this
    one for a transient cause, and the root timer for the root-owned case an
    unprivileged agent can never fix.
    """

    async def test_a_condemned_stand_is_removed_on_the_next_pass(
        self, tmp_path: Path,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.delete_task import CONDEMNED_DIRNAME

        stand = tmp_path / "task-stuck"
        stand.mkdir()
        (stand / "f").write_text("x")
        marker = tmp_path / CONDEMNED_DIRNAME / "stuck"
        marker.parent.mkdir()
        marker.write_text("")

        d = RpcDispatcher(work_dir=tmp_path)
        assert await d.finish_condemned_stands() == 1
        assert not stand.exists()
        assert not marker.exists(), "a carried-out instruction must stop repeating"

    async def test_a_stand_that_still_resists_stays_marked(
        self, tmp_path: Path,
    ) -> None:
        """The root-owned case. Dropping the marker here would lose the only
        record that Council ever asked, and the directory would go back to
        looking like a live stand."""
        if os.geteuid() == 0:
            pytest.skip("running as root — permission semantics don't apply")

        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.delete_task import CONDEMNED_DIRNAME

        stand = tmp_path / "task-rooted"
        inner = stand / "sub"
        inner.mkdir(parents=True)
        (inner / "f").write_text("x")
        inner.chmod(0o500)
        marker = tmp_path / CONDEMNED_DIRNAME / "rooted"
        marker.parent.mkdir()
        marker.write_text("")
        try:
            d = RpcDispatcher(work_dir=tmp_path)
            assert await d.finish_condemned_stands() == 0
            assert marker.exists(), (
                "the marker is the only thing that will bring the root timer back "
                "to this stand"
            )
        finally:
            inner.chmod(0o700)

    async def test_a_marker_whose_stand_is_already_gone_is_dropped(
        self, tmp_path: Path,
    ) -> None:
        """The root timer removes the directory and leaves the marker, on purpose:
        one place decides the instruction is done, and it is this one."""
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.delete_task import CONDEMNED_DIRNAME

        marker = tmp_path / CONDEMNED_DIRNAME / "vanished"
        marker.parent.mkdir()
        marker.write_text("")

        d = RpcDispatcher(work_dir=tmp_path)
        # Nothing reclaimed HERE — the count reports this sweep's own work, and
        # inflating it would make the log claim space it did not free.
        assert await d.finish_condemned_stands() == 0
        assert not marker.exists()

    async def test_no_markers_is_not_an_error(self, tmp_path: Path) -> None:
        from council_agent.dispatcher import RpcDispatcher

        d = RpcDispatcher(work_dir=tmp_path)
        assert await d.finish_condemned_stands() == 0

    async def test_recovery_does_not_revive_a_condemned_stand(
        self, tmp_path: Path,
    ) -> None:
        """The whole point. A stand Council ordered deleted must not come back as
        a working session just because its directory outlived the delete."""
        if os.geteuid() == 0:
            pytest.skip("running as root — permission semantics don't apply")

        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.delete_task import CONDEMNED_DIRNAME

        # Un-removable, so it is still there when recovery scans.
        stand = tmp_path / "task-condemned"
        inner = stand / "sub"
        inner.mkdir(parents=True)
        (inner / "f").write_text("x")
        inner.chmod(0o500)
        (tmp_path / CONDEMNED_DIRNAME).mkdir()
        (tmp_path / CONDEMNED_DIRNAME / "condemned").write_text("")
        # …next to a genuinely live one, which must still recover.
        (tmp_path / "task-live").mkdir()

        try:
            d = RpcDispatcher(work_dir=tmp_path)
            await d.recover_task_sessions_on_startup()
            assert (tmp_path / "task-live" / ".claude" / "settings.json").exists()
            assert not (stand / ".claude").exists(), (
                "recovery wrote a session into a stand Council had deleted"
            )
        finally:
            inner.chmod(0o700)
