"""A review group's answer travels in an envelope: the reply verbatim, and who answered it
(contract v9, ADR-166).

One module holds both halves — the host worker wraps, review-service unwraps — so the two
cannot disagree about the shape. The reply stays byte for byte what the model's run
produced: the envelope ADDS the models the gateway named, and never reshapes the answer.

A reply that is not an envelope is refused, not read as "nobody said": in a consistent
deployment it cannot happen (a worker older than v9 refuses a v9 group before running
it), so one arriving means the two halves disagree, and reading it as "nobody named a
model" would switch the check off on exactly the installation that needs it.
"""

from __future__ import annotations

import json

import pytest
from ai_council_shared.agent_job_contract import (
    AGENT_JOB_CONTRACT_VERSION,
    REVIEW_ANSWERED_BY_KEY,
    REVIEW_REPLY_KEY,
    REVIEW_RULES_READ_KEY,
    WORKER_UPDATE_HINT,
    ReviewAnswer,
    ReviewAnswerEnvelopeError,
    unwrap_review_answer,
    wrap_review_answer,
)

_REPLY = '{"findings": [{"file": "a.py", "quote": "x", "comment": "y"}], "examined": []}'


def test_the_reply_comes_back_byte_for_byte_beside_who_answered() -> None:
    wrapped = wrap_review_answer(
        _REPLY, ["qwen3-max", "qwen3-coder-plus", "qwen3-max"], rules_read=2,
    )

    assert unwrap_review_answer(wrapped) == ReviewAnswer(
        _REPLY, ("qwen3-coder-plus", "qwen3-max"), 2,
    )
    assert set(json.loads(wrapped)) == {
        REVIEW_REPLY_KEY, REVIEW_ANSWERED_BY_KEY, REVIEW_RULES_READ_KEY,
    }


def test_nobody_named_is_carried_as_nobody() -> None:
    assert unwrap_review_answer(wrap_review_answer(_REPLY, [], rules_read=0)) == ReviewAnswer(
        _REPLY, (), 0,
    )


@pytest.mark.parametrize(
    "text",
    [
        _REPLY,  # a bare reply — a worker that predates the envelope
        "Findings reported.",  # prose
        json.dumps({REVIEW_REPLY_KEY: _REPLY}),  # half an envelope
        json.dumps({REVIEW_ANSWERED_BY_KEY: []}),
        json.dumps({REVIEW_REPLY_KEY: 5, REVIEW_ANSWERED_BY_KEY: []}),
        json.dumps({REVIEW_REPLY_KEY: _REPLY, REVIEW_ANSWERED_BY_KEY: "qwen3-max"}),
        json.dumps({REVIEW_REPLY_KEY: _REPLY, REVIEW_ANSWERED_BY_KEY: [7]}),
        # A whole v9 envelope: who answered, and not a word on what it read (ADR-169).
        json.dumps({REVIEW_REPLY_KEY: _REPLY, REVIEW_ANSWERED_BY_KEY: ["qwen3-max"]}),
    ],
)
def test_anything_else_is_refused_naming_the_contract(text: str) -> None:
    with pytest.raises(ReviewAnswerEnvelopeError) as raised:
        unwrap_review_answer(text)

    assert f"v{AGENT_JOB_CONTRACT_VERSION}" in str(raised.value)
    assert WORKER_UPDATE_HINT in str(raised.value)


def test_the_envelope_is_the_contract_that_bumped_the_version() -> None:
    """A v8 worker would hand back the bare reply and the reader would refuse every group
    — the bump is what turns that into a refusal before a model is spent."""
    assert AGENT_JOB_CONTRACT_VERSION >= 9  # noqa: PLR2004 — the version the envelope arrived in
