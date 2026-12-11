"""Tests for shared gRPC utilities (grpc_client.py)."""
from __future__ import annotations

import asyncio
import contextlib
import socket
from collections.abc import AsyncIterator, Generator
from typing import cast

import pytest
from ai_council_shared.grpc_client import (
    CONNECTION_ERROR_TYPES,
    close_channel_safely,
    create_channel,
    create_stub,
    is_connection_error,
    is_upstream_fault,
    is_upstream_fault_or_connection_error,
    parse_address,
)
from grpclib import GRPCError
from grpclib.client import Channel
from grpclib.const import Status as GRPCStatus
from grpclib.exceptions import StreamTerminatedError


class TestParseAddress:
    def test_valid_host_port(self) -> None:
        host, port = parse_address("localhost:50051")
        assert host == "localhost"
        assert port == 50051

    def test_dns_host(self) -> None:
        host, port = parse_address("parser-service:50051")
        assert host == "parser-service"
        assert port == 50051

    def test_ipv4(self) -> None:
        host, port = parse_address("192.168.1.1:8080")
        assert host == "192.168.1.1"
        assert port == 8080

    def test_invalid_no_port(self) -> None:
        with pytest.raises(ValueError, match="Invalid address"):
            parse_address("localhost")


@pytest.fixture()
def _event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    """Provide an event loop for grpclib Channel (requires one at construction)."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    yield loop
    loop.close()
    asyncio.set_event_loop(None)


@pytest.mark.usefixtures("_event_loop")
class TestCreateChannel:
    def test_creates_channel(self) -> None:
        channel = create_channel("localhost:50051")
        assert channel is not None
        channel.close()


@pytest.mark.usefixtures("_event_loop")
class TestCreateStub:
    def test_creates_stub_and_channel(self) -> None:
        from ai_council_proto.ai_council.parser.v1 import ParserServiceStub

        stub, channel = create_stub(ParserServiceStub, "localhost:50051")
        assert isinstance(stub, ParserServiceStub)
        assert channel is not None
        channel.close()

    def test_applies_default_deadline(self) -> None:
        # Every unary call made through the stub inherits this deadline, so a
        # half-open connection fails fast instead of hanging forever.
        from ai_council_proto.ai_council.parser.v1 import ParserServiceStub
        from ai_council_shared.grpc_client import DEFAULT_GRPC_TIMEOUT_S

        stub, channel = create_stub(ParserServiceStub, "localhost:50051")
        assert stub.timeout == DEFAULT_GRPC_TIMEOUT_S
        channel.close()

    def test_timeout_none_opts_out(self) -> None:
        # Streaming RPCs pass timeout=None so a stub-level deadline can't cut
        # the long-lived stream short.
        from ai_council_proto.ai_council.parser.v1 import ParserServiceStub

        stub, channel = create_stub(ParserServiceStub, "localhost:50051", timeout=None)
        assert stub.timeout is None
        channel.close()

    def test_explicit_timeout_override(self) -> None:
        from ai_council_proto.ai_council.parser.v1 import ParserServiceStub

        stub, channel = create_stub(ParserServiceStub, "localhost:50051", timeout=5.0)
        assert stub.timeout == 5.0
        channel.close()


@pytest.mark.usefixtures("_event_loop")
class TestStubForChannel:
    """The half for callers that already own their channel.

    It exists because its absence was a hole, not an inconvenience: `create_stub`
    insists on creating the channel, so a pool that keeps long-lived channels per
    service had no sanctioned way to build a stub at all and fell back to
    `stub_class(channel)` — which betterproto builds with no deadline. That is how
    every unary RPC behind the api-gateway pool came to be undeadlined while the
    convention forbidding it was in force and gated (AF-152).
    """

    def test_it_does_not_touch_the_caller_s_channel(self) -> None:
        from ai_council_proto.ai_council.parser.v1 import ParserServiceStub
        from ai_council_shared.grpc_client import stub_for_channel

        channel = create_channel("localhost:50051")
        stub = stub_for_channel(ParserServiceStub, channel)
        assert isinstance(stub, ParserServiceStub)
        assert stub.channel is channel
        channel.close()

    def test_it_applies_the_same_default_deadline(self) -> None:
        from ai_council_proto.ai_council.parser.v1 import ParserServiceStub
        from ai_council_shared.grpc_client import (
            DEFAULT_GRPC_TIMEOUT_S,
            stub_for_channel,
        )

        channel = create_channel("localhost:50051")
        assert stub_for_channel(ParserServiceStub, channel).timeout == DEFAULT_GRPC_TIMEOUT_S
        channel.close()

    def test_none_still_means_no_deadline_here(self) -> None:
        """Construction is the ONE place that spelling works — see the class above."""
        from ai_council_proto.ai_council.parser.v1 import ParserServiceStub
        from ai_council_shared.grpc_client import stub_for_channel

        channel = create_channel("localhost:50051")
        assert stub_for_channel(ParserServiceStub, channel, timeout=None).timeout is None
        channel.close()

    def test_create_stub_is_built_on_it(self) -> None:
        """One rule, one implementation: `create_stub` = open a channel + this.

        Asserted as an EFFECT rather than by reading the source: both paths must
        produce the same deadline for the same argument, whatever the argument is.
        """
        from ai_council_proto.ai_council.parser.v1 import ParserServiceStub
        from ai_council_shared.grpc_client import stub_for_channel

        for timeout in (None, 5.0, 570.0):
            made, channel = create_stub(
                ParserServiceStub, "localhost:50051", timeout=timeout,
            )
            attached = stub_for_channel(ParserServiceStub, channel, timeout=timeout)
            assert made.timeout == attached.timeout
            channel.close()


class _RecordingStream:
    """The one stream betterproto's unary-unary path drives."""

    def __init__(self, response: object) -> None:
        self._response = response

    async def send_message(self, message: object, end: bool = False) -> None:  # noqa: FBT001, FBT002
        return None

    async def recv_message(self) -> object:
        return self._response


