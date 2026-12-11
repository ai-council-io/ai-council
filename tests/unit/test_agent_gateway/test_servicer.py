"""Unit tests for agent-gateway CouncilAgentServicer (T3.6.b).

The servicer terminates the reverse-connect ``ControlChannel`` stream:
validates the JWT in metadata, checks the VM row is non-revoked,
sends a ``CouncilHelloAck``, then loops on heartbeat / rpc_response /
exec_log frames.

We don't spin up a real grpclib server — we drive the servicer's
``control_channel`` coroutine directly with a fake ``Stream`` that
exposes the metadata + iterator API betterproto generates.
"""
from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock

import grpclib
import jwt
import pytest
from ai_council_proto.ai_council.agent.v1 import (
    AgentHeartbeat,
    AgentHello,
    AgentMessage,
    CouncilMessage,
)
from ai_council_proto.ai_council.state.v1 import (
    DeveloperVm as ProtoDeveloperVM,
)
from ai_council_proto.ai_council.state.v1 import (
    GetDeveloperVmResponse,
    SetDeveloperVmHostResponse,
    UpdateDeveloperVmLastSeenResponse,
    VmAgentTokenState,
)

# At least 32 bytes, HS256's minimum key length (RFC 7518 §3.2): a shorter one makes
# PyJWT warn, and pyproject.toml turns that warning into a failure.
JWT_SECRET = "test-secret-do-not-commit-hs256-key"


def _mint_token(
    *,
    sub: str = "user-1",
    jwt_type: str = "vm_agent",
    vm_id: str = "vm-1",
    exp_offset: int = 3600,
    jti: str = "jti-1",
) -> str:
    payload: dict[str, Any] = {"sub": sub, "exp": int(time.time()) + exp_offset}
    if jwt_type:
        payload["type"] = jwt_type
    if vm_id:
        payload["vm_id"] = vm_id
    if jti:
        payload["jti"] = jti
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


def _proto_vm(
    *, vm_id: str = "vm-1", enrollment_status: str = "pending",
    installed_bundle_id: str = "", agent_version: str = "",
) -> ProtoDeveloperVM:
    return ProtoDeveloperVM(
        id=vm_id,
        user_id="user-1",
        name="laptop",
        enrollment_status=enrollment_status,
        first_connected_at=0,
        last_seen_at=0,
        revoked_at=0,
        metadata_json="{}",
        created_at=int(time.time()),
        installed_bundle_id=installed_bundle_id,
        agent_version=agent_version,
    )


class _FakeStream:
    """Fake ``grpclib.server.Stream`` implementing just what the servicer uses.

    Real grpclib stream supports ``.metadata`` + ``__aiter__`` + ``send_message`` +
    ``end`` (close write side).  We capture outbound messages in
    ``sent`` for assertions.
    """

    def __init__(
        self,
        metadata: dict[str, str] | None,
        inbound: list[AgentMessage],
        *,
        auto_eof: bool = True,
    ) -> None:
        # grpclib's Metadata is a multidict, but a plain dict satisfies
        # the servicer's ``.get("authorization")`` lookup.
        self.metadata = metadata
        self._inbound = inbound
        self.sent: list[CouncilMessage] = []
        self._inbound_q: asyncio.Queue[AgentMessage | None] = asyncio.Queue()
        for msg in inbound:
            self._inbound_q.put_nowait(msg)
        if auto_eof:
            self._inbound_q.put_nowait(None)  # EOF sentinel

    async def send_message(self, msg: CouncilMessage) -> None:
        self.sent.append(msg)

    def __aiter__(self) -> AsyncIterator[AgentMessage]:
        return self._iter()

    async def _iter(self) -> AsyncIterator[AgentMessage]:
        while True:
            item = await self._inbound_q.get()
            if item is None:
                return
            yield item


@pytest.fixture
def state_stub() -> AsyncMock:
    stub = AsyncMock()
    stub.get_developer_vm = AsyncMock(
        return_value=GetDeveloperVmResponse(vm=_proto_vm(), token_state=VmAgentTokenState.LIVE),
    )
    stub.update_developer_vm_last_seen = AsyncMock(
        return_value=UpdateDeveloperVmLastSeenResponse(
            vm=_proto_vm(enrollment_status="online"),
        ),
    )
    # T10.4.followup-b.2 — heartbeat-vm_host forwarder.  Default
    # success response so happy-path tests don't have to wire it.
    stub.set_developer_vm_host = AsyncMock(
        return_value=SetDeveloperVmHostResponse(vm=_proto_vm()),
    )
    return stub


@pytest.fixture
def servicer(state_stub: AsyncMock):
    from agent_gateway.servicer import CouncilAgentServicer

    return CouncilAgentServicer(
        state_client=state_stub,
        jwt_secret=JWT_SECRET,
        jwt_algorithm="HS256",
    )


