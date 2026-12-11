"""Every field the state-service returns for this panel must survive the gateway.

`response_model` is a FILTER: a key it does not declare is dropped silently, with no
error and no failing test. This repository has lost five fields to that hop, so the
check is DERIVED from the producer — the proto message — rather than restated as a
list, which the same person who forgot a field would forget the same way.

`examined_since` is why the derivation matters here rather than being a formality.
It is a fact about the LISTING, not about a row, so every other assertion in this
feature — all of them written over `impediments` — stays green when it is dropped, and
the panel goes back to reporting a count with no horizon: "104 runs, none refused",
read as a claim about all of history over a population that begins yesterday.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    AgentImpediment,
    ListAgentImpedimentsResponse,
)
from api_gateway.routes.agent_impediments import agent_impediments
from api_gateway.schemas.agent_impediments import (
    AgentImpedimentsReport,
    AgentImpedimentView,
)

_SINCE_SECONDS = 1_757_300_000


def _request(response: ListAgentImpedimentsResponse) -> Any:
    async def _call(_req: object) -> ListAgentImpedimentsResponse:
        return response

    state = SimpleNamespace(state=SimpleNamespace(list_agent_impediments=_call))
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(grpc_pool=state)),
    )


def _producer_response(*, since_seconds: int) -> ListAgentImpedimentsResponse:
    return ListAgentImpedimentsResponse(
        impediments=[
            AgentImpediment(
                job="ticket_distill",
                source_id="bind-1",
                subject="Ticket #10784",
                refused_tools=["WebFetch"],
                started_at=Timestamp(seconds=1_757_310_000),
            ),
        ],
        runs_examined=104,
        examined_since=Timestamp(seconds=since_seconds),
    )


def test_the_schema_declares_every_field_the_producer_sends() -> None:
    """Derived from the proto, so a field added later fails here without anyone's memory.

    The gateway renames a `Timestamp` to `<name>_seconds` — the one transformation this
    surface applies — so that suffix is stripped before comparing. Any OTHER divergence
    is a field the reader will never see.
    """
    produced = set(ListAgentImpedimentsResponse.__dataclass_fields__)
    declared = {
        name.removesuffix("_seconds")
        for name in AgentImpedimentsReport.model_fields
    }

    assert produced <= declared, (
        "the gateway's response_model drops "
        f"{sorted(produced - declared)}; a key it does not declare is filtered out "
        "with no error and no failing test"
    )


def test_the_row_schema_declares_every_field_the_producer_sends() -> None:
    """The same derivation one level down — the level that actually lost a field.

    The envelope test above compares the LISTING's fields and is blind to the row's,
    which is where the agent's own words live. When the reported half was added to
    the proto, `AgentImpedimentView` did not name any of it, so every sentence an
    agent wrote was filtered out at this hop: the panel kept rendering runner
    observations, the count stayed right, nothing failed, and the ACTIVE half of the
    feature was invisible while looking implemented.
    """
    produced = set(AgentImpediment.__dataclass_fields__)
    declared = {
        name.removesuffix("_seconds") for name in AgentImpedimentView.model_fields
    }

    assert produced <= declared, (
        "the row's response_model drops "
        f"{sorted(produced - declared)}; a key it does not declare is filtered out "
        "with no error and no failing test"
    )


@pytest.mark.asyncio
async def test_the_horizon_reaches_the_reader_with_the_count() -> None:
    report = await agent_impediments(_request(_producer_response(since_seconds=_SINCE_SECONDS)))

    assert report.runs_examined == 104
    assert report.examined_since_seconds == _SINCE_SECONDS


@pytest.mark.asyncio
async def test_an_absent_horizon_stays_absent_rather_than_becoming_the_epoch() -> None:
    """The control for the test above: 0 must survive as 0, not be filled in.

    An unset proto Timestamp and a run dated 1 Jan 1970 are the same bytes; only a
    reader that treats the zero as absence can tell them apart, and it can only do that
    if the gateway forwards the zero instead of substituting a plausible date.
    """
    report = await agent_impediments(_request(_producer_response(since_seconds=0)))

    assert report.examined_since_seconds == 0
