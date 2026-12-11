"""Tests for the ``dispatch_to_agent`` placeholder activity (T3.6.f, ADR-025).

Drives the activity function directly with a mocked AgentGatewayServiceStub.
Channel teardown, proto JSON round-trip, and error propagation are
the full behavioural contract — op-specific builders that wrap this
activity land in T4.3–T4.6.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, MagicMock, patch

import grpclib
import grpclib.const
import pytest
from ai_council_proto.ai_council.agent.v1 import (
    CloneRepoRequest,
    CloneRepoResponse,
    RpcRequest,
    RpcResponse,
    RunPromptRequest,
    RunPromptResponse,
)
from ai_council_proto.ai_council.agent_gateway.v1 import DispatchToAgentResponse
from orchestrator_service.activities.dispatch_agent import (
    DispatchToAgentResult,
    dispatch_to_agent,
)


def _build_request(request_id: str = "req-1") -> str:
    return RpcRequest(
        request_id=request_id,
        clone_repo=CloneRepoRequest(
            task_id="task-1",
            canonical_url="https://github.com/acme/alpha.git",
            branch="main",
        ),
    ).to_json()


def _build_armed_request(request_id: str = "req-1") -> str:
    """A workspace turn: RunPrompt WITHOUT ``system_prompt_override`` —
    the shape the gateway idle-supervises and the activity dispatches
    with no transport deadline."""
    return RpcRequest(
        request_id=request_id,
        run_prompt=RunPromptRequest(task_id="task-1", message="do the work"),
    ).to_json()


def _patch_stub(response_or_exc):  # noqa: ANN001, ANN202
    mock_stub = AsyncMock()
    if isinstance(response_or_exc, BaseException):
        mock_stub.dispatch_to_agent = AsyncMock(side_effect=response_or_exc)
    else:
        mock_stub.dispatch_to_agent = AsyncMock(return_value=response_or_exc)
    mock_channel = MagicMock()
    return (
        patch(
            "orchestrator_service.activities.dispatch_agent.create_stub",
            return_value=(mock_stub, mock_channel),
        ),
        mock_stub,
        mock_channel,
    )


def _patch_settings():  # noqa: ANN202
    return patch(
        "orchestrator_service.activities.dispatch_agent.settings",
        MagicMock(agent_gateway_host="agent-gateway:50101"),
    )


# ---------------------------------------------------------------------------
# Wire-level capture: what deadline the call ACTUALLY carries
# ---------------------------------------------------------------------------
#
# ``_patch_stub`` replaces the stub, so it can only ever report the argument
# the activity passed — which is not the deadline the RPC travels with.
# betterproto resolves a per-call ``timeout=None`` to the STUB's default
# (``self.timeout if timeout is None else timeout``), so "the activity passed
# None" and "the call has no deadline" are different claims, and for eight
# weeks only the first one was tested. It stayed green while every armed
# workspace turn went out with ``grpc-timeout: 120s`` and turns parked on a
# human question died after ~36 min of retries (2026-08-18, tasks 836b87d2 /
# b3e3e78c).
#
# So these helpers patch the CHANNEL instead and let the real ``create_stub``
# build the real stub on top of it. What lands in ``Channel.request(timeout=)``
# is what goes on the wire, which is the only thing worth asserting.


class _WireStream:
    """The one stream betterproto's unary-unary path drives."""

    def __init__(self, response: object) -> None:
        self._response = response

    async def send_message(self, message: object, end: bool = False) -> None:  # noqa: FBT001, FBT002
        return None

    async def recv_message(self) -> object:
        return self._response


class _WireChannel:
    """A grpclib ``Channel`` stand-in recording the deadline of every call."""

    def __init__(self, response: object) -> None:
        self._response = response
        self.timeouts: list[float | None] = []
        self.closed = False

    def request(  # noqa: PLR0913
        self,
        route: str,
        cardinality: object,
        request_type: object,
        response_type: object,
        *,
        timeout: float | None = None,
        deadline: object = None,
        metadata: object = None,
    ) -> object:
        self.timeouts.append(timeout)
        return self._stream()

    @contextlib.asynccontextmanager
    async def _stream(self) -> AsyncIterator[_WireStream]:
        yield _WireStream(self._response)

    def close(self) -> None:
        self.closed = True


