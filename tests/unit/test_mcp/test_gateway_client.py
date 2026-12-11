from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.writer_line import NO_LINE


@pytest.fixture(autouse=True)
def _forward_auth():  # noqa: ANN202
    """Simulate an incoming MCP request carrying the caller's credential.

    The client holds no token of its own — it forwards the request's
    ``Authorization`` header — so every test needs one present for the request
    path to run.
    """
    with patch(
        "mcp_server.gateway_client.incoming_authorization",
        return_value="Bearer aic_test-token",
    ):
        yield


@pytest.fixture()
def client() -> AsyncHTTPClient:
    return AsyncHTTPClient(base_url="http://test:8000")


class _FakeResponse:
    """Minimal httpx.Response mock."""

    def __init__(self, data: object, status_code: int = 200) -> None:
        self._data = data
        self.status_code = status_code

    def json(self) -> object:
        return self._data

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


# =============================================================================
# Authentication tests
# =============================================================================


@pytest.mark.asyncio()
async def test_forwarded_token_sent_in_header(client: AsyncHTTPClient) -> None:
    """The caller's Authorization header is forwarded as Bearer on every request."""
    mock_http = AsyncMock()
    mock_http.request.return_value = _FakeResponse({"projects": []}, 200)

    with patch.object(client, "_get_raw_client", return_value=mock_http):
        await client.list_projects()

    mock_http.request.assert_called_once()
    call_kwargs = mock_http.request.call_args
    assert "Bearer aic_test-token" in str(call_kwargs)


@pytest.mark.asyncio()
async def test_no_incoming_token_raises_clear_error() -> None:
    """With no forwarded Authorization, the request fails fast with a clear error."""
    client = AsyncHTTPClient(base_url="http://test:8000")
    mock_http = AsyncMock()
    mock_http.request.return_value = _FakeResponse({"projects": []}, 200)

    with patch(
        "mcp_server.gateway_client.incoming_authorization", return_value=None,
    ), patch.object(client, "_get_raw_client", return_value=mock_http), \
            pytest.raises(RuntimeError, match="token missing"):
        await client.list_projects()

    mock_http.request.assert_not_called()


# =============================================================================
# API method tests — verify correct paths and parameters
# =============================================================================


def _make_client() -> AsyncHTTPClient:
    return AsyncHTTPClient(base_url="http://test:8000")


def _setup_mock(response_data: object) -> AsyncMock:
    mock = AsyncMock()
    mock.request.return_value = _FakeResponse(response_data)
    return mock


@pytest.mark.asyncio()
async def test_list_projects() -> None:
    client = _make_client()
    mock_http = _setup_mock({"projects": [{"id": "1", "name": "test"}]})
    with patch.object(client, "_get_raw_client", return_value=mock_http):
        result = await client.list_projects()
    assert result["projects"][0]["name"] == "test"


@pytest.mark.asyncio()
async def test_get_project() -> None:
    client = _make_client()
    mock_http = _setup_mock({"id": "abc", "name": "proj"})
    with patch.object(client, "_get_raw_client", return_value=mock_http):
        result = await client.get_project("abc")
    assert result["id"] == "abc"


@pytest.mark.asyncio()
async def test_create_project() -> None:
    client = _make_client()
    mock_http = _setup_mock({"id": "new", "name": "new-proj"})
    with patch.object(client, "_get_raw_client", return_value=mock_http):
        result = await client.create_project("new-proj", "/repo", "python")
    assert result["id"] == "new"


@pytest.mark.asyncio()
async def test_start_analysis() -> None:
    client = _make_client()
    mock_http = _setup_mock({"job_id": "j1", "status": "started"})
    with patch.object(client, "_get_raw_client", return_value=mock_http):
        result = await client.start_analysis("p1", layers=["L1"])
    assert result["job_id"] == "j1"


@pytest.mark.asyncio()
async def test_get_progress() -> None:
    client = _make_client()
    mock_http = _setup_mock({"job_id": "j1", "status": "running"})
    with patch.object(client, "_get_raw_client", return_value=mock_http):
        result = await client.get_progress("j1")
    assert result["status"] == "running"


@pytest.mark.asyncio()
async def test_get_project_stats() -> None:
    client = _make_client()
    mock_http = _setup_mock({"nodes": 100, "edges": 200})
    with patch.object(client, "_get_raw_client", return_value=mock_http):
        result = await client.get_project_stats("p1")
    assert result["nodes"] == 100


@pytest.mark.asyncio()
async def test_get_project_graph() -> None:
    client = _make_client()
    mock_http = _setup_mock({"nodes": [], "edges": []})
    with patch.object(client, "_get_raw_client", return_value=mock_http):
        await client.get_project_graph("p1", level="package", depth=3)
    call_args = mock_http.request.call_args
    assert call_args[1]["params"]["level"] == "package"


@pytest.mark.asyncio()
async def test_get_entity_context() -> None:
    client = _make_client()
    mock_http = _setup_mock({"fqn": "a.b.C", "properties": {}})
    with patch.object(client, "_get_raw_client", return_value=mock_http):
        result = await client.get_entity_context("p1", "a.b.C")
    assert result["fqn"] == "a.b.C"


@pytest.mark.asyncio()
async def test_get_quality_scores() -> None:
    client = _make_client()
    mock_http = _setup_mock({"scores": []})
    with patch.object(client, "_get_raw_client", return_value=mock_http):
        result = await client.get_quality_scores("p1")
    assert "scores" in result


@pytest.mark.asyncio()
async def test_get_architecture() -> None:
    client = _make_client()
    mock_http = _setup_mock({"layers": [], "patterns": []})
    with patch.object(client, "_get_raw_client", return_value=mock_http):
        result = await client.get_architecture("p1")
    assert "layers" in result


@pytest.mark.asyncio()
async def test_search_entities() -> None:
    client = _make_client()
    mock_http = _setup_mock({"results": [], "total": 0})
    with patch.object(client, "_get_raw_client", return_value=mock_http):
        result = await client.search_entities("p1", "foo")
    assert result["total"] == 0


@pytest.mark.asyncio()
async def test_semantic_search() -> None:
    client = _make_client()
    mock_http = _setup_mock({"results": [], "total": 0})
    with patch.object(client, "_get_raw_client", return_value=mock_http):
        result = await client.semantic_search("p1", "how does auth work", line=NO_LINE)
    assert result["total"] == 0


@pytest.mark.asyncio()
async def test_semantic_search_with_collection() -> None:
    client = _make_client()
    mock_http = _setup_mock({"results": [], "total": 0})
    with patch.object(client, "_get_raw_client", return_value=mock_http):
        await client.semantic_search("p1", "q", collection="architecture", line=NO_LINE)
    call_args = mock_http.request.call_args
    assert call_args[1]["params"]["collection"] == "architecture"


@pytest.mark.asyncio()
async def test_query() -> None:
    client = _make_client()
    mock_http = _setup_mock({"answer": "test answer", "sources": []})
    with patch.object(client, "_get_raw_client", return_value=mock_http):
        result = await client.query("p1", "What patterns are used?", line=NO_LINE)
    assert result["answer"] == "test answer"
