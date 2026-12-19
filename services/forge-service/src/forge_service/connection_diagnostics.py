"""Classify connection failures without copying data from the request or provider."""
from __future__ import annotations

import logging
import re
import ssl
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from traceback import walk_tb

import grpclib
import httpx
from ai_council_shared.forge_errors import ForgeFailure
from ai_council_shared.outbound_url import OutboundUrlRefusedError, OutboundUrlUnresolvedError

logger = logging.getLogger(__name__)
_private_request = ContextVar("forge_private_request", default=False)


class _PrivateRequestFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _private_request.get()


logging.getLogger("httpx").addFilter(_PrivateRequestFilter())


@contextmanager
def private_forge_request() -> Iterator[None]:
    token = _private_request.set(True)
    try:
        yield
    finally:
        _private_request.reset(token)


class ForgeConnectionError(RuntimeError):
    def __init__(self, reason: ForgeFailure, *, status_code: int | None = None) -> None:
        self.reason = reason
        self.status_code = status_code
        super().__init__(reason.guidance)


def _causes(error: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        yield current
        seen.add(id(current))
        current = current.__cause__


def connection_reason(error: Exception) -> ForgeFailure:
    if isinstance(error, ForgeConnectionError):
        return error.reason
    if isinstance(error, OutboundUrlUnresolvedError):
        return ForgeFailure.DNS_TEMPORARY
    if isinstance(error, OutboundUrlRefusedError):
        return _DESTINATION_REASONS.get(error.code, ForgeFailure.INVALID_ADDRESS)
    if isinstance(error, httpx.ProxyError):
        return ForgeFailure.PROXY
    if any(isinstance(cause, ssl.SSLError) for cause in _causes(error)):
        return ForgeFailure.TLS
    return ForgeFailure.UNAVAILABLE


_DESTINATION_REASONS = {
    "internal": ForgeFailure.INTERNAL_ADDRESS,
    "metadata": ForgeFailure.METADATA_ADDRESS,
    "dns_name": ForgeFailure.DNS_NAME,
}


def connection_diagnostic(error: Exception, *, operation: str) -> ForgeFailure:
    reason = connection_reason(error)
    status_code = error.status_code if isinstance(error, ForgeConnectionError) else None
    frames = " → ".join(f"{frame.f_code.co_name}:{line}" for frame, line in walk_tb(error.__traceback__))
    if isinstance(error, OutboundUrlRefusedError):
        logger.warning(
            "Forge %s refused reason=%s role=%s host=%s ip=%s stack=%s",
            operation, reason, error.destination_role, _safe_host(error.host), error.address, frames,
        )
    else:
        logger.warning("Forge %s failed reason=%s http_status=%s stack=%s", operation, reason, status_code, frames)
    return reason


def _safe_host(host: str) -> str:
    host = host.partition("%")[0]
    return host if re.fullmatch(r"[a-zA-Z0-9._:-]{1,253}", host) else ""


def probe_failure_message(error: Exception, *, operation: str) -> str:
    reason = connection_diagnostic(error, operation=operation)
    if isinstance(error, OutboundUrlRefusedError) and reason is ForgeFailure.INTERNAL_ADDRESS:
        return f"{_safe_host(error.host)} resolves to {error.address}. {reason.guidance}"
    return reason.guidance


def connection_rpc_error(
    error: Exception, *, operation: str, refusal_status: grpclib.Status = grpclib.Status.FAILED_PRECONDITION,
) -> grpclib.GRPCError:
    reason = connection_diagnostic(error, operation=operation)
    temporary = reason in {ForgeFailure.DNS_TEMPORARY, ForgeFailure.UNAVAILABLE}
    status = grpclib.Status.UNAVAILABLE if temporary else refusal_status
    return grpclib.GRPCError(status, reason.value)


def oauth_token_refusal(response: httpx.Response) -> ForgeConnectionError:
    reason = ForgeFailure.UNAVAILABLE if response.status_code >= 500 else ForgeFailure.PROVIDER_ERROR
    if response.status_code in {400, 401}:
        try:
            payload: object = response.json()
        except ValueError:
            payload = None
        code = payload.get("error") if isinstance(payload, dict) else None
        if code == "invalid_client":
            reason = ForgeFailure.OAUTH_CLIENT
        elif code == "invalid_grant":
            reason = ForgeFailure.REAUTH
    return ForgeConnectionError(reason, status_code=response.status_code)