def _patch_wire(response: object):  # noqa: ANN202
    """``(patch, channel)`` — the real stub over a deadline-recording channel."""
    channel = _WireChannel(response)
    return (
        patch("ai_council_shared.grpc_client.create_channel", return_value=channel),
        channel,
    )


# ---------------------------------------------------------------------------
# Guard clauses
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestGuards:
    async def test_empty_vm_id_raises(self) -> None:
        with pytest.raises(ValueError, match="vm_id is required"):
            await dispatch_to_agent("", _build_request())

    async def test_empty_rpc_request_json_raises(self) -> None:
        with pytest.raises(ValueError, match="rpc_request_json is required"):
            await dispatch_to_agent("vm-1", "")

    async def test_malformed_rpc_request_json_raises(self) -> None:
        with pytest.raises(ValueError, match="invalid rpc_request_json"):
            await dispatch_to_agent("vm-1", "{{ not json")

    async def test_empty_request_id_in_payload_raises(self) -> None:
        bad = RpcRequest(
            request_id="",
            clone_repo=CloneRepoRequest(task_id="t", canonical_url="u", branch="b"),
        ).to_json()
        with pytest.raises(ValueError, match="request_id is required"):
            await dispatch_to_agent("vm-1", bad)


# ---------------------------------------------------------------------------
# Happy path + channel lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestHappyPath:
    async def test_returns_response_json_and_closes_channel(self) -> None:
        resp = DispatchToAgentResponse(
            rpc_response=RpcResponse(
                request_id="req-1",
                clone_repo=CloneRepoResponse(stand_path="/s", head_sha="abc"),
            ),
        )
        stub_patch, mock_stub, mock_channel = _patch_stub(resp)
        with stub_patch, _patch_settings():
            result = await dispatch_to_agent("vm-1", _build_request())

        assert isinstance(result, DispatchToAgentResult)
        assert result.error == ""
        # Round-trip the reply JSON to verify it decodes + carries our
        # op-specific payload.
        parsed = RpcResponse.from_dict(json.loads(result.rpc_response_json))
        assert parsed.request_id == "req-1"
        assert parsed.clone_repo is not None
        assert parsed.clone_repo.stand_path == "/s"
        mock_channel.close.assert_called_once()

        # Forwarded request + timeout shape.
        call_args = mock_stub.dispatch_to_agent.await_args
        assert call_args is not None
        sent = call_args.args[0]
        assert sent.vm_id == "vm-1"
        assert sent.rpc_request is not None
        assert sent.rpc_request.request_id == "req-1"
        # Default timeout forwarded as 0 — agent-gateway applies its own
        # fallback per T3.6.d contract.
        assert sent.timeout_seconds == 0

    async def test_custom_timeout_forwarded(self) -> None:
        resp = DispatchToAgentResponse(
            rpc_response=RpcResponse(
                request_id="req-1",
                clone_repo=CloneRepoResponse(),
            ),
        )
        stub_patch, mock_stub, _chan = _patch_stub(resp)
        with stub_patch, _patch_settings():
            await dispatch_to_agent(
                "vm-1", _build_request(), timeout_seconds=120,
            )
        sent = mock_stub.dispatch_to_agent.await_args.args[0]
        assert sent.timeout_seconds == 120

    async def test_agent_side_error_surfaces_without_exception(self) -> None:
        """Agent-side errors ride in RpcResponse.error; the activity
        returns the response and lets the caller branch on it.  This
        matches T3.6.d contract — callers distinguish transport vs
        op-level failures explicitly.
        """
        resp = DispatchToAgentResponse(
            rpc_response=RpcResponse(
                request_id="req-1",
                error="subprocess spawn failed",
                clone_repo=CloneRepoResponse(),
            ),
        )
        stub_patch, _stub, _chan = _patch_stub(resp)
        with stub_patch, _patch_settings():
            result = await dispatch_to_agent("vm-1", _build_request())
        assert result.error == "subprocess spawn failed"


