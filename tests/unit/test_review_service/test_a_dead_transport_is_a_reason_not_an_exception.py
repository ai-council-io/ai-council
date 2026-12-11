"""The Temporal-backed judge, on the failures that must not become exceptions.

`run_review` maps judgements onto groups POSITIONALLY and records a reason
against every unit of a failed group. An exception from the transport instead
would take the run and every OTHER group's answer with it, and the ledger would
sweep those units into `failed` with no cause of their own — coverage would then
report a number true about the run and false about every unit in it.

So this adapter never raises. Every test below is an input where a plausible
implementation — one that lets the client's exception out, or zips a short answer
— behaves differently.

The Temporal client is faked at the SEAM this module owns (`_get_client`), not
inside `temporalio`: what is under test is the mapping and the failure policy,
and a fake of the library would be testing the library's shape as I remember it.
"""

from __future__ import annotations

import pytest
from ai_council_shared.agent_budgets import (
    REVIEW_GROUP_BUDGET_SECONDS,
    review_run_budget_seconds,
)
from ai_council_shared.agent_job_contract import (
    ReviewGroupInput,
    ReviewUnitInput,
    wrap_review_answer,
)
from ai_council_shared.workflows.review_groups import (
    ReviewGroupOutcome,
    ReviewGroupsInput,
    ReviewMaterialAddress,
)
from review_service.group_judge import WORKFLOW_NAME, TemporalGroupJudge
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError, TerminatedError
from temporalio.service import RPCError, RPCStatusCode


def _group(anchor: str) -> ReviewGroupInput:
    """A call as the domain composes it since contract v10: rules by name, here none."""
    return ReviewGroupInput(
        anchor=anchor,
        units=[ReviewUnitInput(
            path=f"{anchor}/a.py", operation="modified", hunks="@@ -1 +1 @@",
        )],
    )


class _Client:
    """Answers `execute_workflow` from a script, and records how it was called."""

    def __init__(self, outcomes: object) -> None:
        self._outcomes = outcomes
        self.calls: list[dict[str, object]] = []

    async def execute_workflow(
        self, name: str, arg: object, **kwargs: object,
    ) -> object:
        self.calls.append({"name": name, "arg": arg, **kwargs})
        if isinstance(self._outcomes, Exception):
            raise self._outcomes
        return self._outcomes


#: The blind posture — source I4's own address. Used here because this file is
#: about the TRANSPORT: whether a dead Temporal becomes a reason rather than an
#: exception is the same question at any address, and an invented project id
#: would put a claim about a line into a file that never reads one.
_ADDRESS = ReviewMaterialAddress()


def _judge(client: _Client) -> TemporalGroupJudge:
    judge = TemporalGroupJudge(
        host="temporal:7233", namespace="ai-council",
        task_queue="ai-council-orchestrator",
    )
    judge._client = client  # type: ignore[assignment]  # noqa: SLF001 - the seam under test
    return judge


# --- a transport failure is a reason on every group --------------------------


@pytest.mark.asyncio
async def test_an_unreachable_workflow_fails_every_group_by_name() -> None:
    """Not an exception. The run must still finish and say what happened —
    `run_review` records this reason against every unit of every group, which is
    what keeps the coverage arithmetic honest when nothing was judged."""
    client = _Client(RuntimeError("temporal is down"))

    judgements = await _judge(client)(
        [_group("src/api"), _group("src/db")], address=_ADDRESS, rules_project_id="pid")

    assert len(judgements) == 2
    assert all(not j.reply for j in judgements)
    assert all("could not reach the model" in j.reason for j in judgements)
    assert all("temporal is down" in j.reason for j in judgements)


