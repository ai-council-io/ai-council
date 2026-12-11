"""The telemetry read routes forward the whole contract, not a hand-picked subset.

The hand-written projection in `/telemetry/tool-usage` dropped the response-quality counters the
moment they existed (AM-2.1 / AM-7.2): telemetry-service returned them, the route threw them away,
and the new panel reported "no measured answers" over a table holding 2 655 of them.

That is AM-10.1's shape one layer up — a read gained columns and one mapper did not. It is also
the second time in this program that a field reached a database and never reached a reader, so the
expectation here is DERIVED from the proto message: a field added to the contract tomorrow is
covered without anyone editing this file.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.routes.telemetry import router
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient


def _make_app() -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    pool.telemetry = AsyncMock()
    app.state.grpc_pool = pool
    app.include_router(router)

    # The tenant scope helper reads request.state; an admin with no company sees everything.
    @app.middleware("http")
    async def _as_admin(request, call_next):  # type: ignore[no-untyped-def]  # noqa: ANN001, ANN202
        request.state.user_id = "u-1"
        request.state.user_role = "admin"
        request.state.company_id = ""
        return await call_next(request)

    return app, pool


async def _get(app: FastAPI, url: str) -> object:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.get(url)


class TestToolUsageForwardsTheWholeContract:
    @pytest.mark.asyncio
    async def test_every_contract_field_reaches_the_response(self) -> None:
        from ai_council_proto.ai_council.telemetry.v1 import (
            GetToolUsageResponse,
            ToolUsageRow,
        )

        row = ToolUsageRow(
            tool_name="get_stack_guidance",
            call_count=7,
            measured_count=5,
            no_results_count=1,
        )
        app, pool = _make_app()
        pool.telemetry.get_tool_usage = AsyncMock(
            return_value=GetToolUsageResponse(tools=[row], window_days=30),
        )

        response = await _get(app, "/api/v1/telemetry/tool-usage")
        assert response.status_code == 200  # type: ignore[attr-defined]
        got = response.json()["tools"][0]  # type: ignore[attr-defined]

        assert set(got) == set(row.__dataclass_fields__), (
            "the route's projection is not total — a contract field is dropped at the edge"
        )

    @pytest.mark.asyncio
    async def test_the_counters_arrive_as_numbers(self) -> None:
        """betterproto's `to_dict` renders int64 as a STRING (protobuf's JSON mapping), which
        would turn every rate in the UI into string arithmetic. The route reads the dataclass
        attributes instead, so Python types survive."""
        from ai_council_proto.ai_council.telemetry.v1 import (
            GetToolUsageResponse,
            ToolUsageRow,
        )

        app, pool = _make_app()
        pool.telemetry.get_tool_usage = AsyncMock(
            return_value=GetToolUsageResponse(
                tools=[ToolUsageRow(tool_name="t", call_count=7, measured_count=5)],
                window_days=30,
            ),
        )

        got = (await _get(app, "/api/v1/telemetry/tool-usage")).json()["tools"][0]  # type: ignore[attr-defined]
        assert got["measured_count"] == 5
        assert isinstance(got["measured_count"], int)
        assert isinstance(got["call_count"], int)


class TestTheFollowupMatrixSurvivesTheEdgeToo:
    """The repeated field needs its own total projection — `__dataclass_fields__` on the
    outer message does not reach inside a nested message, so this is a second place the
    same rot can start."""

    @pytest.mark.asyncio
    async def test_every_pair_field_reaches_the_response(self) -> None:
        from ai_council_proto.ai_council.telemetry.v1 import (
            FollowupPairRow,
            GetToolUsageResponse,
        )

        pair = FollowupPairRow(
            first_tool="list_knowledge",
            second_tool="search_code",
            followups=8,
            disjoint_true=3,
            disjoint_false=1,
            disjoint_unknown=4,
        )
        app, pool = _make_app()
        pool.telemetry.get_tool_usage = AsyncMock(
            return_value=GetToolUsageResponse(
                tools=[],
                window_days=30,
                followup_pairs=[pair],
                followups_included=True,
            ),
        )

        body = (await _get(app, "/api/v1/telemetry/tool-usage")).json()  # type: ignore[attr-defined]
        got = body["followup_pairs"][0]
        assert set(got) == set(pair.__dataclass_fields__), (
            "the pair projection is not total — a contract field is dropped at the edge"
        )
        assert got["disjoint_unknown"] == 4
        assert isinstance(got["followups"], int)

    @pytest.mark.asyncio
    async def test_not_computed_is_forwarded_rather_than_shown_as_zero(self) -> None:
        """An empty list must not be the only evidence: it cannot say WHY it is empty."""
        from ai_council_proto.ai_council.telemetry.v1 import GetToolUsageResponse

        app, pool = _make_app()
        pool.telemetry.get_tool_usage = AsyncMock(
            return_value=GetToolUsageResponse(
                tools=[], window_days=30, followups_included=False,
            ),
        )

        body = (await _get(app, "/api/v1/telemetry/tool-usage")).json()  # type: ignore[attr-defined]
        assert body["followups_included"] is False
        assert body["followup_pairs"] == []


def _populated(message_cls: type) -> object:
    """An instance of ``message_cls`` with ONE element in every repeated-message field, built
    from the message's own field table — so a repeated field added tomorrow is in it too."""
    table = message_cls._betterproto.cls_by_field  # type: ignore[attr-defined]
    values: dict[str, object] = {}
    for name, field in message_cls.__dataclass_fields__.items():  # type: ignore[attr-defined]
        element = table.get(name)
        is_message = isinstance(element, type) and hasattr(element, "__dataclass_fields__")
        if is_message and "list" in str(field.type).lower():
            values[name] = [_populated(element)]
    return message_cls(**values)


