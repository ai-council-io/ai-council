"""Every reason the sweep raises a request for is said to the reviewer in words (KC-3.1).

The sweep names a request's reasons (`claim_reviews.REASON_*`, graph-service); the host worker tells
the reviewer why a task was set through `knowledge_review._REASON_WORDS` (packages/shared). Nothing
connected the two: a reason added to the sweep without words reached the reviewer as its bare code —
"Asked because: old_base." — under an instruction that never mentions it. The population is derived
from the producer, so the next reason fails here by name.

Retired reasons are not asked: no sweep raises them, and the requests left with them alone are closed
(`RETIRED_REASONS`). The panel's words are another gate's (`test_every_review_reason_reaches_the_screen`).

WHAT IT CANNOT SEE: whether the words are right — `test_the_knowledge_reviewer_is_given_a_task.py`
holds the sentences a task renders.
"""

from __future__ import annotations

from ai_council_shared import knowledge_review
from graph_service.domain import claim_reviews


def _live_reasons() -> dict[str, str]:
    return {
        name: value for name, value in vars(claim_reviews).items()
        if name.startswith("REASON_") and isinstance(value, str) and value not in claim_reviews.RETIRED_REASONS
    }


def test_the_producer_s_vocabulary_is_read() -> None:
    """The positive control: reasons the sweep raises today are in the population, retired ones not."""
    reasons = _live_reasons()
    assert {"REASON_CODE_CHANGED", "REASON_OLD_BASE", "REASON_SIMILAR_ENTRY"} <= set(reasons), reasons
    assert "REASON_NEVER_CHECKED" not in reasons


def test_every_live_reason_has_words_for_the_reviewer() -> None:
    missing = {name: value for name, value in _live_reasons().items() if value not in knowledge_review._REASON_WORDS}  # noqa: SLF001
    assert not missing, (
        f"reasons the sweep raises with no words for the reviewer: {missing} — the task would say "
        "«Asked because: <code>» (packages/shared/src/ai_council_shared/knowledge_review.py, _REASON_WORDS)"
    )


def test_the_old_base_is_one_word_on_both_sides() -> None:
    """The workflow decides «no diff» by the shared word; the sweep raises by its own."""
    assert knowledge_review.REASON_OLD_BASE == claim_reviews.REASON_OLD_BASE
