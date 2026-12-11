"""How many entries matched is a fact about the DELIVERY, and it rode on the entries.

`KNOWLEDGE_CANDIDATES_PROJECTION` says so in its own docstring — "the same number on every
row of one delivery ... it describes the delivery, not the entry" — and names repetition as
the price of not reshaping three call paths. That price is not repetition. It is that the
number is gone whenever the row list is, and the row list empties on exactly the response
where the number matters most: the one where the per-session redelivery filter withheld
everything, so the reader is holding some of this file's knowledge and none of the rest, and
nothing in the payload can tell them how much rest there is.

Measured live 2026-09-08, three calls under one fresh session id against
`services/graph-service/src/graph_service/domain/knowledge.py`:

    call 1: withheld= 0   delivered= 10   candidates= [148]
    call 2: withheld= 10  delivered= 0    candidates= []
    call 3: withheld= 10  delivered= 0    candidates= []

`withheld_knowledge` survives that (it is on the envelope, by an explicit decision recorded
where it is initialised). The count it should be read against does not. So the envelope
carries `knowledge_candidates` beside it, sourced from the rows BEFORE the filter runs.

## The second half, added 2026-09-09: a count is not a road

Surviving as a NUMBER was still not enough. "Ten of them were delivered to this session
earlier" is true and unusable the moment those ten are no longer in the reader's context, and
nothing about a twenty-minute window keeps them there — a compaction, a long turn or a
restart empties one inside it. So the envelope also carries `withheld`, one address row per
withheld entry, and `TestTheWithheldAreAddressable` below pins it.

Both keys stay. `withheld` is the material; `withheld_knowledge` is what a hook installed
before that key existed reads, and hook/server skew is normal operation here — the hook is
installed per developer by `install-hooks.sh` while graph-service is a container on its own
deploy schedule. Dropping the int would hand every stale hook the ORIGINAL defect back
(withheld entries counted as never sent), which is the thing being repaired.

WHAT TURNS THESE RED: take `knowledge_candidates` out of `get_context_for_path`'s result, or
compute it from `delivered` instead of from `knowledge_entries` — the second is the shape of
the original defect and the first two tests below are what tell them apart. For the address
half: return `withheld` from anything other than the filter's own second element.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from ai_council_shared.knowledge_redelivery import delivery_key
from graph_service.domain.context import get_context_for_path

from tests.unit.test_graph_service.context_repository import context_repository

_PID = "3f2a91c4-5b7e-4d18-9a02-6c1e8f4b3d7a"
_PATH = "src/main.py"
_FQN_A = f"{_PID}::knowledge/decision/b475856c86ed4cb6b8e9bf435a947a96"
_FQN_B = f"{_PID}::knowledge/note/1e8cedce9d11416f9176955ecc4dea75"

#: More than the two rows the delivery limit let through — the difference is the whole point.
_CANDIDATES = 148
#: The version every row carries; what the reader holds is keyed by it (KC-0.1).
_VERSION = "v1"


def _key(fqn: str) -> str:
    """How the reader's hook names an entry it was shown whole (`delivery_key`)."""
    return delivery_key(fqn, _VERSION)


def _repo(knowledge_rows: list[dict[str, Any]]) -> AsyncMock:
    """A repository holding one parsed file whose knowledge query answers ``knowledge_rows``."""
    return context_repository(
        _PID, path=_PATH, file_fqn=f"{_PID}::file/{_PATH}",
        modules=[f"{_PID}::python_module/src.main"], knowledge_rows=knowledge_rows,
    )


def _rows(*fqns: str) -> list[dict[str, Any]]:
    return [
        {"fqn": f, "type": "decision", "title": f"t{i}", "content": "body",
         "content_hash": _VERSION, "candidates": _CANDIDATES}
        for i, f in enumerate(fqns)
    ]


class TestTheFixtureCanExpressTheDefect:
    """The control: the two fixture entries are two keys, and the rows carry the version.

    Keys that collided, or rows keyed over another version than the one held, would make every
    assertion about withholding below pass over a filter that never withheld anything.
    """

    def test_the_fixture_entries_key_to_distinct_identifiers(self) -> None:
        ids = {_key(f) for f in (_FQN_A, _FQN_B)}
        assert len(ids) == 2
        assert {r["content_hash"] for r in _rows(_FQN_A, _FQN_B)} == {_VERSION}


@pytest.mark.asyncio
async def test_the_count_survives_a_response_that_withheld_every_entry() -> None:
    """Call 2 of the live probe. `knowledge` is empty and 148 still has to be sayable."""
    result = await get_context_for_path(
        _repo(_rows(_FQN_A, _FQN_B)), _PID, _PATH,
        held={_key(_FQN_A), _key(_FQN_B)},
    )

    assert result["knowledge"] == []
    assert result["withheld_knowledge"] == 2
    assert result["knowledge_candidates"] == _CANDIDATES, (
        "the count died with the rows that carried it — the reader cannot tell "
        "'nothing is anchored here' from 'you already hold two of a hundred and forty-eight'"
    )


