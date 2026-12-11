"""Tests for the Caddy admin API wrapper (T10.4.c.1, P10 Dev server preview).

httpx ``MockTransport`` — hermetic, no real network.  Each test handler captures the inbound
request so assertions can pin URL + method + body.  (The pattern was borrowed from
``test_llm_client.py``, which went with the API-key LLM substrate in ADR-072.)
"""
from __future__ import annotations

import json as _json
from collections.abc import Callable

import httpx
import pytest
from ai_council_shared.caddy_admin import (
    DEFAULT_SERVER_NAME,
    CaddyAdminError,
    _build_route_json,
    _route_id,
    register_preview_route,
    unregister_preview_route,
)

_ADMIN_URL = "http://caddy-preview:2019"
_DOMAIN = "preview.localhost"

_RequestHandler = Callable[[httpx.Request], httpx.Response]


class _RequestCapture:
    """Collects every request handled by a MockTransport for assertions."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []


def _make_client(
    handler: _RequestHandler, *, capture: _RequestCapture | None = None,
) -> httpx.AsyncClient:
    """Wire a MockTransport-backed AsyncClient.

    The handler receives every request and must return a
    ``httpx.Response``.  When ``capture`` is supplied each request is
    appended for post-call inspection.
    """
    def _wrapped(request: httpx.Request) -> httpx.Response:
        if capture is not None:
            capture.requests.append(request)
        return handler(request)
    return httpx.AsyncClient(
        transport=httpx.MockTransport(_wrapped),
        timeout=5.0,
    )


# ---------------------------------------------------------------------------
# Pure builder
# ---------------------------------------------------------------------------


class TestRouteIdAndBuilder:
    def test_route_id_uses_preview_prefix(self) -> None:
        # Stable prefix so the @id namespace is separated from future
        # @id consumers in the same Caddy admin tree.
        assert _route_id("task-abc") == "preview-task-abc"

    def test_build_route_json_shape(self) -> None:
        route = _build_route_json(
            task_id="task-xyz",
            vm_host="192.168.1.50",
            port=3000,
            preview_domain="preview.localhost",
        )
        # @id pinned for /id/<id>-based teardown.
        assert route["@id"] == "preview-task-xyz"
        # Host matcher is a single-element list of hostnames; Caddy
        # accepts list form so future multi-host routes don't need
        # a shape change.  Host format is ``<task_id>.<preview_domain>``
        # — operator already includes ``preview.`` prefix in the env
        # var (default ``preview.localhost``), so the helper must NOT
        # double-prepend it.  Live test 2026-05-25 caught the bug
        # where it was composed as ``<task>.preview.<domain>`` and
        # missed T10.1's ``*.<preview_domain>`` wildcard matcher.
        assert route["match"] == [
            {"host": ["task-xyz.preview.localhost"]},
        ]
        # Reverse-proxy handler with one upstream dialing
        # vm_host:port.  Caddy parses this exact shape.
        assert route["handle"] == [
            {
                "handler": "reverse_proxy",
                "upstreams": [{"dial": "192.168.1.50:3000"}],
            },
        ]

    def test_build_route_json_with_bracketed_ipv6(self) -> None:
        """T10.4.c.0 servicer guarantees vm_host either bare hostname,
        IPv4 literal, or bracketed IPv6.  Verify the builder composes
        ``[ipv6]:port`` correctly — Caddy upstream parser accepts this
        form natively."""
        route = _build_route_json(
            task_id="t1", vm_host="[2001:db8::1]", port=8080,
            preview_domain="preview.example.com",
        )
        dial = route["handle"][0]["upstreams"][0]["dial"]
        assert dial == "[2001:db8::1]:8080"

    def test_build_route_json_with_production_domain(self) -> None:
        route = _build_route_json(
            task_id="t1", vm_host="10.0.0.5", port=4200,
            preview_domain="preview.example.com",
        )
        host = route["match"][0]["host"][0]
        assert host == "t1.preview.example.com"

    def test_build_route_json_is_terminal(self) -> None:
        """Route must carry ``terminal: true`` so Caddy stops evaluating
        subsequent routes after this one matches.  T10.1's wildcard
        catch-all (``*.preview.localhost``) also matches our specific
        host; without ``terminal`` the catch-all's ``respond 503``
        handler would fire after ours has already written the proxy
        response — a no-op in practice but logged as a handler-chain
        error.  Pinned for consistency with T10.1's own routes."""
        route = _build_route_json(
            task_id="t1", vm_host="1.2.3.4", port=3000,
            preview_domain="preview.localhost",
        )
        assert route["terminal"] is True

    def test_build_route_json_without_auth_omits_forward_auth(self) -> None:
        """T10.3 backward compat: foundation routes without auth_upstream
        carry only the dev-server reverse_proxy (no auth hop)."""
        route = _build_route_json(
            task_id="t1", vm_host="1.2.3.4", port=3000,
            preview_domain="preview.localhost",
        )
        assert len(route["handle"]) == 1
        only = route["handle"][0]
        assert only["handler"] == "reverse_proxy"
        # The dev-server proxy is NOT an auth hop — no handle_response.
        assert "handle_response" not in only
        assert only["upstreams"] == [{"dial": "1.2.3.4:3000"}]

    def test_build_route_json_with_auth_prepends_forward_auth(self) -> None:
        """T10.3 + followup-a: the auth hop comes FIRST so a non-2xx auth
        response short-circuits before the dev-server proxy.

        The auth hop is Caddy's *expanded* forward-auth form — a
        ``reverse_proxy`` with ``rewrite`` + ``handle_response`` — NOT a
        ``forward_auth`` handler, which is not a valid Caddy JSON module
        and makes Caddy reject the whole config (``unknown module:
        http.handlers.forward_auth``).  Pins the followup-a defect fix.
        """
        route = _build_route_json(
            task_id="t1", vm_host="1.2.3.4", port=3000,
            preview_domain="preview.localhost",
            auth_upstream="api-gateway:8000",
        )
        handlers = route["handle"]
        assert len(handlers) == 2
        auth, proxy = handlers
        # Auth hop FIRST: a reverse_proxy that rewrites to the auth URI,
        # dials the auth upstream, and falls through only on a 2xx.
        assert auth["handler"] == "reverse_proxy"
        assert auth["rewrite"] == {
            "method": "GET", "uri": "/api/v1/auth/preview-check",
        }
        assert auth["upstreams"] == [{"dial": "api-gateway:8000"}]
        assert auth["handle_response"][0]["match"] == {"status_code": [2]}
        # X-Forwarded-Host carries <task_id>.<domain> for the ownership gate.
        assert auth["headers"]["request"]["set"]["X-Forwarded-Host"] == [
            "{http.request.host}",
        ]
        # The invalid forward_auth handler must not appear anywhere.
        assert "forward_auth" not in [h["handler"] for h in handlers]
        # Dev-server proxy SECOND.
        assert proxy["handler"] == "reverse_proxy"
        assert "handle_response" not in proxy
        assert proxy["upstreams"] == [{"dial": "1.2.3.4:3000"}]

    def test_build_route_json_custom_auth_uri(self) -> None:
        """Operator may override the auth path (e.g. for a different
        api-gateway prefix or alt-auth setup)."""
        route = _build_route_json(
            task_id="t1", vm_host="1.2.3.4", port=3000,
            preview_domain="preview.localhost",
            auth_upstream="custom-auth:9000",
            auth_uri="/custom/check",
        )
        auth = route["handle"][0]
        assert auth["rewrite"]["uri"] == "/custom/check"
        assert auth["upstreams"] == [{"dial": "custom-auth:9000"}]