# ---------------------------------------------------------------------------
# Error propagation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestHeartbeats:
    async def test_heartbeat_emitted_while_dispatch_pends(self) -> None:
        """Dispatch that takes longer than one heartbeat interval must
        emit at least one ``activity.heartbeat()`` so Temporal doesn't
        fail the activity on ``heartbeat_timeout`` while the RPC is
        still live.
        """
        from orchestrator_service.activities import dispatch_agent as _mod

        heartbeats: list[object] = []

        async def _slow_dispatch(_req, **_kw):  # noqa: ANN001, ANN003, ANN202
            # Let the heartbeat task get at least one tick — patched
            # interval below is 0.01s.
            await asyncio.sleep(0.05)
            return DispatchToAgentResponse(
                rpc_response=RpcResponse(
                    request_id="req-1",
                    clone_repo=CloneRepoResponse(),
                ),
            )

        mock_stub = AsyncMock()
        mock_stub.dispatch_to_agent = AsyncMock(side_effect=_slow_dispatch)
        mock_channel = MagicMock()

        with (
            patch(
                "orchestrator_service.activities.dispatch_agent.create_stub",
                return_value=(mock_stub, mock_channel),
            ),
            _patch_settings(),
            patch.object(_mod, "_HEARTBEAT_INTERVAL_SECONDS", 0.01),
            patch.object(
                _mod.activity,
                "heartbeat",
                side_effect=lambda *args: heartbeats.append(args),
            ),
        ):
            await dispatch_to_agent("vm-1", _build_request())

        assert heartbeats, (
            "expected at least one activity.heartbeat() call during a "
            "dispatch that exceeds the heartbeat interval"
        )
        # Heartbeat payload carries (request_id, sticky tag) so Temporal's
        # details field can correlate a retried activity to its outstanding
        # op AND a retried attempt inherits the dispatch classification.
        # The tag degrades to "maybe_armed" on the first tick: past one
        # heartbeat interval, "provably never started" is off the table.
        assert heartbeats[0] == ("req-1", "maybe_armed")
        mock_channel.close.assert_called_once()

    async def test_heartbeat_exception_does_not_break_dispatch(self) -> None:
        """A flaky ``activity.heartbeat()`` must not bubble up — the
        dispatch path stays green.
        """
        from orchestrator_service.activities import dispatch_agent as _mod

        async def _slow(_req, **_kw):  # noqa: ANN001, ANN003, ANN202
            await asyncio.sleep(0.03)
            return DispatchToAgentResponse(
                rpc_response=RpcResponse(
                    request_id="req-1", clone_repo=CloneRepoResponse(),
                ),
            )

        mock_stub = AsyncMock()
        mock_stub.dispatch_to_agent = AsyncMock(side_effect=_slow)
        mock_channel = MagicMock()

        def _raising_heartbeat(*_a) -> None:  # noqa: ANN002
            raise RuntimeError("not inside a worker")

        with (
            patch(
                "orchestrator_service.activities.dispatch_agent.create_stub",
                return_value=(mock_stub, mock_channel),
            ),
            _patch_settings(),
            patch.object(_mod, "_HEARTBEAT_INTERVAL_SECONDS", 0.01),
            patch.object(
                _mod.activity, "heartbeat", side_effect=_raising_heartbeat,
            ),
        ):
            result = await dispatch_to_agent("vm-1", _build_request())
        assert result.error == ""


