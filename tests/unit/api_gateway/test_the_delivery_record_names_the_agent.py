"""A delivery belongs to one AGENT, and the gateway's record says which.

A subagent's hook payload carries its PARENT's session id, measured, with no separate one
anywhere on a tool event — so a row naming only the session says a delivery reached a
conversation, not a reader. The row names the agent, and it is the only server-side record of
which agent a delivery reached.

Until KC-0.1 this file also held the gateway to FORWARDING the agent to graph-service, because
graph-service withheld what telemetry said the session had been handed and needed the agent to
avoid answering for the wrong reader. That design is gone: what a reader holds is now said by its
own hook — the ledger lives in the agent's window, so it is per agent by construction — and sent
as `held`. graph-service is asked what the reader holds, never who the reader is, and
`test_graph_service_is_asked_what_the_reader_holds_not_who_it_is` keeps it that way.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from typing import Any

import pytest
from ai_council_proto.ai_council.telemetry.v1 import RecordClientHookEventRequest
from api_gateway.routes.conventions import get_context_for_path
from starlette.requests import Request

PROJECT = "a1000000-0000-4000-8000-000000000001"
KNOWLEDGE_A = f"{PROJECT}::knowledge/decision/2a2a7b4d8edc4ef595211322c22a62c4"
AGENT = "ad4cfebcf6309a7d0"


class _FakeState:
    def __init__(self, **kwargs: object) -> None:
        self.__dict__.update(kwargs)


def _request(
    sink: list[RecordClientHookEventRequest],
    asked: list[Any],
    *,
    context: dict[str, Any] | None = None,
    **state: object,
) -> Request:
    async def _record(req: RecordClientHookEventRequest) -> None:
        sink.append(req)

    async def _context(req: object) -> _FakeState:
        asked.append(req)
        return _FakeState(json_payload=json.dumps(context or {}))

    pool = _FakeState(
        telemetry=_FakeState(record_client_hook_event=_record),
        graph=_FakeState(get_context_for_path=_context),
    )
    app = _FakeState(state=_FakeState(grpc_pool=pool))
    return Request(
        {"type": "http", "method": "GET", "headers": [], "app": app, "state": state},
    )


async def _drain() -> None:
    from api_gateway.routes.conventions import _DELIVERY_TASKS

    while _DELIVERY_TASKS:
        await asyncio.gather(*tuple(_DELIVERY_TASKS), return_exceptions=True)


@pytest.fixture(autouse=True)
def _no_leftover_tasks() -> Iterator[None]:
    from api_gateway.routes.conventions import _DELIVERY_TASKS

    _DELIVERY_TASKS.clear()
    yield
    _DELIVERY_TASKS.clear()


@pytest.mark.asyncio
async def test_graph_service_is_asked_what_the_reader_holds_not_who_it_is() -> None:
    """A request that named the reader would invite the filter back to looking the reader up.

    That is the design KC-0.1 removed: the lookup answered with what the server had RETURNED,
    and 87 % of that had never been shown whole. The message carries no session and no agent —
    both are reserved in `graph.proto` — and what the reader holds arrives as `held`.
    """
    sink: list[RecordClientHookEventRequest] = []
    asked: list[Any] = []
    request = _request(sink, asked, context={"knowledge": []}, user_id="u-1")
    key = "0123456789abcdef"

    await get_context_for_path(
        request, PROJECT, path="a.py", session_id="sess-1", agent_id=AGENT, held=f"{key}.3",
    )

    assert len(asked) == 1
    fields = type(asked[0]).__dataclass_fields__
    assert "session_id" not in fields and "agent_id" not in fields, (
        "graph-service is being told who the reader is; since KC-0.1 it is told what the reader "
        "holds, by the hook that showed it"
    )
    assert [h.key for h in asked[0].held] == [key], "what the reader holds did not reach it"


@pytest.mark.asyncio
async def test_the_row_says_which_agent_was_handed_the_entries() -> None:
    sink: list[RecordClientHookEventRequest] = []
    asked: list[Any] = []
    request = _request(
        sink, asked, context={"knowledge": [{"fqn": KNOWLEDGE_A}]}, user_id="u-1",
    )

    await get_context_for_path(
        request, PROJECT, path="a.py", session_id="sess-1", agent_id=AGENT,
    )
    await _drain()

    assert len(sink) == 1
    assert sink[0].payload.get("agent_id") == AGENT, (
        "the delivery row is the only server-side record of which agent a delivery reached — "
        "unrecorded, a subagent's deliveries read as its parent's"
    )


@pytest.mark.asyncio
async def test_the_main_agent_s_row_carries_the_same_empty_value_it_will_be_queried_with() -> None:
    """Written as "" rather than omitted, so every main-agent row has one shape.

    Rows predating the field carry no key at all, and a reader must count those as the main
    agent's — so BOTH spellings have to mean the same thing there. This half only pins that a
    new main-agent row does not invent a third one.
    """
    sink: list[RecordClientHookEventRequest] = []
    asked: list[Any] = []
    request = _request(
        sink, asked, context={"knowledge": [{"fqn": KNOWLEDGE_A}]}, user_id="u-1",
    )

    await get_context_for_path(request, PROJECT, path="a.py", session_id="sess-1")
    await _drain()

    assert sink[0].payload.get("agent_id") == ""