# ---------------------------------------------------------------------------
# register_preview_route
# ---------------------------------------------------------------------------


def _routing_handler(
    *,
    get_response: httpx.Response | None = None,
    patch_response: httpx.Response | None = None,
    get_raises: Exception | None = None,
    patch_raises: Exception | None = None,
) -> _RequestHandler:
    """Build a MockTransport handler that branches on HTTP method.

    Register's GET-modify-PATCH shape needs separate responses for
    the read and the write so tests can pin both legs independently.
    Default GET returns an empty JSON array (Caddy's response when
    the routes slot exists but is empty).  Default PATCH returns 200.
    """
    default_get = httpx.Response(
        200, content=b"[]", headers={"Content-Type": "application/json"},
    )
    default_patch = httpx.Response(200)

    def _h(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            if get_raises is not None:
                raise get_raises
            return get_response or default_get
        if request.method == "PATCH":
            if patch_raises is not None:
                raise patch_raises
            return patch_response or default_patch
        raise AssertionError(
            f"unexpected {request.method} on {request.url}",
        )
    return _h


@pytest.mark.asyncio
class TestRegisterPreviewRoute:
    async def test_get_then_patch_prepends_route(self) -> None:
        """Register issues GET on the routes array then PATCH with the
        new route inserted at index 0.

        Caddy 2.x admin API does not support inserting at a specific
        array index via POST (POST appends), does not accept RFC 6902
        JSON Patch ops, and rejects PUT against an existing path with
        409 — verified live 2026-05-25.  PATCH ("change the value at
        an existing path") is the canonical way to replace the
        routes array.  Prepend is required so the specific host
        matcher wins over T10.1's wildcard catch-all (declared first
        in the Caddyfile, sits at index 0 by default).
        """
        capture = _RequestCapture()
        existing = [
            # Simulate T10.1's wildcard catch-all sitting at index 0.
            {
                "match": [{"host": ["*.preview.localhost"]}],
                "handle": [{"handler": "static_response", "status_code": 503}],
            },
        ]
        get_resp = httpx.Response(
            200,
            content=_json.dumps(existing).encode(),
            headers={"Content-Type": "application/json"},
        )

        async with _make_client(
            _routing_handler(get_response=get_resp), capture=capture,
        ) as client:
            await register_preview_route(
                task_id="abc-123",
                vm_host="vm-laptop.lan",
                port=3000,
                admin_url=_ADMIN_URL,
                preview_domain=_DOMAIN,
                http_client=client,
            )

        assert len(capture.requests) == 2
        get_req, patch_req = capture.requests
        assert get_req.method == "GET"
        assert patch_req.method == "PATCH"
        routes_url = (
            f"{_ADMIN_URL}/config/apps/http/servers/"
            f"{DEFAULT_SERVER_NAME}/routes"
        )
        assert str(get_req.url) == routes_url
        assert str(patch_req.url) == routes_url
        # PATCH body is the FULL array with the new route prepended.
        body = _json.loads(patch_req.content)
        assert isinstance(body, list)
        assert len(body) == 2  # noqa: PLR2004
        assert body[0]["@id"] == "preview-abc-123"
        # Single-level subdomain composition; pinned post live-test fix.
        assert body[0]["match"][0]["host"][0] == "abc-123.preview.localhost"
        assert body[0]["handle"][0]["upstreams"][0]["dial"] == (
            "vm-laptop.lan:3000"
        )
        # T10.1's catch-all preserved at the (now) second position.
        assert body[1]["match"][0]["host"][0] == "*.preview.localhost"

    async def test_replace_drops_prior_id_collision(self) -> None:
        """Re-registering the same task_id must NOT produce duplicate
        routes.  Caller may invoke after a reconciliation loop saw a
        crashed dev-server and a fresh start landed; in that case the
        old route still exists in Caddy with the same @id and a stale
        upstream.  Replace = drop the prior + prepend the new.
        """
        capture = _RequestCapture()
        existing = [
            # Prior route for the same task_id, sitting somewhere in
            # the array — Caddy admin API exposes it by @id so position
            # is irrelevant; but the GET-modify-PUT pattern needs to
            # filter it out so it doesn't appear twice in the new array.
            {
                "@id": "preview-task-x",
                "match": [{"host": ["task-x.preview.localhost"]}],
                "handle": [
                    {
                        "handler": "reverse_proxy",
                        "upstreams": [{"dial": "stale-host:9999"}],
                    },
                ],
            },
            # Unrelated route that must survive untouched.
            {
                "@id": "preview-other",
                "match": [{"host": ["other.preview.localhost"]}],
                "handle": [
                    {
                        "handler": "reverse_proxy",
                        "upstreams": [{"dial": "other-host:8080"}],
                    },
                ],
            },
        ]
        get_resp = httpx.Response(
            200,
            content=_json.dumps(existing).encode(),
            headers={"Content-Type": "application/json"},
        )

        async with _make_client(
            _routing_handler(get_response=get_resp), capture=capture,
        ) as client:
            await register_preview_route(
                task_id="task-x",
                vm_host="fresh-host",
                port=4200,
                admin_url=_ADMIN_URL,
                preview_domain=_DOMAIN,
                http_client=client,
            )

        body = _json.loads(capture.requests[1].content)
        # Exactly TWO entries: the new task-x route + the unrelated one.
        # The stale task-x must be gone.
        assert len(body) == 2  # noqa: PLR2004
        assert body[0]["@id"] == "preview-task-x"
        assert body[0]["handle"][0]["upstreams"][0]["dial"] == (
            "fresh-host:4200"
        )
        assert body[1]["@id"] == "preview-other"
        # Defence: there must be exactly one route per @id in the result.
        ids = [r.get("@id") for r in body]
        assert ids.count("preview-task-x") == 1

    async def test_empty_routes_array_prepends_solo(self) -> None:
        """When Caddy's routes slot is empty (fresh boot, no T10.1
        wildcard yet), the new route lands as the sole entry."""
        capture = _RequestCapture()
        # Default _routing_handler returns ``[]`` for GET.
        async with _make_client(
            _routing_handler(), capture=capture,
        ) as client:
            await register_preview_route(
                task_id="t1", vm_host="1.2.3.4", port=3000,
                admin_url=_ADMIN_URL, preview_domain=_DOMAIN,
                http_client=client,
            )
        body = _json.loads(capture.requests[1].content)
        assert isinstance(body, list)
        assert len(body) == 1
        assert body[0]["@id"] == "preview-t1"

    async def test_null_body_treated_as_empty(self) -> None:
        """Caddy returns ``null`` (JSON null) when the routes key is
        unset — the helper must accept this as "empty array" instead
        of raising on the non-list shape."""
        capture = _RequestCapture()
        get_resp = httpx.Response(
            200,
            content=b"",  # totally empty body
        )
        async with _make_client(
            _routing_handler(get_response=get_resp), capture=capture,
        ) as client:
            await register_preview_route(
                task_id="t1", vm_host="1.2.3.4", port=3000,
                admin_url=_ADMIN_URL, preview_domain=_DOMAIN,
                http_client=client,
            )
        body = _json.loads(capture.requests[1].content)
        assert len(body) == 1
        assert body[0]["@id"] == "preview-t1"

    async def test_non_list_get_payload_raises(self) -> None:
        """Defence-in-depth: if Caddy returns a dict / scalar at the
        routes path (means we hit the wrong endpoint OR Caddy schema
        changed), refuse to PUT garbage — surface as CaddyAdminError."""
        get_resp = httpx.Response(
            200,
            content=b'{"oops": "wrong shape"}',
            headers={"Content-Type": "application/json"},
        )
        async with _make_client(
            _routing_handler(get_response=get_resp),
        ) as client:
            with pytest.raises(CaddyAdminError) as exc_info:
                await register_preview_route(
                    task_id="t1", vm_host="1.2.3.4", port=3000,
                    admin_url=_ADMIN_URL, preview_domain=_DOMAIN,
                    http_client=client,
                )
        assert "non-list payload" in str(exc_info.value)

    async def test_custom_server_name_threaded_into_url(self) -> None:
        """``server_name`` override lands in BOTH the GET and PUT URLs;
        useful if a future T10.x adds a second Caddy listener with a
        custom name."""
        capture = _RequestCapture()
        async with _make_client(
            _routing_handler(), capture=capture,
        ) as client:
            await register_preview_route(
                task_id="t1", vm_host="1.2.3.4", port=3000,
                admin_url=_ADMIN_URL, preview_domain=_DOMAIN,
                server_name="custom-srv",
                http_client=client,
            )
        for req in capture.requests:
            assert "/servers/custom-srv/routes" in str(req.url)

    async def test_trailing_slash_on_admin_url_tolerated(self) -> None:
        """Caller passing ``http://caddy-preview:2019/`` (with trailing
        slash) must not produce double-slash URLs on EITHER leg."""
        capture = _RequestCapture()
        async with _make_client(
            _routing_handler(), capture=capture,
        ) as client:
            await register_preview_route(
                task_id="t1", vm_host="1.2.3.4", port=3000,
                admin_url=f"{_ADMIN_URL}/",
                preview_domain=_DOMAIN,
                http_client=client,
            )
        for req in capture.requests:
            url = str(req.url)
            assert "//" not in url.replace("http://", "")

    async def test_get_failure_raises_caddy_admin_error(self) -> None:
        """Failure on the GET leg surfaces as CaddyAdminError without
        the PUT firing — never write the new array if we don't know
        the current state."""
        capture = _RequestCapture()
        get_resp = httpx.Response(503, content=b"caddy overloaded")
        async with _make_client(
            _routing_handler(get_response=get_resp), capture=capture,
        ) as client:
            with pytest.raises(CaddyAdminError) as exc_info:
                await register_preview_route(
                    task_id="t1", vm_host="1.2.3.4", port=3000,
                    admin_url=_ADMIN_URL, preview_domain=_DOMAIN,
                    http_client=client,
                )
        assert exc_info.value.status_code == 503
        # Only the GET went out; no destructive PUT.
        assert len(capture.requests) == 1
        assert capture.requests[0].method == "GET"

    async def test_patch_failure_raises_caddy_admin_error(self) -> None:
        """Caddy rejecting the PATCH (e.g. bad route shape, 400) must
        surface as CaddyAdminError with status_code preserved so the
        activity can branch on transient vs permanent."""
        patch_resp = httpx.Response(
            400, content=b"invalid route: missing @id",
        )
        async with _make_client(
            _routing_handler(patch_response=patch_resp),
        ) as client:
            with pytest.raises(CaddyAdminError) as exc_info:
                await register_preview_route(
                    task_id="t1", vm_host="1.2.3.4", port=3000,
                    admin_url=_ADMIN_URL, preview_domain=_DOMAIN,
                    http_client=client,
                )
        assert exc_info.value.status_code == 400
        # Message preserves both URL + Caddy response body for diagnosis.
        msg = str(exc_info.value)
        assert "400" in msg
        assert "invalid route" in msg

    async def test_transport_failure_on_get_raises(self) -> None:
        """A network outage on the GET leg wraps the underlying httpx
        exception into CaddyAdminError so callers don't have to catch
        both httpx.HTTPError and CaddyAdminError."""
        async with _make_client(
            _routing_handler(get_raises=httpx.ConnectError("refused")),
        ) as client:
            with pytest.raises(CaddyAdminError) as exc_info:
                await register_preview_route(
                    task_id="t1", vm_host="1.2.3.4", port=3000,
                    admin_url=_ADMIN_URL, preview_domain=_DOMAIN,
                    http_client=client,
                )
        # No status_code — transport failure does not have one.
        assert exc_info.value.status_code is None
        assert "transport failure" in str(exc_info.value)
        # Cause chained for downstream observability.
        assert isinstance(exc_info.value.__cause__, httpx.HTTPError)

    async def test_5xx_on_patch_preserves_status(self) -> None:
        """5xx on PATCH (Caddy under load / restart mid-write) → status
        preserved so the activity's retry policy can fire."""
        patch_resp = httpx.Response(503)
        async with _make_client(
            _routing_handler(patch_response=patch_resp),
        ) as client:
            with pytest.raises(CaddyAdminError) as exc_info:
                await register_preview_route(
                    task_id="t1", vm_host="1.2.3.4", port=3000,
                    admin_url=_ADMIN_URL, preview_domain=_DOMAIN,
                    http_client=client,
                )
        assert exc_info.value.status_code == 503


# ---------------------------------------------------------------------------
# unregister_preview_route
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestUnregisterPreviewRoute:
    async def test_deletes_by_route_id_synthetic_path(self) -> None:
        """Verify DELETE goes to ``/id/preview-<task_id>`` so removal
        works regardless of where the route currently sits in the
        Caddy routes array."""
        capture = _RequestCapture()

        def handler(_r: httpx.Request) -> httpx.Response:
            return httpx.Response(200)

        async with _make_client(handler, capture=capture) as client:
            await unregister_preview_route(
                task_id="abc-123",
                admin_url=_ADMIN_URL,
                http_client=client,
            )
        assert len(capture.requests) == 1
        req = capture.requests[0]
        assert req.method == "DELETE"
        assert str(req.url) == f"{_ADMIN_URL}/id/preview-abc-123"

    async def test_404_is_idempotent(self) -> None:
        """Caddy restart drops runtime routes; reconciliation calling
        unregister on a route that's already gone must NOT error.
        Same applies to a race with the operator's manual Stop."""
        def handler(_r: httpx.Request) -> httpx.Response:
            return httpx.Response(404, content=b'unknown object id')

        async with _make_client(handler) as client:
            # Must not raise — idempotent semantic.
            await unregister_preview_route(
                task_id="gone",
                admin_url=_ADMIN_URL,
                http_client=client,
            )

    async def test_5xx_still_raises(self) -> None:
        """Idempotent 404 must NOT bleed into other 4xx/5xx — a
        ``500 internal error`` from Caddy is a real failure the
        activity should observe."""
        def handler(_r: httpx.Request) -> httpx.Response:
            return httpx.Response(500, content=b'oops')

        async with _make_client(handler) as client:
            with pytest.raises(CaddyAdminError) as exc_info:
                await unregister_preview_route(
                    task_id="t1",
                    admin_url=_ADMIN_URL,
                    http_client=client,
                )
        assert exc_info.value.status_code == 500

    async def test_400_still_raises(self) -> None:
        """Defence-in-depth: the 404-idempotent gate must NOT swallow
        other 4xx (e.g. 400 if Caddy admin API rejects the request
        shape).  Only the literal NOT_FOUND signal is idempotent."""
        def handler(_r: httpx.Request) -> httpx.Response:
            return httpx.Response(400, content=b'bad request')

        async with _make_client(handler) as client:
            with pytest.raises(CaddyAdminError) as exc_info:
                await unregister_preview_route(
                    task_id="t1",
                    admin_url=_ADMIN_URL,
                    http_client=client,
                )
        assert exc_info.value.status_code == 400

    async def test_transport_failure_raises(self) -> None:
        def handler(_r: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("dial tcp: connection refused")

        async with _make_client(handler) as client:
            with pytest.raises(CaddyAdminError) as exc_info:
                await unregister_preview_route(
                    task_id="t1",
                    admin_url=_ADMIN_URL,
                    http_client=client,
                )
        assert exc_info.value.status_code is None
        assert "transport failure" in str(exc_info.value)


# ---------------------------------------------------------------------------
# Client lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestClientLifecycle:
    async def test_injected_client_not_closed_by_helper(self) -> None:
        """Caller-supplied client is owned by the caller; helper must
        not call aclose() on it, otherwise reusing the same client
        across multiple register/unregister calls would break."""
        def handler(_r: httpx.Request) -> httpx.Response:
            return httpx.Response(200)

        client = _make_client(handler)
        try:
            await register_preview_route(
                task_id="t1", vm_host="1.2.3.4", port=3000,
                admin_url=_ADMIN_URL, preview_domain=_DOMAIN,
                http_client=client,
            )
            # Client still usable for a second call.
            await unregister_preview_route(
                task_id="t1",
                admin_url=_ADMIN_URL,
                http_client=client,
            )
        finally:
            await client.aclose()

    async def test_no_client_opens_and_closes_own(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Production path: ``http_client=None`` triggers a short-lived
        AsyncClient per call, opened + closed inside the helper.  Pin
        the open + close pair so a future refactor that forgets to
        aclose() leaves no FDs."""
        opened: list[httpx.AsyncClient] = []
        original_init = httpx.AsyncClient.__init__

        def _spy_init(
            self: httpx.AsyncClient, *args: object, **kwargs: object,
        ) -> None:
            original_init(self, *args, **kwargs)  # type: ignore[arg-type]
            opened.append(self)

        monkeypatch.setattr(httpx.AsyncClient, "__init__", _spy_init)

        # Patch AsyncClient to use a MockTransport so we don't dial real
        # network.  The spy above runs first, our transport-injecting
        # patch second.
        def handler(_r: httpx.Request) -> httpx.Response:
            return httpx.Response(200)

        async def _stub_request(
            self: httpx.AsyncClient,
            method: str,
            url: str,
            **kwargs: object,
        ) -> httpx.Response:
            return handler(
                httpx.Request(method, url),
            )

        monkeypatch.setattr(httpx.AsyncClient, "request", _stub_request)

        # Track aclose calls to verify the helper closed its own client.
        closed: list[httpx.AsyncClient] = []
        original_aclose = httpx.AsyncClient.aclose

        async def _spy_aclose(self: httpx.AsyncClient) -> None:
            closed.append(self)
            await original_aclose(self)

        monkeypatch.setattr(httpx.AsyncClient, "aclose", _spy_aclose)

        await register_preview_route(
            task_id="t1", vm_host="1.2.3.4", port=3000,
            admin_url=_ADMIN_URL, preview_domain=_DOMAIN,
            # http_client omitted on purpose
        )
        # Register issues GET-then-PUT (see
        # TestRegisterPreviewRoute) so with ``http_client=None`` it
        # opens TWO short-lived clients — one per leg.  The invariant
        # is that every client the helper opens it also closes; pin
        # the last two opens against the closed set to catch a future
        # refactor that forgets to aclose() one of them.
        assert len(opened) >= 2  # noqa: PLR2004
        assert opened[-1] in closed
        assert opened[-2] in closed
