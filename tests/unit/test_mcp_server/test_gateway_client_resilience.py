"""Resilience + auth-forwarding tests for ``_AuthenticatedClientBase``.

Covers (a) the connect-retry + clear-error behaviour that protects
``store_knowledge`` / ``create_convention`` write paths from silent failures
when api-gateway is briefly unreachable, and (b) forwarding the caller's
``Authorization`` header downstream (the MCP server holds no token of its own).
"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import httpx
import pytest
from mcp_server.gateway_client import AsyncHTTPClient, _AuthenticatedClientBase


class _Probe(_AuthenticatedClientBase):
    """Minimal subclass exposing ``_request`` for direct assertion."""


@pytest.fixture()
def probe():  # noqa: ANN201
    # Simulate an incoming MCP request carrying the caller's credential, so the
    # forwarding path attaches it and the resilience logic can be exercised.
    with patch(
        "mcp_server.gateway_client.incoming_authorization",
        return_value="Bearer aic_test",
    ):
        yield _Probe(base_url="http://gateway:8000")


# ---------------------------------------------------------------------------
# Auth forwarding
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_forwards_incoming_authorization_header(probe: _Probe) -> None:
    """The caller's Authorization header is forwarded verbatim downstream."""
    fake_response = httpx.Response(200, json={"ok": True})
    request_mock = AsyncMock(return_value=fake_response)

    raw = await probe._get_raw_client()
    with patch.object(raw, "request", request_mock):
        await probe._request("GET", "/api/v1/projects")

    assert request_mock.await_args is not None
    sent_headers = request_mock.await_args.kwargs["headers"]
    assert sent_headers["Authorization"] == "Bearer aic_test"


@pytest.mark.asyncio
async def test_missing_authorization_raises_clear_error() -> None:
    """No incoming header → actionable RuntimeError, and no wire call is made."""
    probe = _Probe(base_url="http://gateway:8000")
    request_mock = AsyncMock()

    raw = await probe._get_raw_client()
    with patch(
        "mcp_server.gateway_client.incoming_authorization", return_value=None,
    ), patch.object(raw, "request", request_mock), pytest.raises(RuntimeError) as exc_info:
        await probe._request("GET", "/api/v1/projects")

    assert "token missing" in str(exc_info.value)
    request_mock.assert_not_awaited()


# ---------------------------------------------------------------------------
# Connect retry / clear-error resilience
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_connect_error_is_retried_once(probe: _Probe) -> None:
    """ConnectError on first attempt → second attempt succeeds → return value."""
    fake_response = httpx.Response(200, json={"ok": True})
    request_mock = AsyncMock(side_effect=[httpx.ConnectError("boom"), fake_response])

    raw = await probe._get_raw_client()
    with patch.object(raw, "request", request_mock), \
         patch("mcp_server.gateway_client.asyncio.sleep", new=AsyncMock()):
        result = await probe._request("POST", "/api/v1/projects/p/knowledge", json={"x": 1})

    assert result is fake_response
    assert request_mock.await_count == 2


@pytest.mark.asyncio
async def test_connect_error_after_retry_raises_clear_runtime_error(
    probe: _Probe,
) -> None:
    """Both attempts fail with ConnectError → RuntimeError with actionable message."""
    request_mock = AsyncMock(side_effect=httpx.ConnectError("boom"))

    raw = await probe._get_raw_client()
    with patch.object(raw, "request", request_mock), \
         patch("mcp_server.gateway_client.asyncio.sleep", new=AsyncMock()), pytest.raises(RuntimeError) as exc_info:
        await probe._request("POST", "/api/v1/projects/p/knowledge", json={"x": 1})

    msg = str(exc_info.value)
    assert "AI Council gateway unreachable" in msg
    assert "NOT applied" in msg  # so Claude knows the write didn't land
    assert request_mock.await_count == 2


@pytest.mark.asyncio
async def test_read_timeout_is_not_retried(probe: _Probe) -> None:
    """ReadTimeout → no retry (could double-create) → clear ambiguity message."""
    request_mock = AsyncMock(side_effect=httpx.ReadTimeout("slow"))

    raw = await probe._get_raw_client()
    with patch.object(raw, "request", request_mock), pytest.raises(RuntimeError) as exc_info:
        await probe._request("POST", "/api/v1/projects/p/knowledge", json={"x": 1})

    msg = str(exc_info.value)
    assert "timed out" in msg
    assert "may or may not have been applied" in msg  # tells Claude to verify
    assert request_mock.await_count == 1  # NOT retried


@pytest.mark.asyncio
async def test_post_with_retry_then_read_timeout(probe: _Probe) -> None:
    """Connect error → retry → ReadTimeout still gets the verify-first message."""
    request_mock = AsyncMock(side_effect=[httpx.ConnectError("boom"), httpx.ReadTimeout("slow")])

    raw = await probe._get_raw_client()
    with patch.object(raw, "request", request_mock), \
         patch("mcp_server.gateway_client.asyncio.sleep", new=AsyncMock()), pytest.raises(RuntimeError) as exc_info:
        await probe._request("POST", "/api/v1/projects/p/knowledge", json={"x": 1})

    msg = str(exc_info.value)
    assert "timed out after retry" in msg
    assert "Verify with list_knowledge" in msg


