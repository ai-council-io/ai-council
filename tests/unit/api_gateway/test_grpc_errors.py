"""Tests for the api-gateway gRPC → HTTP error translation helper."""
from __future__ import annotations

import logging
from typing import cast

import pytest
from api_gateway.grpc_errors import (  # noqa: PLC2701 — _GRPC_TO_HTTP is the table under test
    _GRPC_TO_HTTP,
    LICENCE_AND_POLICY_STATUSES,
    PRECONDITION_IS_412,
    grpc_error_response,
    grpc_error_to_http,
    grpc_error_to_http_text,
)
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.testclient import TestClient
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient


class TestGrpcErrorToHttp:
    """All known gRPC statuses map to actionable HTTP responses."""

    @pytest.mark.parametrize(
        ("grpc_status", "http_status", "error_code"),
        [
            # A credential Council holds for another system was refused — never 401, which would
            # sign the caller out of a session that is fine.
            (GRPCStatus.UNAUTHENTICATED, 502, "upstream_auth_failed"),
            (GRPCStatus.RESOURCE_EXHAUSTED, 429, "rate_limited"),
            (GRPCStatus.INVALID_ARGUMENT, 400, "bad_request"),
            (GRPCStatus.DEADLINE_EXCEEDED, 504, "upstream_timeout"),
            (GRPCStatus.UNAVAILABLE, 503, "upstream_unavailable"),
            (GRPCStatus.NOT_FOUND, 404, "not_found"),
            (GRPCStatus.PERMISSION_DENIED, 403, "permission_denied"),
            # Both are CALLER-fault and were landing on the 502 default —
            # a status that tells the caller to wait rather than to act.
            (GRPCStatus.ALREADY_EXISTS, 409, "already_exists"),
            (GRPCStatus.FAILED_PRECONDITION, 409, "failed_precondition"),
            # Changed between the caller's read and this write — a stale compare-and-set, an
            # entry the probe found and the write did not (ADR-148, second amendment
            # 2026-10-14). The remedy is the caller's: read again, redo. Agent routes read the
            # same status as "the agent is away" through AGENT_AWAY_IS_503 instead.
            (GRPCStatus.ABORTED, 409, "aborted"),
            # The call ran and failed: the server's own fault, and asking again repeats it. Never a
            # 502 — the UI retries 502 and 503, and a retried write can land twice.
            (GRPCStatus.INTERNAL, 500, "server_error"),
            (GRPCStatus.UNKNOWN, 500, "server_error"),
            (GRPCStatus.DATA_LOSS, 500, "server_error"),
            (GRPCStatus.UNIMPLEMENTED, 501, "not_implemented"),
        ],
    )
    def test_status_mapping(
        self,
        grpc_status: GRPCStatus,
        http_status: int,
        error_code: str,
    ) -> None:
        exc = GRPCError(grpc_status, "details from upstream")
        http_exc = grpc_error_to_http(exc)

        assert isinstance(http_exc, HTTPException)
        assert http_exc.status_code == http_status
        # HTTPException.detail is annotated as str in fastapi typeshed,
        # but our `grpc_error_to_http` always packs a dict for structured
        # errors. Cast at the boundary; the isinstance check pins runtime.
        detail = cast("dict[str, object]", http_exc.detail)
        assert isinstance(detail, dict)
        assert detail["error"] == error_code
        assert detail["message"] == "details from upstream"

    def test_preserves_empty_message(self) -> None:
        exc = GRPCError(GRPCStatus.UNAUTHENTICATED, None)
        http_exc = grpc_error_to_http(exc)
        assert http_exc.status_code == 502
        # HTTPException.detail is annotated as str in fastapi typeshed,
        # but our `grpc_error_to_http` always packs a dict for structured
        # errors. Cast at the boundary; the isinstance check pins runtime.
        detail = cast("dict[str, object]", http_exc.detail)
        assert isinstance(detail, dict)
        assert detail["error"] == "upstream_auth_failed"
        assert detail["message"] == ""

    def test_a_status_the_table_does_not_name_is_the_servers_fault(self) -> None:
        """An unclassified failure is a 500: not auto-retried, so a write cannot land twice.

        The subject is DERIVED from the table, never a status spelled here. This test used to
        name `ABORTED`, and the day the table learned that status on purpose (409, ADR-148's
        second amendment) the gate went red for a mapping somebody had just decided — an
        example picked by hand ages into a false alarm, while the default's own population
        cannot. Every status outside the table is checked, so the claim is about the default
        rather than about whichever member of it happens to be listed first.
        """
        unnamed = sorted(
            (status for status in GRPCStatus if status not in _GRPC_TO_HTTP),
            key=lambda status: status.name,
        )
        # Control: an empty population would pass every assertion below in silence.
        assert unnamed, (
            "the table names every gRPC status, so the default mapping has no subject left. "
            "Either this test goes, or a status is deliberately left out and says so here."
        )
        for status in unnamed:
            http_exc = grpc_error_to_http(GRPCError(status, "upstream said this"))
            assert http_exc.status_code == 500, status.name
            # HTTPException.detail is annotated as str in fastapi typeshed,
            # but our `grpc_error_to_http` always packs a dict for structured
            # errors. Cast at the boundary; the isinstance check pins runtime.
            detail = cast("dict[str, object]", http_exc.detail)
            assert isinstance(detail, dict), status.name
            assert detail["error"] == "server_error", status.name
            assert detail["message"] == "upstream said this", status.name