@pytest.mark.asyncio
async def test_a_short_answer_is_refused_rather_than_zipped() -> None:
    """Outcomes are matched positionally, so two answers for three groups cannot
    be aligned — and aligning them anyway would attribute one group's findings to
    another group's units, which nothing downstream could detect."""
    client = _Client([ReviewGroupOutcome(reply="a"), ReviewGroupOutcome(reply="b")])

    judgements = await _judge(client)(
        [_group("a"), _group("b"), _group("c")], address=_ADDRESS, rules_project_id="pid")

    assert len(judgements) == 3
    assert all("2 of 3" in j.reason for j in judgements)
    assert all(not j.reply for j in judgements)


@pytest.mark.asyncio
async def test_nothing_to_judge_starts_no_workflow() -> None:
    client = _Client([])

    assert await _judge(client)([], address=_ADDRESS, rules_project_id="pid") == []
    assert client.calls == [], "an empty run started a workflow anyway"


# --- the answer crosses unchanged --------------------------------------------


@pytest.mark.asyncio
async def test_replies_and_reasons_both_cross_in_order() -> None:
    """Both halves, because a mapping that dropped `reason` would look correct on
    every happy path and silently turn an unjudged group into a clean one."""
    client = _Client([
        # The worker's v9 envelope, built by the function the worker calls (ADR-166).
        ReviewGroupOutcome(anchor="src/api", reply=wrap_review_answer('{"findings": []}', [], rules_read=0)),
        ReviewGroupOutcome(anchor="src/db", reason="nobody took this group"),
    ])

    judgements = await _judge(client)(
        [_group("src/api"), _group("src/db")], address=_ADDRESS, rules_project_id="pid")

    assert judgements[0].reply == '{"findings": []}'
    assert judgements[0].reason == ""
    assert judgements[1].reply == ""
    assert judgements[1].reason == "nobody took this group"


# --- the dispatch is addressed where the workflow lives ----------------------


@pytest.mark.asyncio
async def test_the_workflow_is_started_by_name_on_the_orchestrator_queue() -> None:
    """By NAME because neither service imports the other, and on the ORCHESTRATOR
    queue because that is where the workflow is registered — sending it to
    `ai-council-agent-jobs` would hand it to the worker that runs the ACTIVITY and
    has no such workflow."""
    client = _Client([ReviewGroupOutcome(reply="x")])

    await _judge(client)([_group("src/api")], address=_ADDRESS, rules_project_id="pid")

    call = client.calls[0]
    assert call["name"] == WORKFLOW_NAME
    assert call["task_queue"] == "ai-council-orchestrator"
    assert isinstance(call["arg"], ReviewGroupsInput)
    assert [g.anchor for g in call["arg"].groups] == ["src/api"]


@pytest.mark.asyncio
async def test_the_same_dispatch_reuses_its_workflow_id() -> None:
    """Two askings of the same question must land on one id, and two questions
    must not.

    The id is derived from what is ASKED rather than from a clock. What that
    buys is NOT run-level deduplication — measured 2026-09-02, three COMPLETED
    executions under one id, because the default reuse policy refuses a
    duplicate only while the previous run is open. It buys the opposite
    guarantee: two different dispatches cannot collide, and a repeat arriving
    while the first is still in flight is refused rather than run twice.
    """
    client = _Client([ReviewGroupOutcome(reply="x")])
    judge = _judge(client)

    await judge([_group("src/api")], address=_ADDRESS, rules_project_id="pid")
    await judge([_group("src/api")], address=_ADDRESS, rules_project_id="pid")
    await judge([_group("src/db")], address=_ADDRESS, rules_project_id="pid")

    ids = [call["id"] for call in client.calls]
    assert ids[0] == ids[1], "a retry of one dispatch would run it twice"
    assert ids[0] != ids[2], "two different dispatches share an id"


# --- a rule every group carries travels once per RUN -------------------------


