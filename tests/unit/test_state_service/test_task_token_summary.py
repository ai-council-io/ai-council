"""A task's tokens by kind, from its own history rows — what the token budget is checked against.

The rows are shaped by the writer the product uses (`ai_council_shared.prompt_events.tokens_payload`), not
restated here: a test row built by hand could carry a key the writer never writes.
"""
from __future__ import annotations

import dataclasses
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.agent.v1 import ModelTokens, TokenUsage
from ai_council_proto.ai_council.state.v1 import GetTaskTokenSummaryRequest, GetTaskTokenSummaryResponse
from ai_council_shared.prompt_events import tokens_payload
from state_service.servicer import StateServiceImpl
from state_service.token_summary import CAP_KINDS, TokenSummary, carry_spent_tokens, summarize


def _tokens(*models: ModelTokens, reported: bool = True) -> dict:
    return tokens_payload(TokenUsage(models=list(models), reported=reported))


def test_every_model_and_kind_of_every_terminal_is_summed_one_turn_each() -> None:
    """A turn has one terminal row, a completion or a failure; a failed turn spent what it spent."""
    rows = [
        ("turn_complete", _tokens(ModelTokens(model="claude-sonnet-5-5", input_tokens=10, output_tokens=100,
                                              cache_read_tokens=1000, cache_creation_tokens=50),
                                  ModelTokens(model="claude-haiku-4-5", output_tokens=7))),
        ("error", _tokens(ModelTokens(model="claude-sonnet-5-5", output_tokens=3))),
        ("turn_complete", _tokens()),  # a measured zero is a measured turn
        ("assistant_text", _tokens(ModelTokens(model="m", output_tokens=10**6))),  # not a terminal
    ]
    assert summarize(rows) == TokenSummary(input_tokens=10, output_tokens=110, cache_read_tokens=1000,
                                           cache_creation_tokens=50, turns_with_tokens=3, turns_without_tokens=0)


def test_a_turn_nobody_measured_is_counted_apart_never_as_zero() -> None:
    """A client too old to segment its spend, a row written before 2026-10-28 (a dollar figure, no tokens):
    the sums cannot include them, and the count says how many they leave out."""
    rows = [
        ("turn_complete", _tokens(reported=False)),
        ("turn_complete", None),  # payload->'tokens' of a row written as {"cost_usd": 0.12, ...}
        ("error", None),  # the gateway closed a turn whose agent it lost: it may have run
        ("turn_complete", _tokens(ModelTokens(model="m", output_tokens=5))),
    ]
    summary = summarize(rows)
    assert summary.output_tokens == 5 and summary.turns_with_tokens == 1 and summary.turns_without_tokens == 3


class TestASupersededTerminalKeepsWhatTheTurnSpent:
    """state-service keeps ONE terminal per turn and rewrites it in place when a later producer has a
    better-informed verdict; the gateway's and the orchestrator's verdicts measure nothing."""

    def test_a_failure_that_measured_nothing_keeps_the_agents_tokens(self) -> None:
        agent = {"message": "boom", "code": "claude_error", "tokens": _tokens(ModelTokens(model="m", input_tokens=9))}
        lost = {"message": "contact lost", "code": "dispatch_lost"}
        assert carry_spent_tokens(agent, lost) == {**lost, "tokens": agent["tokens"]}
        assert carry_spent_tokens(agent, None) == {"tokens": agent["tokens"]}

    def test_a_measured_verdict_is_taken_as_it_is_never_added(self) -> None:
        """A second measured terminal for one turn is the same run's terminal delivered again: adding
        would count it twice."""
        first = {"tokens": _tokens(ModelTokens(model="m", output_tokens=4))}
        again = {"session_id": "s", "tokens": _tokens(ModelTokens(model="m", output_tokens=4))}
        assert carry_spent_tokens(first, again) is again

    def test_nothing_measured_on_either_side_stays_as_written(self) -> None:
        lost = {"code": "agent_disconnected"}
        assert carry_spent_tokens({"code": "x"}, lost) is lost
        assert carry_spent_tokens(None, None) is None
        assert carry_spent_tokens({"tokens": _tokens(reported=False)}, lost) is lost


def test_the_cap_kinds_are_kinds_the_row_carries() -> None:
    row = _tokens(ModelTokens(model="m"))
    assert set(CAP_KINDS) <= set(row["models"][0]), "a cap on a kind the row never carries is never reached"


def test_the_response_declares_every_figure_the_summary_has() -> None:
    """The servicer builds the response from the summary's fields; a field the proto lacks would fail
    there, and one the summary lacks would read 0 forever."""
    assert {f.name for f in dataclasses.fields(TokenSummary)} == {
        f.name for f in dataclasses.fields(GetTaskTokenSummaryResponse)}


@pytest.mark.asyncio
class TestTheServicer:
    async def test_requires_task_id(self) -> None:
        impl = StateServiceImpl(MagicMock())
        with pytest.raises(grpclib.GRPCError) as exc:
            await impl.get_task_token_summary(GetTaskTokenSummaryRequest(task_id=""))
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_threads_the_task_and_maps_the_summary(self) -> None:
        repo = MagicMock()
        repo.get_task_token_summary = AsyncMock(return_value=TokenSummary(
            output_tokens=110, cache_read_tokens=1000, turns_with_tokens=2, turns_without_tokens=1))
        resp = await StateServiceImpl(repo).get_task_token_summary(GetTaskTokenSummaryRequest(task_id="task-1"))
        repo.get_task_token_summary.assert_awaited_once_with("task-1")
        assert (resp.output_tokens, resp.cache_read_tokens, resp.turns_with_tokens, resp.turns_without_tokens) == (
            110, 1000, 2, 1)
