"""Answering a question must not depend on the browser's session state.

A question card appears exactly when the agent is BLOCKED and needs a human.
Until now the only way to answer was over the task WebSocket, and the handler
also required an ``activePrid`` held in the tab's memory — so the answer became
unsendable if the socket blipped, the page was reloaded, or the turn that raised
the question had already ended. Both are transport details; neither says
anything about whether the answer is meaningful.

Measured 2026-07-29: a sign-in card rendered with an enabled button, the user
pasted a valid code, and every click was a silent no-op because the turn had
ended and ``activePrid`` was null. The agent went on waiting and timed out ten
minutes later. Nothing told anyone.

The fix addresses the answer to the QUESTION, which is durable, rather than to a
session, which is not: the server resolves the owning turn from the persisted
``question_raised`` row.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.orchestrator.v1 import (
    DeliveryOutcome as ProtoDeliveryOutcome,
)
from ai_council_proto.ai_council.state.v1 import GetTaskTokenSummaryResponse
from api_gateway.routes.tasks import resumed_turn_prompt, router
from fastapi import FastAPI, Request
from grpclib import GRPCError
from httpx import ASGITransport, AsyncClient

TASK = "11111111-1111-1111-1111-111111111111"
USER = "22222222-2222-2222-2222-222222222222"


@dataclass
class _ChatMessage:
    kind: str = ""
    prompt_request_id: str = ""
    payload_json: str = ""
    #: The question card's own body — JSON for structured cards, and the only
    #: place the server can see that a card is asking for a SIGN-IN CODE.
    content: str = ""
    #: Transcript position. The route uses it to tell a terminal that came
    #: AFTER the card from one that preceded it; the doubles below hand out
    #: positions in list order, which is what the tests read as chronology.
    seq: int = 0


@dataclass
class _ChatRowsResp:
    messages: list[_ChatMessage] = field(default_factory=list)


@dataclass
class _AnswerResp:
    """The orchestrator's verdict, as the route receives it.

    ``outcome`` is an int here on purpose. betterproto's pydantic dataclass
    coerces an enum field to a plain int on construction and restores the enum
    only on wire decode, so a route comparing with ``is`` passes against a real
    gRPC reply and fails against every constructed one — a difference nothing
    else in the stack would show. Keeping the double int-shaped means these
    tests break the moment the route stops comparing with ``==``.
    """

    outcome: int = int(ProtoDeliveryOutcome.DELIVERED)
    detail: str = ""


@dataclass
class _SubmitPromptResp:
    prompt_request_id: str = "prid-resumed"


@dataclass
class _Task:
    id: str = TASK
    user_id: str = USER
    backend_config_json: str = ""


@dataclass
class _GetTaskResp:
    task: _Task = field(default_factory=_Task)


def _make_app(
    *,
    messages: list[_ChatMessage] | None = None,
    answer_resp: _AnswerResp | None = None,
    answer_exc: BaseException | None = None,
    submit_exc: BaseException | None = None,
) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    pool.state.get_task = AsyncMock(return_value=_GetTaskResp())
    # Two TARGETED reads, not a window the route then searches. The doubles
    # filter the same way the server does — anything else would let the route
    # pass here while asking the database a question it cannot answer.
    rows = list(messages or [])
    for position, row in enumerate(rows, start=1):
        row.seq = position

    async def _by_question(req: Any) -> _ChatRowsResp:  # noqa: ANN401
        return _ChatRowsResp([
            r for r in rows
            if json.loads(r.payload_json or "{}").get("question_id")
            == req.question_id
        ])

    async def _by_turn(req: Any) -> _ChatRowsResp:  # noqa: ANN401
        return _ChatRowsResp([
            r for r in rows if r.prompt_request_id == req.prompt_request_id
        ])

    pool.state.find_chat_rows_by_question = AsyncMock(side_effect=_by_question)
    pool.state.get_turn_chat_rows = AsyncMock(side_effect=_by_turn)
    pool.state.append_chat_message = AsyncMock(return_value=MagicMock())
    pool.orchestrator.answer_question = AsyncMock(
        return_value=answer_resp or _AnswerResp(), side_effect=answer_exc,
    )
    # The resume road: an answer nobody was waiting for becomes an ordinary
    # turn, through the ordinary submit choke point and its budget gate.
    pool.orchestrator.submit_user_prompt = AsyncMock(
        return_value=_SubmitPromptResp(), side_effect=submit_exc,
    )
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = USER
        request.state.user_role = "user"
        request.state.company_id = "c-1"
        return await call_next(request)

    app.include_router(router)
    return app, pool


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


def _question_row(qid: str, prid: str, body: str = "") -> _ChatMessage:
    return _ChatMessage(
        kind="question_raised",
        prompt_request_id=prid,
        payload_json=json.dumps({"question_id": qid}),
        content=body,
    )


def _reauth_row(qid: str, prid: str) -> _ChatMessage:
    """A sign-in card — answered with a one-time OAuth code."""
    return _question_row(
        qid, prid,
        body=json.dumps({
            "kind": "reauth", "authorize_url": "https://claude.ai/oauth/x",
        }),
    )


def _terminal_row(prid: str, kind: str = "turn_complete") -> _ChatMessage:
    return _ChatMessage(kind=kind, prompt_request_id=prid)


def _dispatch_terminal_row(prid: str, code: str) -> _ChatMessage:
    """The orchestrator's own terminal for a turn it could not dispatch."""
    return _ChatMessage(
        kind="error",
        prompt_request_id=prid,
        payload_json=json.dumps({"code": code, "message": "…"}),
    )


