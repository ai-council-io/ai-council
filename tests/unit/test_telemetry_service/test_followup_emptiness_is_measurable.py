"""The follow-up metric can only judge a search whose emptiness was recorded (AM-4.1).

`detect_followups` excludes a pair whose first search came back empty, because that is
the index failing rather than the answer failing. It can only apply that exclusion when
the call's `result_fingerprint` carries an `empty` key. A query tool whose extractor
does not emit one is not merely unmeasured — every one of its calls lands in
`unmeasurable`, so the tool silently drops out of both halves of the rate while the
panel keeps rendering a confident number for everything else.

The expectation is derived from BOTH sides of the seam and restated on neither:
the subject set comes from `followup.QUERY_TOOLS` (the consumer), the extractor comes
from `fingerprints.result_extractor_for` (the producer). Adding a query tool, or
re-pointing an existing one at an extractor that replaces the baseline instead of
refining it, fails here without anyone having to remember this file exists.

Precedent for why this needs a gate at all: `_task_note_result` and `_rationale_result`
return their own dict wholesale rather than going through `_refine`, so `read_task_note`,
`write_task_note` and `why_was_chosen` have no `empty`, `chars` or `degraded` at all
(audit item AF-10). None of the three is a query tool today, which is the only reason
the follow-up metric is not already blind to them.
"""

from __future__ import annotations

import pytest
from ai_council_telemetry.storage.followup import QUERY_TOOLS
from mcp_server.telemetry.fingerprints import RESULT_REGISTRY, result_extractor_for

#: A plausible non-empty tool answer. The extractors read markup out of a string, so a
#: string is what they must be handed; the specific tags do not matter to this gate.
_SAMPLE_ANSWER = '<results count="2"><item fqn="a"/><item fqn="b"/></results>'


@pytest.mark.parametrize("tool_name", sorted(QUERY_TOOLS))
def test_every_query_tool_records_whether_its_answer_was_empty(tool_name: str) -> None:
    fingerprint = result_extractor_for(tool_name)(_SAMPLE_ANSWER)
    assert "empty" in fingerprint, (
        f"{tool_name} is a query tool, so the follow-up detector must be able to tell "
        f"an empty answer from a useful one — but its extractor emits "
        f"{sorted(fingerprint)}. An extractor must REFINE the baseline (see `_refine`), "
        f"never replace it."
    )


@pytest.mark.parametrize("tool_name", sorted(QUERY_TOOLS))
def test_the_emptiness_signal_actually_discriminates(tool_name: str) -> None:
    """Present is not enough: a key hardwired to one value measures nothing.

    Without this, an extractor returning `{"empty": False}` unconditionally would pass
    the check above while making the exclusion above it dead.
    """
    extractor = result_extractor_for(tool_name)
    assert extractor(_SAMPLE_ANSWER)["empty"] is False
    assert extractor("")["empty"] is True, (
        f"{tool_name} reports the same emptiness for an answer and for nothing at all"
    )


def test_the_subject_set_is_not_silently_empty() -> None:
    """A parametrised gate over an empty set is a green test that checks nothing."""
    assert QUERY_TOOLS
    assert RESULT_REGISTRY, "the extractor registry is the producer side of this seam"
