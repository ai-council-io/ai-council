from __future__ import annotations

import contextvars
import uuid

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

# Context variable for storing correlation ID in the current context
correlation_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "correlation_id",
    default="",
)

CORRELATION_HEADER = "X-Correlation-ID"


def get_correlation_id() -> str:
    """Get the current correlation ID from context."""
    return correlation_id_var.get()


class CorrelationIDMiddleware(BaseHTTPMiddleware):
    """Middleware for managing Correlation ID.

    If the request contains an X-Correlation-ID header, uses it.
    Otherwise, generates a new UUID4.
    Sets the ID in a context variable and adds it to the response header.
    """

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        # Get or generate correlation ID
        cid = request.headers.get(CORRELATION_HEADER)
        if not cid:
            cid = str(uuid.uuid4())

        # Set in context variable
        token = correlation_id_var.set(cid)

        try:
            response = await call_next(request)
            # Add to response header
            response.headers[CORRELATION_HEADER] = cid
            return response
        finally:
            correlation_id_var.reset(token)