@pytest.mark.asyncio
class TestErrorPropagation:
    async def test_grpc_failed_precondition_propagates(self) -> None:
        err = grpclib.GRPCError(
            grpclib.const.Status.FAILED_PRECONDITION,
            "no agent connected for vm_id=vm-1",
        )
        stub_patch, _stub, mock_channel = _patch_stub(err)
        with stub_patch, _patch_settings(), pytest.raises(grpclib.GRPCError) as exc_info:
            await dispatch_to_agent("vm-1", _build_request())
        assert exc_info.value.status == grpclib.const.Status.FAILED_PRECONDITION
        # Channel still closed despite the exception.
        mock_channel.close.assert_called_once()

    async def test_deadline_exceeded_is_non_retryable(self) -> None:
        """A timeout does not stop the agent — retrying would DUPLICATE the op.

        agent-gateway drops the pending future on timeout but the agent keeps
        working, so re-dispatching the same ``request_id`` runs the op a second
        time concurrently (a duplicate chat turn / clone / test suite). Temporal
        must not retry; a caller that wants another attempt mints a fresh id.
        """
        from orchestrator_service.activities.dispatch_agent import (
            DISPATCH_TIMEOUT_ERROR_TYPE,
        )
        from temporalio.exceptions import ApplicationError

        err = grpclib.GRPCError(
            grpclib.const.Status.DEADLINE_EXCEEDED, "agent did not respond",
        )
        stub_patch, _stub, mock_channel = _patch_stub(err)
        with stub_patch, _patch_settings(), pytest.raises(ApplicationError) as exc_info:
            await dispatch_to_agent("vm-1", _build_request())
        assert exc_info.value.type == DISPATCH_TIMEOUT_ERROR_TYPE
        assert exc_info.value.non_retryable is True
        mock_channel.close.assert_called_once()

    async def test_local_transport_deadline_is_also_non_retryable(self) -> None:
        """grpclib raises a bare ``TimeoutError`` when OUR deadline expires
        first — same outcome, same duplicate risk, same verdict."""
        from orchestrator_service.activities.dispatch_agent import (
            DISPATCH_TIMEOUT_ERROR_TYPE,
        )
        from temporalio.exceptions import ApplicationError

        stub_patch, _stub, _chan = _patch_stub(TimeoutError("Deadline exceeded"))
        with stub_patch, _patch_settings(), pytest.raises(ApplicationError) as exc_info:
            await dispatch_to_agent("vm-1", _build_request())
        assert exc_info.value.type == DISPATCH_TIMEOUT_ERROR_TYPE
        assert exc_info.value.non_retryable is True


class TestTransportDeadlineFollowsTheBudget:
    """Regression for incident b2d6b03a — a 120 s transport deadline killed
    workspace turns that had asked agent-gateway for a 60-minute budget."""

    async def test_long_budget_gets_a_longer_transport_deadline(self) -> None:
        wire_patch, channel = _patch_wire(
            DispatchToAgentResponse(
                rpc_response=RpcResponse(
                    request_id="req-1", clone_repo=CloneRepoResponse(),
                ),
            ),
        )
        with wire_patch, _patch_settings():
            await dispatch_to_agent("vm-1", _build_request(), 3600)

        assert len(channel.timeouts) == 1
        timeout = channel.timeouts[0]
        assert timeout is not None
        assert timeout > 3600, (
            "the transport deadline must outlive the budget agent-gateway was "
            f"given, got {timeout}"
        )

    async def test_no_budget_keeps_the_generic_default(self) -> None:
        from ai_council_shared.grpc_client import DEFAULT_GRPC_TIMEOUT_S

        wire_patch, channel = _patch_wire(
            DispatchToAgentResponse(
                rpc_response=RpcResponse(
                    request_id="req-1", clone_repo=CloneRepoResponse(),
                ),
            ),
        )
        with wire_patch, _patch_settings():
            await dispatch_to_agent("vm-1", _build_request())

        assert channel.timeouts == [DEFAULT_GRPC_TIMEOUT_S]

    async def test_aborted_on_session_eviction_propagates(self) -> None:
        """Session evicted mid-wait (VM reconnect) surfaces as ABORTED
        per T3.6.d contract.  Tests a different gRPC status than the
        other error tests so the activity isn't pattern-matching on
        any specific code.
        """
        err = grpclib.GRPCError(
            grpclib.const.Status.ABORTED, "agent session ended before response",
        )
        stub_patch, _stub, _chan = _patch_stub(err)
        with stub_patch, _patch_settings(), pytest.raises(grpclib.GRPCError) as exc_info:
            await dispatch_to_agent("vm-1", _build_request())
        assert exc_info.value.status == grpclib.const.Status.ABORTED


