"""The last hop before the column validates the operator's classification (ADR-112).

A mapping arriving over the wire never passed through the editor — a script, an older UI, a
direct gRPC call. Dropping an unusable entry here would leave the operator with a
classification they believe they set and that governs nothing: the same silent-inert failure
the whole field exists to remove, one layer deeper and invisible to everyone.

So the rule is: stored whole, or refused with the offending status id in the message. The
refusal travels as ``INVALID_ARGUMENT``, which the gateway already renders as a 400 carrying
state-service's own words, so the person editing the form reads the reason rather than
"internal error".
"""

from __future__ import annotations

import json
from typing import Any

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    SetProjectTicketSourceStatusMappingRequest,
)
from state_service.servicer import StateServiceImpl

_SOURCE = "11111111-1111-1111-1111-111111111111"


class _Repo:
    """Records the mapping that reached the column, and nothing else."""

    def __init__(self, *, updated: bool = True) -> None:
        self.calls: list[tuple[str, dict[str, str]]] = []
        self._updated = updated

    async def set_project_ticket_source_status_mapping(
        self, source_id: str, mapping: dict[str, str],
    ) -> bool:
        self.calls.append((source_id, mapping))
        return self._updated


def _impl(repo: Any) -> StateServiceImpl:
    return StateServiceImpl(repo)


async def _send(impl: StateServiceImpl, raw: str) -> Any:
    return await impl.set_project_ticket_source_status_mapping(
        SetProjectTicketSourceStatusMappingRequest(id=_SOURCE, status_mapping=raw),
    )


@pytest.mark.asyncio
class TestWhatIsStored:
    async def test_a_well_formed_mapping_reaches_the_column_whole(self) -> None:
        repo = _Repo()

        resp = await _send(_impl(repo), json.dumps({"12": "rejected", "5": "done"}))

        assert resp.updated is True
        assert repo.calls == [(_SOURCE, {"12": "rejected", "5": "done"})]

    async def test_an_empty_mapping_is_a_write_not_a_no_op(self) -> None:
        """Clearing the classification is how an operator goes back to the tracker's own
        answer, so it must actually reach the column — a guard that skipped it would make
        un-classifying impossible and look like the form not saving."""
        repo = _Repo()

        for raw in ("", "{}"):
            repo.calls.clear()

            await _send(_impl(repo), raw)

            assert repo.calls == [(_SOURCE, {})]

    async def test_a_binding_that_is_gone_answers_false_rather_than_raising(self) -> None:
        """Same contract as the enabled flag beside it: the row may have been deleted
        while the form was open, and that is not an error the operator caused."""
        repo = _Repo(updated=False)

        resp = await _send(_impl(repo), json.dumps({"5": "done"}))

        assert resp.updated is False


@pytest.mark.asyncio
class TestWhatIsRefused:
    @pytest.mark.parametrize(
        ("raw", "expected_in_message"),
        [
            ('{"Closed": "done"}', "Closed"),
            ('{"5": "finished"}', "finished"),
            ('["5", "done"]', "object"),
            ("{not json", "JSON"),
        ],
    )
    async def test_an_unusable_mapping_names_what_is_wrong(
        self, raw: str, expected_in_message: str,
    ) -> None:
        repo = _Repo()

        with pytest.raises(grpclib.GRPCError) as exc:
            await _send(_impl(repo), raw)

        assert exc.value.status is grpclib.const.Status.INVALID_ARGUMENT
        assert expected_in_message in (exc.value.message or "")
        assert repo.calls == [], "nothing may reach the column"

    async def test_one_bad_entry_refuses_the_whole_write(self) -> None:
        """Not "store the good half": the operator submitted one classification, and a
        partial save is a mapping nobody authored — with no way to see which half landed."""
        repo = _Repo()

        with pytest.raises(grpclib.GRPCError):
            await _send(_impl(repo), json.dumps({"5": "done", "7": "maybe"}))

        assert repo.calls == []
