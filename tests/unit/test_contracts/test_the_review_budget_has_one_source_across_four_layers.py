"""The review op's clocks, asserted to be ONE object rather than four agreeing numbers.

`tests/unit/test_orchestrator/test_activity_budget_deadlines.py` is the gate for
this class, and the review op is **outside its population for two independent
reasons** — measured 2026-09-02:

    its roster    every module in `orchestrator_service.activities` declaring
                  a `*_BUDGET_S` constant
    review lives  agent_job_worker/activities/review.py   (a different package —
                  the host worker), and its constant is `REVIEW_TIMEOUT_SECONDS`

**The second is not a naming slip, and calling it one would be the mistake.**
`*_BUDGET_S` is a CONTRACT: wearing it asserts the value exceeds the generic gRPC
default, that a workflow spends it as `start_to_close_timeout`, and that an
activity opens its own stub with `deadline_for_budget` of it. The review op is a
different shape — the host activity spends the budget on `run_agent`, not on a
stub — so `*_TIMEOUT_SECONDS` is the right name, exactly as
`PROVISION_TIMEOUT_SECONDS` is for the identical shape. Renaming it to join that
roster would assert three things that are false.

So the op is uncovered because it genuinely belongs to no existing roster, not
because someone forgot to add it. This gate is the complement, not a workaround.

## What went wrong, and why agreeing numbers are not enough

Two docstrings asserted "no RPC carries this op — so no transport deadline derives
from it". Both were true when written and both expired the same day, when
`RunReview` shipped. Nothing broke, because nothing had yet been written that
COULD break — and a reader who believed either would have left `RunReview` on the
generic 120 s default: a second, shorter cap on a call that legitimately runs five
minutes per group, failing as a transport error that names nothing.

So the assertions here are IDENTITY (`is`), never equality. Four literals that
agree today pass an equality check forever and drift the first time one is edited.

## What this file does NOT check

Every assertion below is about the WIRING — that each layer reads the shared object
rather than a number of its own. None is about whether the ceiling's VALUE covers
what a run can spend, and the two are independent: a perfectly wired chain whose
ceiling is too small kills healthy runs, and passes every test here.

It did. `review_run_budget_seconds` counted group passes and omitted the workflow's
whole PROLOGUE, so a run of four directories or fewer was cut at 360s while the
workflow was working. This file was green throughout, correctly — the wiring was
never the defect. The value is gated by
`tests/unit/test_orchestrator/test_the_review_ceiling_covers_the_prologue.py`,
which derives the prologue from the workflow's own `execute_activity` calls.

Stated here rather than only there because a reader who finds this file first
otherwise concludes the ceiling is covered.
"""

from __future__ import annotations

import inspect

from ai_council_shared.agent_budgets import (
    REVIEW_GROUP_BUDGET_SECONDS,
    review_poll_ceiling_seconds,
    review_run_budget_seconds,
)
from ai_council_shared.grpc_client import DEFAULT_GRPC_TIMEOUT_S, deadline_for_budget


def test_the_activity_cap_is_the_shared_budget_itself() -> None:
    """Layer 1. The innermost clock — what `run_agent` is allowed."""
    from agent_job_worker.activities import review

    assert review.REVIEW_TIMEOUT_SECONDS is REVIEW_GROUP_BUDGET_SECONDS, (
        "the host activity carries its own number; a budget change would move "
        "three layers and leave the one that actually kills the model pass"
    )


def test_the_workflow_allowance_sits_above_the_activity_cap() -> None:
    """Layer 2. Temporal must not kill a pass that is about to finish.

    The RELATIONSHIP is pinned, not the margin: raising the budget stays a one-line
    change, and lowering the workflow below it cannot pass.
    """
    from orchestrator_service.workflows import review_groups

    allowance = review_groups._GROUP_TIMEOUT.total_seconds()  # noqa: SLF001
    assert allowance > REVIEW_GROUP_BUDGET_SECONDS, (
        f"Temporal allows {allowance}s for a pass budgeted at "
        f"{REVIEW_GROUP_BUDGET_SECONDS}s — the shorter cap wins, silently"
    )


def test_the_run_ceiling_is_read_from_the_same_module_by_both_services() -> None:
    """Layer 3, and the one with TWO callers in two services.

    `is` on the function object: an equal-but-separate local helper would satisfy
    every arithmetic assertion and still be the second cap. review-service's judge
    had exactly such a local helper until 2026-09-02.
    """
    from review_service import group_judge

    assert group_judge.review_run_budget_seconds is review_run_budget_seconds

    # The gateway was the second reader until 2026-09-10 and is not one any more:
    # every one of its review routes DISPATCHES, so no call there waits for a run
    # and none has a ceiling to derive. The reader moved to the caller that still
    # waits — the MCP tool, which polls a dispatched run and needs an upper bound
    # on how long to keep asking.
    from mcp_server.tools import local_review

    assert local_review.review_poll_ceiling_seconds is review_poll_ceiling_seconds, (
        "the poller computes its own ceiling; two ceilings drift and the shorter "
        "one abandons a healthy run while it is still being paid for"
    )
    # And the poller's ceiling is derived from THIS budget rather than being a
    # third number: the cap only ever clamps it to what the MCP proxy will hold,
    # so below that crossing the two must agree exactly.
    assert review_poll_ceiling_seconds(1) == review_run_budget_seconds(1)