# ---------------------------------------------------------------------------
# Handshake rejections
# ---------------------------------------------------------------------------


class TestHandshakeRejected:
    """Every rejection path sends hello_ack(accepted=False) and closes."""

    async def _expect_rejected(
        self, stream: _FakeStream, reason_substring: str = "",
    ) -> None:
        assert len(stream.sent) == 1
        out = stream.sent[0]
        assert out.hello_ack is not None
        assert out.hello_ack.accepted is False
        if reason_substring:
            assert reason_substring.lower() in out.hello_ack.reason.lower()

    async def test_missing_authorization_metadata(self, servicer) -> None:  # noqa: ANN001
        stream = _FakeStream(
            metadata={},
            inbound=[AgentMessage(hello=AgentHello(agent_version="0.1.0"))],
        )
        await servicer.control_channel(stream)  # pyright: ignore[reportArgumentType]
        await self._expect_rejected(stream, "missing")

    async def test_malformed_bearer_scheme(self, servicer) -> None:  # noqa: ANN001
        stream = _FakeStream(
            metadata={"authorization": "NotBearer " + _mint_token()},
            inbound=[AgentMessage(hello=AgentHello())],
        )
        await servicer.control_channel(stream)  # pyright: ignore[reportArgumentType]
        await self._expect_rejected(stream, "bearer")

    async def test_invalid_signature(self, servicer) -> None:  # noqa: ANN001
        bad = jwt.encode(
            {"sub": "u", "type": "vm_agent", "vm_id": "v"}, "a-different-secret-of-hs256-length",
        )
        stream = _FakeStream(
            metadata={"authorization": f"Bearer {bad}"},
            inbound=[AgentMessage(hello=AgentHello())],
        )
        await servicer.control_channel(stream)  # pyright: ignore[reportArgumentType]
        await self._expect_rejected(stream, "invalid")

    async def test_session_token_rejected(self, servicer) -> None:  # noqa: ANN001
        session = _mint_token(jwt_type="session", vm_id="")
        stream = _FakeStream(
            metadata={"authorization": f"Bearer {session}"},
            inbound=[AgentMessage(hello=AgentHello())],
        )
        await servicer.control_channel(stream)  # pyright: ignore[reportArgumentType]
        await self._expect_rejected(stream, "vm_agent")

    async def test_revoked_vm_rejected(
        self, servicer, state_stub: AsyncMock,
    ) -> None:  # noqa: ANN001
        state_stub.get_developer_vm.return_value = GetDeveloperVmResponse(
            vm=_proto_vm(enrollment_status="revoked"), token_state=VmAgentTokenState.REVOKED,
        )
        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token()}"},
            inbound=[AgentMessage(hello=AgentHello())],
        )
        await servicer.control_channel(stream)  # pyright: ignore[reportArgumentType]
        await self._expect_rejected(stream, "revoked")

    async def test_missing_vm_rejected(
        self, servicer, state_stub: AsyncMock,
    ) -> None:  # noqa: ANN001
        state_stub.get_developer_vm.side_effect = grpclib.GRPCError(
            grpclib.const.Status.NOT_FOUND, "no such vm",
        )
        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token()}"},
            inbound=[AgentMessage(hello=AgentHello())],
        )
        await servicer.control_channel(stream)  # pyright: ignore[reportArgumentType]
        await self._expect_rejected(stream, "not found")

    @pytest.mark.parametrize("ledger", [VmAgentTokenState.REVOKED, VmAgentTokenState.UNKNOWN])
    async def test_a_token_the_ledger_no_longer_holds_is_refused(
        self, servicer, state_stub: AsyncMock, ledger: VmAgentTokenState,  # noqa: ANN001
    ) -> None:
        """RN-5.2: the VM is live, but this token was replaced — the reason says how to recover."""
        state_stub.get_developer_vm.return_value = GetDeveloperVmResponse(
            vm=_proto_vm(enrollment_status="online"), token_state=ledger,
        )
        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token(jti='jti-old')}"},
            inbound=[AgentMessage(hello=AgentHello())],
        )
        await servicer.control_channel(stream)  # pyright: ignore[reportArgumentType]
        await self._expect_rejected(stream, "no longer valid")
        ack = stream.sent[0].hello_ack
        assert ack is not None
        assert "install.sh --register-local-agent" in ack.reason
        assert state_stub.get_developer_vm.call_args[0][0].token_jti == "jti-old"

    async def test_a_token_without_a_ledger_id_is_refused(
        self, servicer, state_stub: AsyncMock,  # noqa: ANN001
    ) -> None:
        """Nothing to look up is not a pass: a ledger that was not asked vouches for nothing."""
        state_stub.get_developer_vm.return_value = GetDeveloperVmResponse(vm=_proto_vm())
        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token(jti='')}"},
            inbound=[AgentMessage(hello=AgentHello())],
        )
        await servicer.control_channel(stream)  # pyright: ignore[reportArgumentType]
        await self._expect_rejected(stream, "no longer valid")

    async def test_first_frame_not_hello(self, servicer) -> None:  # noqa: ANN001
        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token()}"},
            inbound=[AgentMessage(heartbeat=AgentHeartbeat())],
        )
        await servicer.control_channel(stream)  # pyright: ignore[reportArgumentType]
        await self._expect_rejected(stream, "hello")


