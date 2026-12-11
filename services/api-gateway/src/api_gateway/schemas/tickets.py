"""The Tickets page's listing envelope (ADR-203)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class TicketStatusCount(BaseModel):
    """One tracker status the base holds, and how many of its tickets the search keeps."""

    status: str
    tickets: int


class TicketListResponse(BaseModel):
    """One page of a project's tickets, and what the whole filter holds.

    The rows are graph-service's projection of a ``:Ticket`` and travel as they come — a dict, not
    a model, deliberately: every key is a string the projection names (`_LIST_RETURN`), and a model
    here would be one more list of fields to keep in step with it. The ENVELOPE is declared key by
    key, because a response model is a filter and a total it does not name would be dropped on
    the way to the page — the page would then show "200 of 200" for a source of 4 126.
    """

    tickets: list[dict[str, Any]] = Field(default_factory=list)
    #: Tickets the whole filter holds — the page is a part of it.
    total: int = 0
    offset: int = 0
    limit: int = 0
    has_more: bool = False
    #: Tickets before any search or status choice — what "N of M" reads as M.
    base_total: int = 0
    #: Every status the base holds, in the base's order, with how many of it the search keeps
    #: (zero included): no chip moves or vanishes while the reader types or clicks.
    statuses: list[TicketStatusCount] = Field(default_factory=list)
