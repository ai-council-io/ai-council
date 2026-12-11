"""The host worker says which model ANSWERED a review group, in the gateway's words (ADR-166).

The model a review is signed with is the one the project CHOSE; the one that wrote it is
whichever the ``claude`` CLI's endpoint ran. On Anthropic's API they are the same model.
On an installation whose CLI talks to its own gateway (``ANTHROPIC_BASE_URL``) they need
not be: a gateway that maps ``claude-sonnet-5`` to Qwen answers every review, and without
this every one of them is signed as Sonnet.

Measured on claude 2.1.281, 2026-09-24, against a recording gateway that answers as model
``capprobe``:

    --model claude-sonnet-5      sent to the gateway     claude-sonnet-5
                                 init.model              claude-sonnet-5   <- the request, echoed
                                 result.modelUsage keys  claude-sonnet-5   <- the request, echoed
                                 assistant message.model capprobe          <- the gateway's word

So the gateway's word lives in ONE place, and the two places that look like an answer only
repeat the question. The CLI also writes messages of its own — an unknown model, a
refused request — and names their model ``<synthetic>``; that is not a model that answered.

The two streams under ``streams/`` are those runs, verbatim except for the ``init`` event,
which is trimmed of the host's paths and inventory (none of it is read here).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from agent_job_worker import agent_runner
from agent_job_worker.activities import review
from agent_job_worker.agent_runner import answering_models, run_agent
from ai_council_shared.agent_job_contract import unwrap_review_answer
from ai_council_shared.self_correct import CorrectedResult

from .test_a_review_group_judges_only_what_it_was_given import _group

_STREAMS = Path(__file__).parent / "streams"


def _captured(name: str) -> str:
    return (_STREAMS / name).read_text(encoding="utf-8")


def _assistant(model: str, text: str = "ok") -> str:
    return json.dumps({
        "type": "assistant",
        "message": {"model": model, "role": "assistant",
                    "content": [{"type": "text", "text": text}]},
    })


class TestTheModelThatAnswered:
    def test_is_the_one_the_gateway_named_not_the_one_asked_for(self) -> None:
        stdout = _captured("gateway_named_another_model.jsonl")
        # The control: the request's echo IS in this stream, so a reader that took the
        # first `model` it met would answer claude-sonnet-5 here — and be wrong.
        assert '"model": "claude-sonnet-5"' in stdout

        assert answering_models(stdout) == ("capprobe",)

    def test_a_message_the_cli_wrote_itself_names_no_model(self) -> None:
        stdout = _captured("cli_wrote_a_synthetic_message.jsonl")
        assert '"<synthetic>"' in stdout, "the fixture stopped carrying the case"

        assert answering_models(stdout) == ()

    def test_one_model_speaking_many_times_is_named_once(self) -> None:
        stdout = "\n".join([_assistant("qwen3-coder-plus", "a"), _assistant("qwen3-coder-plus", "b")])

        assert answering_models(stdout) == ("qwen3-coder-plus",)

    def test_two_models_are_both_named_in_a_stable_order(self) -> None:
        """A gateway that balances across backends: both answered, and both are said."""
        stdout = "\n".join([_assistant("qwen3-max"), _assistant("qwen3-coder-plus")])

        assert answering_models(stdout) == ("qwen3-coder-plus", "qwen3-max")

    @pytest.mark.parametrize("stdout", ["", "not json at all\n", '{"type": "result"}\n'])
    def test_a_stream_with_no_answer_names_nobody(self, stdout: str) -> None:
        assert answering_models(stdout) == ()

    def test_a_torn_line_is_skipped_rather_than_fatal(self) -> None:
        stdout = '{"type": "assist\n' + _assistant("qwen3-max") + "\n"

        assert answering_models(stdout) == ("qwen3-max",)


class _FakeProc:
    def __init__(self, stdout: str) -> None:
        self._stdout = stdout.encode()
        self.returncode = 0
        self.pid = 0

    async def communicate(self, _stdin: bytes | None = None) -> tuple[bytes, bytes]:
        return self._stdout, b""

    def kill(self) -> None: ...

    async def wait(self) -> int:
        return 0


def _first_rejected(stdout: str) -> tuple[str | None, str | None]:
    """Refuse the first run's answer, take the second's — one correction, two attempts."""
    if "first" in stdout:
        return None, "the first answer is refused so the correction runs"
    return stdout, None


@pytest.mark.asyncio
class TestTheRunnerCollectsWhoAnswered:
    async def test_from_the_real_stream_the_cli_writes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def fake_exec(*_a: Any, **_k: Any) -> _FakeProc:  # noqa: ANN401
            return _FakeProc(_captured("gateway_named_another_model.jsonl"))

        monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", fake_exec)
        answered: list[str] = []

        await run_agent(
            claude_binary="claude", model="claude-sonnet-5", cwd="/tmp", prompt="p",
            timeout_seconds=30, validate=lambda s: (s, None), correct=None,
            answered_by_out=answered,
        )

        assert answered == ["capprobe"]

    async def test_every_attempt_that_shaped_the_answer_is_named(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A correction is shown the rejected answer, so both attempts wrote the result."""
        stdouts = iter([_assistant("qwen3-max", "first"), _assistant("qwen3-coder-plus", "second")])

        async def fake_exec(*_a: Any, **_k: Any) -> _FakeProc:  # noqa: ANN401
            return _FakeProc(next(stdouts) + "\n")

        monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", fake_exec)
        answered: list[str] = []

        result = await run_agent(
            claude_binary="claude", model="m", cwd="/tmp", prompt="p", timeout_seconds=300,
            validate=_first_rejected, correct=agent_runner.REGENERATE,
            answered_by_out=answered,
        )

        assert result.attempts == 2  # noqa: PLR2004 — one answer and its correction
        assert answered == ["qwen3-max", "qwen3-coder-plus"]


@pytest.mark.asyncio
class TestTheReviewActivityHandsBackWhoAnswered:
    async def test_the_reply_travels_verbatim_beside_the_models_that_wrote_it(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        reply = json.dumps({"findings": [], "examined": [
            {"file": "api/gateway.py", "verdict": "reviewed"},
        ]})

        async def fake_run_agent(**kwargs: Any) -> CorrectedResult:  # noqa: ANN401
            kwargs["answered_by_out"].append("qwen3-coder-plus")
            return CorrectedResult(value=reply, attempts=1)

        monkeypatch.setattr(review.agent_runner, "run_agent", fake_run_agent)

        returned = await review.run_review_group(_group())

        answer = unwrap_review_answer(returned)
        assert (answer.reply, answer.answered_by) == (reply, ("qwen3-coder-plus",))

    async def test_a_gateway_that_named_nobody_is_handed_back_as_nobody(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Empty is a fact the reader keeps apart from "the chosen model answered"."""
        async def fake_run_agent(**_kwargs: Any) -> CorrectedResult:  # noqa: ANN401
            return CorrectedResult(value='{"findings": []}', attempts=1)

        monkeypatch.setattr(review.agent_runner, "run_agent", fake_run_agent)

        returned = await review.run_review_group(_group())

        answer = unwrap_review_answer(returned)
        assert (answer.reply, answer.answered_by) == ('{"findings": []}', ())