# ---------------------------------------------------------------------------
# Handshake accepted + heartbeat path
# ---------------------------------------------------------------------------


class TestHandshakeAccepted:
    async def test_the_registry_learns_what_the_agent_can_do(self, servicer) -> None:  # noqa: ANN001
        """RN-3.1c: what the hello says the agent can do is what the dispatch path judges by."""
        for vm_id, said in (("vm-new", ["task_identity"]), ("vm-old", [])):
            stream = _FakeStream(
                metadata={"authorization": f"Bearer {_mint_token(vm_id=vm_id)}"},
                inbound=[AgentMessage(hello=AgentHello(agent_version="0.1.0", capabilities=said))],
            )
            await servicer.control_channel(stream)  # pyright: ignore[reportArgumentType]
            assert stream.sent[0].hello_ack is not None
            assert stream.sent[0].hello_ack.accepted is True

        assert servicer.registry.capabilities_of("vm-new") == frozenset({"task_identity"})
        assert servicer.registry.capabilities_of("vm-old") == frozenset(), "an agent predating it says nothing"

    async def test_valid_token_with_pending_vm_accepted(
        self, servicer, state_stub: AsyncMock,
    ) -> None:  # noqa: ANN001
        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token(vm_id='vm-42')}"},
            inbound=[AgentMessage(hello=AgentHello(agent_version="0.1.0"))],
        )
        await servicer.control_channel(stream)  # pyright: ignore[reportArgumentType]

        assert len(stream.sent) == 1
        out = stream.sent[0]
        assert out.hello_ack is not None
        assert out.hello_ack.accepted is True
        # stream_id is populated — Council-side correlation helper.
        assert out.hello_ack.stream_id
        # Servicer used the JWT's vm_id to look the VM up.
        state_stub.get_developer_vm.assert_awaited_once()
        call_args = state_stub.get_developer_vm.call_args[0][0]
        assert call_args.vm_id == "vm-42"
        # ...and asked the ledger about THIS token (RN-5.2).
        assert call_args.token_jti == "jti-1"

    async def test_hello_bundle_id_persisted_via_record_agent_version(
        self, servicer, state_stub: AsyncMock,
    ) -> None:  # noqa: ANN001
        """T-VMU — an accepted hello forwards the toolkit version to state."""
        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token(vm_id='vm-7')}"},
            inbound=[
                AgentMessage(
                    hello=AgentHello(
                        agent_version="0.1.0 (bnew123456789)",
                        bundle_id="bnew123456789",
                        last_update_status="succeeded",
                        last_update_bundle_id="bnew123456789",
                    ),
                ),
            ],
        )
        await servicer.control_channel(stream)  # pyright: ignore[reportArgumentType]

        state_stub.record_agent_version.assert_awaited_once()
        req = state_stub.record_agent_version.await_args.args[0]
        assert req.vm_id == "vm-7"
        assert req.installed_bundle_id == "bnew123456789"
        assert req.agent_version == "0.1.0 (bnew123456789)"
        assert req.last_update_status == "succeeded"
        assert req.last_update_bundle_id == "bnew123456789"

    async def test_unchanged_version_skips_redundant_write(
        self, servicer, state_stub: AsyncMock,
    ) -> None:  # noqa: ANN001
        """T-VMU — a flapping agent re-reporting the SAME bundle/version must
        not re-write the identical row on every reconnect."""
        state_stub.get_developer_vm.return_value = GetDeveloperVmResponse(
            vm=_proto_vm(
                vm_id="vm-1", enrollment_status="online",
                installed_bundle_id="bsame123", agent_version="vsame",
            ),
            token_state=VmAgentTokenState.LIVE,
        )
        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token(vm_id='vm-1')}"},
            inbound=[
                AgentMessage(
                    hello=AgentHello(bundle_id="bsame123", agent_version="vsame"),
                ),
            ],
        )
        await servicer.control_channel(stream)  # pyright: ignore[reportArgumentType]
        # Same bundle + version + no update echo → no write.
        state_stub.record_agent_version.assert_not_awaited()
        # But the handshake is still accepted.
        ack = stream.sent[0].hello_ack
        assert ack is not None
        assert ack.accepted is True

    async def test_record_agent_version_failure_does_not_break_handshake(
        self, servicer, state_stub: AsyncMock,
    ) -> None:  # noqa: ANN001
        """A state blip on version-persist must not reject the stream."""
        state_stub.record_agent_version.side_effect = grpclib.GRPCError(
            grpclib.const.Status.UNAVAILABLE, "state down",
        )
        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token(vm_id='vm-8')}"},
            inbound=[AgentMessage(hello=AgentHello(bundle_id="bx"))],
        )
        await servicer.control_channel(stream)  # pyright: ignore[reportArgumentType]
        # Handshake still accepted despite the version-persist failure.
        ack = stream.sent[0].hello_ack
        assert ack is not None
        assert ack.accepted is True

    async def test_heartbeat_triggers_last_seen_update(
        self, servicer, state_stub: AsyncMock,
    ) -> None:  # noqa: ANN001
        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token(vm_id='vm-1')}"},
            inbound=[
                AgentMessage(hello=AgentHello()),
                AgentMessage(heartbeat=AgentHeartbeat(cpu_pct=0.5)),
                AgentMessage(heartbeat=AgentHeartbeat(cpu_pct=0.6)),
            ],
        )
        await servicer.control_channel(stream)  # pyright: ignore[reportArgumentType]

        # Two heartbeats → two state-service calls.
        assert state_stub.update_developer_vm_last_seen.await_count == 2
        # Each call carried the vm_id from the JWT.
        for call in state_stub.update_developer_vm_last_seen.await_args_list:
            assert call[0][0].vm_id == "vm-1"

    async def test_heartbeat_on_revoked_vm_closes_stream(
        self, servicer, state_stub: AsyncMock,
    ) -> None:  # noqa: ANN001
        """Mid-session revocation: agent-gateway notices on next heartbeat.

        state-service's update RPC preserves ``revoked`` status.
        When the response carries ``enrollment_status='revoked'`` the
        servicer stops reading further frames — Council's control plane
        flipped the ledger, we must disconnect.
        """
        # First heartbeat returns 'online' → OK.  Second returns
        # 'revoked' → servicer must stop.
        state_stub.update_developer_vm_last_seen.side_effect = [
            UpdateDeveloperVmLastSeenResponse(vm=_proto_vm(enrollment_status="online")),
            UpdateDeveloperVmLastSeenResponse(vm=_proto_vm(enrollment_status="revoked")),
        ]
        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token()}"},
            # Send three heartbeats — after the second, servicer must
            # stop even though the third is still in the queue.
            inbound=[
                AgentMessage(hello=AgentHello()),
                AgentMessage(heartbeat=AgentHeartbeat()),
                AgentMessage(heartbeat=AgentHeartbeat()),
                AgentMessage(heartbeat=AgentHeartbeat()),
            ],
        )
        await servicer.control_channel(stream)  # pyright: ignore[reportArgumentType]
        # Only the first two heartbeats trigger updates.
        assert state_stub.update_developer_vm_last_seen.await_count == 2