class _DeadlineRecordingChannel:
    """A grpclib ``Channel`` stand-in recording the deadline of every call.

    The deadline that matters is the one handed to ``Channel.request`` — that
    is what becomes the ``grpc-timeout`` header. Anything asserted earlier in
    the chain is a statement about intent, and intent is exactly what the
    resolution below silently discards.
    """

    def __init__(self, response: object) -> None:
        self._response = response
        self.timeouts: list[float | None] = []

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
    async def _stream(self) -> AsyncIterator[_RecordingStream]:
        yield _RecordingStream(self._response)


class TestPerCallTimeoutNoneIsNotAnOptOut:
    """The trap that cost two live workspace turns — pinned where it lives.

    ``create_stub``'s ``timeout=None`` disables the deadline. The IDENTICAL
    spelling on an individual call does the opposite of what it reads as:
    betterproto resolves it as ``self.timeout if timeout is None else timeout``,
    so ``None`` means "inherit the stub's default". "No deadline" is therefore
    expressible ONLY at construction.

    On 2026-08-18 ``dispatch_agent`` computed ``None`` for an armed workspace
    turn and passed it per-call. Every dispatch went out with 120 s, the
    gateway's deadline wrapper cut the stream at ~119 s, and two turns parked
    on a human question were declared lost after ~36 min of retries.

    This test exists so the semantics are a checked fact rather than folklore:
    if a betterproto upgrade ever makes per-call ``None`` mean "no deadline",
    this fails and the warning in ``create_stub`` can be retired.
    """

    @pytest.mark.asyncio
    async def test_per_call_none_inherits_the_stub_default(self) -> None:
        from ai_council_proto.ai_council.parser.v1 import (
            ParseFileRequest,
            ParseFileResponse,
            ParserServiceStub,
        )

        channel = _DeadlineRecordingChannel(ParseFileResponse())
        # cast: the fake implements the one method betterproto touches.
        stub = ParserServiceStub(cast("Channel", channel), timeout=7.0)

        await stub.parse_file(ParseFileRequest(), timeout=None)
        assert channel.timeouts == [7.0], (
            "a per-call timeout=None must be read as 'inherit the stub "
            "default'; if this now yields None, betterproto changed and "
            "create_stub's warning can be retired"
        )

        await stub.parse_file(ParseFileRequest(), timeout=3.0)
        assert channel.timeouts[-1] == 3.0, "an explicit per-call deadline still wins"

    @pytest.mark.asyncio
    async def test_a_stub_built_without_a_deadline_puts_none_on_the_wire(
        self,
    ) -> None:
        """The one spelling that DOES disable it, measured the same way."""
        from ai_council_proto.ai_council.parser.v1 import (
            ParseFileRequest,
            ParseFileResponse,
            ParserServiceStub,
        )

        channel = _DeadlineRecordingChannel(ParseFileResponse())
        stub = ParserServiceStub(cast("Channel", channel), timeout=None)

        await stub.parse_file(ParseFileRequest(), timeout=None)
        assert channel.timeouts == [None]


