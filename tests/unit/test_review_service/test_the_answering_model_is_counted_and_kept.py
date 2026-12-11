"""Who answered each unit is recorded on the unit, kept across reuse, and counted (ADR-166).

The model a run is signed with is the one the project chose; the one that ANSWERED is
whatever the host worker's endpoint said (`GroupJudgement.answered_by`). On an
installation whose ``claude`` CLI talks to its own gateway the two can differ, and a
reader must be able to see it — including on a run that answered every unit from stored
verdicts, which is why the answer is kept per UNIT rather than per run: a verdict written
by Qwen stays Qwen's when the next run reuses it.

``Coverage.answered_by`` counts, per model, the units in force (checked and reused) whose
answer named it. It is a tri-state by construction, and the three read differently:

    {}                       nobody named a model — verdicts from before v9, or a gateway
                             that names none
    {"claude-sonnet-5": n}   the chosen model answered
    {"qwen3-coder-plus": n}  another model answered under the chosen one's name
"""

from __future__ import annotations

import json
from typing import TypedDict

from review_service.domain.persist import (
    compose_run,
    coverage_answered_by,
    restore_results,
    stored_result,
)
from review_service.domain.plan import plan_run
from review_service.domain.reconcile import Ledger, Outcome
from review_service.domain.turn import TurnReading, record_turn
from review_service.domain.unit_identity import DiffFile, Fingerprint, select_units


class _Line(TypedDict):
    """The line's address, TYPED: a `dict[str, str]` unpacked with `**` type-checks against
    EVERY keyword parameter of the callee, so the day `compose_run` took a mapping
    (`rechecked_because`) this dict claimed a string could land there."""

    project_id: str
    repo_id: str
    branch: str


_LINE: _Line = {"project_id": "pid", "repo_id": "repo", "branch": "feat/x"}


def _units(*paths: str) -> tuple:
    return tuple(select_units([DiffFile(operation="modified", path=p) for p in paths]))


def _prints(units: tuple) -> dict:
    return {u.key: Fingerprint(value=f"fp-{u.key.path}") for u in units}


class TestTheLedger:
    def test_counts_who_answered_the_units_it_reviewed(self) -> None:
        units = _units("src/a.py", "src/b.py", "src/c.py", "src/d.py")
        ledger = Ledger(units)
        a, b, c, d = (u.key for u in units)
        ledger.record(a, Outcome.CHECKED, answered_as="qwen3-coder-plus")
        ledger.record(b, Outcome.REUSED, answered_as="qwen3-coder-plus")
        ledger.record(c, Outcome.CHECKED, answered_as="claude-sonnet-5")
        # A unit the reviewer could not judge was not answered for, whoever spoke.
        ledger.record(d, Outcome.FAILED, reason="could not read it", answered_as="qwen3-max")

        coverage = ledger.finalise(reach=None)

        assert coverage.answered_by == {"qwen3-coder-plus": 2, "claude-sonnet-5": 1}
        assert ledger.answered_as_of(a) == "qwen3-coder-plus"

    def test_a_unit_nobody_named_is_not_counted_as_anybody(self) -> None:
        units = _units("src/a.py")
        ledger = Ledger(units)
        ledger.record(units[0].key, Outcome.CHECKED)

        assert ledger.finalise(reach=None).answered_by == {}


class TestATurn:
    def test_records_its_units_as_answered_by_the_model_the_endpoint_named(self) -> None:
        units = _units("src/a.py", "src/b.py")
        ledger = Ledger(units)

        record_turn(
            ledger, [u.key for u in units], reply='{"findings": []}',
            read=lambda _reply: TurnReading(), answered_as="qwen3-coder-plus",
        )

        assert ledger.finalise(reach=None).answered_by == {"qwen3-coder-plus": 2}

    def test_a_reply_that_is_not_an_answer_records_nobody(self) -> None:
        units = _units("src/a.py")
        ledger = Ledger(units)

        record_turn(
            ledger, [units[0].key], reply="",
            read=lambda _reply: TurnReading(), answered_as="qwen3-coder-plus",
        )

        assert ledger.finalise(reach=None).answered_by == {}


class TestKeptAcrossRuns:
    def _stored_by_a_qwen_run(self) -> dict:
        """What a run that Qwen answered leaves behind, read back the way the next run
        reads it — through the unit nodes `compose_run` writes."""
        units = _units("src/a.py")
        ledger = Ledger(units)
        ledger.record(units[0].key, Outcome.CHECKED, answered_as="qwen3-coder-plus")
        nodes = compose_run(
            **_LINE, incarnation="1", ledger=ledger, fingerprints=_prints(units),
            reach=None, reviewer_model="claude-sonnet-5",
        )
        unit_rows = [
            {k: v for k, v in node.properties.items()} for node in nodes
            if node.properties.get("path") == "src/a.py"
        ]
        return restore_results(unit_rows)

    def test_the_unit_node_carries_who_answered_and_reads_back(self) -> None:
        stored = self._stored_by_a_qwen_run()

        found = stored_result(stored, ["src/a.py"])
        assert found is not None
        assert found.answered_as == "qwen3-coder-plus"

    def test_a_reused_verdict_is_still_the_model_that_wrote_it(self) -> None:
        units = _units("src/a.py")

        plan = plan_run(
            units, fingerprints=_prints(units), stored=self._stored_by_a_qwen_run(),
            allow_reuse=True,
        )

        assert plan.pending == ()
        assert plan.ledger.finalise(reach=None).answered_by == {"qwen3-coder-plus": 1}

    def test_a_fresh_unit_nobody_named_clears_what_an_earlier_run_stored(self) -> None:
        """`BatchUpsert` merges: a key left out keeps the earlier run's value."""
        units = _units("src/a.py")
        ledger = Ledger(units)
        ledger.record(units[0].key, Outcome.CHECKED)

        nodes = compose_run(
            **_LINE, incarnation="1", ledger=ledger, fingerprints=_prints(units), reach=None,
        )

        [unit] = [n for n in nodes if n.properties.get("path") == "src/a.py"]
        assert "answered_as" not in unit.properties
        assert "answered_as" in unit.absent


class TestTheStoredState:
    def test_carries_the_count_and_reads_back(self) -> None:
        units = _units("src/a.py", "src/b.py")
        ledger = Ledger(units)
        for unit in units:
            ledger.record(unit.key, Outcome.CHECKED, answered_as="qwen3-coder-plus")

        nodes = compose_run(
            **_LINE, incarnation="1", ledger=ledger, fingerprints=_prints(units),
            reach=None, reviewer_model="claude-sonnet-5",
        )

        state = nodes[0]
        assert json.loads(state.properties["answered_by"]) == {"qwen3-coder-plus": 2}
        assert coverage_answered_by(state.properties) == {"qwen3-coder-plus": 2}

    def test_a_state_nobody_named_stores_nothing_and_reads_empty(self) -> None:
        units = _units("src/a.py")
        ledger = Ledger(units)
        ledger.record(units[0].key, Outcome.CHECKED)

        state = compose_run(
            **_LINE, incarnation="1", ledger=ledger, fingerprints=_prints(units), reach=None,
        )[0]

        assert "answered_by" not in state.properties
        assert "answered_by" in state.absent
        assert coverage_answered_by(state.properties) == {}

    def test_an_unreadable_stored_count_reads_as_nobody_named(self) -> None:
        """Unknown, never a model: a garbled count must not name anyone."""
        assert coverage_answered_by({"answered_by": "{not json"}) == {}
        assert coverage_answered_by({"answered_by": '["qwen3-max"]'}) == {}
