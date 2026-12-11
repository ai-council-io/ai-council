"""The applier reads a pass by the answers' state and the named answers by their names — two statements, chosen by
the caller (KR-45, part B).

What it does not see: the plan each statement takes (the plan gate of KR-22) or what either answers on a store (the
Neo4j tests of `claim_application`); only which of the two each road asks, and with what.

One statement taking both through ``$fqns IS NULL OR r.fqn IN $fqns`` gets one plan for both, and the planner kept
the one that reads every answer of the project. So the choice is the code's: a road that names its answers — the
record's capture of the code it checked, a pass over the named ones — must ask the named form, and only a pass with
no names the other.
"""

from __future__ import annotations

from typing import Any

from graph_service.domain.claim_application import (
    NAMED_VERDICTS_CYPHER,
    VERDICTS_CYPHER,
    apply_answered_reviews,
    capture_code_checks,
)

PID = "11111111-4545-4545-4545-000000000001"


class _Asked:
    """A store that answers nothing and keeps every statement it was asked, with its parameters."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401 — Cypher params
        self.asked.append((cypher, params))
        return []

    def verdict_reads(self) -> list[tuple[str, dict[str, Any]]]:
        return [(c, p) for c, p in self.asked if c in (VERDICTS_CYPHER, NAMED_VERDICTS_CYPHER)]


async def test_a_pass_with_no_names_reads_by_state() -> None:
    store = _Asked()
    await apply_answered_reviews(store, project_id=PID)  # type: ignore[arg-type]

    [(cypher, params)] = store.verdict_reads()
    assert cypher == VERDICTS_CYPHER and "fqns" not in params and params["pid"] == PID


async def test_a_pass_over_named_answers_reads_them_by_name() -> None:
    store = _Asked()
    await apply_answered_reviews(store, project_id=PID, request_fqns=["a", "b"])  # type: ignore[arg-type]

    [(cypher, params)] = store.verdict_reads()
    assert (cypher, params["fqns"], params["pid"]) == (NAMED_VERDICTS_CYPHER, ["a", "b"], PID)


async def test_a_pass_naming_nothing_reads_nothing_of_the_project() -> None:
    """An empty list of names is a pass over nothing — not a pass over every open answer."""
    store = _Asked()
    await apply_answered_reviews(store, project_id=PID, request_fqns=[])  # type: ignore[arg-type]

    [(cypher, params)] = store.verdict_reads()
    assert (cypher, params["fqns"]) == (NAMED_VERDICTS_CYPHER, [])


async def test_the_capture_of_a_record_reads_its_answers_by_name() -> None:
    store = _Asked()
    await capture_code_checks(store, project_id=PID, request_fqns=["a"])  # type: ignore[arg-type]

    [(cypher, params)] = store.verdict_reads()
    assert (cypher, params["fqns"], params["limit"]) == (NAMED_VERDICTS_CYPHER, ["a"], 1)