@pytest.mark.asyncio
async def test_the_count_describes_what_matched_not_what_survived_the_filter() -> None:
    """One of two withheld: the count is still 148, never 1 and never 2.

    This is the test that fails if the count is computed from the delivered list, which is
    the same defect one hop later and the likelier way to "fix" this by hand.
    """
    result = await get_context_for_path(
        _repo(_rows(_FQN_A, _FQN_B)), _PID, _PATH,
        held={_key(_FQN_A)},
    )

    assert result["withheld_knowledge"] == 1
    assert len(result["knowledge"]) == 1
    assert result["knowledge_candidates"] == _CANDIDATES


@pytest.mark.asyncio
async def test_a_delivery_that_withholds_nothing_reports_the_same_count() -> None:
    """The control on the ordinary path — the envelope agrees with the rows."""
    result = await get_context_for_path(_repo(_rows(_FQN_A, _FQN_B)), _PID, _PATH)

    assert result["withheld_knowledge"] == 0
    assert result["knowledge_candidates"] == _CANDIDATES
    assert {e["candidates"] for e in result["knowledge"]} == {_CANDIDATES}


@pytest.mark.asyncio
async def test_the_key_is_present_on_the_early_return() -> None:
    """A path that resolves to nothing returns before any knowledge is fetched.

    Same reasoning as `withheld_knowledge` two lines above it in the initialiser: a reader
    must be able to tell "nothing matched" from "this response predates the field", and the
    key would otherwise be absent on exactly the paths that never count anything.
    """
    repo = context_repository(_PID)

    result = await get_context_for_path(repo, _PID, "nope.xyz")

    assert result["knowledge_candidates"] == 0
    assert result["withheld_knowledge"] == 0


class TestTheWithheldAreAddressable:
    """A withheld entry reaches the envelope as an address, not only as a tally.

    The delivered entries are the control that runs the other way: they must keep their
    bodies. A change that reduced everything to addresses would pass every assertion about
    withholding here and empty the channel.
    """

    @pytest.mark.asyncio
    async def test_every_withheld_entry_is_named_by_its_fqn(self) -> None:
        result = await get_context_for_path(
            _repo(_rows(_FQN_A, _FQN_B)), _PID, _PATH,
            held={_key(_FQN_A), _key(_FQN_B)},
        )

        assert [w["fqn"] for w in result["withheld"]] == [_FQN_A, _FQN_B], (
            "the response says ten were withheld and names none of them — the reader has "
            "no way to reach any entry that has since left their context"
        )

    @pytest.mark.asyncio
    async def test_a_withheld_row_carries_an_address_and_no_body(self) -> None:
        """The cost control. Re-sending the body under a sentence saying it was not sent is
        the defect wearing the fix's clothes."""
        result = await get_context_for_path(
            _repo(_rows(_FQN_A)), _PID, _PATH,
            held={_key(_FQN_A)},
        )

        assert set(result["withheld"][0]) == {"fqn", "title", "type"}
        assert result["knowledge"] == [], "control: the entry was withheld, not delivered"

    @pytest.mark.asyncio
    async def test_the_count_and_the_rows_cannot_disagree(self) -> None:
        """Two keys carry one fact, so the drift is gated rather than trusted.

        The int exists for hooks installed before the rows did (see the module docstring).
        Two representations of one number is a real cost, paid deliberately; this is what
        keeps it from becoming two answers.
        """
        for already in (
            set(),
            {_key(_FQN_A)},
            {_key(_FQN_A), _key(_FQN_B)},
        ):
            result = await get_context_for_path(
                _repo(_rows(_FQN_A, _FQN_B)), _PID, _PATH, held=already,
            )
            assert len(result["withheld"]) == result["withheld_knowledge"], (
                f"the rows and the count disagree for held={already!r}"
            )

    @pytest.mark.asyncio
    async def test_the_rows_key_is_present_on_the_early_return(self) -> None:
        """Same reasoning as the two counts beside it: absent and empty must not be the
        same bytes, or a reader cannot tell "nothing was withheld" from "this response
        predates the field"."""
        repo = context_repository(_PID)

        result = await get_context_for_path(repo, _PID, "nope.xyz")

        assert result["withheld"] == []

    @pytest.mark.asyncio
    async def test_a_delivered_entry_keeps_its_body(self) -> None:
        """The control that runs the other way, and the one that would catch an
        over-correction: only the WITHHELD are reduced to addresses."""
        result = await get_context_for_path(_repo(_rows(_FQN_A, _FQN_B)), _PID, _PATH)

        assert result["withheld"] == []
        assert [e.get("content") for e in result["knowledge"]] == ["body", "body"]