def test_the_wait_derives_from_the_shared_budget() -> None:
    """Not a second literal.

    The activity's own `run_agent` cap and the workflow's `start_to_close` both
    derive from `REVIEW_GROUP_BUDGET_SECONDS`; a number typed here would be a
    third cap that drifts from the two, and the one that fires first wins
    silently.

    The ceiling now lives in `ai_council_shared.agent_budgets` rather than in this
    service, because a SECOND caller needs the same number: whatever invokes
    `RunReview` must derive its transport deadline from the run's own bound. A
    copy on the caller's side would be exactly the drift this test forbids, one
    service over — so the test reaches for the shared object, and the judge is
    asserted to use THAT rather than an equal-looking local one.
    """
    from ai_council_shared.agent_budgets import (  # noqa: PLC0415
        REVIEW_CALLS_IN_FLIGHT,
        review_run_budget_seconds,
    )
    from review_service import group_judge  # noqa: PLC0415

    assert review_run_budget_seconds(1) > REVIEW_GROUP_BUDGET_SECONDS
    # Across a WAVE boundary: a run is one dispatch per wave (ADR-169), each waited out
    # under the ceiling of its own calls, and a second call inside a wave costs nothing.
    assert (
        review_run_budget_seconds(REVIEW_CALLS_IN_FLIGHT + 1)
        == 2 * review_run_budget_seconds(1)
    ), "the wait does not grow by one dispatch per wave"
    assert review_run_budget_seconds(0) == review_run_budget_seconds(1), (
        "an empty run must still have a bound"
    )
    # `is`, not a value comparison: an equal-but-separate local helper would pass
    # every assertion above and still be the second cap.
    assert group_judge.review_run_budget_seconds is review_run_budget_seconds


# --- the ceiling fired, and the sentence may only claim what is true ---------


@pytest.mark.asyncio
async def test_a_ceiling_that_fired_names_itself_rather_than_an_empty_cause() -> None:
    """`str(TimeoutError())` is the EMPTY STRING.

    Routed through the generic branch it renders as "could not reach the model:
    . No group in this run was judged" — a dangling colon where the cause
    belongs, on the one exception this call raises most often. The discriminating
    part is the colon: an implementation that merely reworded the generic
    sentence would still print nothing after it.
    """
    client = _Client(TimeoutError())

    judgements = await _judge(client)(
        [_group("src/api"), _group("src/db")], address=_ADDRESS, rules_project_id="pid")

    assert len(judgements) == 2
    for judgement in judgements:
        assert "model: ." not in judgement.reason, "the cause is still empty"
        assert f"{review_run_budget_seconds(2):.0f}s" in judgement.reason


@pytest.mark.asyncio
async def test_the_reader_is_told_the_abandoned_run_keeps_nothing() -> None:
    """The half of the sentence that was false, and false in the costly direction.

    `wait_for` abandons the RESULT poll rather than cancelling the workflow, so
    the run is indeed still going — but every judgement it produces comes back
    THROUGH this call, and `run_review` composes and stores only after it
    returns. Abandoning the wait therefore keeps nothing: the model time is
    spent and the next run re-judges every unit, because a unit with no stored
    result is exactly what `plan_run` selects again.

    A reader told "it will still store its answers" waits for a run that will
    leave no trace, and then finds the work redone anyway.
    """
    client = _Client(TimeoutError())

    judgements = await _judge(client)([_group("src/api")], address=_ADDRESS, rules_project_id="pid")

    reason = judgements[0].reason
    assert "not cancelled" in reason, "the run IS still going; say so"
    assert "nothing" in reason.lower(), (
        "the sentence does not tell the reader the run keeps no result"
    )


@pytest.mark.asyncio
async def test_the_timeout_sentence_promises_no_refusal_it_cannot_deliver() -> None:
    """The other false half, and it is a RUNTIME DEFAULT rather than a call site.

    "running the same review again will report it as already in flight" holds
    only while the abandoned execution is still open. Measured 2026-09-02
    against the live server: three COMPLETED executions under one derived id.
    Once a run closes, the same id starts a fresh one — which is the honest way
    back, and the opposite of what the sentence promised.

    Asserted as an absence because that is where the defect lives: the branch
    that legitimately says "already in flight" is the one Temporal actually
    refused, and it is not this one.
    """
    client = _Client(TimeoutError())

    judgements = await _judge(client)([_group("src/api")], address=_ADDRESS, rules_project_id="pid")

    assert "already in flight" not in judgements[0].reason, (
        "the ceiling branch promises a duplicate-refusal that only holds while "
        "the abandoned run is still open"
    )


