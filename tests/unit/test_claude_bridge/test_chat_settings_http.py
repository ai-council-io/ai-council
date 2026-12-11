"""The AI chat's settings door: GET on the bridge's own port, and the WS beside it.

The door exists because the model LIST is what this host's `claude` configuration
names — only the host bridge can read it. `websockets` hands every HTTP request to
``process_request``; a WebSocket upgrade must pass through untouched.

Why GET only: ``websockets.http11.Request.parse`` refuses any method but GET (and any
body), so a PUT would be rejected before this handler ran. The choice is written
through api-gateway's ordinary ``PATCH /projects/{id}/settings``.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from ai_council_shared.auth import mint_session_token
from claude_bridge.chat_models import ChatModelOffer
from claude_bridge.chat_settings_client import ChatSettingsUnreadableError
from claude_bridge.chat_settings_http import SETTINGS_PATH_PREFIX, ChatSettingsHttp
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

_SECRET = "test-secret-at-least-32-bytes-long-xxxxx"
_OFFER = ChatModelOffer.from_ids(
    ["model-a", "model-b"], source="/etc/claude/settings.json",
)


class _Client:
    """The gateway read, answering a fixed blob or a named refusal."""

    def __init__(
        self,
        blob: dict[str, object] | None = None,
        *,
        refusal: ChatSettingsUnreadableError | None = None,
    ) -> None:
        self._blob = blob if blob is not None else {}
        self._refusal = refusal
        self.calls: list[tuple[str, str]] = []

    async def read(self, project_id: str, user_token: str) -> dict[str, object]:
        self.calls.append((project_id, user_token))
        if self._refusal is not None:
            raise self._refusal
        return dict(self._blob)

    async def aclose(self) -> None:
        return None


def _token() -> str:
    """A session token minted NOW, at the request that sends it.

    Not a module constant: a token minted at import expires while the module waits for its
    turn. The full suite collects every module first and runs for half an hour, so a
    ten-minute token reached these tests already expired and every one of them read 401.
    """
    return mint_session_token("u1", _SECRET, ttl_seconds=600, role="user", company_id="c1")


async def _get(
    settings: ChatSettingsHttp, path: str, *, token: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """GET *path* from a real server. ``token=None`` sends a fresh token; ``""`` sends none."""
    if token is None:
        token = _token()
    async with serve(
        _accept, "127.0.0.1", 0, process_request=settings,
    ) as server:
        port = server.sockets[0].getsockname()[1]
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        async with httpx.AsyncClient() as client:
            response = await client.get(f"http://127.0.0.1:{port}{path}", headers=headers)
        return response.status_code, response.json()


async def _accept(ws: Any) -> None:  # noqa: ANN401 — a WebSocket connection
    await ws.close()


def _settings(
    client: _Client, *, offer_reader: Any = None,
) -> ChatSettingsHttp:
    return ChatSettingsHttp(
        api_gateway_url="http://gateway",
        jwt_secret=_SECRET,
        client=client,  # type: ignore[arg-type] — the read seam
        offer_reader=offer_reader or (lambda: _OFFER),
    )


class TestTheRead:
    @pytest.mark.asyncio
    async def test_the_page_gets_the_offer_and_the_stored_choice(self) -> None:
        status, body = await _get(
            _settings(_Client({"chat": {"model": "model-b"}})),
            f"{SETTINGS_PATH_PREFIX}p1",
        )
        assert status == 200
        assert body["model"] == "model-b"
        assert body["chosen"] is True
        assert [m["id"] for m in body["models"]] == ["model-a", "model-b"]
        assert [m["is_default"] for m in body["models"]] == [True, False]
        assert body["unusable_reason"] == ""
        assert body["source"] == "/etc/claude/settings.json"

    @pytest.mark.asyncio
    async def test_a_project_that_chose_nothing_is_shown_the_default(self) -> None:
        status, body = await _get(_settings(_Client({})), f"{SETTINGS_PATH_PREFIX}p1")
        assert status == 200
        assert body["model"] == "model-a"
        assert body["chosen"] is False

    @pytest.mark.asyncio
    async def test_a_stale_choice_is_shown_as_stored_with_its_reason(self) -> None:
        status, body = await _get(
            _settings(_Client({"chat": {"model": "sonnet"}})),
            f"{SETTINGS_PATH_PREFIX}p1",
        )
        assert status == 200
        # The page must draw the value that IS stored — drawing the default would
        # hide a project whose chat is refused.
        assert body["model"] == "sonnet"
        assert body["chosen"] is True
        assert "not offered" in body["unusable_reason"]

    @pytest.mark.asyncio
    async def test_the_read_carries_the_callers_token_and_project(self) -> None:
        client = _Client({})
        token = _token()
        await _get(_settings(client), f"{SETTINGS_PATH_PREFIX}p1", token=token)
        assert client.calls == [("p1", token)]


class TestRefusals:
    @pytest.mark.asyncio
    async def test_no_token_is_401(self) -> None:
        status, body = await _get(
            _settings(_Client({})), f"{SETTINGS_PATH_PREFIX}p1", token="",
        )
        assert status == 401
        assert "bearer" in body["detail"]

    @pytest.mark.asyncio
    async def test_a_bad_token_is_401(self) -> None:
        status, _body = await _get(
            _settings(_Client({})), f"{SETTINGS_PATH_PREFIX}p1", token="not-a-jwt",
        )
        assert status == 401

    @pytest.mark.asyncio
    async def test_an_unknown_path_is_404(self) -> None:
        status, _body = await _get(_settings(_Client({})), "/api/v1/chat/other")
        assert status == 404

    @pytest.mark.asyncio
    async def test_a_path_without_a_project_is_404(self) -> None:
        status, _body = await _get(_settings(_Client({})), SETTINGS_PATH_PREFIX)
        assert status == 404

    @pytest.mark.asyncio
    async def test_a_model_list_that_cannot_be_built_is_503(self) -> None:
        def _broken() -> ChatModelOffer:
            raise ValueError("the file names the same model twice")

        status, body = await _get(
            _settings(_Client({}), offer_reader=_broken), f"{SETTINGS_PATH_PREFIX}p1",
        )
        assert status == 503
        assert "twice" in body["detail"]

    @pytest.mark.asyncio
    async def test_the_gateways_refusal_keeps_its_status_and_sentence(self) -> None:
        status, body = await _get(
            _settings(_Client(refusal=ChatSettingsUnreadableError(
                "this project is not yours", status=403,
            ))),
            f"{SETTINGS_PATH_PREFIX}p1",
        )
        assert status == 403
        assert body["detail"] == "this project is not yours"

    @pytest.mark.asyncio
    async def test_a_gateway_that_cannot_be_reached_is_502(self) -> None:
        status, body = await _get(
            _settings(_Client(refusal=ChatSettingsUnreadableError(
                "the Council gateway could not be reached", status=0,
            ))),
            f"{SETTINGS_PATH_PREFIX}p1",
        )
        assert status == 502
        assert "could not be reached" in body["detail"]

    @pytest.mark.asyncio
    async def test_json_is_the_answer_and_is_not_cached(self) -> None:
        async with serve(_accept, "127.0.0.1", 0, process_request=_settings(_Client({}))) as server:
            port = server.sockets[0].getsockname()[1]
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"http://127.0.0.1:{port}{SETTINGS_PATH_PREFIX}p1",
                    headers={"Authorization": f"Bearer {_token()}"},
                )
            assert response.headers["content-type"].startswith("application/json")
            assert response.headers["cache-control"] == "no-store"
            assert json.loads(response.text)["model"] == "model-a"


class TestTheWebSocketIsUntouched:
    @pytest.mark.asyncio
    async def test_a_chat_handshake_still_completes_on_the_same_port(self) -> None:
        async with serve(_accept, "127.0.0.1", 0, process_request=_settings(_Client({}))) as server:
            port = server.sockets[0].getsockname()[1]
            async with connect(f"ws://127.0.0.1:{port}/ws/claude"):
                # The settings handler must return None for an upgrade, letting the
                # chat's own handshake go through. Entering the context IS the
                # assertion: a Response returned here would refuse the handshake.
                pass
