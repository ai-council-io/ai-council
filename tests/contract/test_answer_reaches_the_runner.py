"""The agent's verdict on an answer must survive every hop to the person.

Why this test exists at all
---------------------------

On 2026-08-20 someone answered a question card on task 836b87d2. The HTTP call
returned 200, the card turned green, and nothing happened — ever. Two days
earlier the runner that asked the question had died with its turn; the agent
answered the delivery attempt with ``delivered=false`` ("no active runner — late
reply ignored"), and that sentence was dropped one hop from the person it was
written for.

Every layer was tested. None of the tests could have caught it:

* the orchestrator's tests asserted ``delivered is True`` whenever a Temporal
  workflow existed — encoding the defect as the specification;
* its workflow tests used a fake agent that ALWAYS replied ``delivered: True``,
  so the false branch was not merely unasserted, it was unreachable;
* the api-gateway's tests set the orchestrator's ``delivered`` by hand, proving
  the route reacts to a verdict without ever asking where the verdict came from.

Each hop was checked against a double of the next, and every double was written
from the same wrong belief. This file is the missing seam: the REAL route, the
REAL orchestrator servicer, and a scripted agent — the only place the sentence
"nobody was listening" can be followed from the agent all the way to the HTTP
response.

Deliberately in ``tests/contract/`` rather than ``tests/unit/``: it belongs to
neither service, and that is exactly the point.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    AnswerQuestionResponse as AgentAnswerQuestionResponse,
)
from ai_council_proto.ai_council.agent.v1 import RpcResponse
from ai_council_proto.ai_council.agent_gateway.v1 import (
    DispatchToAgentRequest,
    DispatchToAgentResponse,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    AnswerQuestionRequest as OrcAnswerQuestionRequest,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    AnswerQuestionResponse as OrcAnswerQuestionResponse,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    SubmitUserPromptResponse,
)
from api_gateway.routes.tasks import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from orchestrator_service.servicer import OrchestratorServiceImpl

from tests.unit.grpc_stub_seam import fake_create_stub

TASK = "11111111-1111-1111-1111-111111111111"
USER = "22222222-2222-2222-2222-222222222222"
PRID = "prid-dead-turn"


# --------------------------------------------------------------------------- #
# The one thing that is NOT real here: the agent on the VM.                     #
# --------------------------------------------------------------------------- #


@dataclass
class _ScriptedAgent:
    """agent-gateway + the VM agent behind it, answering one control frame."""

    rpc_response: RpcResponse
    seen: list[DispatchToAgentRequest] = field(default_factory=list)

    def factory(self) -> _ScriptedAgent:
        return self

    async def dispatch_to_agent(
        self,
        request: DispatchToAgentRequest,
        *,
        timeout: float | None,
    ) -> DispatchToAgentResponse:
        self.seen.append(request)
        return DispatchToAgentResponse(rpc_response=self.rpc_response)


class _OrchestratorOverTheWire:
    """The real servicer, with its replies round-tripped through the wire.

    The round-trip is not ceremony. betterproto's pydantic dataclass coerces an
    enum field to a plain int when a message is CONSTRUCTED and restores the
    enum only when one is DECODED, so `resp.outcome is DeliveryOutcome.X` holds
    against a real gRPC reply and fails against every in-process double. Serving
    the decoded shape here — while the unit tests use the constructed one —
    means neither form can pass alone.
    """

    def __init__(self, servicer: OrchestratorServiceImpl, pool: Any) -> None:  # noqa: ANN401
        self._servicer = servicer
        self._pool = pool
        self.submitted: list[str] = []

    async def answer_question(
        self,
        request: OrcAnswerQuestionRequest,
    ) -> OrcAnswerQuestionResponse:
        reply = await self._servicer.answer_question(request)
        return OrcAnswerQuestionResponse().parse(bytes(reply))

    async def submit_user_prompt(self, request: Any) -> SubmitUserPromptResponse:  # noqa: ANN401
        # The resume road ends here, at the ordinary submit RPC. Recording the
        # message is what proves the answer was not merely "not lost" in the
        # abstract but actually became a turn carrying the person's words.
        self.submitted.append(request.message)
        return SubmitUserPromptResponse(prompt_request_id="prid-resumed")


# --------------------------------------------------------------------------- #
# Everything below is the production code path.                                 #
# --------------------------------------------------------------------------- #


@dataclass
class _ChatMessage:
    kind: str = ""
    prompt_request_id: str = ""
    payload_json: str = ""
    content: str = ""
    seq: int = 0


@dataclass
class _ChatRowsResp:
    messages: list[_ChatMessage] = field(default_factory=list)


@dataclass
class _StateTask:
    id: str = TASK
    user_id: str = USER
    vm_id: str = "vm-1"
    status: str = "active"
    backend_config_json: str = ""
    session_id: str = ""


@dataclass
class _GetTaskResp:
    task: _StateTask = field(default_factory=_StateTask)


def _question_row(question_id: str, body: str = "") -> _ChatMessage:
    return _ChatMessage(
        kind="question_raised",
        prompt_request_id=PRID,
        payload_json=json.dumps({"question_id": question_id}),
        content=body,
    )


def _dispatch_lost_row() -> _ChatMessage:
    """The terminal the orchestrator wrote when it gave up re-dispatching.

    Task 836b87d2 carried exactly this row when its question was answered: it
    means "contact was lost, we cannot tell whether the turn ran", which is a
    terminal for the UI but not evidence for this decision.
    """
    return _ChatMessage(
        kind="error",
        prompt_request_id=PRID,
        payload_json=json.dumps({"code": "dispatch_lost", "message": "…"}),
    )


def _build(
    monkeypatch: pytest.MonkeyPatch,
    *,
    agent: _ScriptedAgent,
    messages: list[_ChatMessage],
) -> tuple[FastAPI, MagicMock, _OrchestratorOverTheWire]:
    state_stub = MagicMock()
    state_stub.get_task = AsyncMock(return_value=_GetTaskResp())
    monkeypatch.setattr(
        "orchestrator_service.servicer.create_stub",
        fake_create_stub(StateServiceStub=state_stub),
    )

    servicer = OrchestratorServiceImpl(
        temporal_client=MagicMock(),  # type: ignore[arg-type]
        agent_stub_factory=agent.factory,
    )

    pool = MagicMock()
    pool.state.get_task = AsyncMock(return_value=_GetTaskResp())
    # The route asks two targeted reads; the doubles filter and number rows as the server does.
    for position, row in enumerate(messages, start=1):
        row.seq = position

    async def _by_question(req: Any) -> _ChatRowsResp:  # noqa: ANN401
        return _ChatRowsResp(
            [m for m in messages if json.loads(m.payload_json or "{}").get("question_id") == req.question_id]
        )

    async def _by_turn(req: Any) -> _ChatRowsResp:  # noqa: ANN401
        return _ChatRowsResp([m for m in messages if m.prompt_request_id == req.prompt_request_id])

    pool.state.find_chat_rows_by_question = AsyncMock(side_effect=_by_question)
    pool.state.get_turn_chat_rows = AsyncMock(side_effect=_by_turn)
    pool.state.append_chat_message = AsyncMock(return_value=MagicMock())
    orchestrator = _OrchestratorOverTheWire(servicer, pool)
    pool.orchestrator = orchestrator

    app = FastAPI()
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = USER
        request.state.user_role = "user"
        request.state.company_id = "c-1"
        return await call_next(request)

    app.include_router(router)
    return app, pool, orchestrator


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


@pytest.mark.asyncio
class TestTheAgentsVerdictReachesThePerson:
    async def test_a_live_runner_makes_the_answer_land(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        agent = _ScriptedAgent(
            RpcResponse(
                answer_question=AgentAnswerQuestionResponse(delivered=True),
            ),
        )
        app, _pool, orchestrator = _build(
            monkeypatch,
            agent=agent,
            messages=[_question_row("q-1")],
        )

        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": "use subscribed_users"},
            )

        assert r.status_code == 200
        assert r.json()["delivered"] is True
        # No second turn: the first one is alive and holding the answer.
        assert orchestrator.submitted == []
        # The frame really was addressed to the turn resolved from history.
        sent = agent.seen[0].rpc_request.answer_question
        assert sent is not None
        assert sent.prompt_request_id == PRID

    async def test_a_dead_runner_travels_all_the_way_to_the_http_response(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The 2026-08-20 defect, end to end.

        The agent says nobody is listening. Before this change that sentence
        died in a Temporal signal handler and the caller was told ``delivered``.
        Now it crosses agent → orchestrator → gateway → HTTP, and the answer is
        carried by a new turn instead of being dropped.
        """
        agent = _ScriptedAgent(
            RpcResponse(
                answer_question=AgentAnswerQuestionResponse(delivered=False),
            ),
        )
        app, pool, orchestrator = _build(
            monkeypatch,
            agent=agent,
            messages=[_question_row("q-1"), _dispatch_lost_row()],
        )

        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": "use subscribed_users"},
            )
        await asyncio.sleep(0)  # let the fire-and-forget transcript write run

        assert r.status_code == 200
        body = r.json()
        assert body["delivered"] is False
        assert body["resumed"] is True
        assert body["prompt_request_id"] == "prid-resumed"

        # The person's words are in the turn that was started for them.
        assert len(orchestrator.submitted) == 1
        assert "use subscribed_users" in orchestrator.submitted[0]

        # And the transcript says which turn carried them, so the new turn does
        # not appear out of nowhere on a reload.
        row = pool.state.append_chat_message.await_args.args[0].message
        payload = json.loads(row.payload_json)
        assert payload["resumed_as_new_turn"] is True
        assert payload["resumed_prompt_request_id"] == "prid-resumed"

    async def test_a_sign_in_code_is_refused_rather_than_re_sent(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The resume road stops at the one answer that is a secret.

        Turning an OAuth code into a chat message would write a live credential
        into the transcript and hand it to the agent as prose.
        """
        agent = _ScriptedAgent(
            RpcResponse(
                answer_question=AgentAnswerQuestionResponse(delivered=False),
            ),
        )
        app, pool, orchestrator = _build(
            monkeypatch,
            agent=agent,
            messages=[
                _question_row(
                    "q-1",
                    body=json.dumps(
                        {
                            "kind": "reauth",
                            "authorize_url": "https://claude.ai/oauth/x",
                        }
                    ),
                ),
            ],
        )

        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": "abc123#def456"},
            )
        await asyncio.sleep(0)

        assert r.status_code == 409
        assert orchestrator.submitted == []
        pool.state.append_chat_message.assert_not_awaited()