def test_the_sentence_rests_on_a_policy_nobody_passes() -> None:
    """The default is part of the call and appears at no call site.

    Two independent things decide whether a re-dispatch is refused: what this
    module passes, and what temporalio contributes when it passes nothing. Both
    are pinned here, because the wording above is only correct while both hold —
    and a future `id_reuse_policy=REJECT_DUPLICATE` would make the removed
    promise true again, at which point this test fails and points at the
    sentence that may then be strengthened.
    """
    import ast  # noqa: PLC0415
    import inspect  # noqa: PLC0415
    import textwrap  # noqa: PLC0415

    from review_service import group_judge  # noqa: PLC0415
    from temporalio.client import Client  # noqa: PLC0415
    from temporalio.common import WorkflowIDReusePolicy  # noqa: PLC0415

    default = inspect.signature(Client.execute_workflow).parameters[
        "id_reuse_policy"
    ].default
    assert default is WorkflowIDReusePolicy.ALLOW_DUPLICATE, (
        "temporalio's default changed; the ceiling branch's wording about "
        "re-running assumes a closed id can be reused"
    )
    # Read as a CALL, not as text: the branch's own comment names the field in
    # order to explain the default, and a substring search would read that
    # explanation as the policy being set. The first cut of this gate did
    # exactly that and went red against correct code.
    tree = ast.parse(textwrap.dedent(
        inspect.getsource(group_judge.TemporalGroupJudge._dispatch),  # noqa: SLF001 - where the one dispatch lives since ADR-169
    ))
    passed = {
        kw.arg
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "execute_workflow"
        for kw in node.keywords
    }
    assert not passed & {"id_reuse_policy", "id_conflict_policy"}, (
        "the dispatch now sets a reuse policy, so what happens to a repeat is "
        "no longer the library's default and the ceiling branch must say so"
    )
    assert "task_queue" in passed, (
        "the walk found no real dispatch, so the assertion above is vacuous"
    )


# --- a dispatch too large for the server is not "could not reach the model" ---


def _blob_refusal() -> RPCError:
    """The refusal Temporal's frontend actually issues, measured not invented.

    2026-09-09, this stand's server, a workflow started with a 3 MiB argument::

        TYPE   temporalio.service.RPCError
        status RPCStatusCode.INVALID_ARGUMENT
        STR    'Blob data size exceeds limit.'
    """
    return RPCError(
        "Blob data size exceeds limit.", RPCStatusCode.INVALID_ARGUMENT, b"",
    )


@pytest.mark.asyncio
async def test_a_dispatch_over_the_payload_ceiling_names_the_size_not_the_model(
) -> None:
    """The generic branch renders this PLAUSIBLY, which is why it survived.

    "could not reach the model: Blob data size exceeds limit.." is a readable
    sentence naming the one component that was never involved: the start is
    refused by Temporal's frontend, before the queue, the worker and the vendor
    CLI. The timeout branch beside it exists for the same class of error and was
    written only because that one rendered a dangling colon — loud bug fixed,
    quiet namesake left. Raised by the peer session `ai-council-4f`.
    """
    client = _Client(_blob_refusal())

    judgements = await _judge(client)(
        [_group("a"), _group("b")], address=_ADDRESS, rules_project_id="pid")

    assert len(judgements) == 2
    assert all("could not reach the model" not in j.reason for j in judgements)
    assert all("never started" in j.reason for j in judgements)
    assert all("Root cause:" in j.reason for j in judgements)
    assert all("Next step:" in j.reason for j in judgements)
    assert all("MiB" in j.reason for j in judgements), (
        "the reader was told the dispatch was too large without being told how "
        "large, which is the half they can act on"
    )


