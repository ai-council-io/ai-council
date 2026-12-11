"""An answer is recorded with the parts of the reviewer that gave it (KR-18, KR-65).

`claim_review_queue.ANSWER_CYPHER` writes ``r.answered_by_part``, and a new calibration set carries an
old answer only when every part named there is unchanged (`claim_review_calibration._answered_by_unchanged_parts`).
The parts are `knowledge_review.answering_parts` of the request's task and the tier that answered — the
one rule, rendered into the statement, so graph-service cannot name a part the worker never sent. On a
real Neo4j the effect is held by `tests/integration/test_the_reviewer_is_measured_on_the_code_task_neo4j.py`.
"""

from __future__ import annotations

import json

import pytest
from ai_council_shared.agent_job_contract import (
    KNOWLEDGE_REVIEW_TASK_CODE,
    KNOWLEDGE_REVIEW_TASK_PAIR,
    TIER_AGENT,
    TIER_SHORT,
)
from ai_council_shared.knowledge_review import answering_parts
from graph_service.domain.claim_review_queue import ANSWER_CYPHER

pytestmark = pytest.mark.requirement("R-KR-20")


@pytest.mark.parametrize("task", [KNOWLEDGE_REVIEW_TASK_CODE, KNOWLEDGE_REVIEW_TASK_PAIR])
@pytest.mark.parametrize("tier", [TIER_SHORT, TIER_AGENT])
def test_each_task_and_tier_is_written_with_the_parts_the_shared_rule_names(task: str, tier: str) -> None:
    branch = (
        f"WHEN coalesce(r.task, '{KNOWLEDGE_REVIEW_TASK_CODE}') = '{task}' AND row.tier = '{tier}' "
        f"THEN {json.dumps(list(answering_parts(task, tier)))}"
    )

    assert branch in ANSWER_CYPHER


def test_an_agent_s_code_answer_is_not_said_to_have_passed_the_short_call() -> None:
    """The record of KR-18 wrote ['short_code', 'agent'] for every agent answer: true while the agent
    answered only what the short call escalated, false since KR-65 — and an answer recorded so could
    never be carried, because no set fingerprints `short_code` any more."""
    assert "['short_code', 'agent']" not in ANSWER_CYPHER
    assert '["short_code", "agent"]' not in ANSWER_CYPHER
