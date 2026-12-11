"""Unit tests for council-agent reverse-connect stream client (T3.5.b).

Fake-stub injection pattern — we never spin up a real grpclib server.
The stream client takes a ``stub_factory`` that produces an object
implementing the narrow bidi-stream protocol used by betterproto's
generated ``CouncilAgentServiceStub.control_channel``.  Tests drive the
inbound side of the stream via an ``asyncio.Queue`` and observe the
outbound side via a second queue.

This keeps tests fast (<100ms each) and deterministic, while still
covering the important control flow: handshake success/rejection,
heartbeat cadence, reconnect backoff.
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterable, AsyncIterator

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    AgentHeartbeat,
    AgentMessage,
    CloneRepoRequest,
    CouncilHelloAck,
    CouncilMessage,
    RpcRequest,
)


class _FakeControlChannel:
    """Test double for betterproto's streaming RPC call.

    Impersonates the shape ``stub.control_channel(async_iterable,
    metadata=...)`` returns: an async iterator over ``CouncilMessage``
    that the caller consumes concurrently with pushing
    ``AgentMessage`` frames into the request iterable.

    The fake exposes two queues:
      * ``inbound``  — tests push ``CouncilMessage`` frames that the
                       client will see as if they came from Council.
      * ``outbound`` — receives every ``AgentMessage`` the client
                       sent, so tests can assert on ordering and
                       contents.

    An EOF sentinel (``None``) on ``inbound`` closes the stream as if
    Council disconnected cleanly.
    """

    def __init__(self) -> None:
        self.inbound: asyncio.Queue[CouncilMessage | None] = asyncio.Queue()
        self.outbound: asyncio.Queue[AgentMessage] = asyncio.Queue()
        self.metadata: dict[str, str] | None = None
        self._consumer_task: asyncio.Task[None] | None = None

    async def _consume_requests(self, request_iter: AsyncIterable[AgentMessage]) -> None:
        async for msg in request_iter:
            await self.outbound.put(msg)

    def __call__(
        self,
        request_iter: AsyncIterable[AgentMessage],
        *,
        metadata: list[tuple[str, str]] | None = None,
    ) -> AsyncIterator[CouncilMessage]:
        # betterproto stubs accept metadata as a list of pairs; we
        # normalise to a dict for easier test assertions.
        self.metadata = dict(metadata) if metadata else None
        # Spawn a background task to drain the request iterable into
        # the ``outbound`` queue while the test awaits on inbound.
        self._consumer_task = asyncio.create_task(self._consume_requests(request_iter))
        return self._iter_responses()

    async def _iter_responses(self) -> AsyncIterator[CouncilMessage]:
        while True:
            item = await self.inbound.get()
            if item is None:
                return
            yield item


class _FakeStub:
    """Minimal stand-in for ``CouncilAgentServiceStub``.

    Only exposes ``control_channel`` — the only RPC on the service.
    """

    def __init__(self, fake: _FakeControlChannel) -> None:
        self._fake = fake

    def control_channel(
        self,
        request_iter: AsyncIterable[AgentMessage],
        *,
        metadata: list[tuple[str, str]] | None = None,
    ) -> AsyncIterator[CouncilMessage]:
        return self._fake(request_iter, metadata=metadata)


class _FakeChannel:
    """Test double for ``grpclib.client.Channel`` — only needs ``close``."""

    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def settings():
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv("AI_COUNCIL_AGENT_JWT_TOKEN", "test-token")
    monkeypatch.setenv("AI_COUNCIL_AGENT_VM_NAME", "unit-test-vm")
    monkeypatch.setenv("AI_COUNCIL_AGENT_HEARTBEAT_INTERVAL_SECONDS", "0.05")
    monkeypatch.setenv("AI_COUNCIL_AGENT_RECONNECT_INITIAL_BACKOFF_SECONDS", "0.01")
    monkeypatch.setenv("AI_COUNCIL_AGENT_RECONNECT_MAX_BACKOFF_SECONDS", "0.08")
    try:
        from council_agent.config import Settings

        yield Settings()  # pyright: ignore[reportCallIssue]
    finally:
        monkeypatch.undo()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestHandshake:
    """AgentHello → CouncilHelloAck contract."""

    async def test_hello_is_first_outbound_frame(self, settings) -> None:
        from council_agent.client import StreamClient

        fake = _FakeControlChannel()
        channel = _FakeChannel()
        client = StreamClient(
            settings=settings,
            stub_factory=lambda: (_FakeStub(fake), channel),
        )
        stop = asyncio.Event()

        # Push an accepting ack so the session starts, then EOF so
        # _run_one_session returns cleanly for this micro-test.
        await fake.inbound.put(CouncilMessage(hello_ack=CouncilHelloAck(accepted=True, stream_id="s1")))
        await fake.inbound.put(None)

        await client._run_one_session(stop_event=stop, reconnect_count=0)

        first = await fake.outbound.get()
        assert first.hello is not None
        assert first.hello.vm_name == "unit-test-vm"
        assert first.hello.reconnect_count == 0
        # agent_version should be non-empty (set from settings)
        assert first.hello.agent_version

    async def test_hello_names_what_this_agent_can_do(self, settings) -> None:
        """Council refuses an agent that cannot act as a task's owner a turn of anyone else's task
        (RN-3.1c); the hello is where it learns which kind of agent it talks to."""
        from council_agent.client import StreamClient

        fake = _FakeControlChannel()
        client = StreamClient(settings=settings, stub_factory=lambda: (_FakeStub(fake), _FakeChannel()))
        await fake.inbound.put(CouncilMessage(hello_ack=CouncilHelloAck(accepted=True, stream_id="s1")))
        await fake.inbound.put(None)

        await client._run_one_session(stop_event=asyncio.Event(), reconnect_count=0)

        first = await fake.outbound.get()
        assert first.hello is not None
        assert "task_identity" in first.hello.capabilities

    async def test_hello_echoes_the_verdict_on_disk_when_it_connects(
        self, settings, tmp_path,
    ) -> None:
        """The root updater writes its verdict while the agent runs — a refused update
        does not swap, and a rollback writes after its restart. The hello must carry
        what result.json says when the stream opens, not what it said at boot."""
        from council_agent.client import StreamClient

        settings.update_dir = tmp_path
        fake = _FakeControlChannel()
        client = StreamClient(settings=settings, stub_factory=lambda: (_FakeStub(fake), _FakeChannel()))
        (tmp_path / "result.json").write_text(
            '{"status": "failed", "error": "the runtime failed its sha256 check", "bundle_id": "bnew"}',
        )
        await fake.inbound.put(CouncilMessage(hello_ack=CouncilHelloAck(accepted=True, stream_id="s1")))
        await fake.inbound.put(None)

        await client._run_one_session(stop_event=asyncio.Event(), reconnect_count=1)

        first = await fake.outbound.get()
        assert first.hello is not None
        assert first.hello.last_update_status == "failed"
        assert first.hello.last_update_error == "the runtime failed its sha256 check"
        assert first.hello.last_update_bundle_id == "bnew"

    async def test_jwt_sent_as_authorization_metadata(self, settings) -> None:
        from council_agent.client import StreamClient

        fake = _FakeControlChannel()
        channel = _FakeChannel()
        client = StreamClient(
            settings=settings,
            stub_factory=lambda: (_FakeStub(fake), channel),
        )
        stop = asyncio.Event()
        await fake.inbound.put(CouncilMessage(hello_ack=CouncilHelloAck(accepted=True)))
        await fake.inbound.put(None)

        await client._run_one_session(stop_event=stop, reconnect_count=0)

        assert fake.metadata is not None
        # grpclib expects HTTP/2 pseudo-header style — lowercase key,
        # "Bearer <token>" value.
        assert fake.metadata.get("authorization") == "Bearer test-token"

    async def test_rejection_raises_fatal(self, settings) -> None:
        from council_agent.client import StreamClient, StreamRejectedError

        fake = _FakeControlChannel()
        channel = _FakeChannel()
        client = StreamClient(
            settings=settings,
            stub_factory=lambda: (_FakeStub(fake), channel),
        )
        stop = asyncio.Event()
        await fake.inbound.put(
            CouncilMessage(hello_ack=CouncilHelloAck(accepted=False, reason="revoked")),
        )
        await fake.inbound.put(None)

        with pytest.raises(StreamRejectedError) as excinfo:
            await client._run_one_session(stop_event=stop, reconnect_count=0)
        assert "revoked" in str(excinfo.value)
        assert channel.closed

    async def test_non_hello_ack_first_frame_raises(self, settings) -> None:
        """Protocol contract: first frame from Council must be hello_ack.

        If Council misbehaves and sends an RpcRequest before the ack,
        the agent must tear down the session rather than dispatch
        mid-handshake.
        """
        from council_agent.client import ProtocolError, StreamClient

        fake = _FakeControlChannel()
        channel = _FakeChannel()
        client = StreamClient(
            settings=settings,
            stub_factory=lambda: (_FakeStub(fake), channel),
        )
        stop = asyncio.Event()
        # betterproto + pydantic enforces that oneof groups must have
        # exactly one populated branch — construct a minimally valid
        # RpcRequest with CloneRepoRequest as its payload branch.
        await fake.inbound.put(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="rogue",
                    clone_repo=CloneRepoRequest(task_id="t"),
                ),
            ),
        )
        await fake.inbound.put(None)

        with pytest.raises(ProtocolError):
            await client._run_one_session(stop_event=stop, reconnect_count=0)
        assert channel.closed


class TestHeartbeat:
    """Post-handshake the client emits AgentHeartbeat at cadence."""

    async def test_heartbeat_emitted_at_cadence(self, settings) -> None:
        from council_agent.client import StreamClient

        fake = _FakeControlChannel()
        channel = _FakeChannel()
        client = StreamClient(
            settings=settings,
            stub_factory=lambda: (_FakeStub(fake), channel),
        )
        stop = asyncio.Event()

        await fake.inbound.put(CouncilMessage(hello_ack=CouncilHelloAck(accepted=True)))

        session_task = asyncio.create_task(client._run_one_session(stop_event=stop, reconnect_count=0))
        try:
            # First outbound is hello; drain it.
            hello = await fake.outbound.get()
            assert hello.hello is not None

            # With heartbeat_interval=0.05s, two heartbeats fit comfortably
            # in 0.15s real time.  Tolerate scheduling jitter.
            h1 = await asyncio.wait_for(fake.outbound.get(), timeout=0.5)
            h2 = await asyncio.wait_for(fake.outbound.get(), timeout=0.5)
            assert h1.heartbeat is not None
            assert h2.heartbeat is not None
            assert isinstance(h1.heartbeat, AgentHeartbeat)
        finally:
            await fake.inbound.put(None)
            await asyncio.wait_for(session_task, timeout=1.0)

    async def test_heartbeat_carries_measured_resources_not_zeros(
        self, settings,
    ) -> None:
        """The regression this closes was three layers of nothing.

        `cpu_pct`/`mem_used_bytes`/`disk_used_bytes` were declared in the proto as
        a signal "for the Developer VMs UI", hardcoded to 0 here, dropped by
        agent-gateway, and rendered nowhere — so council-vm-laptop reaching 95 %
        of its disk was invisible while a live task failed to build its stack.

        Asserted on the DISK figures because they are the ones that must be
        non-zero on any real box: memory needs `/proc/meminfo` and CPU needs a
        second beat, but a filesystem always has a size.
        """
        from council_agent.client import StreamClient

        fake = _FakeControlChannel()
        channel = _FakeChannel()
        client = StreamClient(
            settings=settings, stub_factory=lambda: (_FakeStub(fake), channel),
        )
        stop = asyncio.Event()
        await fake.inbound.put(
            CouncilMessage(hello_ack=CouncilHelloAck(accepted=True)),
        )
        session_task = asyncio.create_task(
            client._run_one_session(stop_event=stop, reconnect_count=0),
        )
        try:
            await fake.outbound.get()  # hello
            hb = await asyncio.wait_for(fake.outbound.get(), timeout=0.5)
            assert hb.heartbeat is not None
            assert hb.heartbeat.disk_total_bytes > 0, (
                "the heartbeat is still sending placeholder zeros"
            )
            assert hb.heartbeat.disk_used_bytes > 0
            assert hb.heartbeat.disk_used_bytes <= hb.heartbeat.disk_total_bytes
        finally:
            await fake.inbound.put(None)
            await asyncio.wait_for(session_task, timeout=1.0)

    async def test_heartbeat_carries_vm_host_from_settings(self) -> None:
        """T10.4.followup-b.2 — install-script writes
        ``AI_COUNCIL_AGENT_VM_HOST`` to the config; the heartbeat
        loop MUST surface it so agent-gateway can hydrate
        ``developer_vm.vm_host``.  Empty (default) → empty field on
        the wire so the gateway forwarder no-ops."""
        from council_agent.client import StreamClient
        from council_agent.config import Settings

        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setenv("AI_COUNCIL_AGENT_JWT_TOKEN", "test-token")
        monkeypatch.setenv("AI_COUNCIL_AGENT_HEARTBEAT_INTERVAL_SECONDS", "0.05")
        monkeypatch.setenv("AI_COUNCIL_AGENT_VM_HOST", "192.168.1.50")
        try:
            settings_with_host = Settings()  # pyright: ignore[reportCallIssue]
        finally:
            monkeypatch.undo()

        fake = _FakeControlChannel()
        channel = _FakeChannel()
        client = StreamClient(
            settings=settings_with_host,
            stub_factory=lambda: (_FakeStub(fake), channel),
        )
        stop = asyncio.Event()
        await fake.inbound.put(
            CouncilMessage(hello_ack=CouncilHelloAck(accepted=True)),
        )
        session_task = asyncio.create_task(
            client._run_one_session(stop_event=stop, reconnect_count=0),
        )
        try:
            hello = await fake.outbound.get()
            assert hello.hello is not None
            hb = await asyncio.wait_for(fake.outbound.get(), timeout=0.5)
            assert hb.heartbeat is not None
            # The vm_host field carries through to the wire.
            assert hb.heartbeat.vm_host == "192.168.1.50"
        finally:
            await fake.inbound.put(None)
            await asyncio.wait_for(session_task, timeout=1.0)


class TestReconnectLoop:
    """Outer reconnect loop survives session errors with exponential backoff."""

    async def test_reset_on_stop_event(self, settings) -> None:
        """``run()`` returns cleanly when stop_event is set."""
        from council_agent.client import StreamClient

        fake = _FakeControlChannel()
        channel = _FakeChannel()
        client = StreamClient(
            settings=settings,
            stub_factory=lambda: (_FakeStub(fake), channel),
        )
        stop = asyncio.Event()

        await fake.inbound.put(CouncilMessage(hello_ack=CouncilHelloAck(accepted=True)))

        run_task = asyncio.create_task(client.run(stop_event=stop))

        # Let the handshake complete + a few heartbeats flow.
        await asyncio.wait_for(fake.outbound.get(), timeout=0.5)  # hello

        stop.set()
        # Belt-and-suspenders: an EOF also ends the session. The stop-aware read
        # loop no longer needs it (see test_stop_event_unblocks_idle_reader), but
        # pushing it keeps this test covering the clean-EOF path too.
        await fake.inbound.put(None)

        await asyncio.wait_for(run_task, timeout=1.0)

    async def test_stop_event_unblocks_idle_reader(self, settings) -> None:
        """SIGINT/SIGTERM path: setting stop_event ends the session even when
        the reader is parked on an idle stream (no inbound frame, no EOF).
        Before the stop-aware read loop this hung until Council sent a frame —
        the 'Ctrl-C doesn't quit' bug in foreground (systemd's SIGKILL masked
        it on a VM)."""
        from council_agent.client import StreamClient

        fake = _FakeControlChannel()
        channel = _FakeChannel()
        client = StreamClient(
            settings=settings,
            stub_factory=lambda: (_FakeStub(fake), channel),
        )
        stop = asyncio.Event()

        # Only the handshake ack — then the stream goes idle: no more frames and
        # crucially NO EOF sentinel, mimicking a live-but-quiet Council.
        await fake.inbound.put(CouncilMessage(hello_ack=CouncilHelloAck(accepted=True)))

        run_task = asyncio.create_task(client.run(stop_event=stop))
        await asyncio.wait_for(fake.outbound.get(), timeout=0.5)  # drain hello

        # Let the reader park on the idle stream, then signal shutdown.
        await asyncio.sleep(0.05)
        stop.set()

        # Must return promptly WITHOUT any EOF push — this is the Ctrl-C fix.
        await asyncio.wait_for(run_task, timeout=1.0)
        assert channel.closed

    async def test_reconnect_after_transient_error(self, settings) -> None:
        """Transient error → sleep backoff → retry with incremented reconnect_count."""
        from council_agent.client import StreamClient

        attempts: list[int] = []
        sessions: list[_FakeControlChannel] = []

        def factory() -> tuple[_FakeStub, _FakeChannel]:
            attempts.append(len(attempts))
            fake = _FakeControlChannel()
            sessions.append(fake)
            return _FakeStub(fake), _FakeChannel()

        client = StreamClient(settings=settings, stub_factory=factory)
        stop = asyncio.Event()

        run_task = asyncio.create_task(client.run(stop_event=stop))

        # First session: push ack, then simulate disconnect.
        # Wait for the first session to be created.
        for _ in range(50):
            if sessions:
                break
            await asyncio.sleep(0.01)
        assert sessions, "first session was never created"

        await sessions[0].inbound.put(CouncilMessage(hello_ack=CouncilHelloAck(accepted=True)))
        # Drain hello
        await asyncio.wait_for(sessions[0].outbound.get(), timeout=0.5)
        # Clean EOF → session ends → reconnect loop kicks in.
        await sessions[0].inbound.put(None)

        # Wait for the SECOND session to be created (proves reconnect happened).
        for _ in range(50):
            if len(sessions) >= 2:
                break
            await asyncio.sleep(0.01)
        assert len(sessions) >= 2, "client did not reconnect after clean disconnect"

        # Second session's hello should have reconnect_count >= 1.
        await sessions[1].inbound.put(CouncilMessage(hello_ack=CouncilHelloAck(accepted=True)))
        hello2 = await asyncio.wait_for(sessions[1].outbound.get(), timeout=0.5)
        assert hello2.hello is not None
        assert hello2.hello.reconnect_count >= 1

        # Shutdown.
        stop.set()
        await sessions[1].inbound.put(None)
        await asyncio.wait_for(run_task, timeout=1.0)

    async def test_rejection_is_fatal_no_reconnect(self, settings) -> None:
        """Rejected hello_ack → run() exits instead of looping forever."""
        from council_agent.client import StreamClient, StreamRejectedError

        fake = _FakeControlChannel()
        channel = _FakeChannel()
        client = StreamClient(
            settings=settings,
            stub_factory=lambda: (_FakeStub(fake), channel),
        )
        stop = asyncio.Event()
        await fake.inbound.put(
            CouncilMessage(hello_ack=CouncilHelloAck(accepted=False, reason="jwt revoked")),
        )
        await fake.inbound.put(None)

        with pytest.raises(StreamRejectedError):
            await client.run(stop_event=stop)


class TestInboundHandlerConcurrency:
    """Detached-task dispatch invariants (Finding #5 deadlock fix).

    The agent's inbound read loop MUST NOT await an inbound handler
    inline. Handlers can issue agent-initiated RPCs (Push →
    ``fetch_push_credential``, file_watcher → ``task_diff_changed``)
    whose responses arrive on the SAME stream — awaiting the handler
    inline would deadlock the read loop and the RPC response in
    lockstep. Each frame must spawn its own task; the loop has to
    continue iterating so reverse responses can be routed.
    """

    async def test_handler_can_await_reverse_response_without_deadlock(
        self, settings,
    ) -> None:
        """The classic Finding #5 repro condensed into a unit test.

        Scenario: handler receives RpcRequest, calls
        ``current_dispatcher.call(...)`` and awaits the matching
        reverse response. The reverse response only arrives if the
        inbound loop is still iterating — i.e. the handler must NOT be
        awaited inline.
        """
        from ai_council_proto.ai_council.agent.v1 import (
            AgentRpcResponse,
            RequestPushCredentialResponse,
            TaskDiffChangedRequest,
        )
        from council_agent.client import StreamClient

        fake = _FakeControlChannel()
        await fake.inbound.put(
            CouncilMessage(hello_ack=CouncilHelloAck(accepted=True, stream_id="s")),
        )

        handler_call_count = 0
        handler_completed = asyncio.Event()
        captured_response = []

        async def _handler(msg, send) -> None:  # noqa: ANN001
            nonlocal handler_call_count
            if _payload_kind(msg) != "rpc_request":
                return
            handler_call_count += 1
            # Issue an agent-initiated RPC and await the response.
            # If the read loop awaits THIS coroutine inline, the
            # ``handle_response`` for the reverse frame never runs
            # and this await deadlocks forever.  The test will
            # time out at the outer wait_for boundary.
            assert client.current_dispatcher is not None
            response = await client.current_dispatcher.call(
                task_diff_changed=TaskDiffChangedRequest(
                    task_id="t1", head_sha="abc",
                ),
                timeout=2.0,
            )
            captured_response.append(response)
            handler_completed.set()

        client = StreamClient(
            settings=settings,
            stub_factory=lambda: (_FakeStub(fake), _FakeChannel()),
            inbound_handler=_handler,
        )

        stop = asyncio.Event()
        run_task = asyncio.create_task(client.run(stop_event=stop))
        try:
            # Drive the scenario:
            #  1. Push an RpcRequest frame — handler starts, issues
            #     agent-initiated RPC, await begins.
            await fake.inbound.put(
                CouncilMessage(
                    rpc_request=RpcRequest(
                        request_id="rpc-1",
                        clone_repo=CloneRepoRequest(
                            task_id="t1", canonical_url="https://x", branch="m",
                        ),
                    ),
                ),
            )
            #  2. Wait for the agent's outbound side to emit the
            #     AgentRpcRequest envelope (post-hello, post-handler-
            #     start).  Then echo a matching response.
            request_id = None
            for _ in range(50):
                frame = await asyncio.wait_for(fake.outbound.get(), timeout=1.0)
                rpc_req = getattr(frame, "agent_rpc_request", None)
                if rpc_req is not None and rpc_req.request_id:
                    request_id = rpc_req.request_id
                    break
            assert request_id is not None, (
                "handler never emitted agent-initiated RPC — likely "
                "deadlocked at inbound await before reaching dispatcher.call"
            )
            await fake.inbound.put(
                CouncilMessage(
                    agent_rpc_response=AgentRpcResponse(
                        request_id=request_id,
                        request_push_credential=RequestPushCredentialResponse(
                            username="u", token="t",
                        ),
                        error="",
                    ),
                ),
            )
            #  3. Handler should finish under a reasonable cap.  Pre-
            #     fix this hangs until the 2 s dispatcher timeout, then
            #     the handler raises AgentRpcTimeoutError instead of
            #     setting handler_completed — both failure modes flunk
            #     the assertion.
            await asyncio.wait_for(handler_completed.wait(), timeout=3.0)
            assert handler_call_count == 1
            assert len(captured_response) == 1
        finally:
            stop.set()
            await fake.inbound.put(None)
            await asyncio.wait_for(run_task, timeout=2.0)

    async def test_handler_errors_logged_not_raised(self, settings) -> None:
        """A handler crash must not tear down the read loop.

        Detached tasks add a done callback; we assert the loop keeps
        consuming after a handler crashes.
        """
        from council_agent.client import StreamClient

        fake = _FakeControlChannel()
        await fake.inbound.put(
            CouncilMessage(hello_ack=CouncilHelloAck(accepted=True, stream_id="s")),
        )

        seen_frames: list[str] = []

        async def _handler(msg, send) -> None:  # noqa: ANN001
            kind = _payload_kind(msg)
            seen_frames.append(kind)
            if len(seen_frames) == 1:
                raise RuntimeError("boom")

        client = StreamClient(
            settings=settings,
            stub_factory=lambda: (_FakeStub(fake), _FakeChannel()),
            inbound_handler=_handler,
        )

        stop = asyncio.Event()
        run_task = asyncio.create_task(client.run(stop_event=stop))
        try:
            await fake.inbound.put(
                CouncilMessage(
                    rpc_request=RpcRequest(
                        request_id="r1",
                        clone_repo=CloneRepoRequest(
                            task_id="t", canonical_url="x", branch="m",
                        ),
                    ),
                ),
            )
            await fake.inbound.put(
                CouncilMessage(
                    rpc_request=RpcRequest(
                        request_id="r2",
                        clone_repo=CloneRepoRequest(
                            task_id="t", canonical_url="x", branch="m",
                        ),
                    ),
                ),
            )
            for _ in range(50):
                if len(seen_frames) >= 2:
                    break
                await asyncio.sleep(0.02)
            assert len(seen_frames) == 2, (
                f"second frame not delivered — read loop torn down by "
                f"handler crash. seen={seen_frames}"
            )
        finally:
            stop.set()
            await fake.inbound.put(None)
            await asyncio.wait_for(run_task, timeout=2.0)


def _payload_kind(msg: CouncilMessage) -> str:
    groups = getattr(msg, "_group_current", {})
    if isinstance(groups, dict):
        return groups.get("payload", "")
    return ""


class TestExponentialBackoff:
    """Backoff grows on repeated failures and caps at reconnect_max."""

    async def test_backoff_cap(self, settings) -> None:
        from council_agent.client import StreamClient

        # Only exercises ``_next_backoff`` which doesn't touch the
        # stub/channel — a dummy factory suffices.
        client = StreamClient(
            settings=settings,
            stub_factory=lambda: (None, None),  # pyright: ignore[reportArgumentType]
        )

        # Starting at initial = 0.01, doubling each failure:
        # 0.01 → 0.02 → 0.04 → 0.08 (cap) → 0.08 → ...
        b = settings.reconnect_initial_backoff_seconds
        observed = [b]
        for _ in range(6):
            b = client._next_backoff(b)
            observed.append(b)
        assert observed[-1] == pytest.approx(settings.reconnect_max_backoff_seconds)
        # Monotonic up to the cap.
        for prev, curr in zip(observed[:-1], observed[1:], strict=True):
            assert curr >= prev
        # Capped — never exceeds the max.
        for v in observed:
            assert v <= settings.reconnect_max_backoff_seconds + 1e-9
