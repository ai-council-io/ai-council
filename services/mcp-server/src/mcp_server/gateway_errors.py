"""User-facing errors for gateway connection failures and HTTP timeouts."""
from __future__ import annotations

import httpx

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


def gateway_connection_error(
    method: str, path: str, error: httpx.ConnectError | httpx.ConnectTimeout,
) -> str:
    fallback = (
        "timed out connecting to the gateway"
        if isinstance(error, httpx.ConnectTimeout)
        else "could not establish a connection to the gateway"
    )
    reason = str(error).strip() or fallback
    message = f"AI Council gateway unreachable ({method} {path}): {reason}. "
    if method.upper() not in _SAFE_METHODS:
        message += "The write was NOT applied. "
    return message + "Please retry the MCP tool call or check that api-gateway is running."


def gateway_timeout_error(
    method: str, path: str, error: httpx.ReadTimeout | httpx.WriteTimeout, *, after_retry: bool = False,
) -> str:
    phase = (
        "waiting for the gateway response"
        if isinstance(error, httpx.ReadTimeout)
        else "sending the request to the gateway"
    )
    detail = str(error).strip()
    reason = f"{phase} ({detail})" if detail else phase
    retry = " after retry" if after_retry else ""
    message = f"AI Council gateway timed out{retry} ({method} {path}): {reason}."
    if method.upper() in _SAFE_METHODS:
        return message
    return (
        f"{message} The write may or may not have been applied. "
        "Verify with list_knowledge / list_conventions before retrying."
    )