# ---------------------------------------------------------------------------
# Heartbeat vm_host propagation (T10.4.followup-b.2)
# ---------------------------------------------------------------------------


class TestHeartbeatVMHostPropagation:
    """Agent reports its auto-detected outbound IP via heartbeat;
    agent-gateway forwards to state-service with ``if_empty=True`` so
    operator UI overrides win."""

    async def test_non_empty_vm_host_forwarded_with_if_empty_true(
        self, servicer, state_stub: AsyncMock,  # noqa: ANN001
    ) -> None:
        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token(vm_id='vm-1')}"},
            inbound=[
                AgentMessage(hello=AgentHello()),
                AgentMessage(
                    heartbeat=AgentHeartbeat(vm_host="192.168.1.50"),
                ),
            ],
        )
        await servicer.control_channel(stream)  # pyright: ignore[reportArgumentType]
        state_stub.set_developer_vm_host.assert_awaited_once()
        call_arg = state_stub.set_developer_vm_host.await_args.args[0]
        assert call_arg.vm_id == "vm-1"
        assert call_arg.vm_host == "192.168.1.50"
        # Precedence guard — operator UI override always wins.
        assert call_arg.if_empty is True
        # T10.4.followup-c — agent self-report must NOT carry an
        # actor_id; that would flood the audit log every ~10s.  Only
        # operator-driven api-gateway PUT populates actor_id.
        assert call_arg.actor_id == ""

    async def test_empty_vm_host_skips_forward(
        self, servicer, state_stub: AsyncMock,  # noqa: ANN001
    ) -> None:
        """Older agents (pre-followup-b.2) or operators who cleared
        ``AI_COUNCIL_AGENT_VM_HOST`` send an empty string — must not
        fire a no-op SetDeveloperVMHost call."""
        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token()}"},
            inbound=[
                AgentMessage(hello=AgentHello()),
                AgentMessage(heartbeat=AgentHeartbeat()),  # vm_host=""
            ],
        )
        await servicer.control_channel(stream)  # pyright: ignore[reportArgumentType]
        # Last-seen update still fires — that's the heartbeat's primary
        # contract.  vm_host forward does NOT.
        assert state_stub.update_developer_vm_last_seen.await_count == 1
        state_stub.set_developer_vm_host.assert_not_awaited()

    async def test_whitespace_only_vm_host_skipped_after_strip(
        self, servicer, state_stub: AsyncMock,  # noqa: ANN001
    ) -> None:
        """Defensive: a config that wrote whitespace into the env var
        shouldn't trigger a SetDeveloperVMHost call (which the
        state-service would reject as effectively-empty after its own
        strip)."""
        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token()}"},
            inbound=[
                AgentMessage(hello=AgentHello()),
                AgentMessage(heartbeat=AgentHeartbeat(vm_host="   ")),
            ],
        )
        await servicer.control_channel(stream)  # pyright: ignore[reportArgumentType]
        state_stub.set_developer_vm_host.assert_not_awaited()

    async def test_forwarder_failure_does_not_kill_session(
        self, servicer, state_stub: AsyncMock,  # noqa: ANN001
    ) -> None:
        """vm_host propagation is convenience; a state-service blip
        on the host-set MUST NOT close the agent's session.  The
        last-seen update is the primary heartbeat contract."""
        state_stub.set_developer_vm_host.side_effect = grpclib.GRPCError(
            grpclib.const.Status.UNAVAILABLE, "state down",
        )
        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token()}"},
            inbound=[
                AgentMessage(hello=AgentHello()),
                AgentMessage(
                    heartbeat=AgentHeartbeat(vm_host="192.168.1.50"),
                ),
                AgentMessage(
                    heartbeat=AgentHeartbeat(vm_host="192.168.1.50"),
                ),
            ],
        )
        # Should complete without raising.
        await servicer.control_channel(stream)  # pyright: ignore[reportArgumentType]
        # Both heartbeats triggered forwarder attempts even though
        # the first one failed — best-effort retried on next tick.
        assert state_stub.set_developer_vm_host.await_count == 2
        # Last-seen updates still fired for both — session alive.
        assert state_stub.update_developer_vm_last_seen.await_count == 2


