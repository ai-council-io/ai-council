"""A project's settings, read for the AI chat's model choice.

The bridge is a host process and does not hold a database; project settings live in
state-service, reachable only through api-gateway. The caller's own token travels
with the read, so the gateway — not this module — decides whether they may see the
project.

**What this does not do.** It does not cache: a choice saved a second ago must apply
to the very next turn (ADR-165's rule for the reviewer, the same reason here). It
does not interpret the blob; ``chat_models`` does, and it is the one reader.
"""

from __future__ import annotations

from collections.abc import Mapping

import httpx

#: The read a turn waits on. The gateway answers from state-service, so this is the
#: same short budget the bridge's other project reads use (the resolver, the
#: permissions client) — a turn must not hang on a settings read.
_READ_TIMEOUT_SECONDS = 5.0


class ChatSettingsUnreadableError(RuntimeError):
    """The project's settings could not be read.

    Carries the status the gateway gave (0 when it could not be reached) and the
    sentence a person should see: the bridge's refusals name the cause, never a
    generic "unavailable" (the project's rule for user-visible failure records).
    """

    def __init__(self, message: str, *, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class ChatSettingsClient:
    """`ChatSettingsClient` over api-gateway's project read."""

    def __init__(self, api_gateway_url: str) -> None:
        self._api_gateway_url = api_gateway_url.rstrip("/")
        # Lazily constructed so importing this module never opens a socket (mirrors
        # the bridge's other clients and keeps the test suite offline).
        self._client: httpx.AsyncClient | None = None

    async def read(self, project_id: str, user_token: str) -> Mapping[str, object]:
        """The project's settings blob, or `ChatSettingsUnreadableError` naming the cause."""
        client = await self._get_client()
        url = f"{self._api_gateway_url}/api/v1/projects/{project_id}"
        try:
            response = await client.get(
                url, headers={"Authorization": f"Bearer {user_token}"},
            )
        except httpx.HTTPError as exc:
            msg = (
                f"could not read this project's chat settings: the Council gateway "
                f"could not be reached ({type(exc).__name__}: {exc})"
            )
            raise ChatSettingsUnreadableError(msg) from exc
        if response.status_code != httpx.codes.OK:
            detail = _detail(response)
            msg = (
                f"could not read this project's chat settings: the Council gateway "
                f"answered {response.status_code}"
                + (f" — {detail}" if detail else "")
            )
            raise ChatSettingsUnreadableError(msg, status=response.status_code)
        body = response.json()
        if not isinstance(body, Mapping):
            msg = "could not read this project's chat settings: the gateway answer is not an object"
            raise ChatSettingsUnreadableError(msg, status=response.status_code)
        settings = body.get("settings")
        return settings if isinstance(settings, Mapping) else {}

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=_READ_TIMEOUT_SECONDS)
        return self._client

    async def aclose(self) -> None:
        """Close the shared client; called on bridge shutdown."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None


def _detail(response: httpx.Response) -> str:
    """The gateway's own sentence for a refusal, when it sent one."""
    try:
        body = response.json()
    except ValueError:
        return ""
    if isinstance(body, Mapping):
        detail = body.get("detail")
        if isinstance(detail, str):
            return detail
    return ""


__all__ = ["ChatSettingsClient", "ChatSettingsUnreadableError"]