# ---------------------------------------------------------------------------
# Armed worker turns: unbounded transport + honest failure taxonomy
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestArmedTurnTransportIsUnbounded:
    """The incident (task 50952b78): a wall-clock transport deadline killed
    turns the agent was actively working on.  An armed turn's end is owned by
    the gateway's IDLE watchdog, so this RPC must carry no deadline at all."""

    async def test_armed_turn_gets_no_transport_deadline(self) -> None:
        """Asserted on the WIRE, not on the argument the activity passed.

        The predecessor of this test read ``mock_stub.…kwargs["timeout"]`` and
        saw the ``None`` it expected, while betterproto was resolving that
        ``None`` to the stub's 120 s default and the real call went out with
        ``grpc-timeout: 120s`` (2026-08-18, tasks 836b87d2 / b3e3e78c). An
        assertion about an intention cannot fail when the intention is the
        thing that does not survive the layer below it.
        """
        wire_patch, channel = _patch_wire(
            DispatchToAgentResponse(
                rpc_response=RpcResponse(
                    request_id="req-1", run_prompt=RunPromptResponse(),
                ),
            ),
        )
        with wire_patch, _patch_settings():
            await dispatch_to_agent("vm-1", _build_armed_request(), 3600)

        assert channel.timeouts == [None], (
            "an armed workspace turn must travel with NO transport deadline; "
            f"the call went out with {channel.timeouts[0]!r}. A turn parked on "
            "a human question outlives any wall-clock bound by design."
        )

    async def test_the_max_silence_budget_is_still_forwarded(self) -> None:
        """``timeout_seconds`` keeps riding in the same field — the gateway
        now reads it as max silence, but the wire shape is unchanged."""
        stub_patch, mock_stub, _chan = _patch_stub(
            DispatchToAgentResponse(
                rpc_response=RpcResponse(
                    request_id="req-1", run_prompt=RunPromptResponse(),
                ),
            ),
        )
        with stub_patch, _patch_settings():
            await dispatch_to_agent("vm-1", _build_armed_request(), 3600)

        sent = mock_stub.dispatch_to_agent.await_args.args[0]
        assert sent.timeout_seconds == 3600