# ---------------------------------------------------------------------------
# Helper — token round-trip with validate_jwt
# ---------------------------------------------------------------------------


class TestRegistryIntegration:
    """rpc_response / exec_log dispatch + session lifecycle (T3.6.c)."""

    async def test_rpc_response_resolves_pending_future(
        self, servicer, state_stub: AsyncMock,  # noqa: ANN001, ARG002
    ) -> None:
        from ai_council_proto.ai_council.agent.v1 import (
            CloneRepoResponse,
            RpcResponse,
        )

        # Pre-register a pending future on the session the servicer
        # will eventually own.  We do this by registering in the
        # shared registry under the same vm_id; the servicer's
        # register call will EVICT this stale session — so we wire
        # the test differently: let the servicer create its session,
        # then hook into it and register the pending future.
        #
        # Strategy: inspect the registry mid-stream via a fake inbound
        # sequence that triggers pending creation before the response
        # arrives.  Simpler: use the registry API after the hello has
        # been processed by delaying the rpc_response frame enough
        # for the servicer to register the session.  Since _FakeStream
        # feeds everything eagerly, we hook via a custom inbound
        # generator.
        # For this test we'll use a simpler approach: run the session
        # and inspect results.  Register the future from a background
        # task after the session appears.

        session_captured: list[StreamSession] = []

        from agent_gateway.registry import StreamSession

        async def arm_future_after_register() -> None:
            # Busy-wait for the session to appear, then register a
            # pending future + feed a matching rpc_response via the
            # fake stream's inbound queue.
            for _ in range(100):
                current = await servicer.registry.get("vm-1")
                if current is not None:
                    session_captured.append(current)
                    current.register_pending("req-42")
                    return
                await asyncio.sleep(0.001)
            pytest.fail("session never appeared in registry")

        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token()}"},
            inbound=[AgentMessage(hello=AgentHello())],
            auto_eof=False,
        )

        arm_task = asyncio.create_task(arm_future_after_register())
        session_task = asyncio.create_task(
            servicer.control_channel(stream),  # pyright: ignore[reportArgumentType]
        )

        # Wait for the arm task to finish registering the future.
        await arm_task
        assert session_captured
        session = session_captured[0]

        # Now push the rpc_response into the stream's inbound queue.
        await stream._inbound_q.put(
            AgentMessage(
                rpc_response=RpcResponse(
                    request_id="req-42",
                    clone_repo=CloneRepoResponse(),
                ),
            ),
        )
        await stream._inbound_q.put(None)  # EOF

        await asyncio.wait_for(session_task, timeout=1.0)

        # The future registered by arm_future_after_register must have
        # been resolved by the servicer's rpc_response branch.
        # The future is gone from _pending after resolve; but we kept
        # a reference?  No — register_pending returned the Future but
        # we didn't capture it.  Re-register to verify the map is clean.
        assert not session.is_pending("req-42")

    async def test_exec_log_pushed_into_log_queue(self, servicer) -> None:  # noqa: ANN001
        from ai_council_proto.ai_council.agent.v1 import ExecLogLine, LogStream

        log_q_ref: list[asyncio.Queue] = []

        async def arm_log_queue_after_register() -> None:
            for _ in range(100):
                current = await servicer.registry.get("vm-1")
                if current is not None:
                    log_q_ref.append(current.open_log_queue("exec-1"))
                    return
                await asyncio.sleep(0.001)
            pytest.fail("session never appeared in registry")

        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token()}"},
            inbound=[AgentMessage(hello=AgentHello())],
            auto_eof=False,
        )

        arm_task = asyncio.create_task(arm_log_queue_after_register())
        session_task = asyncio.create_task(
            servicer.control_channel(stream),  # pyright: ignore[reportArgumentType]
        )

        await arm_task
        log_q = log_q_ref[0]

        exec_log = ExecLogLine(
            request_id="exec-1", stream=LogStream.STDOUT, line="hello",
        )
        await stream._inbound_q.put(AgentMessage(exec_log=exec_log))
        await stream._inbound_q.put(None)
        await asyncio.wait_for(session_task, timeout=1.0)

        received = await asyncio.wait_for(log_q.get(), timeout=0.5)
        # The servicer forwards the ExecLogLine proto as-is (session
        # keeps routing transport-neutral — no unpacking).
        assert received is exec_log

    async def test_prompt_event_pushed_into_prompt_event_queue(
        self, servicer,  # noqa: ANN001
    ) -> None:
        """P6.5 / T6.10.c — incoming AgentMessage.prompt_event frames
        route into the per-request prompt-event queue (mirror of the
        exec_log path)."""
        from ai_council_proto.ai_council.agent.v1 import (
            PromptEvent,
            TextDeltaEvent,
        )

        prompt_q_ref: list[asyncio.Queue] = []

        async def arm_prompt_queue_after_register() -> None:
            for _ in range(100):
                current = await servicer.registry.get("vm-1")
                if current is not None:
                    prompt_q_ref.append(
                        current.open_prompt_event_queue("turn-1"),
                    )
                    return
                await asyncio.sleep(0.001)
            pytest.fail("session never appeared in registry")

        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token()}"},
            inbound=[AgentMessage(hello=AgentHello())],
            auto_eof=False,
        )

        arm_task = asyncio.create_task(arm_prompt_queue_after_register())
        session_task = asyncio.create_task(
            servicer.control_channel(stream),  # pyright: ignore[reportArgumentType]
        )

        await arm_task
        prompt_q = prompt_q_ref[0]

        evt = PromptEvent(
            request_id="turn-1",
            text_delta=TextDeltaEvent(text="hi"),
        )
        await stream._inbound_q.put(AgentMessage(prompt_event=evt))
        await stream._inbound_q.put(None)
        await asyncio.wait_for(session_task, timeout=1.0)

        received = await asyncio.wait_for(prompt_q.get(), timeout=0.5)
        assert received is evt

    async def test_terminal_rpc_response_for_run_prompt_closes_prompt_queue(
        self, servicer,  # noqa: ANN001
    ) -> None:
        """When the agent emits a terminal RpcResponse.run_prompt, the
        public-port servicer must close the matching prompt-event queue
        so any StreamPromptEvents reader exits via EOF (P6.5 mirror of
        the exec close-on-terminal contract).
        """
        from agent_gateway.registry import PROMPT_EVENT_QUEUE_EOF
        from ai_council_proto.ai_council.agent.v1 import (
            RpcResponse,
            RunPromptResponse,
        )

        prompt_q_ref: list[asyncio.Queue] = []

        async def arm_prompt_queue_after_register() -> None:
            for _ in range(100):
                current = await servicer.registry.get("vm-1")
                if current is not None:
                    # Pre-register the pending future for the terminal
                    # rpc_response handler to resolve.
                    current.register_pending("turn-1")
                    prompt_q_ref.append(
                        current.open_prompt_event_queue("turn-1"),
                    )
                    return
                await asyncio.sleep(0.001)
            pytest.fail("session never appeared in registry")

        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token()}"},
            inbound=[AgentMessage(hello=AgentHello())],
            auto_eof=False,
        )

        arm_task = asyncio.create_task(arm_prompt_queue_after_register())
        session_task = asyncio.create_task(
            servicer.control_channel(stream),  # pyright: ignore[reportArgumentType]
        )
        await arm_task
        prompt_q = prompt_q_ref[0]

        terminal = RpcResponse(
            request_id="turn-1",
            run_prompt=RunPromptResponse(session_id="sess-1"),
        )
        await stream._inbound_q.put(AgentMessage(rpc_response=terminal))
        await stream._inbound_q.put(None)
        await asyncio.wait_for(session_task, timeout=1.0)

        # Reader sees EOF — no leftover frames.
        got = await asyncio.wait_for(prompt_q.get(), timeout=0.5)
        assert got is PROMPT_EVENT_QUEUE_EOF

    async def test_agent_disconnect_mid_turn_writes_a_terminal(
        self, servicer,  # noqa: ANN001
    ) -> None:
        """An agent that drops mid-turn must still leave the turn terminal.

        Flushing the partial history alone (the old behaviour) left the turn
        non-terminal forever: the UI's completion oracle is the persisted
        terminal row, so the user sat in front of a reply that could never
        arrive. The stream must end with ``error{code:"agent_disconnected"}``.
        """
        from agent_gateway.registry import PROMPT_EVENT_QUEUE_EOF
        from ai_council_proto.ai_council.agent.v1 import (
            PromptEvent,
            TextDeltaEvent,
        )

        prompt_q_ref: list[asyncio.Queue] = []

        async def arm_turn_after_register() -> None:
            for _ in range(100):
                current = await servicer.registry.get("vm-1")
                if current is not None:
                    # Same arming the dispatch path does for a worker turn.
                    current.attach_or_arm_turn("turn-1", "task-1", 3600)
                    prompt_q_ref.append(
                        current.open_prompt_event_queue("turn-1"),
                    )
                    return
                await asyncio.sleep(0.001)
            pytest.fail("session never appeared in registry")

        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token()}"},
            inbound=[AgentMessage(hello=AgentHello())],
            auto_eof=False,
        )

        arm_task = asyncio.create_task(arm_turn_after_register())
        session_task = asyncio.create_task(
            servicer.control_channel(stream),  # pyright: ignore[reportArgumentType]
        )
        await arm_task
        prompt_q = prompt_q_ref[0]

        await stream._inbound_q.put(
            AgentMessage(
                prompt_event=PromptEvent(
                    request_id="turn-1",
                    text_delta=TextDeltaEvent(text="partial"),
                ),
            ),
        )
        # Agent drops without ever sending its terminal RpcResponse.
        await stream._inbound_q.put(None)
        await asyncio.wait_for(session_task, timeout=1.0)

        assert (await asyncio.wait_for(prompt_q.get(), timeout=0.5)).text_delta
        terminal = await asyncio.wait_for(prompt_q.get(), timeout=0.5)
        assert terminal.error is not None
        assert terminal.error.code == "agent_disconnected"
        assert (
            await asyncio.wait_for(prompt_q.get(), timeout=0.5)
            is PROMPT_EVENT_QUEUE_EOF
        )

    async def test_finally_deregisters_and_cancels_pending(
        self, servicer,  # noqa: ANN001
    ) -> None:
        """When the stream closes, the session must be removed from
        the registry and any straggler pending futures cancelled.
        """
        captured: list[StreamSession] = []
        pending_ref: list[asyncio.Future] = []

        from agent_gateway.registry import StreamSession

        async def arm_and_wait() -> None:
            for _ in range(100):
                current = await servicer.registry.get("vm-1")
                if current is not None:
                    captured.append(current)
                    pending_ref.append(current.register_pending("stuck"))
                    return
                await asyncio.sleep(0.001)

        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token()}"},
            inbound=[AgentMessage(hello=AgentHello())],
            auto_eof=False,
        )
        arm_task = asyncio.create_task(arm_and_wait())
        session_task = asyncio.create_task(
            servicer.control_channel(stream),  # pyright: ignore[reportArgumentType]
        )

        await arm_task
        # Close the stream.
        await stream._inbound_q.put(None)
        await asyncio.wait_for(session_task, timeout=1.0)

        # Registry is empty for this vm.
        assert await servicer.registry.get("vm-1") is None
        # The pending future got cancelled.
        assert pending_ref[0].cancelled()


