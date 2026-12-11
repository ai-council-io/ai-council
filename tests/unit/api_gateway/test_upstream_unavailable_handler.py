"""A call the circuit breaker refused is a 503 on EVERY route, not only on the routes that remember.

An open breaker surfaces from the gRPC proxy as ``Circuit breaker open for service X``, and
about a hundred route catch sites turn it into a 503 by hand. A route without that catch
answered ``500 Internal Server Error`` instead. Measured 2026-09-17 on the dev stand: a deploy
restarted state-service, the gateway's breaker to it opened, and ``PUT
/admin/system-config/{key}`` — one of the routes with no catch — answered 500. The one-shot
that writes the SonarQube connection read that as a server defect and gave up, where a 503
would have told it to wait.

So the refusal has its own type, and ``create_app`` answers it once for all routes.
"""

from __future__ import annotations

import pytest
from api_gateway.grpc_clients import UpstreamUnavailableError, _breaker_open_error
from api_gateway.main import _upstream_unavailable_handler, app
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response

from tests.unit.api_gateway.routes.test_system_config import _make_app


def _app_raising(exc: BaseException) -> FastAPI:
    application = FastAPI()
    application.add_exception_handler(UpstreamUnavailableError, _upstream_unavailable_handler)

    @application.get("/refused")
    async def _refused() -> None:
        raise exc

    return application


async def _get(application: FastAPI, path: str) -> Response:
    transport = ASGITransport(app=application, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        return await client.get(path)


def test_the_breaker_refusal_keeps_the_runtime_error_contract() -> None:
    """The hundred existing catch sites still see what they catch today."""
    refusal = _breaker_open_error("state", "set_system_config")
    assert isinstance(refusal, UpstreamUnavailableError)
    assert isinstance(refusal, RuntimeError)
    assert str(refusal) == "Circuit breaker open for service state"
    assert (refusal.service, refusal.rpc) == ("state", "set_system_config")


@pytest.mark.asyncio
async def test_a_route_that_does_not_catch_the_refusal_still_answers_503() -> None:
    response = await _get(_app_raising(_breaker_open_error("state", "set_system_config")), "/refused")

    assert response.status_code == 503
    assert response.json() == {"detail": "Circuit breaker open for service state"}


@pytest.mark.asyncio
async def test_an_unreachable_peer_answers_503_and_names_it() -> None:
    refusal = UpstreamUnavailableError("state", "list_system_config_keys", cause=ConnectionRefusedError())
    response = await _get(_app_raising(refusal), "/refused")

    assert response.status_code == 503
    assert response.json() == {"detail": "Service state could not be reached (ConnectionRefusedError)"}


@pytest.mark.asyncio
async def test_any_other_runtime_error_is_still_a_server_defect() -> None:
    """Control: the handler is for the typed refusal only, not a blanket RuntimeError -> 503."""
    response = await _get(_app_raising(RuntimeError("a genuine bug")), "/refused")

    assert response.status_code == 500


def test_the_application_answers_the_refusal_for_every_route() -> None:
    assert app.exception_handlers.get(UpstreamUnavailableError) is _upstream_unavailable_handler


@pytest.mark.asyncio
async def test_the_system_config_write_that_answered_500_now_answers_503() -> None:
    """The route from the measurement, with the handler the application installs."""
    application, _ = _make_app(set_exc=_breaker_open_error("state", "set_system_config"))
    application.add_exception_handler(UpstreamUnavailableError, _upstream_unavailable_handler)

    transport = ASGITransport(app=application, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        response = await client.put(
            "/api/v1/admin/system-config/analysis_source.sonarqube", json={"value": "{}"},
        )

    assert response.status_code == 503
    assert response.json()["detail"] == "Circuit breaker open for service state"


def _app_converting(inner: BaseException, *, status: int = 500, chained: bool = True) -> FastAPI:
    """A route of the common shape: a broad `except Exception` answering its own status."""
    from api_gateway.main import _http_exception_handler
    from fastapi import HTTPException
    from starlette.exceptions import HTTPException as StarletteHTTPException

    application = FastAPI()
    application.add_exception_handler(UpstreamUnavailableError, _upstream_unavailable_handler)
    application.add_exception_handler(StarletteHTTPException, _http_exception_handler)

    @application.get("/converted")
    async def _converted() -> None:
        try:
            raise inner
        except Exception as exc:
            if not chained:  # no `from`: Python still records the refusal as `__context__`
                raise HTTPException(status_code=status, detail="Search failed")  # noqa: B904
            raise HTTPException(status_code=status, detail="Search failed") from exc

    return application


@pytest.mark.asyncio
async def test_a_route_that_turned_the_refusal_into_its_own_500_still_answers_503() -> None:
    """95 route catch sites answer 500 from a broad `except Exception` around a pool call
    (counted 2026-10-08 by an AST walk of the gateway). Each swallowed the typed refusal the
    application answers 503: a vector-service restart made `/knowledge-similar` answer
    "500 Search failed" for 33 s, and the UI repeats 503 for a read but not 500. The 500 raised
    while handling the refusal carries it in its chain, and is answered as what it was."""
    refusal = UpstreamUnavailableError("vector", "search", cause=ConnectionRefusedError())

    response = await _get(_app_converting(refusal), "/converted")

    assert response.status_code == 503
    assert response.json() == {"detail": "Service vector could not be reached (ConnectionRefusedError)"}


@pytest.mark.asyncio
async def test_a_500_raised_without_from_is_read_through_its_context() -> None:
    response = await _get(_app_converting(_breaker_open_error("vector", "search"), chained=False), "/converted")

    assert response.status_code == 503
    assert response.json() == {"detail": "Circuit breaker open for service vector"}


@pytest.mark.asyncio
async def test_a_500_from_a_genuine_failure_stays_500() -> None:
    response = await _get(_app_converting(ValueError("a genuine bug")), "/converted")

    assert response.status_code == 500
    assert response.json() == {"detail": "Search failed"}


@pytest.mark.asyncio
async def test_a_route_that_chose_another_status_during_the_refusal_keeps_it() -> None:
    """Only the anonymous 500 is re-read: a route that answered 404 meant 404."""
    refusal = _breaker_open_error("graph", "get_knowledge")

    response = await _get(_app_converting(refusal, status=404), "/converted")

    assert response.status_code == 404


def test_the_application_reads_every_http_error_through_that_handler() -> None:
    from api_gateway.main import _http_exception_handler
    from starlette.exceptions import HTTPException as StarletteHTTPException

    assert app.exception_handlers.get(StarletteHTTPException) is _http_exception_handler


@pytest.mark.asyncio
async def test_knowledge_similar_answers_503_while_vector_service_restarts() -> None:
    """The live case: the real route's own catch, then the handler the application installs."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from api_gateway.main import _http_exception_handler
    from api_gateway.routes.knowledge import find_similar_knowledge
    from fastapi import HTTPException

    refusal = UpstreamUnavailableError("vector", "search", cause=ConnectionRefusedError())
    pool = SimpleNamespace(vector=SimpleNamespace(search=AsyncMock(side_effect=refusal)))
    request: object = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(grpc_pool=pool)),
        state=SimpleNamespace(user_id="u"), query_params={"q": "x"},
    )
    with pytest.raises(HTTPException) as raised:
        await find_similar_knowledge(request, "p", q="x", limit=5, bar="duplicate", must_mention="")  # type: ignore[arg-type]
    assert raised.value.status_code == 500, "the route's own answer — what the handler re-reads"

    response = await _http_exception_handler(SimpleNamespace(), raised.value)  # type: ignore[arg-type]

    assert response.status_code == 503
