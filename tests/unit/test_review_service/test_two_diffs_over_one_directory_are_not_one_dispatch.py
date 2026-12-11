"""The dispatch id must change when the CODE changes, not only the directories.

`TemporalGroupJudge._workflow_suffix` derives the Temporal workflow id so that a
retry of one dispatch reuses it. Until 2026-09-02 the material was
``"|".join(anchors) + "#count"`` — directory names and a count, and nothing about
what is in them.

## The discriminating case, and it is the ordinary one

A developer reviews `app/billing/`, fixes what came back, and reviews
`app/billing/` again. Same anchors, same count, therefore the SAME workflow id
for two genuinely different questions. While the first run is still in flight —
and a run is minutes long — Temporal refuses the second as
`WorkflowExecutionAlreadyStarted`, so the second review does not happen, and the
caller is told "the review run could not reach the model", which names the wrong
thing entirely.

## What the old docstring claimed, and what was measured

It said: *"a retry of the SAME dispatch reuses the id, so Temporal refuses the
duplicate instead of running every group a second time."* Measured against the
live server after three dispatches of one review::

    Completed  review-groups-0ee021a964f4f7b7dff9e93e   1 minute ago
    Completed  review-groups-0ee021a964f4f7b7dff9e93e  11 minutes ago
    Completed  review-groups-0ee021a964f4f7b7dff9e93e  14 minutes ago

**Three executions under one id.** The default `WorkflowIDReusePolicy` refuses a
duplicate only while the previous run is RUNNING; once it closes, the same id
starts a fresh run. So the protection the id was built for did not exist in the
direction the docstring claimed, and did exist in the direction it never
mentioned — which is the direction that costs a review.

Run-level deduplication is not this id's job and never was: a genuinely repeated
review finds each unit's stored result by fingerprint and reuses it before any
dispatch happens. What this id must do is keep two DIFFERENT dispatches apart.
"""

from __future__ import annotations

import dataclasses

import pytest
from ai_council_shared.agent_job_contract import ReviewGroupInput, ReviewUnitInput
from ai_council_shared.workflows.review_groups import ReviewMaterialAddress
from review_service.group_judge import TemporalGroupJudge
from temporalio.exceptions import WorkflowAlreadyStartedError


def _group(anchor: str, *, hunks: str, rules: list[str] | None = None,
           path: str = "a.py") -> ReviewGroupInput:
    return ReviewGroupInput(
        anchor=anchor,
        units=[ReviewUnitInput(path=path, operation="modified", hunks=hunks)],
        rules=rules or [],
    )


def _suffix(
    *groups: ReviewGroupInput, address: ReviewMaterialAddress | None = None,
) -> str:
    """The id for these groups at this address.

    The address defaults to the EMPTY one — the blind posture — so every case
    below keeps asking exactly the question it asked before the address existed.
    Whether the address itself separates two dispatches is asserted in
    `test_the_run_tells_the_workflow_which_line_it_is_reviewing`, where the
    runner that composes it lives.
    """
    return TemporalGroupJudge._workflow_suffix(  # noqa: SLF001
        list(groups), address or ReviewMaterialAddress(),
    )


def test_the_same_dispatch_keeps_its_id() -> None:
    """A retry must land on the same id, or nothing here is idempotent.

    The control for every assertion below: without it an implementation that
    hashed a clock would satisfy all the difference cases and break retries.
    """
    a = _group("app/billing", hunks="+ charge(order)")
    b = _group("app/billing", hunks="+ charge(order)")

    assert _suffix(a) == _suffix(b)


def test_two_diffs_over_the_same_directory_get_different_ids() -> None:
    """THE discriminating case, and the one the old material could not express.

    Same anchor, same count, different code. Under the old suffix these collided,
    and while the first was in flight the second was refused with a cause naming
    the model rather than the collision.
    """
    first = _group("app/billing", hunks="+ charge(order)")
    second = _group("app/billing", hunks="+ charge(order, retries=3)")

    assert _suffix(first) != _suffix(second)


