"""A ticket the project's graph does not hold is never handed to the distillation agent.

2026-09-30 to 2026-10-01 on the stand: 807 tickets of Q00/ouroboros had a record and no graph node
(the batch-write skew). The worker read each one through the gateway to stage its attachments, got
404, and handed it to `claude -p` anyway. The agent asked `get_ticket` — the same gateway route, the
same token — got the same 404, reached for `list_tickets` (refused), and either failed the ticket
(~$0.15 a batch, #22 more than 13 times) or wrote a note from the subject line and code search and
reported it `distilled` (15 tickets), which no later sweep would ever distil again.

The staging read IS the agent's read — same door, same credential — so its 404 is the agent's
answer, known before the agent costs anything. Only a 404 is that proof: "no response" or a 5xx
says nothing about the ticket, and such a ticket still goes to the agent (the control below).
"""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest
from agent_job_worker import agent_runner
from agent_job_worker.activities import ticket_distill as mod
from agent_job_worker.agent_runner import AgentOutcome
from ai_council_shared.agent_job_contract import TicketDistillInput

_TICKETS = [
    {"external_id": "22", "subject": "[Story 0.1] Project Initialization with uv"},
    {"external_id": "25", "subject": "[Story 0.4] Configuration"},
]


def _gateway(statuses: dict[str, int]) -> Any:  # noqa: ANN401
    """The gateway's ticket detail route: each ticket answers its status, a readable one its body."""

    def http_get(url: str, _token: str, _timeout: float) -> tuple[int, bytes]:
        external_id = url.rstrip("/").rsplit("/", 1)[-1]
        status = statuses.get(external_id, 404)
        if status != 200:
            return status, b""
        return 200, json.dumps({"external_id": external_id, "attachments": []}).encode()

    return http_get


def _agent(prompts: list[str], results: list[dict[str, Any]]) -> Any:  # noqa: ANN401
    async def spawn(**kwargs: Any) -> AgentOutcome:  # noqa: ANN401
        prompts.append(kwargs["prompt"])
        text = json.dumps({"results": results})
        line = {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}
        return AgentOutcome(ok=True, stdout=json.dumps(line) + "\n")

    return spawn


async def _distill() -> list[Any]:
    return await mod.run_ticket_distill(TicketDistillInput(
        project_id="73943a1b", source_id="src-1", provider="github",
        mcp_token="owner-token", tickets=_TICKETS,
    ))


async def test_a_batch_the_graph_holds_none_of_costs_no_agent_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prompts: list[str] = []
    monkeypatch.setattr(mod, "_http_get", _gateway({}))
    monkeypatch.setattr(agent_runner, "_spawn_agent", _agent(prompts, []))

    results = await _distill()

    assert prompts == [], "claude -p was started for tickets the graph does not hold"
    assert [(r.external_id, r.status) for r in results] == [("22", "failed"), ("25", "failed")]
    for result in results:
        assert "not in this project's graph" in result.error
        assert "404" in result.error


async def test_only_the_tickets_the_graph_holds_reach_the_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prompts: list[str] = []
    monkeypatch.setattr(mod, "_http_get", _gateway({"25": 200}))
    monkeypatch.setattr(agent_runner, "_spawn_agent", _agent(prompts, [
        {"external_id": "25", "status": "distilled", "title": "Ticket #25: [Story 0.4] Configuration",
         "entries_written": 1, "knowledge_fqn": "73943a1b::knowledge/note/n25"},
    ]))

    results = await _distill()

    (prompt,) = prompts
    assert "external_id=25:" in prompt
    assert "external_id=22" not in prompt, "a ticket the graph does not hold was put in the queue"
    assert [(r.external_id, r.status) for r in results] == [("22", "failed"), ("25", "distilled")]


async def test_control_a_ticket_that_could_not_be_asked_still_reaches_the_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No response is not an answer about the ticket: the agent may still read it.
    prompts: list[str] = []
    monkeypatch.setattr(mod, "_http_get", _gateway({"22": 0, "25": 503}))
    monkeypatch.setattr(agent_runner, "_spawn_agent", _agent(prompts, [
        {"external_id": "22", "status": "distilled", "title": "Ticket #22: x", "entries_written": 0},
        {"external_id": "25", "status": "distilled", "title": "Ticket #25: y", "entries_written": 0},
    ]))

    results = await _distill()

    (prompt,) = prompts
    assert "external_id=22:" in prompt
    assert "external_id=25:" in prompt
    assert [r.status for r in results] == ["distilled", "distilled"]


async def test_the_log_names_the_ticket_it_could_not_read(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(mod, "_http_get", _gateway({"25": 503}))
    monkeypatch.setattr(agent_runner, "_spawn_agent", _agent([], []))

    with caplog.at_level(logging.INFO, logger=mod.__name__):
        await _distill()

    text = caplog.text
    assert "? (#" not in text, "a ticket-level failure has no file name to print"
    assert "#22:" in text
    assert "#25: the ticket could not be read (HTTP 503)" in text
