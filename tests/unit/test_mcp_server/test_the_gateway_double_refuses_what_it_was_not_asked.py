"""The double's own gate, and its positive control is the defect it replaces.

Every assertion here has a partner that must point the other way: the bare
``AsyncMock`` arm proves the coroutine is really produced, so "the double returns
a dict" cannot pass because nothing was ever wrong.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from tests.unit.gateway_double import (
    UndeclaredGatewayCall,
    gateway_double,
    refusals_recorded,
)


async def test_a_bare_asyncmock_answers_a_payload_key_with_a_truthy_coroutine() -> None:
    """The positive control: without this the tests below prove nothing.

    Not a claim about mocks in general — it is the exact shape of all seven
    producer sites, which are ``.get()`` lines on an awaited payload rather than
    the call lines anybody stubbed.
    """
    bare = AsyncMock()

    payload = await bare.find_similar_knowledge("p", "q")
    leaked = payload.get("results", [])

    assert asyncio.iscoroutine(leaked), "the class this double exists for is gone"
    assert leaked, "and it is TRUTHY, which is why the road takes the wrong branch"
    leaked.close()  # this test may not leak the thing it is describing


async def test_the_double_answers_with_the_real_value() -> None:
    """A declared answer arrives as itself, so ``.get()`` is a real dict method."""
    client = gateway_double(find_similar_knowledge={"results": [{"fqn": "a"}]})

    payload = await client.find_similar_knowledge("p", "q")
    got = payload.get("results", [])

    assert not asyncio.iscoroutine(got)
    assert got == [{"fqn": "a"}]
    assert payload.get("absent", "fallback") == "fallback", (
        "a key the answer does not carry must read as absent; a mock would have "
        "made it present and truthy"
    )


@pytest.mark.expects_undeclared_gateway_call
async def test_an_undeclared_call_refuses_by_name() -> None:
    client = gateway_double(find_similar_knowledge={"results": []})

    with pytest.raises(UndeclaredGatewayCall) as caught:
        await client.get_session_branch("session")

    assert "get_session_branch" in str(caught.value), (
        "the refusal must name the method; 'a gateway call was not stubbed' "
        "leaves the reader to find which one out of sixty-eight"
    )
    assert refusals_recorded() == ("get_session_branch",), (
        "the marker excuses this test from the teardown check, so the ledger has "
        "to be asserted here or the excuse would hide a broken ledger"
    )


@pytest.mark.expects_undeclared_gateway_call
async def test_the_refusal_survives_the_best_effort_handler_it_hides_behind() -> None:
    """Why the refusal is a ``BaseException`` and not an ``AssertionError``.

    Three of the seven producer sites sit inside ``try: ... except Exception:
    pass``. An ordinary error there is swallowed, the test takes the degraded
    road, and the run stays green — the defect wearing the fix's clothes.
    """
    client = gateway_double()
    reached_the_swallow = False

    with pytest.raises(UndeclaredGatewayCall):
        try:
            await client.get_problem_kinds("p")
        except Exception:  # noqa: BLE001 - the production shape, on purpose
            reached_the_swallow = True

    assert not reached_the_swallow, (
        "an Exception subclass would have been absorbed here, which is exactly "
        "the posture in metrics.py and knowledge_tool.py"
    )
    assert refusals_recorded() == ("get_problem_kinds",)


@pytest.mark.expects_undeclared_gateway_call
async def test_a_swallowing_gather_hides_the_refusal_and_the_ledger_does_not() -> None:
    """The one posture the exception class cannot beat, and why the ledger exists.

    ``asyncio.gather(..., return_exceptions=True)`` captures a ``BaseException`` as
    a VALUE, so widening the class makes the capture MORE certain, not less. The
    idiom below — gather, ``isinstance(result, BaseException)``, log and continue
    with ``[]`` — is the repo's, not an invention: `gateway_client.py:960`,
    `rag_service/grpc_server.py:945`, `orchestrator/workflows/review_groups.py:379`,
    `analysis_worker/storage.py:960`, `api_gateway/routes/search.py:182`.

    It is replicated here rather than driven through `get_reflection_context`
    because that method is itself on ``AsyncHTTPClient``: the double refuses it by
    name before its body can run, so the real site cannot demonstrate the hole it
    contains. Found by `ai-council-4f`.
    """
    client = gateway_double()

    async def road() -> dict[str, list[object]]:
        results = await asyncio.gather(
            client.get_problem_kinds("p"), return_exceptions=True,
        )
        return {"kinds": [] if isinstance(results[0], BaseException) else results[0]}

    answer = await road()

    assert answer == {"kinds": []}, (
        "the refusal did not survive the road — if this ever fails, the gather "
        "stopped capturing and the ledger has one less reason to exist"
    )
    assert refusals_recorded() == ("get_problem_kinds",), (
        "the road answered honest-looking emptiness; only a record that never "
        "travelled through it can say a question went unanswered"
    )


async def test_a_declared_answer_may_be_a_failure() -> None:
    """A degraded branch is ASKED for, never inherited from a mock that answers
    anything — otherwise the best-effort path is tested by accident or not at all."""
    client = gateway_double(get_problem_kinds=RuntimeError("gateway is down"))

    with pytest.raises(RuntimeError, match="gateway is down"):
        await client.get_problem_kinds("p")


def test_a_misspelled_method_fails_at_the_fixture() -> None:
    """``spec`` is what makes a typo a failure instead of a new mock attribute."""
    with pytest.raises(AttributeError, match="find_similiar_knowledge"):
        gateway_double(find_similiar_knowledge={"results": []})
