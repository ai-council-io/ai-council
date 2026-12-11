"""A blind reader stays blind across every hop its request takes (ADR-195, R-KR-20).

The known-answer set of the knowledge review is built from supersessions the base already declares,
and a reviewer shown the declaration answers right whether or not it can judge. So the run reads
blind: a signed token claim, entered by the api-gateway for the request, travels as gRPC metadata
through the two helpers every service goes through — ``create_channel`` on the way out,
``serve_grpc`` on the way in — and onward from there.

Pinned here over loopback with real grpclib servers: the posture reaches a handler two hops away,
a request without it reads as usual, one request's posture never leaks into the next or into one
running beside it, and only the spelling the sender writes reads as blind. The claim's own round
trip — minted, validated, decoded by the gateway's reader — is pinned beside it.

WHAT THIS DOES NOT DO: prove that any particular service is served by ``serve_grpc`` or calls
through ``create_channel`` (the channel and tracing gates hold that), or that a read hides anything
once blind — that is the reader's own test (graph-service's contradictions projection).
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Any

import pytest
from ai_council_shared.auth import blind_reading_claim, mint_session_token, validate_jwt
from ai_council_shared.blind_reading import (
    BLIND_READING_METADATA,
    blind_in_metadata,
    is_blind_reading,
    reading_blind,
)
from ai_council_shared.grpc_client import create_channel
from ai_council_shared.grpc_server import serve_grpc
from grpclib.const import Cardinality, Handler
from grpclib.health.v1.health_grpc import HealthStub
from grpclib.health.v1.health_pb2 import HealthCheckRequest, HealthCheckResponse

from tests.free_port import free_port

pytestmark = pytest.mark.requirement("R-KR-20")

_METHOD = "/grpc.health.v1.Health/Check"
_SECRET = "a-test-secret-long-enough-for-hs256-signing"


class _Hop:
    """Answers SERVING when its handler reads blind and NOT_SERVING when it does not.

    With ``onward`` set it first asks that server the same question and answers with what it heard,
    so a client two hops away learns what the far end saw.
    """

    def __init__(self, onward: int | None = None, pause: float = 0.0) -> None:
        self.onward = onward
        self.pause = pause
        self.seen: list[bool] = []

    async def _check(self, stream: Any) -> None:  # noqa: ANN401 — grpclib's server stream
        await stream.recv_message()
        await asyncio.sleep(self.pause)
        blind = is_blind_reading()
        self.seen.append(blind)
        if self.onward is not None:
            blind = await _ask(self.onward)
        status = HealthCheckResponse.SERVING if blind else HealthCheckResponse.NOT_SERVING
        await stream.send_message(HealthCheckResponse(status=status))

    def __mapping__(self) -> dict[str, Handler]:
        return {
            _METHOD: Handler(self._check, Cardinality.UNARY_UNARY, HealthCheckRequest, HealthCheckResponse),
        }


@contextlib.asynccontextmanager
async def _serving(service: _Hop) -> AsyncIterator[int]:
    port = free_port()
    task = asyncio.create_task(serve_grpc([service], host="127.0.0.1", port=port))
    for _ in range(100):
        try:
            _, writer = await asyncio.open_connection("127.0.0.1", port)
        except OSError:
            await asyncio.sleep(0.02)
            continue
        writer.close()
        break
    try:
        yield port
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def _ask(port: int) -> bool:
    channel = create_channel(f"127.0.0.1:{port}")
    try:
        reply = await HealthStub(channel).Check(HealthCheckRequest(), timeout=5)
    finally:
        channel.close()
    return reply.status == HealthCheckResponse.SERVING


@pytest.mark.asyncio
async def test_a_blind_request_is_blind_two_hops_away() -> None:
    far, near = _Hop(), _Hop()
    async with _serving(far) as far_port:
        near.onward = far_port
        async with _serving(near) as near_port:
            with reading_blind():
                assert await _ask(near_port) is True

    assert (near.seen, far.seen) == ([True], [True])


@pytest.mark.asyncio
async def test_a_request_without_the_posture_reads_as_usual() -> None:
    far, near = _Hop(), _Hop()
    async with _serving(far) as far_port:
        near.onward = far_port
        async with _serving(near) as near_port:
            assert await _ask(near_port) is False

    assert (near.seen, far.seen) == ([False], [False])


@pytest.mark.asyncio
async def test_a_blind_request_leaves_the_next_one_as_it_was() -> None:
    hop = _Hop()
    async with _serving(hop) as port:
        with reading_blind():
            await _ask(port)
        await _ask(port)

    assert hop.seen == [True, False]
    assert is_blind_reading() is False


@pytest.mark.asyncio
async def test_two_requests_at_once_each_read_their_own_posture() -> None:
    hop = _Hop(pause=0.2)

    async def blind() -> bool:
        with reading_blind():
            return await _ask(port)

    async with _serving(hop) as port:
        answers = await asyncio.gather(blind(), _ask(port), blind(), _ask(port))

    assert answers == [True, False, True, False]
    assert sorted(hop.seen) == [False, False, True, True]


@pytest.mark.parametrize(("pairs", "blind"), [
    ([(BLIND_READING_METADATA, "true")], True),
    ([(BLIND_READING_METADATA, "True")], False),
    ([(BLIND_READING_METADATA, "1")], False),
    ([(BLIND_READING_METADATA, "")], False),
    ([], False),
])
def test_only_the_spelling_the_sender_writes_reads_as_blind(
    pairs: list[tuple[str, str]], blind: bool,
) -> None:
    assert blind_in_metadata(dict(pairs)) is blind


def test_a_minted_blind_token_validates_as_blind_and_others_do_not() -> None:
    blind = mint_session_token("u-1", _SECRET, blind_reading=True)
    plain = mint_session_token("u-1", _SECRET)

    assert validate_jwt(blind, _SECRET).blind_reading is True
    assert validate_jwt(plain, _SECRET).blind_reading is False


@pytest.mark.parametrize(("payload", "blind"), [
    ({"blind_reading": True}, True),
    ({"blind_reading": "true"}, False),
    ({"blind_reading": 1}, False),
    ({}, False),
])
def test_the_claim_is_the_json_true_and_nothing_that_resembles_it(
    payload: dict[str, object], blind: bool,
) -> None:
    assert blind_reading_claim(payload) is blind