class TestDefaultGrpcTimeout:
    """``_default_grpc_timeout`` env parsing (AI_COUNCIL_GRPC_DEFAULT_TIMEOUT_S)."""

    def test_default_is_120(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from ai_council_shared.grpc_client import _default_grpc_timeout

        monkeypatch.delenv("AI_COUNCIL_GRPC_DEFAULT_TIMEOUT_S", raising=False)
        assert _default_grpc_timeout() == 120.0

    def test_custom_value(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from ai_council_shared.grpc_client import _default_grpc_timeout

        monkeypatch.setenv("AI_COUNCIL_GRPC_DEFAULT_TIMEOUT_S", "45.5")
        assert _default_grpc_timeout() == 45.5

    @pytest.mark.parametrize("raw", ["0", "-1", "", "  "])
    def test_zero_or_invalid_negative_disables(
        self, monkeypatch: pytest.MonkeyPatch, raw: str,
    ) -> None:
        # 0/empty/negative ⇒ no default deadline (opt-out at the deployment level).
        from ai_council_shared.grpc_client import _default_grpc_timeout

        monkeypatch.setenv("AI_COUNCIL_GRPC_DEFAULT_TIMEOUT_S", raw)
        assert _default_grpc_timeout() is None

    def test_garbage_falls_back_to_120(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from ai_council_shared.grpc_client import _default_grpc_timeout

        monkeypatch.setenv("AI_COUNCIL_GRPC_DEFAULT_TIMEOUT_S", "not-a-number")
        assert _default_grpc_timeout() == 120.0


class TestDeadlineForBudget:
    """A budgeted RPC must outlive its own budget.

    Regression guard for the workspace-turn incident: RunPrompt asked
    agent-gateway for 3600 s, the stub-level 120 s default fired first, and
    every turn longer than two minutes died with the agent still running.
    """

    def test_budget_gets_margin_on_top(self) -> None:
        from ai_council_shared.grpc_client import (
            TRANSPORT_DEADLINE_MARGIN_S,
            deadline_for_budget,
        )

        assert deadline_for_budget(3600) == 3600.0 + TRANSPORT_DEADLINE_MARGIN_S

    def test_hour_long_budget_outlives_the_generic_default(self) -> None:
        from ai_council_shared.grpc_client import (
            DEFAULT_GRPC_TIMEOUT_S,
            deadline_for_budget,
        )

        assert DEFAULT_GRPC_TIMEOUT_S is not None
        derived = deadline_for_budget(60 * 60)
        assert derived is not None
        assert derived > DEFAULT_GRPC_TIMEOUT_S

    @pytest.mark.parametrize("budget", [0, None, -5])
    def test_no_budget_falls_back_to_generic_default(
        self, budget: float | None,
    ) -> None:
        from ai_council_shared.grpc_client import (
            DEFAULT_GRPC_TIMEOUT_S,
            deadline_for_budget,
        )

        assert deadline_for_budget(budget) == DEFAULT_GRPC_TIMEOUT_S

    def test_short_budget_never_tightens_the_default(self) -> None:
        # A 5 s budget must not shrink the deadline below the generic
        # liveness default — adding a budget can only relax it.
        from ai_council_shared.grpc_client import (
            DEFAULT_GRPC_TIMEOUT_S,
            deadline_for_budget,
        )

        assert deadline_for_budget(5) == DEFAULT_GRPC_TIMEOUT_S


class TestIsConnectionError:
    @pytest.mark.parametrize(
        "exc",
        [
            ConnectionRefusedError("nope"),
            ConnectionResetError("nope"),
            ConnectionAbortedError("nope"),
            BrokenPipeError("nope"),
            StreamTerminatedError("nope"),
            TimeoutError("nope"),
            # A stopped compose container's name stops resolving: EAI_AGAIN, measured on the
            # dev stand 2026-09-17 while state-service was down.
            socket.gaierror(-3, "Try again"),
        ],
    )
    def test_transport_errors_match(self, exc: BaseException) -> None:
        assert is_connection_error(exc)

    def test_grpc_unknown_with_missing_content_type_matches(self) -> None:
        exc = GRPCError(GRPCStatus.UNKNOWN, "Missing content-type header", None)
        assert is_connection_error(exc)

    def test_grpc_unknown_other_message_does_not_match(self) -> None:
        # UNKNOWN with a non-transport message is NOT a connection
        # error — it's a real (if opaque) server fault.
        exc = GRPCError(GRPCStatus.UNKNOWN, "internal computation error", None)
        assert not is_connection_error(exc)

    def test_grpc_unavailable_does_not_match(self) -> None:
        # UNAVAILABLE is server-fault, not transport — caller should
        # NOT rebuild the channel, only retry / open the breaker.
        exc = GRPCError(GRPCStatus.UNAVAILABLE, "downstream busy", None)
        assert not is_connection_error(exc)

    def test_value_error_does_not_match(self) -> None:
        assert not is_connection_error(ValueError("not a transport error"))

    def test_connection_types_tuple_is_frozen_subset(self) -> None:
        # Sanity: every entry is actually an exception subclass — guards
        # against future edits accidentally adding a non-exception.
        for entry in CONNECTION_ERROR_TYPES:
            assert isinstance(entry, type)
            assert issubclass(entry, BaseException)


class TestIsUpstreamFault:
    @pytest.mark.parametrize(
        "status",
        [
            GRPCStatus.UNAVAILABLE,
            GRPCStatus.UNKNOWN,
            GRPCStatus.DEADLINE_EXCEEDED,
            GRPCStatus.INTERNAL,
            GRPCStatus.RESOURCE_EXHAUSTED,
        ],
    )
    def test_server_faults_match(self, status: GRPCStatus) -> None:
        assert is_upstream_fault(GRPCError(status, "boom", None))

    @pytest.mark.parametrize(
        "status",
        [
            GRPCStatus.NOT_FOUND,
            GRPCStatus.INVALID_ARGUMENT,
            GRPCStatus.PERMISSION_DENIED,
            GRPCStatus.UNAUTHENTICATED,
            GRPCStatus.ALREADY_EXISTS,
            GRPCStatus.FAILED_PRECONDITION,
            GRPCStatus.OUT_OF_RANGE,
            GRPCStatus.UNIMPLEMENTED,
        ],
    )
    def test_client_faults_do_not_match(self, status: GRPCStatus) -> None:
        assert not is_upstream_fault(GRPCError(status, "boom", None))


class TestIsUpstreamFaultOrConnectionError:
    def test_connection_error_matches(self) -> None:
        assert is_upstream_fault_or_connection_error(ConnectionRefusedError())

    def test_missing_content_type_matches(self) -> None:
        assert is_upstream_fault_or_connection_error(
            GRPCError(GRPCStatus.UNKNOWN, "Missing content-type header", None),
        )

    def test_unavailable_matches(self) -> None:
        assert is_upstream_fault_or_connection_error(
            GRPCError(GRPCStatus.UNAVAILABLE, "down", None),
        )

    def test_not_found_does_not_match(self) -> None:
        assert not is_upstream_fault_or_connection_error(
            GRPCError(GRPCStatus.NOT_FOUND, "missing", None),
        )

    def test_unauthenticated_does_not_match(self) -> None:
        # Auth failures must NEVER be retried — that would mask real
        # bad-credentials cases as transient blips.
        assert not is_upstream_fault_or_connection_error(
            GRPCError(GRPCStatus.UNAUTHENTICATED, "bad token", None),
        )

    def test_unrelated_exception_does_not_match(self) -> None:
        assert not is_upstream_fault_or_connection_error(ValueError("unrelated"))


@pytest.mark.usefixtures("_event_loop")
class TestCloseChannelSafely:
    @pytest.mark.asyncio
    async def test_none_is_noop(self) -> None:
        # Must not raise.
        await close_channel_safely(None)

    @pytest.mark.asyncio
    async def test_closes_real_channel(self) -> None:
        channel = create_channel("localhost:50051")
        await close_channel_safely(channel)
        # Calling again on already-closed channel still must not raise.
        await close_channel_safely(channel)

    @pytest.mark.asyncio
    async def test_handles_async_close(self) -> None:
        closed = False

        class _AsyncCloseChannel:
            async def close(self) -> None:  # pragma: no cover — exercised in test
                nonlocal closed
                closed = True

        await close_channel_safely(_AsyncCloseChannel())  # type: ignore[arg-type]
        assert closed

    @pytest.mark.asyncio
    async def test_handles_sync_close(self) -> None:
        closed = False

        class _SyncCloseChannel:
            def close(self) -> None:  # pragma: no cover — exercised in test
                nonlocal closed
                closed = True

        await close_channel_safely(_SyncCloseChannel())  # type: ignore[arg-type]
        assert closed

    @pytest.mark.asyncio
    async def test_swallows_close_exception(self) -> None:
        class _BrokenChannel:
            def close(self) -> None:
                raise RuntimeError("pipe already broken")

        # Must not propagate — the caller is mid-recovery and a
        # failure to close mustn't block creating a fresh channel.
        await close_channel_safely(_BrokenChannel())  # type: ignore[arg-type]
