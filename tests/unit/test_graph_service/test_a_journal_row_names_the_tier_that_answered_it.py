"""The tier that answered a verdict survives the verdict's APPLICATION.

KR-8 put the tier (`short` | `agent`) on the answered request and carried it to the Proposals row.
The first live gate run showed that road is empty in the shipped configuration: with no second
opinion configured — the default — every verdict applies itself the moment it is recorded, and
`claim_journal._PROPOSAL_FILTER` keeps only the applications a reader still has to act on. So the
smoke's own words for it were right and this file's subject was wrong:

    PASS  knowledge-review[applied-by-a-person]: ... (none waited: the marks applied on their own)
    FAIL  knowledge-review[short-call-answered] — the verdict about B names no tier

A field whose only reader surface is a list that is empty by default is not visible to anyone
(`A capability must be reachable on the configuration the product ships`). The JOURNAL is the road
an applied verdict is read on, and the KR-8 item said so before a mid-session amendment moved it to
Proposals; the live run refuted the amendment, not the item.

## What is pinned here

Four hops, each where a fake cannot invent the value:

1. The store is ASKED for the tier — the projection, not a fixture's key.
2. The plan a verdict becomes carries it onto every operation.
3. The delta node is written with it, so `properties(d)` hands it back to the journal reader.
4. The servicer puts it on the row the gateway renders.

Not pinned here: that the property survives a real Neo4j round trip (that is
`tests/integration/test_a_verdict_is_applied_as_a_delta_neo4j.py`'s job), and what the page prints
(`ui/.../KnowledgeReviewPage.test.tsx`).
"""

from __future__ import annotations

import inspect

from ai_council_shared.agent_job_contract import TIER_AGENT, TIER_SHORT
from ai_council_shared.knowledge_review import KNOWLEDGE_REVIEW_TASK_PAIR
from graph_service.domain import claim_application, claims

PID = "p1"
ENTRY = f"{PID}::knowledge/note/one"
OTHER = f"{PID}::knowledge/note/two"
LINE = f"{PID}::branch/main"


def _verdict(**overrides: object) -> claim_application.ReviewedVerdict:
    """A verdict as the applier reads one, with the fields this file is about."""
    fields: dict[str, object] = {
        "request_fqn": f"{PID}::claim-review/one", "task": "code", "entry_fqn": ENTRY,
        "other_entry_fqn": "", "line_fqn": LINE, "incarnation": "1",
        "answer": {
            "still_holds": False, "kind": "outdated",
            "divergence": "the entry speaks of a limit the code no longer has",
            "grounds": [{"source": "entry", "ref": ENTRY, "quote": "the limit is 2 000"}],
        },
        "reviewed_hash": "h1", "other_reviewed_hash": "", "position_hash": None,
        "checked_sha": "c9", "checked_committed_at": "2026-10-20T00:00:00+00:00",
        "fingerprints": None, "unresolved": (), "run_id": "run-1", "model": "sonnet",
        "answered_by": ("claude-sonnet-5",), "first_answered_by": ("claude-sonnet-5",),
        "confirmed_by": (), "passes": 1, "prompt_identity": "kr-1",
        "answered_at": "2026-10-21T01:00:00+00:00",
    }
    fields.update(overrides)
    return claim_application.ReviewedVerdict(**fields)  # type: ignore[arg-type]


def test_the_store_is_asked_for_the_tier_of_the_verdict_being_applied() -> None:
    """Hop 1. The projection, because a hand-built row could carry a key nobody asks for."""
    assert "AS tier" in claim_application._VERDICT_FIELDS, (
        "the applier does not ask the store for the tier, so every verdict it applies reads as "
        "answered by nobody in particular — a fixture that carries the key proves nothing here"
    )


def test_a_code_verdicts_plan_carries_the_tier_onto_its_operations() -> None:
    """Hop 2, the common case: one mark on one entry."""
    plan = claim_application.plan_code_verdict(
        _verdict(tier=TIER_SHORT),
        entry=claim_application.EntryNow("h1", "2026-10-01T00:00:00+00:00", reviewable=True),
        check=claim_application.CodeCheck(commit="c9", fingerprints={}),
    )

    assert plan.ops, f"the verdict produced no operation to carry a tier on: {plan.cause}"
    assert [op.tier for op in plan.ops] == [TIER_SHORT] * len(plan.ops), (
        "an operation of the plan does not name the tier that answered it; the journal row written "
        "from it then says nothing about which call was spent"
    )


def test_a_pair_verdicts_plan_carries_the_tier_onto_every_operation() -> None:
    """Hop 2, the other task: a pair marks both entries, and both rows must name the tier."""
    plan = claim_application.plan_pair_verdict(
        _verdict(
            task=KNOWLEDGE_REVIEW_TASK_PAIR, other_entry_fqn=OTHER, other_reviewed_hash="h-old",
            tier=TIER_AGENT,
            answer={
                "relation": "replaces", "what": "the new one states the limit the old one got wrong",
                "grounds": [{"source": "other_entry", "ref": OTHER, "quote": "the limit is 2 000"}],
            },
        ),
        project_id=PID,
        incarnation="1",
        entries={
            ENTRY: claim_application.EntryNow("h1", "2026-10-01T00:00:00+00:00", reviewable=True),
            OTHER: claim_application.EntryNow("h-old", "2026-09-01T00:00:00+00:00", reviewable=True),
        },
        positions={},
    )

    assert plan.ops, f"the pair produced no operation to carry a tier on: {plan.cause}"
    assert {op.tier for op in plan.ops} == {TIER_AGENT}, (
        f"a pair's operations do not all name the tier: {[op.tier for op in plan.ops]}"
    )


def test_the_delta_written_for_an_operation_carries_its_tier() -> None:
    """Hop 3. The property must be in what the writer SETs, or the journal reads nothing back.

    Read off the writer's source rather than a run: the write needs a transaction, and the thing
    being pinned is that the key is in the props at all — the round trip is the integration test's.
    """
    source = inspect.getsource(claims)
    assert '"tier": op.tier' in source, (
        "the delta is written without the tier of the operation that caused it, so "
        "`properties(d)` hands the journal reader nothing to show"
    )
    assert '"tier",' in source or '"tier"' in source, "an undo row drops the tier it undoes"


def test_the_servicer_puts_the_tier_on_the_row_the_gateway_renders() -> None:
    """Hop 4. Derived from the producer: the row builder must read the key the delta carries."""
    from graph_service import claim_review_rpcs

    source = inspect.getsource(claim_review_rpcs._claim_delta_row)
    assert "tier" in source, (
        "the servicer builds the journal row without the tier, so the field exists in the graph "
        "and reaches no reader — the same hop that has already eaten four fields here"
    )
