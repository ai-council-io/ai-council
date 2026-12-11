"""A position of a kind code does not check gets no code task (R-KR-58, KR-7).

Invariant 3 of the knowledge-review programme: decisions and measurements are not checked against
code. The sweep used to raise a code task for ANY position with a kind, so a reviewer read code for
a question whose answer was fixed by construction — `claim_application.plan_code_verdict` never
marks a decision "outdated" and never marks a measurement at all. Measured on stable 2026-10-20:
556 of 1 034 answered code tasks over five days (53.8 %) stood on such a position.

One rule says which kinds the code checks — `claims.code_checks_kind` — and every detection reads
it before any signature is computed, so a position the rule exempts costs nothing beyond the row
that carried it. ``SweepReport.kind_exempt`` counts the positions passed over, not the requests
that would have been raised: the count is taken before the comparison that would say so.

What this file does NOT prove: that the queries it stands in for return what it feeds them. The
whole path over a real Neo4j — including the closing of standing requests and the first check that
classifies a kind — is `tests/integration/test_a_moved_state_raises_one_review_neo4j.py`
(`TestADecisionGetsNoCodeTask`).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from datetime import timedelta
from typing import Any, cast

import pytest
from graph_service.domain import claim_carry, claim_reviews
from graph_service.domain.claim_reviews import (
    ENTRY_STATES_CYPHER,
    MERGED_IN_CYPHER,
    OLD_BASE_SCOPE_CYPHER,
    OWN_POSITIONS_CYPHER,
    POSITION_KINDS_CYPHER,
    POSITIONS_ON_LINES_CYPHER,
    REASON_BORROWED,
    REASON_CHANGE_CHECKED_ONLY,
    REASON_CODE_CHANGED,
    REASON_OLD_BASE,
    REASON_WORK_NOT_LANDED,
    Reading,
    SweepReport,
)
from graph_service.domain.claims import (
    CLAIM_KINDS,
    KINDS_NOT_CHECKED_BY_CODE,
    POSITIONS_CYPHER,
    code_checks_kind,
)
from graph_service.domain.uncommitted import OverdueWork
from graph_service.repository import Neo4jRepository

pytestmark = pytest.mark.requirement("R-KR-58")

PID = "c0ffee00-1111-2222-3333-444444444444"
REPO_ID = "deadbeef-1111-2222-3333-444444444444"
MAIN = f"{PID}::branch/{REPO_ID}/main"
FEAT = f"{PID}::branch/{REPO_ID}/feat"
SYMBOL = "python_function/ai-council.m.f"
QUIET = timedelta(0)

#: The line as `ACTIVE_LINES_CYPHER` returns it.
LINE: dict[str, Any] = {
    "fqn": MAIN, "repo_id": REPO_ID, "name": "main", "incarnation": "1",
    "has_overlay": False, "tip_sha": "c2", "overlay_sha": "", "is_base": True,
    "tip_committed_at": "2026-10-10T00:00:00+00:00",
}
OTHER_LINE: dict[str, Any] = {**LINE, "fqn": FEAT, "name": "feat", "is_base": False}

#: What the line's code says now — moved away from every position's `verified_fingerprints`.
MOVED = {SYMBOL: "fp-now"}


def _entry(name: str) -> str:
    return f"{PID}::knowledge/note/{name}"


def _claim_props(name: str, kind: str) -> dict[str, Any]:
    return {
        "fqn": f"{PID}::claim/{name}", "entry_fqn": _entry(name), "kind": kind,
        "entry_hash": "h1", "verified_commit": "c1",
        "verified_fingerprints": json.dumps({SYMBOL: "fp-then"}),
        "written_at": "2026-09-29T00:00:00+00:00", "updated_at": "2026-10-01T00:00:00+00:00",
    }


def _own_row(name: str, kind: str, line_fqn: str = MAIN) -> dict[str, Any]:
    return {
        "line_fqn": line_fqn, "entry_fqn": _entry(name), "content_hash": "h1",
        "updated_at": "2026-10-01T00:00:00+00:00", "claim": _claim_props(name, kind),
    }


class _Repo:
    """Answers the sweep's reads from fixed rows, by the query constant each detection sends."""

    def __init__(
        self,
        *,
        own: list[dict[str, Any]] | None = None,
        positions: list[dict[str, Any]] | None = None,
        kinds: list[dict[str, Any]] | None = None,
        old_base: list[dict[str, Any]] | None = None,
        entries: Sequence[str] = (),
        merged: dict[str, list[str]] | None = None,
    ) -> None:
        self._own = own or []
        self._positions = positions or []
        self._kinds = kinds or []
        self._old_base = old_base or []
        self._entries = list(entries)
        self._merged = merged or {}
        self.asked: list[str] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.asked.append(cypher)
        if cypher == OWN_POSITIONS_CYPHER:
            return self._own
        if cypher == POSITIONS_CYPHER:
            return self._positions
        if cypher == POSITION_KINDS_CYPHER:
            wanted = {(str(p["entry"]), str(p["line"])) for p in params["pairs"]}
            return [row for row in self._kinds if (row["entry_fqn"], row["line_fqn"]) in wanted]
        if cypher == ENTRY_STATES_CYPHER:
            return [
                {"entry_fqn": fqn, "content_hash": "h1", "updated_at": "2026-10-01T00:00:00+00:00"}
                for fqn in params["entry_fqns"] if fqn in self._entries
            ]
        if cypher == MERGED_IN_CYPHER:
            return [{"line_fqn": k, "sources": v} for k, v in self._merged.items()]
        if cypher == POSITIONS_ON_LINES_CYPHER:
            return [{"entry_fqn": fqn} for fqn in self._entries]
        if cypher == OLD_BASE_SCOPE_CYPHER:
            return self._old_base
        return []


