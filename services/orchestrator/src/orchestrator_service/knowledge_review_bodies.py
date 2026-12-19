"""Attach the staged bodies a knowledge review can safely read."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_COULD_NOT_REVIEW, KNOWLEDGE_REVIEW_TASK_PAIR
from ai_council_shared.knowledge_review import ENTRY_MAX_CHARS, oversized_reason

from orchestrator_service.activities.knowledge_review import OUTCOME_UNREACHED, StagedBody

if TYPE_CHECKING:
    from ai_council_shared.agent_job_contract import KnowledgeReviewItem

    from orchestrator_service.workflows.knowledge_review import _Review


def place_bodies(
    review: _Review, items: list[KnowledgeReviewItem], bodies: dict[str, StagedBody], *, pin_pair: bool,
) -> list[KnowledgeReviewItem]:
    return [item for item in items if _place_bodies(review, item, bodies, pin_pair=pin_pair)]


def _place_bodies(
    review: _Review, item: KnowledgeReviewItem, bodies: dict[str, StagedBody], *, pin_pair: bool,
) -> bool:
    """Point the task at its staged texts, or record why it cannot be sent."""
    pair = item.task == KNOWLEDGE_REVIEW_TASK_PAIR
    names = [(item.entry_fqn, item.current_hash)]
    if pair:
        names.append((item.other_entry_fqn, item.other_entry_hash))
    for fqn, expected in names:
        body = bodies.get(fqn)
        if body is None:
            review.fail([item], f"the body of {fqn} was not staged, and nothing said why")
            return False
        if body.unreadable:
            review.fail([item], body.unreadable)
            return False
        if body.known_answer_lost:
            # A calibration fixture without a known answer must never be scored (KC-2.36).
            review.put(item, KNOWLEDGE_REVIEW_COULD_NOT_REVIEW, cause=body.known_answer_lost)
            return False
        if body.chars > ENTRY_MAX_CHARS:
            review.put(item, KNOWLEDGE_REVIEW_COULD_NOT_REVIEW, cause=oversized_reason(body.chars))
            return False
        if pin_pair and pair and expected and expected != body.content_hash:
            review.put(item, OUTCOME_UNREACHED, cause="a pair text changed after the lease; review it on a new lease")
            return False
    entry, other = bodies[item.entry_fqn], bodies.get(item.other_entry_fqn, StagedBody())
    item.body_ref, item.entry_program_status = entry.body_ref, entry.program_status
    item.other_body_ref, item.other_entry_program_status = other.body_ref, other.program_status
    return True
