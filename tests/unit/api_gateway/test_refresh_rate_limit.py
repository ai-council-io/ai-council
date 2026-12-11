"""`/auth/refresh` must survive a client that has stopped being polite.

2026-08-10: a single browser tab holding an access token with no refresh cookie
sent **29 881** `POST /api/v1/auth/refresh` in three minutes — ~166 req/s, every
one a 401 — for hours. api-gateway sat at ~48 % CPU until the tab was closed.

The client bug is fixed separately (`use-token-refresh.ts` had no backoff). This
is the half that does not depend on every client being correct, and it is
ADR-028's own backlog item: "ADR-031: rate-limiting on /auth/refresh via slowapi".

Two things had to be true and neither was:

1. **The limiter had to actually run.** `middleware/rate_limit.py` builds a
   `Limiter` with `default_limits=["60/minute"]`, `main.py` attaches it to
   `app.state` and registers the `RateLimitExceeded` handler — and nothing was
   ever decorated, nor was `SlowAPIMiddleware` added. `default_limits` apply to
   decorated routes, so the exception handler could never fire. Rate limiting was
   decorative, which is why 166 req/s sailed through.

2. **The key had to be the SESSION, not the IP.** The gateway sits behind the UI
   nginx, so `get_remote_address` returns the nginx container's address for EVERY
   user — one shared bucket. A per-IP limit would have punished every user for one
   spinning tab. Keyed on the refresh cookie, the offender throttles alone.
"""
from __future__ import annotations

import pytest
from api_gateway.middleware.rate_limit import limiter, refresh_rate_limit_key
from fastapi import FastAPI
from fastapi.testclient import TestClient
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded


def _refresh(client: TestClient, session: str) -> int:
    """POST /auth/refresh carrying ``session`` as its refresh cookie, and return the status.

    Sent as a ``Cookie`` header, so EVERY attempt carries exactly this session — the storm's
    own shape. A cookie set on the client would follow whatever the previous answer's
    ``Set-Cookie`` did to it, and a per-request ``cookies=`` is deprecated (pyproject.toml
    makes that warning an error).
    """
    return client.post(
        "/api/v1/auth/refresh", headers={"Cookie": f"refresh_token={session}"},
    ).status_code


class TestTheKeyIsolatesOneSession:
    def test_the_cookie_decides_the_bucket(self) -> None:
        """Behind nginx the source address is identical for everyone, so it cannot
        be the bucket. The refresh cookie is per-session by construction."""

        class _Req:
            def __init__(self, cookie: str | None) -> None:
                self.cookies = {"refresh_token": cookie} if cookie else {}
                self.client = type("C", (), {"host": "172.30.1.31"})()
                self.headers: dict[str, str] = {}

        a = refresh_rate_limit_key(_Req("session-a"))  # type: ignore[arg-type]
        b = refresh_rate_limit_key(_Req("session-b"))  # type: ignore[arg-type]

        assert a != b, "two sessions share a bucket — one tab would throttle all"

    def test_the_raw_token_never_becomes_the_key(self) -> None:
        """The key lands in the limiter's storage and in error paths; a refresh
        token is a credential and must not be either."""

        class _Req:
            cookies = {"refresh_token": "super-secret-token"}
            client = type("C", (), {"host": "172.30.1.31"})()
            headers: dict[str, str] = {}

        key = refresh_rate_limit_key(_Req())  # type: ignore[arg-type]

        assert "super-secret-token" not in key

    def test_a_cookieless_caller_falls_back_to_its_address(self) -> None:
        """The storm had NO cookie — that is precisely the case to bound. Without
        a fallback those requests would share one empty-string bucket, which is
        either useless or a way to lock out every cookieless caller at once."""

        class _Req:
            cookies: dict[str, str] = {}
            client = type("C", (), {"host": "203.0.113.7"})()
            headers: dict[str, str] = {}

        assert "203.0.113.7" in refresh_rate_limit_key(_Req())  # type: ignore[arg-type]


class TestTheLimitActuallyFires:
    """The bar this whole file exists for: an unbounded caller gets 429."""

    @staticmethod
    def _app() -> FastAPI:
        from api_gateway.routes.auth import router

        app = FastAPI()
        app.state.limiter = limiter
        app.add_exception_handler(
            RateLimitExceeded, _rate_limit_exceeded_handler,  # type: ignore[arg-type]
        )
        app.include_router(router)
        return app

    @pytest.fixture(autouse=True)
    def _reset_limiter(self, monkeypatch: pytest.MonkeyPatch) -> None:
        limiter.reset()

        # A dead session is the storm's own condition, and it is what the route
        # reaches Redis to discover. Stubbed so these tests exercise the LIMITER
        # rather than the token store — the rotation itself has its own race
        # tests (tests/integration/test_token_store_race.py).
        async def _dead(_raw: str) -> None:
            return None

        monkeypatch.setattr(
            "api_gateway.routes.auth.rotate_refresh_token", _dead,
        )

    def test_a_hammering_session_starts_getting_429(self) -> None:
        client = TestClient(self._app())

        statuses = [_refresh(client, "a-dead-session") for _ in range(60)]

        assert 429 in statuses, (
            "no request was throttled — the limiter is decorative again"
        )

    def test_the_first_attempts_are_not_throttled(self) -> None:
        """A legitimate client refreshes rarely; the bound must not turn a normal
        rotation into a failure."""
        client = TestClient(self._app())

        first = _refresh(client, "fresh-session")

        assert first != 429

    def test_one_bad_session_does_not_throttle_another(self) -> None:
        """The nginx-shared-IP trap: had the key stayed per-IP, this second
        session would inherit the first one's exhausted bucket."""
        client = TestClient(self._app())
        for _ in range(60):
            _refresh(client, "noisy")

        victim = _refresh(client, "quiet")

        assert victim != 429