def test_mapping_binds_control_channel_to_stream_aware_handler() -> None:
    """Regression guard: ``__mapping__`` must point at our stream-aware
    ``control_channel`` rather than betterproto's wrapper.

    If a future betterproto release renames the internal dunder, this
    test will catch it — our handler depends on direct Stream access
    for metadata.
    """
    from agent_gateway.servicer import CouncilAgentServicer

    state_stub = AsyncMock()
    servicer = CouncilAgentServicer(
        state_client=state_stub, jwt_secret="x",
    )
    mapping = servicer.__mapping__()
    handler = mapping["/ai_council.agent.v1.CouncilAgentService/ControlChannel"]
    # The bound handler IS our control_channel (not wrapped).
    assert handler.func.__func__ is CouncilAgentServicer.control_channel


class TestDuplicateInFlightRefusalIsNotATerminal:
    """The agent's duplicate-dispatch sentinel (gateway-restart hole).

    Council re-forwarding a RunPrompt whose runner the agent still has is
    refused with the exact ``a turn is already in flight for request_id=…``
    error.  For a turn armed here that frame is proof the work is ONGOING:
    finalizing on it would orphan the live turn, fail-open the dispatch, and
    let the driver start a second worker in the same stand.
    """

    async def test_refusal_keeps_the_turn_armed_until_the_real_terminal(
        self, servicer,  # noqa: ANN001
    ) -> None:
        from agent_gateway.turn_supervisor import DUPLICATE_IN_FLIGHT_PREFIX
        from ai_council_proto.ai_council.agent.v1 import (
            PromptEvent,
            RpcResponse,
            RunPromptResponse,
            TurnCompleteEvent,
        )

        outcome_refs: list[tuple] = []

        async def arm_turn_after_register() -> None:
            for _ in range(100):
                current = await servicer.registry.get("vm-1")
                if current is not None:
                    outcome_refs.append(
                        current.attach_or_arm_turn("turn-1", "task-1", 3600),
                    )
                    return
                await asyncio.sleep(0.001)
            pytest.fail("session never appeared in registry")

        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token()}"},
            inbound=[AgentMessage(hello=AgentHello())],
            auto_eof=False,
        )
        arm_task = asyncio.create_task(arm_turn_after_register())
        session_task = asyncio.create_task(
            servicer.control_channel(stream),  # pyright: ignore[reportArgumentType]
        )
        await arm_task
        future, _should_forward = outcome_refs[0]

        # The duplicate refusal arrives first…
        await stream._inbound_q.put(
            AgentMessage(
                rpc_response=RpcResponse(
                    request_id="turn-1",
                    error=f"{DUPLICATE_IN_FLIGHT_PREFIX}turn-1",
                ),
            ),
        )
        # …then the agent's real work continues and terminalizes normally.
        await stream._inbound_q.put(
            AgentMessage(
                prompt_event=PromptEvent(
                    request_id="turn-1",
                    turn_complete=TurnCompleteEvent(session_id="s"),
                ),
            ),
        )
        real_terminal = RpcResponse(
            request_id="turn-1",
            run_prompt=RunPromptResponse(session_id="s", final_text="done"),
        )
        await stream._inbound_q.put(AgentMessage(rpc_response=real_terminal))
        await stream._inbound_q.put(None)
        await asyncio.wait_for(session_task, timeout=1.0)

        # The dispatch waiter got the REAL outcome, not the refusal.
        assert future.result() is real_terminal

    async def test_refusal_for_an_unknown_turn_finalizes_as_usual(
        self, servicer,  # noqa: ANN001
    ) -> None:
        """Same error text for a request_id that is NOT armed here is an
        ordinary failure and resolves the pending op as before."""
        from agent_gateway.turn_supervisor import DUPLICATE_IN_FLIGHT_PREFIX
        from ai_council_proto.ai_council.agent.v1 import RpcResponse

        pending_refs: list[asyncio.Future] = []

        async def register_after_session() -> None:
            for _ in range(100):
                current = await servicer.registry.get("vm-1")
                if current is not None:
                    pending_refs.append(current.register_pending("stranger"))
                    return
                await asyncio.sleep(0.001)
            pytest.fail("session never appeared in registry")

        stream = _FakeStream(
            metadata={"authorization": f"Bearer {_mint_token()}"},
            inbound=[AgentMessage(hello=AgentHello())],
            auto_eof=False,
        )
        arm_task = asyncio.create_task(register_after_session())
        session_task = asyncio.create_task(
            servicer.control_channel(stream),  # pyright: ignore[reportArgumentType]
        )
        await arm_task

        refusal = RpcResponse(
            request_id="stranger",
            error=f"{DUPLICATE_IN_FLIGHT_PREFIX}stranger",
        )
        await stream._inbound_q.put(AgentMessage(rpc_response=refusal))
        await stream._inbound_q.put(None)
        await asyncio.wait_for(session_task, timeout=1.0)

        assert pending_refs[0].result() is refusal


def test_token_minted_here_matches_shared_validator() -> None:
    """Regression guard: our test fixture + shared validator must agree.

    If the token shape drifts (claim renamed, algorithm changed) we
    want the failure in isolation, not deep inside the servicer.
    """
    from ai_council_shared.auth import validate_jwt

    token = _mint_token(vm_id="vm-99")
    info = validate_jwt(token, JWT_SECRET)
    assert info.jwt_type == "vm_agent"
    assert info.vm_id == "vm-99"


# Sanity check helper: encode a JWT payload by hand to guard against
# a silent PyJWT version bump changing alg defaults.
def _b64url(payload: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
