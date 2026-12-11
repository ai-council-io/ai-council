"""One's own context-delivery limits: read by anyone signed in, changed with Profile · Edit (ADR-149).

The hooks read these limits with the person's own token on every session, so the READ must never
be refused: a refusal would read as "no limits" by design, and a person who set a limit would
silently not get it. The WRITE answers to `settings:profile:edit`, the grant that already governs
the other switches on the Profile page (draft mode, API keys — ADR-120).

The stored value is one key, ``context_delivery``, in the user's settings. state-service merges
settings at the top level, so writing it leaves every other preference alone.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_shared.authz_resolution import Grant
from api_gateway.routes.profile import router
from api_gateway.schemas.users import ContextDeliveryLimits
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.authz_stubs import stub_permissions

PATH = "/api/v1/profile/context-delivery"
NO_LIMITS = dict.fromkeys(ContextDeliveryLimits.model_fields)


def _app(settings: dict[str, Any] | str) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    stored = settings if isinstance(settings, str) else json.dumps(settings)
    pool.state = MagicMock()
    pool.state.get_user = AsyncMock(
        return_value=SimpleNamespace(user=SimpleNamespace(id="user-1", role="user",
                                                          settings_json=stored)),
    )
    pool.state.update_user = AsyncMock(return_value=SimpleNamespace(user=SimpleNamespace()))
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "user-1"
        request.state.user_email = "u@example.com"
        request.state.user_role = "user"
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(router)
    return app, pool


def _profile(action: str) -> Grant:
    return Grant(resource_type="settings", scope_id="", feature="profile", action=action, effect=1)


async def _call(app: FastAPI, method: str, body: object = None) -> Any:  # noqa: ANN401
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, PATH, json=body)


@pytest.mark.asyncio
class TestReadingOnesOwn:
    async def test_nothing_set_reads_as_no_limits(self, monkeypatch: pytest.MonkeyPatch) -> None:
        stub_permissions(monkeypatch, grants=())
        app, pool = _app({"draft_mode": True})
        r = await _call(app, "GET")
        assert r.status_code == 200
        assert r.json() == NO_LIMITS
        assert pool.state.get_user.await_args.args[0].id == "user-1"

    async def test_what_was_set_is_what_is_read(self, monkeypatch: pytest.MonkeyPatch) -> None:
        stub_permissions(monkeypatch, grants=())
        limits = {**NO_LIMITS, "rules_per_prompt": 1500, "file_knowledge": 0}
        app, _ = _app({"context_delivery": limits})
        assert (await _call(app, "GET")).json() == limits

    async def test_a_stored_value_this_version_cannot_read_is_no_limits_and_logged(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Only a hand-edited row can hold this; answering 500 would switch the person's hooks
        to "no limits" anyway (that is what an unanswered read means to them), so the gateway
        says the same thing on purpose — and logs why."""
        stub_permissions(monkeypatch, grants=())
        app, _ = _app({"context_delivery": {"rules_per_prompt": "lots"}})
        with caplog.at_level(logging.WARNING):
            r = await _call(app, "GET")
        assert r.status_code == 200
        assert r.json() == NO_LIMITS
        assert any("context_delivery" in rec.getMessage() for rec in caplog.records)


@pytest.mark.asyncio
class TestChangingOnesOwn:
    async def test_profile_edit_writes_the_one_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        stub_permissions(monkeypatch, grants=(_profile("edit"),))
        app, pool = _app({})
        body = {**NO_LIMITS, "rules_per_prompt": 2000, "session_total": 0}
        r = await _call(app, "PUT", body)
        assert r.status_code == 200
        assert r.json() == body
        sent = pool.state.update_user.await_args.args[0]
        assert sent.id == "user-1"
        assert json.loads(sent.settings_json) == {"context_delivery": body}

    @pytest.mark.parametrize("grants", [(), (_profile("view"),)], ids=["none", "view only"])
    async def test_without_profile_edit_nothing_is_written(
        self, monkeypatch: pytest.MonkeyPatch, grants: tuple[Grant, ...],
    ) -> None:
        stub_permissions(monkeypatch, grants=grants)
        app, pool = _app({})
        r = await _call(app, "PUT", {**NO_LIMITS, "rules_per_prompt": 2000})
        assert r.status_code == 403
        assert "context-delivery" in r.json()["detail"]
        pool.state.update_user.assert_not_awaited()

    @pytest.mark.parametrize(
        "bad",
        [
            {"rules_per_prompt": -1},
            {"rules_per_prompt": 100},
            {"rules_per_prompt": "2000"},
            {"rules_per_prompt": True},
            {"rules_per_prompt": 1500.5},
            {"rules_per_prompt": 10**9},
            {"per_prompt": 2000},
        ],
        ids=["negative", "below the floor", "a string", "a bool", "a fraction", "absurd",
             "an unknown key"],
    )
    async def test_a_value_no_hook_could_honour_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, bad: dict[str, object],
    ) -> None:
        stub_permissions(monkeypatch, grants=(_profile("edit"),))
        app, pool = _app({})
        r = await _call(app, "PUT", {**NO_LIMITS, **bad})
        assert r.status_code == 422
        pool.state.update_user.assert_not_awaited()

    async def test_zero_and_the_floor_are_both_accepted(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        stub_permissions(monkeypatch, grants=(_profile("edit"),))
        app, _ = _app({})
        body = {**NO_LIMITS, "rules_per_prompt": 0, "file_knowledge": 500}
        assert (await _call(app, "PUT", body)).status_code == 200


@pytest.mark.asyncio
class TestTheRedeliveryWindowIsMinutes:
    """``knowledge_redelivery_minutes`` is a window in MINUTES (ADR-157), not a cap in characters.

    The 500-character floor of the other keys does not apply to it, ``0`` means "never withhold,
    send in full every time" and ``null`` means the installation's window.
    """

    @pytest.mark.parametrize("window", [None, 0, 1, 60, 1440])
    async def test_a_window_is_stored_as_sent(
        self, monkeypatch: pytest.MonkeyPatch, window: int | None,
    ) -> None:
        stub_permissions(monkeypatch, grants=(_profile("edit"),))
        app, pool = _app({})
        r = await _call(app, "PUT", {**NO_LIMITS, "knowledge_redelivery_minutes": window})
        assert r.status_code == 200, r.text
        assert r.json()["knowledge_redelivery_minutes"] == window
        sent = json.loads(pool.state.update_user.await_args.args[0].settings_json)
        assert sent["context_delivery"]["knowledge_redelivery_minutes"] == window

    @pytest.mark.parametrize(
        "bad", [-1, 1441, "60", True, 1.5],
        ids=["negative", "over a day", "a string", "a bool", "a fraction"],
    )
    async def test_a_window_no_reader_could_use_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, bad: object,
    ) -> None:
        stub_permissions(monkeypatch, grants=(_profile("edit"),))
        app, pool = _app({})
        r = await _call(app, "PUT", {**NO_LIMITS, "knowledge_redelivery_minutes": bad})
        assert r.status_code == 422
        pool.state.update_user.assert_not_awaited()

    async def test_a_stored_window_is_what_the_hooks_read(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        stub_permissions(monkeypatch, grants=())
        app, _ = _app({"context_delivery": {"knowledge_redelivery_minutes": 90}})
        assert (await _call(app, "GET")).json()["knowledge_redelivery_minutes"] == 90
