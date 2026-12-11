"""The gateway stamps what the token says about the writer, not what the body claims (KC-D7, R-KR-46).

An entry the ticket-distill job creates reaches graph-service as ticket history: the job's token
carries ``job=ticket_distill`` and the route turns it into ``provenance_source``. The body has no say:
the model writing it cannot opt in or out, and a person cannot file their entry as ticket history.

The route function is called directly — what is under test is the mapping from the authenticated
request to the gRPC message.

WHAT TURNS THESE RED: the route not reading the token's job; a job other than ticket distillation
stamped as ticket history; a person's write stamped at all.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_shared.agent_job_contract import TICKET_DISTILL_JOB, TICKET_HISTORY_PROVENANCE
from api_gateway.routes.knowledge import create_knowledge
from api_gateway.schemas.knowledge import KnowledgeCreate
from api_gateway.writer_line import WriterLine

pytestmark = [pytest.mark.asyncio, pytest.mark.requirement("R-KR-46")]

PID = "11111111-1111-1111-1111-111111111111"


def _request(job: str) -> MagicMock:
    pool = MagicMock()
    pool.graph = AsyncMock()
    pool.graph.create_knowledge = AsyncMock(
        return_value=type("R", (), {"json_payload": json.dumps({"fqn": "k1"})})(),
    )
    pool.rag = AsyncMock()

    request = MagicMock()
    request.app.state.grpc_pool = pool
    request.state.user_id = "u-1"
    request.state.user_draft_mode = False
    # What `remember_writer_line` keeps when the caller states no line (BR-1.1).
    request.state.writer_line = WriterLine()
    request.state.job = job
    return request


def _body() -> KnowledgeCreate:
    return KnowledgeCreate(
        type="note",
        title="Ticket #42: login fails",
        content="c",
        format="markdown",
        tags=["source=github", "ticket_id=42"],
        upsert_by_title=False,
        anchors=[],
    )


async def _sent(request: MagicMock) -> Any:  # noqa: ANN401
    call = request.app.state.grpc_pool.graph.create_knowledge.await_args
    assert call is not None, "the route never reached graph-service"
    return call.args[0]


async def test_the_ticket_distill_job_writes_ticket_history() -> None:
    request = _request(TICKET_DISTILL_JOB)

    await create_knowledge(request, PID, _body())

    assert (await _sent(request)).provenance_source == TICKET_HISTORY_PROVENANCE


@pytest.mark.parametrize("job", ["", "knowledge_review"], ids=["a-person", "another-job"])
async def test_any_other_writer_claims_nothing(job: str) -> None:
    request = _request(job)

    await create_knowledge(request, PID, _body())

    assert (await _sent(request)).provenance_source == "", (
        "the same ticket-shaped body from anyone else is not ticket history: the token decides"
    )
