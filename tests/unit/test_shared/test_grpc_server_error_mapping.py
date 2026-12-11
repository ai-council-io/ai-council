"""``serve_grpc`` can translate a service's failures once, for every RPC.

grpclib's fallback for an unhandled exception is ``UNKNOWN: Internal Server
Error``. A service whose every method reaches the same store (graph-service and
Neo4j) would otherwise have to catch and translate in each handler — dozens of
methods, and the rule lapses on the next one someone writes. The mapper is
installed at the server instead, so it covers whatever the service grows.

These tests exercise the wrapping itself against a stand-in service; the
Neo4j-specific translation is pinned in ``test_graph_service/test_errors.py``.
"""

from __future__ import annotations

import pytest
from ai_council_shared.grpc_server import _MappedService
from grpclib import GRPCError
from grpclib.const import Cardinality, Handler
from grpclib.const import Status as GRPCStatus


class _StoreDownError(Exception):
    """Stands in for a driver-level failure the service knows how to explain."""


def _mapper(exc: BaseException) -> GRPCError | None:
    if isinstance(exc, _StoreDownError):
        return GRPCError(GRPCStatus.UNAVAILABLE, f"store down: {exc}")
    return None


class _Service:
    """A betterproto-shaped service: handlers take a stream and are coroutines."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def _ok(self, stream: object) -> str:
        self.calls.append("ok")
        return "value"

    async def _store_down(self, stream: object) -> None:
        raise _StoreDownError("connection refused")

    async def _unmapped(self, stream: object) -> None:
        raise ValueError("something else entirely")

    async def _deliberate(self, stream: object) -> None:
        raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "caller sent nonsense")

    def __mapping__(self) -> dict[str, Handler]:
        return {
            f"/svc/{name}": Handler(func, Cardinality.UNARY_UNARY, None, None)
            for name, func in [
                ("Ok", self._ok),
                ("StoreDown", self._store_down),
                ("Unmapped", self._unmapped),
                ("Deliberate", self._deliberate),
            ]
        }


@pytest.fixture
def mapping() -> dict[str, Handler]:
    return _MappedService(_Service(), _mapper).__mapping__()


@pytest.mark.asyncio
class TestMappedService:
    async def test_every_rpc_is_wrapped(self, mapping: dict[str, Handler]) -> None:
        assert set(mapping) == {
            "/svc/Ok", "/svc/StoreDown", "/svc/Unmapped", "/svc/Deliberate",
        }

    async def test_handler_metadata_is_preserved(self, mapping: dict[str, Handler]) -> None:
        """grpclib reads cardinality and the message types off the handler —
        replacing only ``func`` keeps the RPC dispatchable."""
        assert mapping["/svc/Ok"].cardinality is Cardinality.UNARY_UNARY

    async def test_success_passes_through(self, mapping: dict[str, Handler]) -> None:
        assert await mapping["/svc/Ok"].func(object()) == "value"

    async def test_known_failure_gets_its_status(self, mapping: dict[str, Handler]) -> None:
        with pytest.raises(GRPCError) as exc:
            await mapping["/svc/StoreDown"].func(object())
        assert exc.value.status is GRPCStatus.UNAVAILABLE
        assert "connection refused" in (exc.value.message or "")

    async def test_unrecognised_failure_is_re_raised_unchanged(
        self, mapping: dict[str, Handler],
    ) -> None:
        """Swallowing these into some catch-all status would hide real bugs
        behind a plausible-looking gRPC error."""
        with pytest.raises(ValueError, match="something else entirely"):
            await mapping["/svc/Unmapped"].func(object())

    async def test_deliberate_grpc_error_keeps_its_status(
        self, mapping: dict[str, Handler],
    ) -> None:
        with pytest.raises(GRPCError) as exc:
            await mapping["/svc/Deliberate"].func(object())
        assert exc.value.status is GRPCStatus.INVALID_ARGUMENT

    async def test_original_exception_is_kept_as_the_cause(
        self, mapping: dict[str, Handler],
    ) -> None:
        """The traceback must still lead to the line that actually failed."""
        with pytest.raises(GRPCError) as exc:
            await mapping["/svc/StoreDown"].func(object())
        assert isinstance(exc.value.__cause__, _StoreDownError)
