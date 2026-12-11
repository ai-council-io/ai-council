from __future__ import annotations

from datetime import datetime
from typing import Any, Generic, TypeVar

from pydantic import BaseModel

T = TypeVar("T")


class ErrorResponse(BaseModel):
    """Standard error response."""

    detail: str
    error_code: str | None = None
    correlation_id: str | None = None


class PaginatedResponse(BaseModel, Generic[T]):
    """Standard paginated response."""

    items: list[Any]
    total: int
    offset: int = 0
    limit: int = 50


class TimestampMixin(BaseModel):
    """Mixin with timestamps."""

    created_at: datetime | None = None
    updated_at: datetime | None = None