def test_a_changed_rule_set_changes_the_dispatch() -> None:
    """Rules travel INTO the model's prompt, so two rule sets are two questions.

    Same files, same content, different rules bound to them — the answer can
    differ, so the dispatches must be distinguishable.
    """
    plain = _group("app/billing", hunks="+ x", rules=[])
    ruled = _group("app/billing", hunks="+ x", rules=["no bare except"])

    assert _suffix(plain) != _suffix(ruled)


def test_a_different_file_at_the_same_anchor_changes_the_dispatch() -> None:
    """The path is part of what the model is asked about, not just the folder."""
    one = _group("app/billing", hunks="+ x", path="charge.py")
    two = _group("app/billing", hunks="+ x", path="refund.py")

    assert _suffix(one) != _suffix(two)


def test_a_different_reviewer_is_a_different_dispatch() -> None:
    """The model travels with the group since 2026-09-22 and the worker runs it, so
    the same diff put to two models is two questions. Colliding would refuse the
    second as "already running" while the first — a different reviewer — is."""
    opus = dataclasses.replace(_group("app/billing", hunks="+ x"), model="model-a")
    sonnet = dataclasses.replace(_group("app/billing", hunks="+ x"), model="model-b")

    assert _suffix(opus) != _suffix(sonnet)


def test_the_order_groups_arrive_in_does_not_change_the_id() -> None:
    """Two dispatches of the same work must not differ by iteration order.

    A dict or a set upstream can reorder groups without changing the question,
    and an order-sensitive id turns that into a second full run — every group
    judged again, model time spent for nothing.
    """
    a = _group("app/billing", hunks="+ x")
    b = _group("app/orders", hunks="+ y")

    assert _suffix(a, b) == _suffix(b, a)


def test_a_subset_does_not_collide_with_its_superset() -> None:
    """One group of a pair is a different question from the pair.

    The old material carried the count for exactly this, and it is kept: once
    hashing is order-insensitive, a subset must still not collide.
    """
    a = _group("app/billing", hunks="+ x")
    b = _group("app/orders", hunks="+ y")

    assert _suffix(a) != _suffix(a, b)


def test_the_id_stays_short_and_legal_whatever_the_diff_carries() -> None:
    """A workflow id built from paths would carry whatever a path carries.

    Hashing keeps the id bounded and opaque no matter how large the hunks are —
    checked on a diff two orders of magnitude past anything realistic.
    """
    huge = _group("app/" + "x" * 500, hunks="+" + "y" * 100_000)
    suffix = _suffix(huge)

    assert len(suffix) == 24
    assert suffix.isalnum()


# --- the second half: what a LEGITIMATE reuse must say ------------------------


@pytest.mark.asyncio
async def test_a_dispatch_already_in_flight_says_so_and_not_that_the_model_is_unreachable(
) -> None:
    """The reuse that stays legitimate, and the cause it must carry.

    With a content-derived id the collisions above are gone, but one reuse
    remains real and correct: the SAME review asked twice while the first is
    still running — a double click, a retried HTTP call, two terminals. Temporal
    refuses the second with `WorkflowAlreadyStartedError`, and that is not a
    failure of the model, the network, or the worker.

    The old handler put every exception through one sentence — "the review run
    could not reach the model" — which sends the reader to check Temporal, the
    queue and the vendor CLI for a run that is at that moment healthy and
    working. The convention on user-visible failure records is explicit: the
    text must name the actual cause, and the fallback's symptom is not it.
    """
    judge = TemporalGroupJudge(host="h", namespace="n", task_queue="q")

    class _Client:
        async def execute_workflow(self, *a: object, **k: object) -> object:
            raise WorkflowAlreadyStartedError(
                workflow_id="review-groups-x", workflow_type="ReviewGroupsWorkflow",
            )

    judge._get_client = _Client_factory(_Client())  # type: ignore[assignment] # noqa: SLF001

    judgements = await judge(
        [_group("app/billing", hunks="+ x")], address=ReviewMaterialAddress(),
        rules_project_id="pid",
    )

    assert len(judgements) == 1
    reason = judgements[0].reason
    assert "already" in reason.lower(), reason
    assert "could not reach the model" not in reason, (
        "an in-flight duplicate is reported as an unreachable model, which sends "
        "the reader to debug a system that is working"
    )


def _Client_factory(client: object):  # noqa: ANN202, N802
    async def _get() -> object:
        return client
    return _get