@pytest.mark.asyncio
class TestArmedTurnFailureTaxonomy:
    """Retryable, HONEST classifications for a failed armed dispatch:
    NeverStarted only when provable, Lost everywhere else."""

    async def test_unbroken_live_refusal_chain_proves_never_started(
        self,
    ) -> None:
        from orchestrator_service.activities import dispatch_agent as _mod
        from orchestrator_service.activities.dispatch_agent import (
            DISPATCH_NEVER_STARTED_ERROR_TYPE,
        )
        from temporalio.exceptions import ApplicationError

        err = grpclib.GRPCError(
            grpclib.const.Status.FAILED_PRECONDITION,
            "no agent connected for vm_id=vm-1",
        )
        stub_patch, _stub, _chan = _patch_stub(err)
        with (
            stub_patch,
            _patch_settings(),
            # Synchronous refusal BEFORE any heartbeat tick: the tag is
            # still unknown, so the refusal chain is proof.
            patch.object(_mod, "_HEARTBEAT_INTERVAL_SECONDS", 60.0),
            pytest.raises(ApplicationError) as exc_info,
        ):
            await dispatch_to_agent("vm-1", _build_armed_request())

        assert exc_info.value.type == DISPATCH_NEVER_STARTED_ERROR_TYPE
        assert exc_info.value.non_retryable is False
        assert "never" in str(exc_info.value).lower() or "refused" in str(
            exc_info.value,
        ).lower()

    async def test_transport_failure_leaves_the_turn_lost(self) -> None:
        from orchestrator_service.activities import dispatch_agent as _mod
        from orchestrator_service.activities.dispatch_agent import (
            DISPATCH_LOST_ERROR_TYPE,
        )
        from temporalio.exceptions import ApplicationError

        heartbeats: list[object] = []
        err = grpclib.GRPCError(
            grpclib.const.Status.UNAVAILABLE, "connection reset by peer",
        )
        stub_patch, _stub, _chan = _patch_stub(err)
        with (
            stub_patch,
            _patch_settings(),
            patch.object(_mod, "_HEARTBEAT_INTERVAL_SECONDS", 60.0),
            patch.object(
                _mod.activity,
                "heartbeat",
                side_effect=lambda *args: heartbeats.append(args),
            ),
            pytest.raises(ApplicationError) as exc_info,
        ):
            await dispatch_to_agent("vm-1", _build_armed_request())

        assert exc_info.value.type == DISPATCH_LOST_ERROR_TYPE
        assert exc_info.value.non_retryable is False
        # The degraded tag is persisted immediately so a retried attempt
        # inherits it even if this attempt dies before the next tick.
        assert heartbeats == [("req-1", "maybe_armed")]

    async def test_inherited_degraded_tag_makes_even_a_refusal_lost(
        self,
    ) -> None:
        """A previous attempt already lost contact once.  A clean refusal
        chain NOW must not be read as "provably never started" — the turn
        may be running from that earlier attempt."""
        from orchestrator_service.activities import dispatch_agent as _mod
        from orchestrator_service.activities.dispatch_agent import (
            DISPATCH_LOST_ERROR_TYPE,
        )
        from temporalio.exceptions import ApplicationError

        class _FakeInfo:
            heartbeat_details = ("req-1", "maybe_armed")

        err = grpclib.GRPCError(
            grpclib.const.Status.FAILED_PRECONDITION,
            "no agent connected for vm_id=vm-1",
        )
        stub_patch, _stub, _chan = _patch_stub(err)
        with (
            stub_patch,
            _patch_settings(),
            patch.object(_mod, "_HEARTBEAT_INTERVAL_SECONDS", 60.0),
            patch.object(_mod.activity, "info", return_value=_FakeInfo()),
            pytest.raises(ApplicationError) as exc_info,
        ):
            await dispatch_to_agent("vm-1", _build_armed_request())

        assert exc_info.value.type == DISPATCH_LOST_ERROR_TYPE
        assert exc_info.value.non_retryable is False

    async def test_non_armed_timeout_semantics_are_untouched(self) -> None:
        """Clone/analysis ops keep the raw GRPCError propagation and the
        non-retryable timeout — the taxonomy only covers armed turns."""
        err = grpclib.GRPCError(
            grpclib.const.Status.FAILED_PRECONDITION,
            "no agent connected for vm_id=vm-1",
        )
        stub_patch, _stub, _chan = _patch_stub(err)
        with stub_patch, _patch_settings(), pytest.raises(grpclib.GRPCError):
            await dispatch_to_agent("vm-1", _build_request())

    async def test_a_messageless_status_still_names_a_cause(self) -> None:
        """The red banner ends in "Cause: {detail}" — it must never read "None".

        grpclib's own server-side deadline wrapper aborts the stream with no
        ``grpc-message`` at all, so the naive ``exc.message`` put a literal
        ``None`` in front of two users on 2026-08-18. A banner that prints
        ``None`` discredits every other sentence in it.
        """
        from temporalio.exceptions import ApplicationError

        err = grpclib.GRPCError(grpclib.const.Status.DEADLINE_EXCEEDED)
        stub_patch, _stub, _chan = _patch_stub(err)
        with stub_patch, _patch_settings(), pytest.raises(ApplicationError) as exc_info:
            await dispatch_to_agent("vm-1", _build_armed_request())

        detail = str(exc_info.value)
        assert "None" not in detail, detail
        assert "DEADLINE_EXCEEDED" in detail, detail