@pytest.mark.asyncio
@pytest.mark.parametrize("after_retry", [False, True])
@pytest.mark.parametrize(
    ("operation", "args", "path", "timeout_error", "phase"),
    [
        ("find_path", ("p", "a", "b"), "/api/v1/projects/p/path",
         httpx.ReadTimeout, "waiting for the gateway response"),
        ("find_usages", ("p", "a"), "/api/v1/projects/p/usages/a",
         httpx.ReadTimeout, "waiting for the gateway response"),
        ("find_usages", ("p", "a"), "/api/v1/projects/p/usages/a",
         httpx.WriteTimeout, "sending the request to the gateway"),
    ],
)
async def test_graph_get_timeout_names_the_phase(
    operation: str,
    args: tuple[str, ...],
    path: str,
    timeout_error: type[httpx.TimeoutException],
    phase: str,
    after_retry: bool,
) -> None:
    timeout = timeout_error("")
    errors = [httpx.ConnectError("refused"), timeout] if after_retry else [timeout]
    request = AsyncMock(side_effect=errors)
    client = AsyncHTTPClient(base_url="http://gateway:8000")
    try:
        raw = await client._get_raw_client()
        with (
            patch.object(raw, "request", request),
            patch("mcp_server.gateway_client.incoming_authorization", return_value="Bearer aic_test"),
            patch("mcp_server.gateway_client.asyncio.sleep", new=AsyncMock()),
            pytest.raises(RuntimeError) as exc_info,
        ):
            await getattr(client, operation)(*args)
    finally:
        await client.close()

    message = str(exc_info.value)
    assert f"GET {path}" in message
    assert ("after retry" in message) is after_retry
    assert phase in message
    assert "applied" not in message
    assert "list_knowledge" not in message
    assert exc_info.value.__cause__ is timeout
    assert request.await_count == len(errors)


@pytest.mark.asyncio
async def test_get_connect_timeout_after_retry_names_the_phase(probe: _Probe) -> None:
    timeout = httpx.ConnectTimeout("")
    request = AsyncMock(side_effect=timeout)
    raw = await probe._get_raw_client()
    with (
        patch.object(raw, "request", request),
        patch("mcp_server.gateway_client.asyncio.sleep", new=AsyncMock()),
        pytest.raises(RuntimeError) as exc_info,
    ):
        await probe._request("GET", "/api/v1/projects")

    message = str(exc_info.value)
    assert "connecting to the gateway" in message
    assert "applied" not in message
    assert request.await_count == 2


@pytest.mark.asyncio
async def test_first_attempt_success_no_retry(probe: _Probe) -> None:
    """Happy path: single attempt, response returned, no sleep."""
    fake_response = httpx.Response(200, json={"ok": True})
    request_mock = AsyncMock(return_value=fake_response)

    raw = await probe._get_raw_client()
    sleep_mock = AsyncMock()
    with patch.object(raw, "request", request_mock), \
         patch("mcp_server.gateway_client.asyncio.sleep", new=sleep_mock):
        result = await probe._request("GET", "/api/v1/projects")

    assert result is fake_response
    assert request_mock.await_count == 1
    sleep_mock.assert_not_called()


# ---------------------------------------------------------------------------
# Task-local analysis client methods (T11.5.c.3.c)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_task_analysis_report_404_returns_not_found_sentinel() -> None:
    """A 404 (no analysis run yet) is an expected state, not an error — the
    method returns a sentinel rather than raising."""
    from mcp_server.gateway_client import AsyncHTTPClient

    client = AsyncHTTPClient(base_url="http://gateway:8000")
    with patch.object(
        client, "_request",
        new=AsyncMock(return_value=httpx.Response(404, json={"detail": "none"})),
    ):
        result = await client.get_task_analysis_report("t-1")
    assert result == {"status": "not_found"}


@pytest.mark.asyncio
async def test_get_task_analysis_report_200_returns_body() -> None:
    from mcp_server.gateway_client import AsyncHTTPClient

    client = AsyncHTTPClient(base_url="http://gateway:8000")
    body = {"task_id": "t-1", "delta": {"delta_available": True}}
    resp = httpx.Response(
        200, json=body, request=httpx.Request("GET", "http://gateway:8000/x"),
    )
    with patch.object(client, "_request", new=AsyncMock(return_value=resp)):
        result = await client.get_task_analysis_report("t-1")
    assert result == body


@pytest.mark.asyncio
async def test_run_task_analysis_returns_workflow_id() -> None:
    from mcp_server.gateway_client import AsyncHTTPClient

    client = AsyncHTTPClient(base_url="http://gateway:8000")
    resp = httpx.Response(
        202, json={"workflow_id": "wf-1"},
        request=httpx.Request("POST", "http://gateway:8000/x"),
    )
    with patch.object(client, "_request", new=AsyncMock(return_value=resp)) as req:
        result = await client.run_task_analysis("t-1")
    assert result == {"workflow_id": "wf-1"}
    # POST to the analysis endpoint.
    assert req.await_args is not None
    assert req.await_args.args[0] == "POST"
    assert req.await_args.args[1] == "/api/v1/tasks/t-1/analysis"