def test_the_transport_deadline_outlives_the_run_it_carries() -> None:
    """Layer 4. The generic default is not a safety net here — it is a second cap.

    Asserted over a RANGE of group counts rather than one: a deadline derived from
    a constant instead of from the argument passes at any single point.
    """
    for groups in (1, 4, 32):
        ceiling = review_run_budget_seconds(groups)
        deadline = deadline_for_budget(ceiling)
        assert deadline is not None
        assert deadline > ceiling, (
            f"{groups} group(s): the transport deadline {deadline}s does not "
            f"outlive the run's own ceiling {ceiling}s"
        )
        assert DEFAULT_GRPC_TIMEOUT_S is None or deadline > DEFAULT_GRPC_TIMEOUT_S


def test_the_poller_derives_its_ceiling_rather_than_naming_a_number() -> None:
    """Read off the SOURCE, because a grep for the helper's name passes on code
    that computes it and then uses something else.

    **The subject moved twice, and each move was forced by a road changing shape
    rather than chosen.** It was `run_review` at the gateway until 2026-09-09,
    then `review_supplied_diff` at the gateway until 2026-09-10, and it is the MCP
    poller now — because that is where the last caller that WAITS for a run lives.
    A gateway route holds a connection only long enough to dispatch.

    Asserting this against a gateway route today would pass on the day somebody
    made a dispatch wait again, which is why the companion below says no gateway
    route carries a review-sized deadline. The pair is the check; either alone is
    half.
    """
    from mcp_server.tools import local_review

    source = inspect.getsource(local_review)
    assert "ceiling_seconds=review_poll_ceiling_seconds(" in source, (
        "the poller's ceiling is not derived from the run budget — it is the one "
        "caller left in this op that waits for a run and may wait minutes"
    )
    # Through the cap, never around it: the raw budget outgrows what the MCP
    # proxy holds one request open for, and a poll site taking it directly is
    # cut by the transport before it can say why. That crossing has its own gate,
    # `test_the_agents_poll_fits_inside_the_proxy_allowance.py`.
    assert "ceiling_seconds=review_run_budget_seconds(" not in source


def test_the_dispatch_carries_no_review_sized_deadline() -> None:
    """The other half, and the reason the pair exists.

    A budget on a call that no longer waits is not harmless: it is a liveness
    guard set to the length of a whole review, so a half-open connection to
    review-service would hang the dispatch for up to 27 minutes while looking
    exactly like a run in progress. Case 1 of the budgeted-RPC convention — plain
    unary, no budget in the path, generic default — and stating it as a test is
    what stops the next reader from "restoring" the derivation they find one
    function above.
    """
    from api_gateway.routes import review as route

    # DERIVED over every dispatching route rather than naming one: the list grew
    # from one to three over two days, and a gate naming today's members would
    # have passed silently on each addition.
    dispatching = [
        fn for name, fn in vars(route).items()
        if callable(fn) and not name.startswith("_")
        and getattr(fn, "__module__", "") == route.__name__
        and "ReviewRunHandleSchema" in str(
            getattr(fn, "__annotations__", {}).get("return", ""))
    ]
    assert len(dispatching) >= 3, (
        f"the walk found {len(dispatching)} dispatching route(s); three exist "
        f"(run, branch, supplied-diff), so the walk itself is broken and the "
        f"assertion below is vacuous"
    )
    carrying = [
        fn.__name__ for fn in dispatching
        if "deadline_for_budget" in inspect.getsource(fn)
    ]
    assert not carrying, (
        f"these dispatching routes were given the RUN's deadline: {carrying}. "
        "Nothing waits for a run in a dispatch — what is left is a short call, "
        "and this turns the liveness guard on it into a review-length silence"
    )


def test_every_layer_moves_when_the_budget_moves() -> None:
    """The property all four exist for, stated once.

    Not a value check: each layer is asserted above to REFERENCE the shared object,
    so this asserts the shape of that guarantee — one source, four readers, no
    literal anywhere in the chain.
    """
    from agent_job_worker.activities import review
    from mcp_server.tools import local_review
    from orchestrator_service.workflows import review_groups
    from review_service import group_judge

    derived = {
        "activity cap": review.REVIEW_TIMEOUT_SECONDS is REVIEW_GROUP_BUDGET_SECONDS,
        "run ceiling (judge)": (
            group_judge.review_run_budget_seconds is review_run_budget_seconds),
        # The gateway held this until 2026-09-10 and holds nothing now: its review
        # routes all dispatch. The poller is the reader that replaced it.
        "run ceiling (poller)": (
            local_review.review_poll_ceiling_seconds is review_poll_ceiling_seconds),
    }
    assert all(derived.values()), f"layers holding their own number: {derived}"
    assert review_groups._GROUP_TIMEOUT.total_seconds() > REVIEW_GROUP_BUDGET_SECONDS  # noqa: SLF001
