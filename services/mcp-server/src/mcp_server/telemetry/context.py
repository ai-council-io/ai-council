"""Telemetry context provider for mcp-server.

Responsibilities:

- Resolve the caller's ``(user_id, user_name, company_id)`` **per request** from
  the forwarded ``Authorization`` header, by asking the gateway ``/auth/whoami``
  (the single source of truth — works for both ``aic_`` keys and ``vm_agent``
  JWTs). Cached by token hash to avoid a round-trip on every event. No bearer →
  anonymous (NULL user_id).
- Derive a ``session_id`` for each call from the ``X-AI-Council-Session-ID``
  header the spawner sets (see ``ai_council_shared.mcp_config``), falling back to
  the transport's ``mcp-session-id`` for a client on a protocol revision that
  still has one. No header, no session: the call is recorded UNATTRIBUTED rather
  than assigned an invented identity.
- Snapshot a :class:`TelemetryContext` for each instrumented call so the
  middleware can enrich events with user / session / feature flag data.
"""
from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import dataclass

from ai_council_shared.mcp_config import (
    RUN_KIND_HEADER,
    SESSION_ID_HEADER,
    SESSION_SOURCE_ABSENT,
    SESSION_SOURCE_HEADER,
)
from ai_council_shared.telemetry.mcp_middleware import TelemetryContext

logger = logging.getLogger(__name__)

# Identity is resolved from a (live) gateway call; cache it per token so a busy
# session does not hit /whoami on every event. Positive entries live 5 min;
# unknown/invalid bearers get a short negative TTL so a fixed token recovers
# quickly without hammering the gateway.
_IDENTITY_POSITIVE_TTL_SECONDS = 300.0
_IDENTITY_NEGATIVE_TTL_SECONDS = 30.0

_Identity = tuple["str | None", "str | None", "str | None"]


@dataclass
class _IdentityCacheEntry:
    identity: _Identity
    expiry: float


def _extract_headers(context: object) -> object | None:
    """Try to get a headers-like mapping from a request-like object."""
    for attr in ("headers", "request_headers"):
        headers = getattr(context, attr, None)
        if headers is not None:
            return headers
    return None


def _safe_header_get(headers: object, name: str) -> str | None:
    """Safely read a header value, returning None on any failure."""
    try:
        val = headers.get(name)  # type: ignore[attr-defined]
        return val if val else None
    except Exception:
        return None


def caller_marks(context: object | None) -> tuple[str, str]:
    """``(session_source, run_kind)`` of the request being served, as the caller declared them.

    Passed on as declared: whether a value belongs to its closed set is judged once, by the
    service that stores it (``ai_council_shared.mcp_config.recorded_mark`` in telemetry
    ingest). The one thing decided here is what only this side can see — that NO session-source
    header arrived, which is recorded as ``absent``. No request at all (a call outside the HTTP
    transport) answers ``("", "")``: nothing was declared, and nothing is invented.
    """
    headers = _extract_headers(context) if context is not None else None
    if headers is None:
        return "", ""
    source = (_safe_header_get(headers, SESSION_SOURCE_HEADER) or "").strip()
    kind = (_safe_header_get(headers, RUN_KIND_HEADER) or "").strip()
    return source or SESSION_SOURCE_ABSENT, kind


def caller_client() -> tuple[str, str]:
    """``(name, version)`` the MCP client of the request being served gave in ``clientInfo``.

    The SDK keeps it as the session's ``client_params``: from the ``initialize`` handshake on the
    session protocols, from the request envelope on 2026-07-28, where it is optional. A client
    that named itself nowhere, or a call outside a request, answers ``("", "")`` — never the
    server's own name, which every row carried until 2026-11-17
    (``knowledge/note/a209b92adb1b4e538b90c66135de8fa9``).
    """
    try:
        from mcp_server.incoming import incoming_context  # noqa: PLC0415

        session = getattr(incoming_context(), "session", None)
        info = getattr(getattr(session, "client_params", None), "client_info", None)
    except Exception:
        return "", ""
    if info is None:
        return "", ""
    return str(getattr(info, "name", "") or ""), str(getattr(info, "version", "") or "")


