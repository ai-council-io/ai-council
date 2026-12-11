"""Read/write AI-chat conversation messages via the api-gateway.

AI Chat (migration 025) owns conversation context: the bridge replays the
stored transcript into each prompt instead of using a Claude ``--resume``
session. This client is how the bridge talks to the persistence layer — it
loads the transcript and writes each turn's rows through the api-gateway
REST surface, authenticated AS THE USER (the same Bearer token used for
project resolution). State-service stays the single persistence authority;
the bridge is a thin client (mirrors ``project_resolver.py``: one shared
keep-alive ``AsyncClient``).

Every call is best-effort from the caller's perspective: a persistence
outage degrades to "live chat works, this turn isn't saved" rather than
breaking the conversation — see ``main.py`` which catches and logs.
"""
from __future__ import annotations

import base64
import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)


class ConversationClient:
    """Loads + persists conversation messages via the api-gateway."""

    def __init__(self, api_gateway_url: str, timeout: float = 10.0) -> None:
        self._base = api_gateway_url.rstrip("/")
        self._timeout = timeout
        # Lazily constructed so the test suite (which monkeypatches httpx)
        # doesn't build a real client at import time.
        self._client: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout)
        return self._client

    @staticmethod
    def _headers(token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"} if token else {}

    async def list_messages(
        self, conversation_id: str, token: str,
    ) -> list[dict[str, Any]]:
        """Return the conversation transcript (chronological, oldest first)."""
        client = await self._get_client()
        url = f"{self._base}/api/v1/conversations/{conversation_id}/messages"
        resp = await client.get(
            url, headers=self._headers(token), params={"limit": 5000},
        )
        resp.raise_for_status()
        data = resp.json()
        messages = data.get("messages", [])
        return messages if isinstance(messages, list) else []

    async def append_message(
        self,
        conversation_id: str,
        token: str,
        *,
        role: str,
        kind: str,
        content: str = "",
        payload: dict[str, Any] | None = None,
        attachments: list[Any] | None = None,
        prompt_request_id: str = "",
        turn_seq: int = 0,
    ) -> None:
        """Persist one row (e.g. the user message before the model runs)."""
        client = await self._get_client()
        url = f"{self._base}/api/v1/conversations/{conversation_id}/messages"
        body = {
            "role": role,
            "kind": kind,
            "content": content,
            "payload": payload,
            "attachments": attachments,
            "prompt_request_id": prompt_request_id,
            "turn_seq": turn_seq,
        }
        resp = await client.post(url, headers=self._headers(token), json=body)
        resp.raise_for_status()

    async def append_messages_batch(
        self,
        conversation_id: str,
        token: str,
        messages: list[dict[str, Any]],
    ) -> None:
        """Persist a turn's worth of rows in one round-trip."""
        if not messages:
            return
        client = await self._get_client()
        url = f"{self._base}/api/v1/conversations/{conversation_id}/messages/batch"
        resp = await client.post(
            url, headers=self._headers(token), json={"messages": messages},
        )
        resp.raise_for_status()

    async def upload_artifact(
        self,
        conversation_id: str,
        token: str,
        *,
        filename: str,
        mime_type: str,
        content: bytes,
        message_seq: int = 0,
    ) -> str | None:
        """Store one agent-generated artifact; return its id.

        Authenticated AS THE USER (the bridge mints a fresh token per call, as
        for message persistence). The bytes travel base64-encoded in JSON — the
        gateway caps the decoded size. Returns the new artifact id, or ``None``
        when the response carries none. Raises ``httpx.HTTPStatusError`` on a
        non-2xx so the caller can treat upload as best-effort.
        """
        client = await self._get_client()
        url = f"{self._base}/api/v1/conversations/{conversation_id}/artifacts"
        body = {
            "filename": filename,
            "mime_type": mime_type,
            "content_b64": base64.b64encode(content).decode("ascii"),
            "message_seq": message_seq,
        }
        resp = await client.post(url, headers=self._headers(token), json=body)
        resp.raise_for_status()
        data = resp.json()
        artifact_id = data.get("id")
        return artifact_id if isinstance(artifact_id, str) and artifact_id else None

    async def aclose(self) -> None:
        """Close the shared client; called on bridge shutdown."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None
