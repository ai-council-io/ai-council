"""`MAX_ANCHORS` may bound the work; it may not do it in silence (AF-104).

## The defect this pins

The graph half anchors at most `MAX_ANCHORS` of the identifiers a question names, and said
nothing about the rest. Measured 2026-08-27: a question naming four identifiers had its fourth
never looked up, while a control naming two lost nothing — so the silence was real and the
instrument discriminates.

Four of the five caps on that path already announce what they dropped (`(+N more modules not
shown)`, `(+N more dependency edges not shown)`, `neighbours_omitted`), and the principle is
written seven lines BELOW the silent one, at `MAX_NEIGHBOURS_PER_RELATION`: *a truncated list
that does not admit it reads as a complete one — which is how "this class depends on nothing
else" gets asserted.*

## What is deliberately NOT asserted

The value of the cap. With the drop reported, that number stops being load-bearing for
correctness — the conclusion `LexicalCoverage` reached for `_MAX_COVERAGE_TERMS`, for the same
reason: a larger cap moves the silence rather than ending it, and choosing the number would be
choosing how often to be wrong. Asserting `MAX_ANCHORS == 3` here would re-encode as a
specification the very thing AF-104 measured as a defect.

So the tests below drive whatever the cap happens to be, and assert only the RELATION between
what was named and what was asked.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from rag_service.grpc_server import MAX_ANCHORS, _resolve_anchors
from rag_service.query_variants import expand_question
from rag_service.relevance import AnchorCoverage


class _Stub:
    """A graph-service that resolves every term to a distinct entity."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    async def search_entities(self, request: Any) -> Any:
        self.asked.append(request.query)
        payload = {"results": [{"fqn": f"p::python_class/m.{request.query}", "match_tier": 0}]}
        return type("R", (), {"json_payload": json.dumps(payload)})()


def _question_naming(n: int) -> str:
    names = ["ContextAssembler", "RankFusion", "EvidenceMerge", "QueryRouter", "AnchorCoverage"]
    return "How do " + ", ".join(names[:n]) + " interact?"


@pytest.mark.asyncio
async def test_a_question_naming_more_than_the_cap_says_so() -> None:
    """The reader is told a name of theirs was never asked about."""
    named = MAX_ANCHORS + 1
    variants = expand_question(_question_naming(named))
    assert len(variants.entities) == named, "the fixture must out-name the cap to test anything"

    stub = _Stub()
    resolved = await _resolve_anchors(stub, "p", variants)

    assert len(stub.asked) == MAX_ANCHORS, "the cap still bounds the round trips"
    assert resolved.entries.coverage.not_looked_up == named - MAX_ANCHORS
    assert resolved.entries.coverage.named == named
    assert resolved.entries.coverage.sentence(), "and it reaches the reader as words"


@pytest.mark.asyncio
async def test_a_question_within_the_cap_says_nothing() -> None:
    """CONTROL. Without it a report that always speaks would pass the test above."""
    variants = expand_question(_question_naming(MAX_ANCHORS - 1))
    resolved = await _resolve_anchors(_Stub(), "p", variants)

    assert resolved.entries.coverage.not_looked_up == 0
    assert resolved.entries.coverage.sentence() == ""


@pytest.mark.asyncio
async def test_a_question_naming_nothing_claims_no_drop() -> None:
    """CONTROL. The fallback probe is not the caller's word, so it is not theirs to be told about.

    Without this a report keyed on the resolver's own `terms` would announce a drop of a probe
    the caller never wrote — a true count of the wrong population.
    """
    variants = expand_question("how does any of this actually work")
    assert not variants.entities, "the fixture must name nothing, or it tests the branch above"

    resolved = await _resolve_anchors(_Stub(), "p", variants)
    assert resolved.entries.coverage == AnchorCoverage(named=0, not_looked_up=0, cap=MAX_ANCHORS)
    assert resolved.entries.coverage.sentence() == ""
