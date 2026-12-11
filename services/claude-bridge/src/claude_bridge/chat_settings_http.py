"""The AI chat's settings over plain HTTP, on the bridge's own WebSocket port.

Why a second door on the same port, and why only GET: the settings page needs the
list of models this HOST names, and the host bridge is the only process that can read
it. ``websockets.serve`` hands every HTTP request it receives to ``process_request``;
a WebSocket upgrade returns ``None`` and the handshake proceeds untouched, while a
plain request is answered here. ``websockets``' request parser accepts **GET only and
no body** (``websockets.http11.Request.parse``), so this door reads; the choice is
written through api-gateway's generic ``PATCH /projects/{id}/settings``.

**What this does not do — read before relying on it.**

* It does not decide who may see a project: the caller's own token travels to
  api-gateway, which answers that question.
* It does not validate the stored choice on WRITE. A value written around the UI is
  refused when the chat opens and before every turn (``chat_model_unusable``), not
  here.
* It does not cache the model list; every request re-reads the CLI's settings file.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from http import HTTPStatus

from ai_council_shared.claude_cli_calls import exposition
from websockets.datastructures import Headers
from websockets.http11 import Request, Response

from claude_bridge.auth import AuthInfo, validate_jwt
from claude_bridge.chat_models import (
    SETTINGS_SECTION,
    ChatModelOffer,
    UnusableChatModelError,
    read_chat_settings,
)
from claude_bridge.chat_settings_client import ChatSettingsClient, ChatSettingsUnreadableError

#: The settings path. It sits under the gateway's ``/api/v1`` namespace so the UI keeps
#: one API client; nginx routes this prefix to the bridge instead.
SETTINGS_PATH_PREFIX = "/api/v1/chat/settings/"

#: Where the stack's Prometheus reads how this bridge's chat turns ended (RN-1.0,
#: ``ai_council_shared.claude_cli_calls``). Not under ``/api/v1``: nginx does not route it,
#: Prometheus reaches the host port directly as ``host.docker.internal:9100``.
METRICS_PATH = "/metrics"


#: The line ``websockets`` writes for every answer that is not a WebSocket upgrade.
_REJECTED = "connection rejected (%d %s)"


class _AnsweredIsNotRejected(logging.Filter):
    """Drops ``websockets``' "connection rejected" line for an answer this door gave as success.

    What it cannot do: it matches the library's own message template, so if ``websockets``
    rewords that line, the 200s come back to the log (nothing else changes). The scrape test
    drives the real library and goes red when that happens.

    The library names every non-upgrade response a rejected connection, the 200 included. With
    Prometheus reading ``/metrics`` every 15 s the bridge's log said "connection rejected
    (200 OK)" four times a minute, and its owner read that as a failure (2026-10-30). A refusal
    (4xx, 5xx) keeps its line: there the library's word is true.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if record.msg != _REJECTED or not isinstance(record.args, tuple) or not record.args:
            return True
        status = record.args[0]
        return not (isinstance(status, int) and HTTPStatus.OK <= status < HTTPStatus.MULTIPLE_CHOICES)


def server_logger() -> logging.Logger:
    """The logger ``websockets.serve`` takes beside this door: its own, minus answered requests."""
    logger = logging.getLogger("websockets.server")
    if not any(isinstance(f, _AnsweredIsNotRejected) for f in logger.filters):
        logger.addFilter(_AnsweredIsNotRejected())
    return logger