@pytest.mark.asyncio
async def test_an_ordinary_transport_error_still_takes_the_generic_branch(
) -> None:
    """The control that makes the test above evidence rather than a tautology.

    `RPCError` is what temporalio raises for every server-side refusal, so a
    branch keyed on the TYPE would swallow an unreachable server too and report
    it as an oversized payload. The discriminator is the sentence, and this is
    the input on which a type-keyed implementation answers differently.
    """
    client = _Client(
        RPCError("connection refused", RPCStatusCode.UNAVAILABLE, b""),
    )

    judgements = await _judge(client)([_group("a")], address=_ADDRESS, rules_project_id="pid")

    assert "could not reach the model" in judgements[0].reason
    assert "connection refused" in judgements[0].reason
    assert "never started" not in judgements[0].reason


# --- the RETURN leg of the same ceiling --------------------------------------


def _result_refusal() -> WorkflowFailureError:
    """What the caller receives when the workflow's RESULT is over the ceiling.

    Measured 2026-09-09 on this stand by running a workflow that returns 3 MiB::

        RESULT RAISED  temporalio.client._exceptions.WorkflowFailureError
          str(exc)     'Workflow execution failed'
          exc.cause    TerminatedError('BadScheduleActivityAttributes:
                       CompleteWorkflowExecutionCommandAttributes.Result
                       exceeds size limit.')
        STATUS after   TERMINATED
        second dispatch under the same id:  ACCEPTED

    The shape is why the classifier walks the cause chain: the sentence is NOT on
    the exception the caller catches. A fixture that put the server's words on
    `str(exc)` would pass against an implementation that only reads the wrapper —
    the belief and the fixture written by one hand, which is exactly what
    measuring it prevents.
    """
    return WorkflowFailureError(cause=TerminatedError(
        "BadScheduleActivityAttributes: "
        "CompleteWorkflowExecutionCommandAttributes.Result exceeds size limit.",
    ))


@pytest.mark.asyncio
async def test_an_answer_too_large_to_return_says_the_model_was_spent() -> None:
    """The mirror image of the outgoing refusal, and it must not borrow its words.

    Here the model WAS called and every group WAS judged; the answers died on the
    way back. So "could not reach the model" is false twice over. Since ADR-169 every
    answer is capped by the host worker and a dispatch carries one wave of them, so
    this leg means a construction that no longer holds. Raised by the peer session
    `ai-council-4f`, who named the fork; which side it falls on was measured.
    """
    client = _Client(_result_refusal())

    judgements = await _judge(client)(
        [_group("a"), _group("b")], address=_ADDRESS, rules_project_id="pid")

    assert len(judgements) == 2
    assert all("could not reach the model" not in j.reason for j in judgements)
    assert all("never started" not in j.reason for j in judgements), (
        "the outgoing refusal's sentence was reused for the return leg"
    )
    assert all("time is spent" in j.reason for j in judgements)
    assert all("Root cause:" in j.reason for j in judgements)
    assert all("Next step:" in j.reason for j in judgements)
    assert all("not refused as a duplicate" in j.reason for j in judgements), (
        "the reader was not told the id is free, which is the half that decides "
        "whether running it again is even possible"
    )


@pytest.mark.asyncio
async def test_an_ordinary_workflow_failure_still_takes_the_generic_branch(
) -> None:
    """The control for the cause-chain walk.

    `WorkflowFailureError` is what every failed workflow raises, so a branch keyed
    on the TYPE would report an ordinary crash as an oversized answer. The
    discriminator is the server's sentence, one link down the chain.
    """
    client = _Client(WorkflowFailureError(
        cause=ApplicationError("the group judge blew up"),
    ))

    judgements = await _judge(client)([_group("a")], address=_ADDRESS, rules_project_id="pid")

    assert "could not reach the model" in judgements[0].reason
    assert "time is spent" not in judgements[0].reason