@pytest.mark.asyncio
class TestAnswerQuestionRest:
    async def test_resolves_the_owning_turn_from_the_persisted_question(
        self,
    ) -> None:
        """The caller sends only the question id — the turn is server knowledge."""
        app, pool = _make_app(messages=[_question_row("q-1", "prid-abc")])
        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": "the-code"},
            )
        assert r.status_code == 200
        assert r.json() == {
            "delivered": True, "resumed": False, "prompt_request_id": "",
        }
        sent = pool.orchestrator.answer_question.await_args.args[0]
        assert sent.task_id == TASK
        assert sent.question_id == "q-1"
        assert sent.answer == "the-code"
        assert sent.prompt_request_id == "prid-abc"

    async def test_newest_question_wins_when_an_id_repeats(self) -> None:
        """Re-sending a prompt raises a fresh card; the live turn is the last one."""
        app, pool = _make_app(messages=[
            _question_row("q-1", "prid-old"),
            _question_row("q-1", "prid-new"),
        ])
        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": "x"},
            )
        assert r.status_code == 200
        sent = pool.orchestrator.answer_question.await_args.args[0]
        assert sent.prompt_request_id == "prid-new"

    async def test_unknown_question_is_404_not_a_silent_success(self) -> None:
        app, pool = _make_app(messages=[_question_row("q-other", "prid-1")])
        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": "x"},
            )
        assert r.status_code == 404
        pool.orchestrator.answer_question.assert_not_awaited()

    async def test_a_question_whose_turn_ended_is_refused(self) -> None:
        """ADR-043 I3: the persisted terminal row is the oracle.

        Measured 2026-07-29: the orchestrator accepts the signal regardless
        (``delivered`` reports receipt, not readership) and the AGENT drops it as
        a "late reply" one hop away, where no user ever sees it. Deciding here is
        what turns a dead card into an honest one."""
        app, pool = _make_app(messages=[
            _question_row("q-1", "prid-1"),
            _terminal_row("prid-1"),
        ])
        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": "x"},
            )
        assert r.status_code == 409
        assert "no longer" in r.json()["detail"].lower()
        # Never bother the orchestrator with an answer nobody awaits.
        pool.orchestrator.answer_question.assert_not_awaited()

    async def test_an_errored_turn_counts_as_ended(self) -> None:
        app, _ = _make_app(messages=[
            _question_row("q-1", "prid-1"),
            _terminal_row("prid-1", kind="error"),
        ])
        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": "x"},
            )
        assert r.status_code == 409

    async def test_a_dispatch_lost_terminal_does_not_seal_the_card(self) -> None:
        """``dispatch_lost`` says "we cannot tell" — it is not proof of an end.

        Observed 2026-08-18 (tasks 836b87d2 / b3e3e78c): a transport deadline
        exhausted the dispatch retries while BOTH agents sat parked on the very
        questions whose cards this row then sealed. The agents were alive and
        waiting; the only thing that had given up was the orchestrator's
        re-dispatch loop. Refusing here removed the one control that could
        unblock them, permanently, and left re-typing the answer as a new
        message as the only way out.

        Letting it through is what makes the uncertainty resolvable: the
        orchestrator ASKS the agent, and the agent's answer — delivered, or no
        runner at all — is what the person is finally told. Sealing here would
        replace a question that has an answer with a guess that does not.
        """
        app, pool = _make_app(messages=[
            _question_row("q-1", "prid-1"),
            _dispatch_terminal_row("prid-1", "dispatch_lost"),
        ])
        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": "yes, proceed"},
            )
        assert r.status_code == 200
        assert (
            pool.orchestrator.answer_question.await_args.args[0].prompt_request_id
            == "prid-1"
        )

    async def test_a_dispatch_failed_terminal_still_seals_the_card(self) -> None:
        """The other verdict is evidence: ``dispatch_failed`` is only written
        when a live gateway refused every attempt, so nothing is running and
        nobody is waiting for this answer."""
        app, pool = _make_app(messages=[
            _question_row("q-1", "prid-1"),
            _dispatch_terminal_row("prid-1", "dispatch_failed"),
        ])
        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": "x"},
            )
        assert r.status_code == 409
        pool.orchestrator.answer_question.assert_not_awaited()

    async def test_a_real_terminal_after_dispatch_lost_seals_the_card(self) -> None:
        """The inconclusive row is not a licence to ignore a later conclusive
        one: whichever terminal the turn ends up with is the one that counts."""
        app, pool = _make_app(messages=[
            _question_row("q-1", "prid-1"),
            _dispatch_terminal_row("prid-1", "dispatch_lost"),
            _terminal_row("prid-1"),
        ])
        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": "x"},
            )
        assert r.status_code == 409
        pool.orchestrator.answer_question.assert_not_awaited()

    async def test_a_terminal_row_from_another_turn_does_not_close_this_one(
        self,
    ) -> None:
        """Turns interleave in one transcript; only this turn's ending counts."""
        app, _ = _make_app(messages=[
            _terminal_row("prid-older"),
            _question_row("q-1", "prid-1"),
            _terminal_row("prid-older"),
        ])
        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": "x"},
            )
        assert r.status_code == 200

    async def test_a_re_raised_question_reopens_it(self) -> None:
        """Re-sending the prompt raises a fresh card; the earlier turn's ending
        must not condemn the new one."""
        app, pool = _make_app(messages=[
            _question_row("q-1", "prid-old"),
            _terminal_row("prid-old"),
            _question_row("q-1", "prid-new"),
        ])
        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": "x"},
            )
        assert r.status_code == 200
        assert pool.orchestrator.answer_question.await_args.args[0].prompt_request_id == "prid-new"

    async def test_an_empty_answer_is_allowed(self) -> None:
        """The wire protocol permits it (a bare acknowledgement)."""
        app, pool = _make_app(messages=[_question_row("q-1", "prid-1")])
        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": ""},
            )
        assert r.status_code == 200
        assert pool.orchestrator.answer_question.await_args.args[0].answer == ""

    async def test_the_answer_is_persisted_for_the_transcript(self) -> None:
        app, pool = _make_app(messages=[_question_row("q-1", "prid-1")])
        async with _client(app) as c:
            await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": "the-code"},
            )
        # Fire-and-forget — let the scheduled write run.
        await asyncio.sleep(0)
        pool.state.append_chat_message.assert_awaited()
        row = pool.state.append_chat_message.await_args.args[0].message
        assert row.kind == "question_answered"
        assert row.prompt_request_id == "prid-1"
        assert row.content == "the-code"

    async def test_a_foreign_task_is_hidden_as_404(self) -> None:
        app, pool = _make_app(messages=[_question_row("q-1", "prid-1")])
        pool.state.get_task = AsyncMock(
            return_value=_GetTaskResp(_Task(user_id="someone-else")),
        )
        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": "x"},
            )
        assert r.status_code == 404
        pool.orchestrator.answer_question.assert_not_awaited()

    async def test_orchestrator_failure_surfaces(self) -> None:
        app, _ = _make_app(
            messages=[_question_row("q-1", "prid-1")],
            answer_exc=GRPCError(grpclib.const.Status.UNAVAILABLE, "down"),
        )
        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": "x"},
            )
        assert r.status_code >= 400


