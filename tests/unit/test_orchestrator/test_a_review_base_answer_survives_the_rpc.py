"""The RPC that hands a base-resolution back to a waiting caller.

`resolve_review_bases` is the producer `accept_material`'s `resolvable_shas`
never had. Between the two stand a workflow and this RPC, and every one of the
four states the workflow distinguishes has to survive both hops — because the
whole point of distinguishing them is that a caller acts differently on each:

    resolvable           git found the commit          -> the review may proceed
    unresolved_reason    dug to the limit, not there   -> the sha is probably wrong
    unreadable_reason    git could not be asked        -> WE could not look
    unaddressable_reason no address to fetch from      -> the PROJECT must be fixed

Collapsing the last two reports our own shallow clone as the developer's bad
sha — correct-sounding and useless, which is the failure the whole taxonomy
exists to prevent.

**A failed fetch is a REASON here, never a gRPC error**, and that is the
load-bearing decision this file pins. An UNAVAILABLE would make "we could not
look" indistinguishable from "the orchestrator is down" one hop from a caller
that must tell a developer which it was.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.orchestrator.v1 import ResolveReviewBasesRequest


def _servicer(result: Any = None, failure: Exception | None = None) -> Any:  # noqa: ANN401
    """The real servicer over a scripted Temporal client.

    The client is the one true external boundary here; everything between the
    request and the answer is production code.
    """
    from orchestrator_service.servicer import OrchestratorServiceImpl

    handle = MagicMock()
    if failure is not None:
        handle.result = AsyncMock(side_effect=failure)
    else:
        handle.result = AsyncMock(return_value=result)
    client = MagicMock()
    client.start_workflow = AsyncMock(return_value=handle)

    impl = OrchestratorServiceImpl.__new__(OrchestratorServiceImpl)
    impl._client = client  # noqa: SLF001
    return impl, client


def _request(**over: Any) -> ResolveReviewBasesRequest:  # noqa: ANN401
    base: dict[str, Any] = {
        "project_id": "pid", "repo_id": "repo", "wanted": ["abc123"],
    }
    base.update(over)
    return ResolveReviewBasesRequest(**base)


# --- the three states, each on an input where they diverge --------------------


@pytest.mark.asyncio
async def test_a_resolved_base_comes_back_named() -> None:
    impl, client = _servicer({
        "resolvable": ["abc123"], "unresolved_reason": "",
        "unreadable_reason": "", "deepened": True,
    })

    answer = await impl.resolve_review_bases(_request())

    assert answer.resolvable == ["abc123"]
    assert (answer.unresolved_reason, answer.unreadable_reason) == ("", "")
    assert answer.deepened is True, (
        "the cost signal was dropped; a caller cannot tell a cheap answer from "
        "one that grew the clone"
    )
    client.start_workflow.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_base_dug_for_and_not_found_keeps_its_limit() -> None:
    """The middle state. Its text names the LIMIT, and that is what a caller
    acts on — "not found" without it cannot be distinguished from a shallow
    clone by anybody downstream."""
    impl, _ = _servicer({
        "resolvable": [], "deepened": True,
        "unresolved_reason": "deepened to 5000 commits and abc123 did not appear",
        "unreadable_reason": "",
    })

    answer = await impl.resolve_review_bases(_request())

    assert "5000" in answer.unresolved_reason
    assert answer.unreadable_reason == "", (
        "the dug-to-the-limit answer also claims git could not be asked — the "
        "two states are being reported as one"
    )


@pytest.mark.asyncio
async def test_a_clone_that_could_not_be_asked_says_so_and_does_not_raise() -> None:
    """The discriminating input for this file's central decision.

    A servicer that raised UNAVAILABLE here passes every other assertion in this
    file, because none of them reaches this branch.
    """
    impl, _ = _servicer(failure=RuntimeError("temporal is unreachable"))

    answer = await impl.resolve_review_bases(_request())

    assert answer.resolvable == []
    assert "temporal is unreachable" in answer.unreadable_reason
    assert answer.unresolved_reason == "", (
        "a transport failure was reported as 'we dug and did not find it' — the "
        "caller would tell the developer their sha is wrong"
    )


@pytest.mark.asyncio
async def test_a_run_that_outlived_its_budget_is_unreadable_not_unresolved() -> None:
    """A timeout is 'we could not look', never 'it is not there'."""
    impl, _ = _servicer(failure=TimeoutError())

    answer = await impl.resolve_review_bases(_request())

    assert "budget" in answer.unreadable_reason
    assert answer.unresolved_reason == ""
    assert answer.resolvable == []


# --- what IS refused, and what is deliberately not ---------------------------


@pytest.mark.parametrize("field", ["project_id", "repo_id"])
@pytest.mark.asyncio
async def test_an_unaddressable_clone_is_refused_before_any_workflow(
    field: str,
) -> None:
    """Each part on its own: a test emptying both at once passes for a servicer that
    checks only one.

    Refused rather than answered, because these two COMPOSE the path. An empty
    segment does not name a different clone — it names a path that is not the
    one the caller meant, and answering about it would be answering a question
    nobody asked.

    There is no third part since 2026-09-22. The request used to carry the caller's
    `remote` and the check fetched it; the address now comes from the repository row
    Council keeps (`resolve_review_identity`), so the field is `reserved` on the wire.
    """
    impl, client = _servicer({})

    with pytest.raises(grpclib.GRPCError) as caught:
        await impl.resolve_review_bases(_request(**{field: ""}))

    assert caught.value.status == grpclib.const.Status.INVALID_ARGUMENT
    assert field in str(caught.value.message)
    # `await_count == 0`, not `assert_not_awaited(), "msg"`. That form is a TUPLE:
    # the check still fires (the mock raises on its own) but the message is dead,
    # and pyright reports it as an unused expression. Three of exactly this shape
    # were found in this repository before.
    assert client.start_workflow.await_count == 0, (
        "a refused request still started work"
    )


@pytest.mark.asyncio
async def test_an_address_the_project_does_not_have_crosses_as_its_own_reason() -> None:
    """The fourth answer, and it is not "we could not look".

    An unaddressable repository is refused before any fetch, and the refusal names the
    project's configuration as the thing to fix. Folded into `unreadable_reason` it would
    read "this is our side" to a developer whose request named a repository the project
    does not hold — the exact misdirection measured live on 2026-09-22.
    """
    impl, _ = _servicer({
        "resolvable": [], "unresolved_reason": "", "unreadable_reason": "",
        "deepened": False,
        "unaddressable_reason": "this project has no repository with id x",
    })

    answer = await impl.resolve_review_bases(_request())

    assert answer.unaddressable_reason == "this project has no repository with id x"
    assert (answer.unreadable_reason, answer.unresolved_reason) == ("", "")


@pytest.mark.asyncio
async def test_the_workflow_is_not_handed_the_caller_s_remote() -> None:
    """The control for the reserved field: nothing the caller says about where the
    repository lives reaches the check any more, so an old client's value cannot
    steer the fetch."""
    impl, client = _servicer({"resolvable": []})

    await impl.resolve_review_bases(_request())

    workflow_input = client.start_workflow.await_args.args[1]
    assert workflow_input.remote == ""


@pytest.mark.asyncio
async def test_an_empty_wanted_list_is_answered_rather_than_refused() -> None:
    """Asking about nothing is a legitimate question — the clone is materialised
    and nothing is looked up. Refusing it would make the caller special-case an
    ordinary state."""
    impl, client = _servicer({
        "resolvable": [], "unresolved_reason": "",
        "unreadable_reason": "", "deepened": False,
    })

    answer = await impl.resolve_review_bases(_request(wanted=[]))

    assert (answer.unresolved_reason, answer.unreadable_reason) == ("", "")
    client.start_workflow.assert_awaited_once()


@pytest.mark.asyncio
async def test_two_calls_are_two_questions() -> None:
    """The ids must differ. A deterministic id would re-attach the second caller
    to the first one's run — and hand it an answer about a DIFFERENT `wanted`
    set, which is worse than making it wait."""
    impl, client = _servicer({"resolvable": []})

    await impl.resolve_review_bases(_request(wanted=["aaa"]))
    await impl.resolve_review_bases(_request(wanted=["bbb"]))

    ids = [c.kwargs["id"] for c in client.start_workflow.await_args_list]
    assert len(set(ids)) == 2, f"both calls used one workflow id: {ids}"
    assert all(i.startswith("review-bases-") for i in ids)


# --- the layers, and the field map ------------------------------------------


def test_the_workflow_allowance_is_derived_from_the_fetch_bound() -> None:
    """Not a literal — and the ARITHMETIC cannot show that.

    The first version of this test compared values and was mutation-tested with
    `timedelta(seconds=330)`, which is exactly what the derivation evaluates to
    today. It stayed green. A second literal that happens to agree is the whole
    defect this test exists to prevent: it agrees until somebody edits one of
    them, and then the shorter cap wins silently.

    So the derivation is read off the SOURCE. The value relationship is asserted
    too — it is real and worth pinning — but it is the weaker half.
    """
    import inspect

    from ai_council_shared.review_material import REVIEW_MATERIAL_TIMEOUT_SECONDS
    from orchestrator_service.activities import review_material as activity
    from orchestrator_service.workflows import resolve_review_bases as wf

    assert (
        activity.RESOLVE_REVIEW_BASES_START_TO_CLOSE_SECONDS
        > REVIEW_MATERIAL_TIMEOUT_SECONDS
    ), "the Temporal cap does not outlive the fetch it wraps"

    source = inspect.getsource(wf)
    assert (
        "timedelta(seconds=RESOLVE_REVIEW_BASES_START_TO_CLOSE_SECONDS)" in source
    ), (
        "the workflow's allowance is not READ from the activity's constant; a "
        "number that merely equals it today is a second cap waiting to drift"
    )
    assert wf._RESOLVE_TIMEOUT.total_seconds() == (  # noqa: SLF001
        activity.RESOLVE_REVIEW_BASES_START_TO_CLOSE_SECONDS
    )


@pytest.mark.asyncio
async def test_every_key_the_workflow_answers_with_reaches_the_wire() -> None:
    """Derived from the PRODUCER the servicer actually reads: the workflow's answer.

    Since 2026-09-22 the workflow answers in one shape of its own (`_answer`), and the
    servicer maps it key by key. A key the proto declares and the mapper forgets is
    dropped in silence — so each key gets a value of its own, and each must arrive.
    """
    from orchestrator_service.workflows.resolve_review_bases import _answer

    marked: dict[str, Any] = {}
    for key, value in _answer().items():
        if isinstance(value, bool):
            marked[key] = True
        elif isinstance(value, list):
            marked[key] = [f"{key}-sha"]
        else:
            marked[key] = f"{key}-text"
    impl, _ = _servicer(marked)

    answer = await impl.resolve_review_bases(_request())

    dropped = {k: v for k, v in marked.items() if getattr(answer, k, None) != v}
    assert not dropped, f"the workflow answered with these and the wire lost them: {dropped}"


def test_every_key_the_activity_returns_crosses_the_rpc() -> None:
    """Derived from the PRODUCER, not from a list of expected keys.

    The activity's result is a plain dict, so nothing types-checks this hop: a
    key the mapper forgets is dropped in silence. Walking `MaterialClone` — the
    dataclass the activity serialises — makes forgetting one fail here.
    """
    import dataclasses

    from ai_council_proto.ai_council.orchestrator.v1 import (
        ResolveReviewBasesResponse,
    )
    from ai_council_shared.review_material import MaterialClone

    produced = {f.name for f in dataclasses.fields(MaterialClone)}
    declared = {f.name for f in dataclasses.fields(ResolveReviewBasesResponse)}
    # `fork` answers `fork_of` — where a branch left its base (ADR-169) — and this RPC's
    # REQUEST cannot ask that: only `ReviewChangeWorkflow` asks, and it reads the answer inside
    # the workflow. An answer to a question the wire cannot pose never crosses it, so it is
    # exempt by DECISION — derived from the request, so the exemption lapses the day the
    # request gains the question and the answer then has to be declared here too.
    asked = {f.name for f in dataclasses.fields(ResolveReviewBasesRequest)}
    unaskable = set() if "fork_of" in asked else {"fork"}
    assert not produced - declared - unaskable, (
        f"the activity produces {sorted(produced - declared - unaskable)} and the wire does "
        f"not carry it — the caller can never see it"
    )