class ChatSettingsHttp:
    """``process_request`` for the AI chat's settings."""

    def __init__(
        self,
        *,
        api_gateway_url: str,
        jwt_secret: str,
        client: ChatSettingsClient | None = None,
        offer_reader: Callable[[], ChatModelOffer] | None = None,
    ) -> None:
        self._jwt_secret = jwt_secret
        self._client = client or ChatSettingsClient(api_gateway_url)
        # A seam for tests: what the host names. Defaults to the real reader, imported
        # lazily so a test can replace it without touching the machine's settings.
        self._offer_reader = offer_reader or _host_offer

    async def __call__(
        self, connection: object, request: Request,
    ) -> Response | None:
        """Answer HTTP requests; leave the WebSocket handshake alone."""
        if _is_websocket_upgrade(request):
            return None
        path, _, _query = request.path.partition("?")
        if path == METRICS_PATH:
            return _metrics()
        if not path.startswith(SETTINGS_PATH_PREFIX):
            return _json(HTTPStatus.NOT_FOUND, {"detail": f"no such path: {path}"})
        project_id = path[len(SETTINGS_PATH_PREFIX):].strip("/")
        if not project_id or "/" in project_id:
            return _json(
                HTTPStatus.NOT_FOUND,
                {"detail": "the chat settings path names no single project"},
            )
        token = _bearer_token(request)
        if not token:
            return _json(
                HTTPStatus.UNAUTHORIZED, {"detail": "a bearer token is required"},
            )
        try:
            auth = validate_jwt(token, self._jwt_secret)
        except ValueError as exc:
            return _json(HTTPStatus.UNAUTHORIZED, {"detail": str(exc)})
        return await self._answer(project_id, token, auth)

    async def _answer(
        self, project_id: str, token: str, auth: AuthInfo,
    ) -> Response:
        del auth  # the gateway decides visibility from the token itself
        try:
            offer = _as_offer(self._offer_reader())
        except Exception as exc:  # noqa: BLE001 — a broken host list is a refusal, named
            return _json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"detail": f"this host's model list cannot be read: {exc}"},
            )
        try:
            blob = await self._client.read(project_id, token)
        except ChatSettingsUnreadableError as exc:
            return _json(_status_for(exc), {"detail": str(exc)})
        return _json(HTTPStatus.OK, _payload(blob, offer))

    async def aclose(self) -> None:
        await self._client.aclose()


def _payload(blob: Mapping[str, object], offer: ChatModelOffer) -> dict[str, object]:
    """What the settings page draws: the stored choice (or the default), the offer."""
    chosen = blob.get(SETTINGS_SECTION) is not None
    try:
        settings = read_chat_settings(blob, offer)
        model, unusable_reason = settings.model, ""
    except UnusableChatModelError as exc:
        # The page must show the value that IS stored, with the reason it cannot run —
        # drawing the default here would hide a project whose chats are refused.
        section = blob.get(SETTINGS_SECTION)
        stored = section.get("model", "") if isinstance(section, Mapping) else ""
        model, unusable_reason = str(stored), str(exc)
    return {
        "model": model,
        "chosen": chosen,
        "models": [
            {
                "id": option.id,
                "label": option.label,
                "is_default": option.id == offer.default,
            }
            for option in offer.models
        ],
        "unusable_reason": unusable_reason,
        "source": offer.source,
    }


def _host_offer() -> ChatModelOffer:
    """What this host's CLI names, or the built-in list naming why it was used."""
    from ai_council_shared.host_claude import read_host_claude_settings

    return ChatModelOffer.from_host(read_host_claude_settings())


def _as_offer(candidate: object) -> ChatModelOffer:
    if not isinstance(candidate, ChatModelOffer):
        msg = f"the host model reader answered {type(candidate).__name__}, not an offer"
        raise TypeError(msg)
    return candidate


def _is_websocket_upgrade(request: Request) -> bool:
    return request.headers.get("Upgrade", "").lower() == "websocket"


def _bearer_token(request: Request) -> str:
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer":
        return ""
    return token.strip()


def _status_for(exc: ChatSettingsUnreadableError) -> HTTPStatus:
    """The gateway's own classification, unless it could not answer at all."""
    if exc.status in (
        HTTPStatus.UNAUTHORIZED,
        HTTPStatus.FORBIDDEN,
        HTTPStatus.NOT_FOUND,
        HTTPStatus.SERVICE_UNAVAILABLE,
    ):
        return HTTPStatus(exc.status)
    return HTTPStatus.BAD_GATEWAY


def _metrics() -> Response:
    body, content_type = exposition()
    return Response(
        status_code=int(HTTPStatus.OK),
        reason_phrase=HTTPStatus.OK.phrase,
        headers=Headers({"Content-Type": content_type, "Cache-Control": "no-store"}),
        body=body,
    )


def _json(status: HTTPStatus, payload: Mapping[str, object]) -> Response:
    body = json.dumps(payload).encode("utf-8")
    return Response(
        status_code=int(status),
        reason_phrase=status.phrase,
        headers=Headers(
            {
                "Content-Type": "application/json; charset=utf-8",
                "Cache-Control": "no-store",
            },
        ),
        body=body,
    )


__all__ = ["METRICS_PATH", "SETTINGS_PATH_PREFIX", "ChatSettingsHttp"]