@pytest.mark.asyncio
class TestTheAnswerSurvivesADeadTurn:
    """What the agent says about the answer is what the person is told.

    Until 2026-08-20 nothing here was possible to write: the orchestrator
    reported "the workflow accepted the signal" under the name ``delivered``,
    so the agent's real verdict — ``delivered=false``, "no active runner, late
    reply ignored" — had no way to reach this layer. A person answered a card
    whose runner had been dead for two days, saw a green tick, and waited.
    """

    async def test_a_dead_turn_turns_the_answer_into_a_new_one(self) -> None:
        app, pool = _make_app(
            messages=[
                _question_row("q-1", "prid-1"),
                _dispatch_terminal_row("prid-1", "dispatch_lost"),
            ],
            answer_resp=_AnswerResp(
                outcome=int(ProtoDeliveryOutcome.NO_LISTENER),
                detail="the workspace agent has no runner executing this turn",
            ),
        )
        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": "use subscribed_users"},
            )

        assert r.status_code == 200
        assert r.json() == {
            "delivered": False,
            "resumed": True,
            "prompt_request_id": "prid-resumed",
        }
        submitted = pool.orchestrator.submit_user_prompt.await_args.args[0]
        # The answer rides verbatim inside a message that says why it arrives
        # without the question: the session that asked it is gone.
        assert "use subscribed_users" in submitted.message
        assert submitted.message == resumed_turn_prompt("use subscribed_users")

    async def test_the_resumed_answer_says_so_in_the_transcript(self) -> None:
        app, pool = _make_app(
            messages=[_question_row("q-1", "prid-1")],
            answer_resp=_AnswerResp(
                outcome=int(ProtoDeliveryOutcome.NO_LISTENER),
            ),
        )
        async with _client(app) as c:
            await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": "x"},
            )
        await asyncio.sleep(0)

        row = pool.state.append_chat_message.await_args.args[0].message
        payload = json.loads(row.payload_json)
        assert payload["question_id"] == "q-1"
        assert payload["resumed_as_new_turn"] is True
        assert payload["resumed_prompt_request_id"] == "prid-resumed"

    async def test_an_unreachable_agent_starts_nothing_and_records_nothing(
        self,
    ) -> None:
        """UNKNOWN is not NO_LISTENER.

        The runner may be alive and parked on this very question — an agent
        that restarts reattaches to its in-flight turns. A fresh turn here
        would put a second worker into the same stand, and an "answered" row
        would claim something nobody verified.
        """
        app, pool = _make_app(
            messages=[_question_row("q-1", "prid-1")],
            answer_resp=_AnswerResp(
                outcome=int(ProtoDeliveryOutcome.UNREACHABLE),
                detail="no agent connected for vm_id=vm-1",
            ),
        )
        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": "x"},
            )
        await asyncio.sleep(0)

        assert r.status_code == 503
        assert "no agent connected" in r.json()["detail"]
        pool.orchestrator.submit_user_prompt.assert_not_awaited()
        pool.state.append_chat_message.assert_not_awaited()

    async def test_a_gone_task_is_refused_not_resumed(self) -> None:
        app, pool = _make_app(
            messages=[_question_row("q-1", "prid-1")],
            answer_resp=_AnswerResp(
                outcome=int(ProtoDeliveryOutcome.TASK_GONE),
                detail="this task is archived",
            ),
        )
        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": "x"},
            )
        await asyncio.sleep(0)

        assert r.status_code == 409
        pool.orchestrator.submit_user_prompt.assert_not_awaited()
        pool.state.append_chat_message.assert_not_awaited()

    async def test_a_sign_in_code_is_never_re_sent_as_a_message(self) -> None:
        """The one answer that must not become a chat row.

        A sign-in card is answered with a live OAuth code. Re-sending it as an
        ordinary message would persist a credential in the task transcript and
        hand it to the agent as prose — and it would not even work, since the
        code only means anything to the token exchange the dead runner held.
        """
        app, pool = _make_app(
            messages=[_reauth_row("q-1", "prid-1")],
            answer_resp=_AnswerResp(
                outcome=int(ProtoDeliveryOutcome.NO_LISTENER),
            ),
        )
        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": "abc123#def456"},
            )
        await asyncio.sleep(0)

        assert r.status_code == 409
        assert "sign-in" in r.json()["detail"].lower()
        pool.orchestrator.submit_user_prompt.assert_not_awaited()
        pool.state.append_chat_message.assert_not_awaited()

    async def test_a_capped_task_refuses_the_resuming_turn(self) -> None:
        """The resume rides the ordinary submit road, so it meets the ordinary
        budget gate — an answer must not be a way around the cap."""
        app, pool = _make_app(
            messages=[_question_row("q-1", "prid-1")],
            answer_resp=_AnswerResp(
                outcome=int(ProtoDeliveryOutcome.NO_LISTENER),
            ),
        )
        pool.state.get_task = AsyncMock(
            return_value=_GetTaskResp(
                _Task(backend_config_json=json.dumps({"token_caps": {"input_tokens": 100}})),
            ),
        )
        pool.state.get_task_token_summary = AsyncMock(
            return_value=GetTaskTokenSummaryResponse(input_tokens=200),
        )
        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/answer-question",
                json={"question_id": "q-1", "answer": "x"},
            )
        await asyncio.sleep(0)

        assert r.status_code == 409
        assert r.json()["detail"]["error"] == "budget_exceeded"
        pool.orchestrator.submit_user_prompt.assert_not_awaited()
        pool.state.append_chat_message.assert_not_awaited()
