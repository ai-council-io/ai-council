"""The seed journal's coverage answer is a TRI-STATE, and every hop must keep all three.

`history_truncated` says whether the cap cut a repository's history short. `None` is the
third state and is not a decoration: it means the run never enumerated the history, so
nobody can say — and the field it replaced could not express that. `skipped_over_cap` was
an `INTEGER NOT NULL DEFAULT 0`, so a run that could not reach the forge journalled `0`,
which reads as "nothing was left out" about a listing that never arrived (audit AF-71, the
same shape AF-72 fixed one field over).

## Why a gate rather than trust

This path has eaten fields before — `deleted_at`, `deleted`, `branches`, `has_more` — and
the failure is always silent: a schema, a mapper or a projection that does not name a key
drops it with no error and no failing test. Here the risk is narrower and quieter still,
because the value that gets lost is a `None`: `history_truncated=row.history_truncated`
and `history_truncated=bool(row.history_truncated)` look equally reasonable at every hop,
and only one of them can say "nobody looked".

So the three states are driven through the REAL mapper and the REAL route, and what is
asserted is that they stay three. A test that checked only `True`/`False` would pass
against every implementation that collapses the third.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from ai_council_proto.ai_council.state.v1 import (
    KnowledgeSeedRun as ProtoKnowledgeSeedRun,
)
from ai_council_proto.ai_council.state.v1 import (
    ListKnowledgeSeedRunsResponse,
)
from api_gateway.routes.knowledge import list_knowledge_seed_runs
from state_service.models import KnowledgeSeedRun as SeedRunRow
from state_service.project_run_rpcs import _knowledge_seed_run_to_proto

#: The three answers the producer can give.
COVERAGE_STATES: tuple[bool | None, ...] = (True, False, None)


def _row(history_truncated: bool | None) -> SeedRunRow:  # noqa: FBT001
    """A `knowledge_seed_run` row, shaped like the ORM model the mapper reads.

    Cast rather than constructed: the real model needs a session to acquire its defaults,
    and the mapper only reads attributes. The project idiom for a stand-in of a real type.
    """
    return cast("SeedRunRow", _RowFields(history_truncated))


class _RowFields:
    def __init__(self, history_truncated: bool | None) -> None:  # noqa: FBT001
        self.id = "run-1"
        self.project_id = "p-1"
        self.repository_id = "r-1"
        self.provider = "gitlab"
        self.provider_repo_id = "42"
        self.status = "succeeded"
        self.captured = 0
        self.already_captured = 0
        self.failed_units = 0
        self.history_truncated = history_truncated
        self.reason = ""
        self.triggered_by = "sweep"
        self.started_at = datetime(2026, 8, 27, 12, 0, tzinfo=UTC)
        self.finished_at = datetime(2026, 8, 27, 12, 1, tzinfo=UTC)


def _request(runs: list[ProtoKnowledgeSeedRun]) -> Any:  # noqa: ANN401
    async def _list(_req: Any) -> ListKnowledgeSeedRunsResponse:  # noqa: ANN401
        return ListKnowledgeSeedRunsResponse(runs=runs)

    pool = SimpleNamespace(state=SimpleNamespace(list_knowledge_seed_runs=_list))
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(grpc_pool=pool)))


class TestTheStateServiceMapperKeepsAllThree:
    def test_each_state_survives_the_proto_hop_unchanged(self) -> None:
        carried = [
            _knowledge_seed_run_to_proto(_row(s)).history_truncated
            for s in COVERAGE_STATES
        ]
        assert carried == [True, False, None]

    def test_the_three_are_still_distinguishable_after_the_hop(self) -> None:
        """The control the assertion above needs.

        `[True, False, None]` compares equal to `[1, 0, None]` in Python, so the first
        test alone cannot tell a boolean from an integer that happens to agree. What has
        to hold is that no two of the three states arrive as the same value.
        """
        carried = [
            _knowledge_seed_run_to_proto(_row(s)).history_truncated
            for s in COVERAGE_STATES
        ]
        assert len({repr(v) for v in carried}) == len(COVERAGE_STATES)


@pytest.mark.asyncio
class TestTheGatewayRouteKeepsAllThree:
    async def test_each_state_reaches_the_client_unchanged(self) -> None:
        runs = [_knowledge_seed_run_to_proto(_row(s)) for s in COVERAGE_STATES]
        body = await list_knowledge_seed_runs(_request(runs), project_id="p-1")
        assert [r["history_truncated"] for r in body["runs"]] == [True, False, None]

    async def test_the_key_is_present_even_when_the_answer_is_unknown(self) -> None:
        """Absence and `null` are different news to a reader.

        A row whose key is missing is a shape the client does not know; a row whose key is
        `null` is a run that could not judge its own coverage. The UI branches on the
        second and would reach the right cell for the first only by accident.
        """
        runs = [_knowledge_seed_run_to_proto(_row(None))]
        body = await list_knowledge_seed_runs(_request(runs), project_id="p-1")
        assert "history_truncated" in body["runs"][0]
        assert body["runs"][0]["history_truncated"] is None

    async def test_every_key_the_proto_carries_is_declared_by_the_route(self) -> None:
        """Derived from the producer, not from a list somebody maintains.

        A hand-written expectation is written by the same author who forgot a key, so it
        forgets the same key. The proto message's own field set is the expectation, minus
        the one the route deliberately drops.
        """
        runs = [_knowledge_seed_run_to_proto(_row(True))]
        body = await list_knowledge_seed_runs(_request(runs), project_id="p-1")

        #: Declared, so an omission reads as a decision rather than an oversight:
        #: `project_id` is the path parameter the caller already holds.
        dropped_on_purpose = {"project_id"}
        expected = set(ProtoKnowledgeSeedRun.__dataclass_fields__) - dropped_on_purpose
        assert expected <= set(body["runs"][0])