def _fake(**rows: Any) -> Neo4jRepository:  # noqa: ANN401
    """The fake as a detection sees it: a repository it only ever calls `query` on."""
    return cast("Neo4jRepository", _Repo(**rows))


@pytest.fixture
def no_neighbours(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reads this file is not about: nothing is replaced, the line's code has moved, and a
    branch reads only its own line."""

    async def replaced_on(*_: Any, **__: Any) -> set[str]:  # noqa: ANN401
        return set()

    async def code_on(*_: Any, **__: Any) -> dict[str, str | None]:  # noqa: ANN401
        return dict(MOVED)

    async def hops(*_: Any, **__: Any) -> dict[str, int]:  # noqa: ANN401
        return {FEAT: 0, MAIN: 1}

    monkeypatch.setattr(claim_reviews, "replaced_on", replaced_on)
    monkeypatch.setattr(claim_reviews, "_code_on", code_on)
    monkeypatch.setattr(claim_reviews, "_hops", hops)


class TestTheRule:
    def test_the_code_checks_a_description_and_a_position_with_no_verdict(self) -> None:
        assert code_checks_kind("code_description") is True
        # A baseline position (detection 0) carries the code its entry was written on and no
        # verdict: it is still measured against the line's code — that is detection 1's subject.
        assert code_checks_kind("") is True

    def test_the_code_checks_neither_a_decision_nor_a_measurement(self) -> None:
        assert code_checks_kind("decision") is False
        assert code_checks_kind("measurement") is False

    def test_the_exempt_kinds_are_kinds(self) -> None:
        """A typo in the set would exempt nothing and read as a working rule."""
        assert KINDS_NOT_CHECKED_BY_CODE < CLAIM_KINDS


class TestOwnPositions:
    """Detection 1: the line's own positions against the code as it is now."""

    async def test_a_description_whose_code_moved_is_asked(self, no_neighbours: None) -> None:
        del no_neighbours
        report = SweepReport()
        specs = await claim_reviews._own_positions(
            _fake(own=[_own_row("desc", "code_description")]), PID, {MAIN: LINE}, QUIET, report=report,
        )

        assert [(s.entry_fqn, s.reasons) for s in specs] == [(_entry("desc"), (REASON_CODE_CHANGED,))]
        assert report.kind_exempt == 0

    @pytest.mark.parametrize("kind", sorted(KINDS_NOT_CHECKED_BY_CODE))
    async def test_the_same_move_under_an_exempt_kind_is_asked_nothing(
        self, kind: str, no_neighbours: None,
    ) -> None:
        del no_neighbours
        report = SweepReport()
        specs = await claim_reviews._own_positions(
            _fake(own=[_own_row("x", kind)]), PID, {MAIN: LINE}, QUIET, report=report,
        )

        assert specs == []
        assert report.kind_exempt == 1, "the positions passed over are counted"

    async def test_each_position_is_judged_by_its_own_kind(self, no_neighbours: None) -> None:
        del no_neighbours
        report = SweepReport()
        specs = await claim_reviews._own_positions(
            _fake(own=[
                _own_row("desc", "code_description"),
                _own_row("dec", "decision"),
                _own_row("meas", "measurement"),
                _own_row("base", ""),
            ]),
            PID, {MAIN: LINE}, QUIET, report=report,
        )

        assert sorted(s.entry_fqn for s in specs) == [_entry("base"), _entry("desc")]
        assert report.kind_exempt == 2


class TestBorrowedPositions:
    """Detection 2: a position a line reads from another line, against this line's code."""

    def _repo(self, kind: str) -> Neo4jRepository:
        return _fake(
            positions=[{
                "entry_fqn": _entry("x"), "line_fqn": MAIN, "claim": _claim_props("x", kind),
            }],
            entries=[_entry("x")],
            merged={FEAT: [MAIN]},
        )

    async def test_a_description_read_on_other_code_is_asked(self, no_neighbours: None) -> None:
        del no_neighbours
        report = SweepReport()
        specs = await claim_reviews._borrowed(
            self._repo("code_description"), PID, {FEAT: OTHER_LINE}, QUIET, report=report,
        )

        assert [(s.entry_fqn, s.reasons) for s in specs] == [(_entry("x"), (REASON_BORROWED,))]
        assert report.kind_exempt == 0

    @pytest.mark.parametrize("kind", sorted(KINDS_NOT_CHECKED_BY_CODE))
    async def test_an_exempt_kind_read_on_other_code_is_asked_nothing(
        self, kind: str, no_neighbours: None,
    ) -> None:
        del no_neighbours
        report = SweepReport()
        specs = await claim_reviews._borrowed(
            self._repo(kind), PID, {FEAT: OTHER_LINE}, QUIET, report=report,
        )

        assert specs == []
        assert report.kind_exempt == 1


class TestWorkThatNeverLanded:
    """R-KR-54: an entry whose uncommitted work has not reached its line in seven days."""

    OVERDUE = (OverdueWork(entry_fqn=_entry("x"), line_fqn=MAIN, over="c0", files=("m.py",)),)

    def _repo(self, kind: str | None) -> Neo4jRepository:
        kinds = [] if kind is None else [{"entry_fqn": _entry("x"), "line_fqn": MAIN, "kind": kind}]
        return _fake(entries=[_entry("x")], kinds=kinds)

    @pytest.mark.parametrize("kind", [None, "", "code_description"])
    async def test_an_entry_the_code_checks_is_asked(self, kind: str | None) -> None:
        report = SweepReport()
        specs = await claim_reviews._work_not_landed(
            self._repo(kind), PID, self.OVERDUE, {MAIN: LINE}, QUIET, report=report,
        )

        assert [s.reasons for s in specs] == [(REASON_WORK_NOT_LANDED,)]
        assert report.kind_exempt == 0

    @pytest.mark.parametrize("kind", sorted(KINDS_NOT_CHECKED_BY_CODE))
    async def test_an_entry_standing_on_an_exempt_position_is_asked_nothing(self, kind: str) -> None:
        report = SweepReport()
        specs = await claim_reviews._work_not_landed(
            self._repo(kind), PID, self.OVERDUE, {MAIN: LINE}, QUIET, report=report,
        )

        assert specs == []
        assert report.kind_exempt == 1


class TestTheBacklogAskedWhole:
    """The old base and the entries nobody read whole (KC-2.35): a code task with no diff."""

    #: The line's commit is newer than the entry's last edit, or the backlog waits for newer code.
    LINE: dict[str, Any] = {**LINE, "tip_committed_at": "2026-10-19T00:00:00+00:00"}

    def _row(self, reason: str, *kinds: str) -> dict[str, Any]:
        return {
            "entry_fqn": _entry("x"), "content_hash": "h1",
            "updated_at": "2026-10-01T00:00:00+00:00", "reason": reason, "kinds": list(kinds),
        }

    async def _ask(self, row: dict[str, Any], report: SweepReport) -> list[Any]:
        return await claim_reviews._old_base(
            _fake(old_base=[row]), PID, {MAIN: self.LINE}, Reading({}), QUIET, (), report,
        )

    async def test_an_entry_with_no_verdict_is_asked_whole(self) -> None:
        """The old base itself is never exempt: with no verdict there is no kind yet, and that
        first check is what says one."""
        report = SweepReport()

        specs = await self._ask(self._row(REASON_OLD_BASE), report)

        assert [s.reasons for s in specs] == [(REASON_OLD_BASE,)]
        assert report.kind_exempt == 0

    async def test_a_description_nobody_read_whole_is_asked_whole(self) -> None:
        report = SweepReport()

        specs = await self._ask(self._row(REASON_CHANGE_CHECKED_ONLY, "code_description"), report)

        assert [s.reasons for s in specs] == [(REASON_CHANGE_CHECKED_ONLY,)]
        assert report.kind_exempt == 0

    @pytest.mark.parametrize("kind", sorted(KINDS_NOT_CHECKED_BY_CODE))
    async def test_an_exempt_kind_nobody_read_whole_is_asked_nothing(self, kind: str) -> None:
        """A verdict the code does not check does not become checkable by being asked whole."""
        report = SweepReport()

        specs = await self._ask(self._row(REASON_CHANGE_CHECKED_ONLY, kind), report)

        assert specs == []
        assert report.kind_exempt == 1

    async def test_a_description_beside_a_decision_is_still_asked(self) -> None:
        """Control: the entry holds a position the code DOES check on one of the lines counted."""
        report = SweepReport()

        specs = await self._ask(
            self._row(REASON_CHANGE_CHECKED_ONLY, "decision", "code_description"), report,
        )

        assert [s.reasons for s in specs] == [(REASON_CHANGE_CHECKED_ONLY,)]
        assert report.kind_exempt == 0


READ = "python_function/ai-council.m.read_it"
NOT_READ = "python_function/ai-council.m.not_read"


def _carryable_props(name: str, **overrides: Any) -> dict[str, Any]:  # noqa: ANN401
    """A description whose code verdict read ``READ`` and quoted the code — on code that moved only
    under ``NOT_READ`` (`MOVED_OUTSIDE`)."""
    return {
        **_claim_props(name, "code_description"),
        "verified_fingerprints": json.dumps({READ: "fp-read", NOT_READ: "fp-then"}),
        "checked_symbols": json.dumps([READ]),
        "grounds_json": json.dumps([{"source": "code", "ref": "m.py", "quote": "return 1"}]),
        "grounds_cut": "false",
        **overrides,
    }


MOVED_OUTSIDE = {READ: "fp-read", NOT_READ: "fp-now"}


@pytest.fixture
def moved_outside(no_neighbours: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """The line's code moved under the symbol no verdict read, and only there."""
    del no_neighbours

    async def code_on(*_: Any, **__: Any) -> dict[str, str | None]:  # noqa: ANN401
        return dict(MOVED_OUTSIDE)

    monkeypatch.setattr(claim_reviews, "_code_on", code_on)


class TestACarryIsOffered:
    """KR-12: a shift outside what a code verdict read is offered to the carry — only for a code
    change on the line's own position, and not while the project's holdouts disagree."""

    async def _own(self, *rows: dict[str, Any]) -> list[claim_reviews.RequestSpec]:
        return await claim_reviews._own_positions(_fake(own=list(rows)), PID, {MAIN: LINE}, QUIET, report=SweepReport())

    async def test_a_shift_outside_what_the_verdict_read_is_a_candidate(self, moved_outside: None) -> None:
        del moved_outside
        row = {**_own_row("desc", "code_description"), "claim": _carryable_props("desc")}

        [spec] = await self._own(row)

        assert spec.reasons == (REASON_CODE_CHANGED,)
        assert spec.carry_candidate is not None and spec.carry_candidate.moved_outside == (NOT_READ,)
        assert (spec.carry_sha, spec.carry_prev_holds) == ("c2", True)

    async def test_a_marked_position_is_offered_as_not_holding(self, moved_outside: None) -> None:
        """A divergence found on code older than the entry, and the line still on code older than it
        (2026-10-10): not caught up, so the shift may be carried — with the verdict «does not hold»."""
        del moved_outside
        claim = _carryable_props(
            "desc", diverges_since="c1", divergence="not yet", code_committed_at="2026-10-05T00:00:00+00:00",
            written_at="2026-10-15T00:00:00+00:00",
        )

        [spec] = await self._own({**_own_row("desc", "code_description"), "claim": claim})

        assert spec.carry_candidate is not None and spec.carry_prev_holds is False

    async def test_a_shift_of_what_the_verdict_read_is_asked(self, no_neighbours: None) -> None:
        del no_neighbours  # the code moved under every symbol (`MOVED` holds `SYMBOL` only)
        row = {**_own_row("desc", "code_description"), "claim": _carryable_props(
            "desc", verified_fingerprints=json.dumps({SYMBOL: "fp-then"}), checked_symbols=json.dumps([SYMBOL]),
        )}

        [spec] = await self._own(row)

        assert spec.carry_candidate is None and spec.carry_sha == ""

    async def test_a_verdict_on_text_the_entry_no_longer_has_is_asked(self, moved_outside: None) -> None:
        """The entry was edited after its verdict: the verdict answers words the entry no longer says,
        so the shift is asked, never offered — the write's own compare-and-set would refuse it anyway."""
        del moved_outside
        row = {**_own_row("desc", "code_description"), "content_hash": "h2", "claim": _carryable_props("desc")}

        [spec] = await self._own(row)

        assert spec.reasons == (REASON_CODE_CHANGED,)
        assert spec.carry_candidate is None and spec.carry_sha == ""

    async def test_a_divergence_the_code_caught_up_with_is_asked(self, moved_outside: None) -> None:
        """Found on code older than the entry, and the line now on newer code: asked again, never
        carried — the very case the old answer cannot speak for."""
        del moved_outside
        claim = _carryable_props(
            "desc", diverges_since="c1", divergence="not yet", code_committed_at="2026-09-01T00:00:00+00:00",
        )

        [spec] = await self._own({**_own_row("desc", "code_description"), "claim": claim})

        assert spec.reasons == (REASON_CODE_CHANGED, claim_reviews.REASON_CODE_CAUGHT_UP)
        assert spec.carry_candidate is None

    @staticmethod
    def _agreement(answered: int, agreed: int) -> list[dict[str, Any]]:
        return [{"project_id": PID, "answered": answered, "agreed": agreed}]

    async def _carried(
        self, specs: list[claim_reviews.RequestSpec], agreement: list[dict[str, Any]],
    ) -> tuple[list[claim_reviews.RequestSpec], SweepReport]:
        repo = _Repo()
        original = repo.query

        async def query(cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
            if cypher == claim_carry.CARRY_AGREEMENT_CYPHER:
                return agreement
            return await original(cypher, **params)

        repo.query = query  # type: ignore[method-assign]
        report = SweepReport()
        return await claim_reviews._carried(cast("Neo4jRepository", repo), PID, specs, report), report

    async def _candidates(self, count: int) -> list[claim_reviews.RequestSpec]:
        rows = [{**_own_row(f"e{i}", "code_description"), "claim": _carryable_props(f"e{i}")} for i in range(count)]
        return await self._own(*rows)

    async def test_one_in_ten_goes_to_the_model_and_the_rest_to_the_carry(self, moved_outside: None) -> None:
        del moved_outside
        specs = await self._candidates(40)

        marked, report = await self._carried(specs, self._agreement(0, 0))

        held = {s.key for s in marked if s.carry == claim_carry.CARRY_HOLDOUT}
        offered = {s.key for s in marked if s.carry == claim_carry.CARRY_CANDIDATE}
        assert held == {s.key for s in specs if claim_carry.holdout(s.key)}
        assert held and offered and held | offered == {s.key for s in specs}
        assert (report.carry_holdouts, report.carry_candidates) == (len(held), len(offered))
        assert report.carry_paused is False

    async def test_a_disagreeing_window_pauses_the_carry(self, moved_outside: None) -> None:
        del moved_outside
        specs = await self._candidates(5)

        marked, report = await self._carried(specs, self._agreement(40, 35))

        assert [s.carry for s in marked] == [""] * 5, "on a pause every shift is asked, as before KR-12"
        assert (report.carry_paused, report.carry_answered, report.carry_agreed) == (True, 40, 35)
        assert (report.carry_candidates, report.carry_holdouts) == (0, 0)

    async def test_a_request_of_two_detections_is_not_offered(self, moved_outside: None) -> None:
        """Merged with another detection's reason, the shift is no longer `code_changed` alone."""
        del moved_outside
        [spec] = await self._candidates(1)

        merged = replace(spec, reasons=(*spec.reasons, REASON_BORROWED))
        [marked], _ = await self._carried([merged], self._agreement(0, 0))

        assert marked.carry == ""

    def test_a_raise_writes_what_the_carry_reads(self) -> None:
        spec = claim_reviews.RequestSpec(
            entry_fqn=_entry("x"), line_fqn=MAIN, incarnation="1", entry_hash="h1", code_signature="sig",
            reasons=(REASON_CODE_CHANGED,), not_before="",
        )
        plain = claim_reviews._request_props(PID, spec, "2026-10-22T00:00:00+00:00")
        offered = claim_reviews._request_props(
            PID, replace(spec, carry=claim_carry.CARRY_CANDIDATE, carry_sha="c2", carry_prev_holds=False),
            "2026-10-22T00:00:00+00:00",
        )

        assert not {"carry", "carry_sha", "carry_prev_holds"} & set(plain)
        assert (offered["carry"], offered["carry_sha"], offered["carry_prev_holds"]) == ("candidate", "c2", "false")
        assert {k: v for k, v in offered.items() if not k.startswith("carry")} == plain
        assert "carry_candidate" not in offered, "what the pass holds in memory is not written"
