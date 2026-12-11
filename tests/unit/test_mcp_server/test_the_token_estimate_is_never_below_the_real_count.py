"""A response budget counted in tokens must never think a response is smaller than it is.

The client caps a tool result in TOKENS (`MAX_MCP_OUTPUT_TOKENS`, 25 000 by default) and, when a
response crosses it, replaces the whole thing with a single-line artifact that has no line
boundaries to chunk on. Measured 2026-07-27: one `check_conventions_before_editing` call rendered
~77 KB and came back unreadable to both the mentor and the worker.

So the estimator has ONE dangerous direction. Over-estimating costs delivery — rules deferred to a
named follow-up call. Under-estimating costs the ENTIRE answer, including the bookkeeping that was
supposed to say what was missing. Every assertion here is about the estimate staying ABOVE.

## Why a recorded fixture, and what it is

"Never below" can only be checked against counts that were MEASURED, not derived from the same
ratios the estimator uses — a fixture computed by the estimator's own arithmetic would agree with
it by construction. `tests/unit/test_mcp_server/fixtures/token_counts.json` holds 26 real samples
of this project's own text (English convention bodies, Russian knowledge bodies, an FQN-dense
render, an XML envelope) with counts from `tiktoken` cl100k_base, recorded once by
`scripts/dev/record_token_counts.py`. No test needs tiktoken or a network.

**cl100k is a PROXY.** The MCP client's tokenizer is not public. That is why the estimator is
required to stay above the recorded counts by a MARGIN rather than merely to match them: the
margin, not the proxy, is what carries the guarantee.

## What the same fixture refuted

The obvious constants — 4 characters per token for Latin, 1.6 for everything else — under-count
the two shapes this surface renders most: an FQN-dense block measured **2.26** characters per
token (hex runs have no word boundaries for a BPE to use) and an XML envelope 3.35. At 4 the
estimate for the first is 44 % BELOW the truth, in the one direction that destroys the answer.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mcp_server.tools.response_budget import (
    RESPONSE_TOKEN_BUDGET,
    estimate_tokens,
)

FIXTURE = Path(__file__).parent / "fixtures" / "token_counts.json"

#: How far above the recorded count the estimate must stay.
#:
#: Not 1.0: the recorded counts come from a different tokenizer than the one that will do the
#: capping, so an estimator that merely matched cl100k would be one tokenizer's difference away
#: from under-counting. 1.10 is the smallest margin every sample in the corpus clears.
MIN_MARGIN = 1.10


def _samples() -> list[dict]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["samples"]


def test_the_fixture_holds_both_shapes_the_estimate_must_survive() -> None:
    """The control for every assertion below.

    A corpus of English prose alone would let a 4-chars-per-token constant pass, and that
    constant is exactly what the measurement refuted. The fixture has to contain the dense case
    for "never below" to mean anything.
    """
    ids = [s["id"] for s in _samples()]
    assert any(i.startswith("convention:") for i in ids), "English prose"
    assert any(i.startswith("knowledge:") for i in ids), "Cyrillic prose"
    assert "rendered:fqn-dense" in ids, "the densest ASCII this surface emits"

    dense = next(s for s in _samples() if s["id"] == "rendered:fqn-dense")
    ratio = len(dense["text"]) / dense["tokens_cl100k"]
    assert ratio < 3.0, (
        f"the dense sample measures {ratio:.2f} characters per token — if it has drifted above "
        f"3 it no longer discriminates, and a 4-per-token estimator would pass this file"
    )


@pytest.mark.parametrize("sample", _samples(), ids=lambda s: s["id"])
def test_no_sample_is_estimated_below_what_it_really_costs(sample: dict) -> None:
    real = sample["tokens_cl100k"]
    got = estimate_tokens(sample["text"])

    assert got >= real * MIN_MARGIN, (
        f"{sample['id']}: estimated {got} tokens for text that really costs {real} "
        f"({got / real:.2f}x). Under-estimating is what lets an assembled response cross the "
        f"client's cap and arrive as an unparseable single line"
    )


def test_empty_text_costs_nothing() -> None:
    assert estimate_tokens("") == 0


def test_the_estimate_grows_with_the_text() -> None:
    """Monotonicity, because a budget loop subtracts these numbers as it goes: an estimator that
    could shrink on longer input would let a section admit an item that does not fit."""
    short = estimate_tokens("a" * 100)
    long = estimate_tokens("a" * 1000)
    assert long > short


def test_the_budget_leaves_the_client_room() -> None:
    """20 000 of the client's default 25 000, stated as a relation rather than as a number.

    The cap belongs to the client and can be raised there; what must hold is that this surface
    aims below it, so the estimator's own margin is not the only thing between a response and
    the cliff.
    """
    assert RESPONSE_TOKEN_BUDGET <= 20_000
    assert RESPONSE_TOKEN_BUDGET >= 8_000, (
        "a budget small enough to omit most of a normal answer trades one failure for another"
    )