def _missing_keys(message: object, projected: object, where: str = "") -> list[str]:
    """Every field of ``message`` (recursively through repeated messages) absent from the JSON."""
    missing: list[str] = []
    for name in message.__dataclass_fields__:  # type: ignore[attr-defined]
        path = f"{where}.{name}" if where else name
        if not isinstance(projected, dict) or name not in projected:
            missing.append(path)
            continue
        value = getattr(message, name)
        if isinstance(value, list) and value and hasattr(value[0], "__dataclass_fields__"):
            missing += _missing_keys(value[0], projected[name][0], f"{path}[0]")
    return missing


class TestEveryNestedMessageCrossesTheEdge:
    """The per-kind counts and the causes of unattributed calls (migration 024) are repeated
    messages: the route listed its repeated fields by hand, so each new one would have died at
    the edge one level below the fix written for its siblings. Derived from the message."""

    @pytest.mark.asyncio
    async def test_every_field_of_every_nested_message_reaches_the_response(self) -> None:
        from ai_council_proto.ai_council.telemetry.v1 import GetToolUsageResponse

        response = _populated(GetToolUsageResponse)
        assert response.run_kind_counts and response.unattributed_by_cause, (  # type: ignore[attr-defined]
            "control: the builder must populate the repeated fields it is meant to cover"
        )
        app, pool = _make_app()
        pool.telemetry.get_tool_usage = AsyncMock(return_value=response)

        body = (await _get(app, "/api/v1/telemetry/tool-usage")).json()  # type: ignore[attr-defined]

        assert _missing_keys(response, body) == []

    @pytest.mark.asyncio
    async def test_the_kinds_asked_for_reach_telemetry(self) -> None:
        from ai_council_proto.ai_council.telemetry.v1 import GetToolUsageResponse

        app, pool = _make_app()
        pool.telemetry.get_tool_usage = AsyncMock(return_value=GetToolUsageResponse())

        await _get(app, "/api/v1/telemetry/tool-usage?run_kinds=job&run_kinds=not_recorded")
        await _get(app, "/api/v1/telemetry/tool-usage")

        asked = [call.args[0].run_kinds for call in pool.telemetry.get_tool_usage.await_args_list]
        assert asked == [["job", "not_recorded"], []]