class TestARouteNamesWhatAStatusMeansToIt:
    """``overrides`` changes only the statuses it names; every other status keeps the table.

    The per-route statuses are the ones the MUST `a-caller-fault-grpc-status-never-falls-
    through-to-500` itself calls "per route". A route that names them may not thereby
    swallow the rest: that is how the ten private tables sent PERMISSION_DENIED to 500.
    """

    def test_an_override_changes_only_its_status(self) -> None:
        overrides = {GRPCStatus.FAILED_PRECONDITION: 412}
        keys = grpc_error_to_http_text(
            GRPCError(GRPCStatus.FAILED_PRECONDITION, "set the keys"), overrides=overrides,
        )
        assert (keys.status_code, keys.detail) == (412, "set the keys")
        # Control: the status the route did not name is the table's, words and all.
        denied = grpc_error_to_http_text(
            GRPCError(GRPCStatus.PERMISSION_DENIED, "not yours"), overrides=overrides,
        )
        assert (denied.status_code, denied.detail) == (403, "not yours")

    @pytest.mark.parametrize(
        ("overrides", "grpc_status", "http_status"),
        [
            (PRECONDITION_IS_412, GRPCStatus.FAILED_PRECONDITION, 412),
            (PRECONDITION_IS_412, GRPCStatus.NOT_FOUND, 404),
            (LICENCE_AND_POLICY_STATUSES, GRPCStatus.FAILED_PRECONDITION, 403),
            (LICENCE_AND_POLICY_STATUSES, GRPCStatus.RESOURCE_EXHAUSTED, 402),
            (LICENCE_AND_POLICY_STATUSES, GRPCStatus.ALREADY_EXISTS, 409),
        ],
    )
    def test_the_declared_route_families(
        self, overrides: object, grpc_status: GRPCStatus, http_status: int,
    ) -> None:
        answer = grpc_error_to_http_text(GRPCError(grpc_status, "x"), overrides=overrides)  # type: ignore[arg-type]
        assert answer.status_code == http_status

    def test_the_fallback_speaks_only_when_the_server_did_not(self) -> None:
        silent = grpc_error_to_http_text(GRPCError(GRPCStatus.NOT_FOUND, None), fallback="Task not found")
        assert silent.detail == "Task not found"
        spoken = grpc_error_to_http_text(GRPCError(GRPCStatus.NOT_FOUND, "gone"), fallback="Task not found")
        assert spoken.detail == "gone"


def _app_that_raises() -> FastAPI:
    app = FastAPI()
    app.add_exception_handler(GRPCError, grpc_error_response)

    @app.get("/boom/{name}")
    async def boom(name: str) -> None:
        raise GRPCError(getattr(GRPCStatus, name), f"{name} from the server")

    @app.get("/plain")
    async def plain() -> None:
        raise RuntimeError("a bug of ours")

    return app


class TestAStatusNoRouteCaughtStillGoesThroughTheTable:
    """A ``GRPCError`` a route re-raised, or never caught, is answered by the same table.

    Without the app-level handler it reached FastAPI as an unhandled exception: a
    text/plain ``500 Internal Server Error`` with no sentence, whatever the status.
    """

    @pytest.mark.parametrize(
        ("name", "http_status"),
        [
            ("PERMISSION_DENIED", 403),
            ("NOT_FOUND", 404),
            ("ALREADY_EXISTS", 409),
            ("FAILED_PRECONDITION", 409),
            ("UNAVAILABLE", 503),
            ("INTERNAL", 500),
        ],
    )
    async def test_an_uncaught_status_is_answered_by_the_table(
        self, name: str, http_status: int,
    ) -> None:
        async with AsyncClient(
            transport=ASGITransport(app=_app_that_raises(), raise_app_exceptions=False),
            base_url="http://t",
        ) as client:
            resp = await client.get(f"/boom/{name}")
        assert resp.status_code == http_status
        assert resp.json() == {"detail": f"{name} from the server"}

    async def test_a_non_grpc_fault_is_still_a_500(self) -> None:
        """Control: the handler catches gRPC statuses, not every bug the gateway has."""
        async with AsyncClient(
            transport=ASGITransport(app=_app_that_raises(), raise_app_exceptions=False),
            base_url="http://t",
        ) as client:
            resp = await client.get("/plain")
        assert resp.status_code == 500

    async def test_a_server_fault_is_logged_and_a_caller_fault_is_not_a_warning(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.set_level(logging.INFO, logger="api_gateway.grpc_errors")
        async with AsyncClient(
            transport=ASGITransport(app=_app_that_raises(), raise_app_exceptions=False),
            base_url="http://t",
        ) as client:
            await client.get("/boom/INTERNAL")
            await client.get("/boom/PERMISSION_DENIED")
        warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
        assert [("INTERNAL" in r.getMessage()) for r in warnings] == [True]
        assert any("PERMISSION_DENIED" in r.getMessage() for r in caplog.records)

    def test_a_websocket_is_closed_rather_than_answered_with_a_response(self) -> None:
        app = FastAPI()
        app.add_exception_handler(GRPCError, grpc_error_response)

        @app.websocket("/ws")
        async def ws(websocket: WebSocket) -> None:
            await websocket.accept()
            raise GRPCError(GRPCStatus.UNAVAILABLE, "down")

        with (
            TestClient(app) as client,
            client.websocket_connect("/ws") as conn,
            pytest.raises(WebSocketDisconnect) as closed,
        ):
            conn.receive_text()
        assert closed.value.code == 1011

    def test_the_real_app_registers_it(self) -> None:
        from api_gateway.main import create_app

        assert create_app().exception_handlers.get(GRPCError) is grpc_error_response


def test_a_silent_refusal_is_named_not_printed_as_a_tuple() -> None:
    """No message and no fallback: the status by name, never the exception's repr."""
    answer = grpc_error_to_http_text(GRPCError(GRPCStatus.PERMISSION_DENIED, None))
    assert answer.status_code == 403
    assert "PERMISSION_DENIED" in str(answer.detail)
    assert "<Status" not in str(answer.detail)
