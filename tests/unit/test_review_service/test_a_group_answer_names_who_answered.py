"""A group's answer comes back in the worker's envelope, and the judge opens it (ADR-166, ADR-169).

The host worker hands back the reply VERBATIM beside the models its CLI's endpoint said
answered (`wrap_review_answer`, since contract v9) and how many rule bodies reached its prompt
(since v10). The judge is the one place review-service opens that envelope: the reply goes on
to be read exactly as before, and who answered rides beside it on the `GroupJudgement` to the
ledger. The groups here name no rules, so every honest answer says it read none.

The replies below are built by the SAME function the worker calls, so a change to the
envelope's shape changes both halves of this test together — the fixture cannot hold a
belief about the worker's output that the worker does not.
"""

from __future__ import annotations

import pytest
from ai_council_shared.agent_job_contract import AGENT_JOB_CONTRACT_VERSION, wrap_review_answer
from ai_council_shared.workflows.review_groups import ReviewGroupOutcome

from .test_a_dead_transport_is_a_reason_not_an_exception import (
    _ADDRESS,
    _Client,
    _group,
    _judge,
)

_REPLY = '{"findings": [], "examined": [{"file": "src/api/a.py", "verdict": "reviewed"}]}'


@pytest.mark.asyncio
async def test_the_reply_reaches_the_reader_verbatim_with_who_answered() -> None:
    client = _Client([
        ReviewGroupOutcome(
            anchor="src/api",
            reply=wrap_review_answer(_REPLY, ["qwen3-coder-plus"], rules_read=0),
        ),
        ReviewGroupOutcome(anchor="src/web", reply=wrap_review_answer(_REPLY, [], rules_read=0)),
    ])

    judgements = await _judge(client)(
        [_group("src/api"), _group("src/web")], address=_ADDRESS, rules_project_id="pid",
    )

    assert [(j.reply, j.answered_by, j.reason) for j in judgements] == [
        (_REPLY, ("qwen3-coder-plus",), ""),
        (_REPLY, (), ""),
    ]


@pytest.mark.asyncio
async def test_a_reply_outside_the_envelope_fails_its_group_by_name() -> None:
    """A worker older than the envelope refuses a newer group, so a bare reply means the
    halves disagree — read as "nobody named a model", it would switch the check off unseen."""
    client = _Client([
        ReviewGroupOutcome(anchor="src/api", reply=_REPLY),
        ReviewGroupOutcome(
            anchor="src/web",
            reply=wrap_review_answer(_REPLY, ["claude-sonnet-5"], rules_read=0),
        ),
    ])

    judgements = await _judge(client)(
        [_group("src/api"), _group("src/web")], address=_ADDRESS, rules_project_id="pid",
    )

    assert judgements[0].reply == ""
    assert f"v{AGENT_JOB_CONTRACT_VERSION}" in judgements[0].reason
    assert "agent-job worker" in judgements[0].reason, "the cause must say what to update"
    # The neighbour's answer is its own: one group's broken envelope costs one group.
    assert (judgements[1].reply, judgements[1].answered_by) == (_REPLY, ("claude-sonnet-5",))


@pytest.mark.asyncio
async def test_a_group_that_failed_stays_a_failure() -> None:
    client = _Client([ReviewGroupOutcome(anchor="src/api", reason="nobody took this group")])

    judgements = await _judge(client)(
        [_group("src/api")], address=_ADDRESS, rules_project_id="pid",
    )

    assert [(j.reply, j.answered_by, j.reason) for j in judgements] == [
        ("", (), "nobody took this group"),
    ]