class TelemetryContextProvider:
    """Build per-call :class:`TelemetryContext` snapshots."""

    def __init__(
        self,
        *,
        user_id: str | None = None,
        user_name: str | None = None,
        company_id: str | None = None,
        feature_flags: dict[str, str] | None = None,
        mcp_profile: str | None = None,
    ) -> None:
        self._user_id = user_id
        self._user_name = user_name
        self._company_id = company_id
        self._feature_flags: dict[str, str] = dict(feature_flags or {})
        self._mcp_profile = mcp_profile
        # token_hash -> (identity, expiry). Keyed by a hash, never the raw token.
        self._identity_cache: dict[str, _IdentityCacheEntry] = {}

    # ------------------------------------------------------------------
    # User resolution
    # ------------------------------------------------------------------

    @property
    def user_id(self) -> str | None:
        return self._user_id

    @property
    def user_name(self) -> str | None:
        return self._user_name

    @property
    def company_id(self) -> str | None:
        """Fallback tenant (normally ``None``).

        Per-request identity (resolved from the forwarded bearer via
        :meth:`resolve_identity_cached`) supplies ``company_id`` on each event;
        this instance field is only the fallback when no identity is provided.
        """
        return self._company_id

    @staticmethod
    def _token_hash(token: str) -> str:
        """Stable cache key for a bearer — the raw token is never stored."""
        return hashlib.blake2b(token.encode("utf-8"), digest_size=16).hexdigest()

    async def resolve_identity_cached(self) -> _Identity:
        """Resolve the CURRENT request's caller to ``(user_id, user_name, company_id)``.

        Reads the forwarded bearer from the request context and asks the gateway
        ``/auth/whoami`` (single source of truth — works for ``aic_`` keys AND
        ``vm_agent`` JWTs). Cached by token hash so a busy session does not hit
        the gateway on every event. The raw token is never stored or logged —
        only its ``blake2b`` hash is used as a cache key. No bearer → anonymous.
        """
        from mcp_server.incoming import incoming_bearer  # noqa: PLC0415

        bearer = incoming_bearer()
        if not bearer:
            return None, None, None
        key = self._token_hash(bearer)
        now = time.monotonic()
        hit = self._identity_cache.get(key)
        if hit is not None and hit.expiry > now:
            return hit.identity
        identity = await self._resolve_identity_via_gateway()
        ttl = (
            _IDENTITY_POSITIVE_TTL_SECONDS
            if identity[0]
            else _IDENTITY_NEGATIVE_TTL_SECONDS
        )
        self._identity_cache[key] = _IdentityCacheEntry(identity=identity, expiry=now + ttl)
        return identity

    @staticmethod
    async def _resolve_identity_via_gateway() -> _Identity:
        """Call the gateway ``/auth/whoami`` with the forwarded caller credential.

        The gateway client forwards the current request's ``Authorization``
        header, so this resolves whoever made the MCP call. Any failure (no auth,
        gateway down, 401) degrades to anonymous — telemetry never breaks a tool.
        """
        try:
            from mcp_server.client import get_client  # noqa: PLC0415

            data = await get_client().whoami()
        except Exception:
            logger.debug(
                "whoami resolution failed; telemetry event will have NULL user_id",
                exc_info=True,
            )
            return None, None, None
        user_id = (data.get("user_id") or "").strip() or None
        # /whoami returns user_email; use it as the human-readable display name.
        user_name = (data.get("user_email") or "").strip() or None
        company_id = (data.get("company_id") or "").strip() or None
        return user_id, user_name, company_id

    # ------------------------------------------------------------------
    # Session id
    # ------------------------------------------------------------------

    def extract_session_id(self, context: object | None = None) -> str:
        """Resolve which session this call belongs to, or "" when nobody said.

        Resolution order:
        1. ``X-AI-Council-Session-ID`` — the spawner naming the run. This is the
           one that matters: every client of this server is configured by us
           (bridge per session, job worker per run, install-hooks per machine),
           so whoever spawns the client knows the session and puts it here.
        2. ``mcp-session-id`` — the MCP transport session, when the negotiated
           revision still has one. Protocol 2026-07-28 made every request
           self-contained and removed it, so this is a legacy-client path now,
           not something to rely on.

        Empty means UNATTRIBUTED, and that is a fact worth reporting rather than
        papering over. This used to fall back to a per-process hash, which is the
        worst granularity available: it glued every unidentified client on the
        machine into one "session", so the sessions list filled with rows nobody
        made, and `decide_link` — which dedupes candidates into a SET, so one id
        seen twice is one candidate — stopped being able to refuse an ambiguous
        link and would attribute one agent's files to another's knowledge. A
        fabricated identity is worse than none.
        """
        if context is not None:
            headers = _extract_headers(context)
            if headers is not None:
                custom = _safe_header_get(headers, SESSION_ID_HEADER)
                if custom:
                    return custom
                mcp_sid = _safe_header_get(headers, "mcp-session-id")
                if mcp_sid:
                    return mcp_sid
        return ""

    # ------------------------------------------------------------------
    # Context assembly
    # ------------------------------------------------------------------

    def get_context(
        self,
        session_id: str | None = None,
        *,
        identity: _Identity | None = None,
        project_id: str = "",
        session_source: str = "",
        run_kind: str = "",
    ) -> TelemetryContext:
        sid = session_id or self.extract_session_id()
        # Per-request identity (resolved from the forwarded bearer) wins; the
        # instance fields are the fallback (always None in normal operation).
        user_id, user_name, company_id = identity or (self._user_id, self._user_name, self._company_id)
        active_modes, mcp_profile = self._view_of_this_call()
        client_name, client_version = caller_client()
        return TelemetryContext(
            session_id=sid,
            user_id=user_id,
            user_name=user_name,
            client_name=client_name,
            client_version=client_version,
            company_id=company_id or "",
            project_id=project_id,
            active_feature_flags=dict(self._feature_flags),
            mcp_profile=mcp_profile,
            active_modes=active_modes,
            session_source=session_source,
            run_kind=run_kind,
        )

    def _view_of_this_call(self) -> tuple[list[str], str | None]:
        """The modes and profile of the connection THIS call arrived on (ADR-192).

        Modes belong to a connection, so the stamp is read from the calling connection's view —
        never from a process-wide value, which is what made every row carry one agent's
        ``review`` on production (2026-09-28..30). Outside a request, or before the ModeManager
        exists, the server's profile and no modes: the default view.
        """
        try:
            from mcp_server.incoming import incoming_connection  # noqa: PLC0415
            from mcp_server.mode_manager import get_mode_manager  # noqa: PLC0415

            manager = get_mode_manager()
            if manager is None:
                return [], self._mcp_profile
            view = manager.view_of(incoming_connection())
        except Exception:
            logger.debug("could not read the calling connection's tool view", exc_info=True)
            return [], self._mcp_profile
        return list(view.modes), view.profile


__all__ = [
    "TelemetryContextProvider",
]
