"""A verdict recorded after its line moved on is completed, not thrown away (KR-14, ADR-195).

A reviewer checks an entry at P; its answer arrives after the line moved to F, and the applier writes
every identity of the check with `UNKNOWN_FINGERPRINT` — which symbols the verdict speaks of is
known, their code at P is not. Before KR-14 that cost three things: the reader was told «the code
moved under N symbols» about code nobody compared; the sweep keyed the state like the answered
request and raised nothing; and the carry (KR-12) read every unknown fingerprint as moved.

The pure half is held here: the three spellings of `code_signature`, the label `check_pending`, the
rule that completes a check from the files git says did not change (`claim_measure.measured_check`)
and the operation that writes it (`plan_measure`), and the key a still-unfinished state is raised
under. The graph half — listing, completion, the sweep after it and the carry of the remainder —
runs against a real Neo4j in `tests/integration/test_a_moved_state_raises_one_review_neo4j.py`
(`TestAVerdictOutlivesTheCommit`).

WHAT TURNS THESE RED: "" and None spelled alike (a pending identity unmeasured on the line then reads
as unchanged code); an unknown fingerprint counted as a difference on the reader's code; a symbol in
a changed file given the fingerprint it has at F; a check completed on the commit F rather than kept
at P; a completion that moves a mark; a state still unfinished raised under the answered request's key.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from typing import Any, cast

import pytest
from ai_council_shared.agent_job_contract import TIER_MEASURED
from graph_service.domain import claim_reviews
from graph_service.domain.claim_measure import (
    Measurement,
    awaiting_comparison,
    measured_check,
    pending_identities,
    plan_measure,
)
from graph_service.domain.claim_reviews import (
    OWN_POSITIONS_CYPHER,
    REASON_CODE_CHANGED,
    SweepReport,
    code_signature,
)
from graph_service.domain.claims import (
    UNKNOWN_FINGERPRINT,
    CodeCheck,
    Ground,
    LineSymbol,
    Provenance,
    ReaderClaim,
    StoredClaim,
    content_of,
    is_outdated,
    label_for,
)
from graph_service.repository import Neo4jRepository

pytestmark = pytest.mark.requirement("R-KR-13", "R-KR-28", "R-KR-30")

PID = "c0ffee00-1111-2222-3333-444444444444"
REPO_ID = "deadbeef-1111-2222-3333-444444444444"
MAIN = f"{PID}::branch/{REPO_ID}/main"
ENTRY = f"{PID}::knowledge/note/a"
A = "python_function/ai-council.m.a"
B = "python_function/ai-council.n.b"
C = "python_function/ai-council.n.c"
M_PY = "ai-council/m.py"
N_PY = "ai-council/n.py"


def _symbol(identity: str, file_path: str, fingerprint: str | None, start: int = 1, end: int = 9) -> LineSymbol:
    return LineSymbol(
        identity=identity, name=identity.rsplit(".", 1)[-1], kind="Function", file_path=file_path,
        start_line=start, end_line=end, fingerprint=fingerprint,
    )


def _stored(**overrides: object) -> StoredClaim:
    fields: dict[str, object] = {
        "fqn": f"{PID}::claim/a", "entry_fqn": ENTRY, "line_fqn": MAIN,
        "kind": "code_description", "entry_hash": "h1", "outdated": False,
        "check": CodeCheck(commit="P", fingerprints={A: UNKNOWN_FINGERPRINT, B: UNKNOWN_FINGERPRINT}),
        "measured_at": "", "diverges_since": "", "divergence": "",
        "code_committed_at": "2026-10-22T15:17:00+00:00", "written_at": "2026-10-20T00:00:00+00:00",
        "archived_at": "", "archive_reason": "",
        "provenance": Provenance(review_run="run-1", model="sonnet"), "state_hash": "s0",
        "updated_at": "2026-10-22T18:20:00+00:00", "checked_symbols": (A,),
        "grounds": (Ground("code", "m.py", "return 1"),),
    }
    fields.update(overrides)
    return StoredClaim(**fields)  # type: ignore[arg-type]


class TestTheCodeSignature:
    """The key a state is raised under spells three states of an identity apart (KR-14, item 4)."""

    def test_unknown_unmeasured_and_gone_are_three_states(self) -> None:
        unknown = code_signature([A], {A: UNKNOWN_FINGERPRINT})
        unmeasured = code_signature([A], {A: None})
        gone = code_signature([A], {})
        assert len({unknown, unmeasured, gone}) == 3, "a check that could not compare is not unmeasured code"

    def test_no_state_of_the_three_equals_a_fingerprint(self) -> None:
        signatures = {code_signature([A], {A: v}) for v in (UNKNOWN_FINGERPRINT, None)} | {code_signature([A], {})}
        assert code_signature([A], {A: "fp"}) not in signatures

    def test_a_check_with_no_identities_signs_nothing(self) -> None:
        assert code_signature([], {}) == ""


class TestWhatTheReaderIsTold:
    """`check_pending` is an observation — «not compared yet» — never «the code moved» (KR-14, item 1)."""

    LINE = {A: "fa", B: "fb", C: "fc"}

    def test_a_check_the_line_left_before_it_was_read_is_pending_not_moved(self) -> None:
        label = label_for(ReaderClaim(ENTRY, "current", _stored()), self.LINE)
        assert (label.kind, label.commit, label.pending, label.measured, label.differs) == (
            "check_pending", "P", (A, B), 0, (),
        )

    def test_a_partly_completed_check_says_how_many_were_compared(self) -> None:
        claim = _stored(check=CodeCheck(commit="P", fingerprints={A: "fa", B: UNKNOWN_FINGERPRINT, C: "fc"}))
        label = label_for(ReaderClaim(ENTRY, "current", claim), self.LINE)
        assert (label.kind, label.pending, label.measured) == ("check_pending", (B,), 2)

    def test_a_measured_difference_beats_the_pending_rest(self) -> None:
        claim = _stored(check=CodeCheck(commit="P", fingerprints={A: "fa-then", B: UNKNOWN_FINGERPRINT}))
        label = label_for(ReaderClaim(ENTRY, "current", claim), self.LINE)
        assert (label.kind, label.differs, label.pending, label.measured) == (
            "verified_on_other_code", (A,), (B,), 1,
        ), "only what was measured can be said to differ"

    def test_a_completed_check_on_the_reader_s_code_is_verified(self) -> None:
        claim = _stored(check=CodeCheck(commit="P", fingerprints={A: "fa", B: "fb"}))
        label = label_for(ReaderClaim(ENTRY, "current", claim), self.LINE)
        assert (label.kind, label.pending, label.measured) == ("verified_on_code", (), 2)

    def test_a_mark_stays_a_mark_and_counts_only_measured_differences(self) -> None:
        marked = _stored(
            diverges_since="P", divergence="it keeps blank lines",
            code_committed_at="2026-10-22T15:17:00+00:00", written_at="2026-10-20T00:00:00+00:00",
            check=CodeCheck(commit="P", fingerprints={A: "fa", B: UNKNOWN_FINGERPRINT}),
        )
        label = label_for(ReaderClaim(ENTRY, "current", marked), self.LINE)
        assert (label.kind, label.differs, label.pending) == ("outdated", (), (B,)), (
            "an unknown fingerprint is not other code — the mark is not said to be set elsewhere"
        )


class TestTheCheckIsCompletedFromWhatDidNotChange:
    """A file unchanged between P and F holds the same symbols at both (`measured_check`, item 3)."""

    CHECK = CodeCheck(commit="P", fingerprints={A: UNKNOWN_FINGERPRINT, B: UNKNOWN_FINGERPRINT, C: "fc-then"})

    def test_an_unchanged_file_gives_its_symbol_the_fingerprint_it_has_now(self) -> None:
        symbols = {A: _symbol(A, M_PY, "fa"), B: _symbol(B, N_PY, "fb")}
        done = measured_check(self.CHECK, symbols, changed={N_PY})
        assert done.check.fingerprints == {A: "fa", B: UNKNOWN_FINGERPRINT, C: "fc-then"}
        assert (done.measured, done.still_pending) == ((A,), (B,))
        assert done.check.commit == "P", "the fingerprints hold at P and at F alike; the check stays at P"

    @pytest.mark.parametrize("symbol", [
        pytest.param(None, id="gone-at-F"),
        pytest.param(_symbol(A, M_PY, None), id="unmeasured-at-F"),
    ])
    def test_a_symbol_the_line_cannot_measure_stays_unknown(self, symbol: LineSymbol | None) -> None:
        symbols = {A: symbol} if symbol is not None else {}
        done = measured_check(self.CHECK, symbols, changed=set())
        assert done.check.fingerprints[A] == UNKNOWN_FINGERPRINT and A in done.still_pending

    def test_a_measured_identity_keeps_what_was_checked_even_where_the_line_moved(self) -> None:
        """Completing a check fills what was unknown; what was known stays — the sweep, not this, says
        whether that code moved since."""
        symbols = {A: _symbol(A, M_PY, "fa"), B: _symbol(B, M_PY, "fb"), C: _symbol(C, M_PY, "fc-now")}
        done = measured_check(self.CHECK, symbols, changed=set())
        assert done.check.fingerprints[C] == "fc-then"

    def test_every_file_changed_measures_nothing(self) -> None:
        symbols = {A: _symbol(A, M_PY, "fa"), B: _symbol(B, N_PY, "fb")}
        done = measured_check(self.CHECK, symbols, changed={M_PY, N_PY})
        assert done.measured == () and done.check == self.CHECK

    def test_a_quote_in_an_unchanged_file_joins_the_check_and_one_in_a_changed_file_does_not(self) -> None:
        held = _symbol(C, M_PY, "fq")
        moved = _symbol("python_function/ai-council.n.q", N_PY, "fz")
        done = measured_check(self.CHECK, {}, changed={N_PY}, ground_holders=[held, moved, None])
        assert done.check.fingerprints.get(C) == "fc-then", "a quoted symbol the check held keeps its value"
        assert "python_function/ai-council.n.q" not in done.check.fingerprints
        assert (done.grounds_placed, done.grounds_unanchored) == (1, 2)

    def test_a_quoted_symbol_new_to_the_check_joins_it(self) -> None:
        quoted = "python_function/ai-council.m.quoted"
        done = measured_check(self.CHECK, {}, changed=set(), ground_holders=[_symbol(quoted, M_PY, "fq")])
        assert done.check.fingerprints[quoted] == "fq" and done.grounds_placed == 1

    def test_pending_identities_are_the_unknown_ones(self) -> None:
        assert pending_identities(self.CHECK) == (A, B)
        assert pending_identities(CodeCheck(commit="P", fingerprints={A: "fa"})) == ()


class TestTheCompletionIsWritten:
    """One `change` delta of tier `measured` — only the check moves (item 3)."""

    def _done(self, claim: StoredClaim) -> Measurement:
        return measured_check(claim.check, {A: _symbol(A, M_PY, "fa"), B: _symbol(B, N_PY, "fb")}, changed={N_PY})

    def test_the_delta_changes_the_check_and_nothing_else(self) -> None:
        claim = _stored()
        op = plan_measure(claim, self._done(claim), to_sha="F", request_fqn="req-1")
        assert not isinstance(op, str)
        assert (op.op, op.tier, op.request_fqn) == ("change", TIER_MEASURED, "req-1")
        assert (op.claim_hash_read, op.entry_hash_read, op.provenance) == ("s0", "h1", claim.provenance)
        assert op.content is not None
        assert op.content == replace(content_of(claim), check=CodeCheck(
            commit="P", fingerprints={A: "fa", B: UNKNOWN_FINGERPRINT},
        ))
        assert op.verdict == {"measured": {
            "from": "P", "to": "F", "measured": [A], "still_pending": [B], "grounds_placed": 0,
        }}

    def test_a_completion_never_moves_a_mark(self) -> None:
        claim = _stored(diverges_since="P", divergence="it keeps blank lines", outdated=True)
        op = plan_measure(claim, self._done(claim), to_sha="F", request_fqn="")
        assert not isinstance(op, str) and op.content is not None
        assert is_outdated(op.content) is is_outdated(content_of(claim)) is True
        assert (op.content.diverges_since, op.content.divergence) == ("P", "it keeps blank lines")

    def test_nothing_measured_writes_nothing(self) -> None:
        claim = _stored()
        nothing = measured_check(claim.check, {}, changed=set())
        assert isinstance(plan_measure(claim, nothing, to_sha="F", request_fqn=""), str)


class _Own:
    """Answers `OWN_POSITIONS_CYPHER` with fixed rows."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    async def query(self, cypher: str, **_: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        return self._rows if cypher == OWN_POSITIONS_CYPHER else []


LINE: dict[str, Any] = {
    "fqn": MAIN, "repo_id": REPO_ID, "name": "main", "incarnation": "1", "has_overlay": False,
    "tip_sha": "F", "overlay_sha": "", "is_base": True, "tip_committed_at": "2026-10-22T18:12:50+00:00",
}


class TestAnUnfinishedStateIsRaised:
    """A position whose check is still unfinished is another state than any answered request (item 4)."""

    @pytest.fixture
    def line_code(self, monkeypatch: pytest.MonkeyPatch) -> dict[str, str | None]:
        code: dict[str, str | None] = {A: "fa", B: "fb"}

        async def code_on(*_: Any, **__: Any) -> dict[str, str | None]:  # noqa: ANN401
            return dict(code)

        async def replaced_on(*_: Any, **__: Any) -> set[str]:  # noqa: ANN401
            return set()

        monkeypatch.setattr(claim_reviews, "_code_on", code_on)
        monkeypatch.setattr(claim_reviews, "replaced_on", replaced_on)
        return code

    async def _spec(self, check: dict[str, str]) -> claim_reviews.RequestSpec:
        claim = {
            "fqn": f"{PID}::claim/a", "entry_fqn": ENTRY, "kind": "code_description", "entry_hash": "h1",
            "verified_commit": "P", "verified_fingerprints": json.dumps(check),
            "written_at": "2026-10-20T00:00:00+00:00", "updated_at": "2026-10-22T18:20:00+00:00",
        }
        row = {"line_fqn": MAIN, "entry_fqn": ENTRY, "content_hash": "h1", "updated_at": "", "claim": claim}
        repo = cast("Neo4jRepository", _Own([row]))
        [spec] = await claim_reviews._own_positions(repo, PID, {MAIN: LINE}, timedelta(0), report=SweepReport())
        return spec

    async def test_the_unfinished_rest_is_raised_under_a_key_of_its_own(self, line_code: dict[str, str | None]) -> None:
        """B's file changed between P and F, B itself did not: the line's code reads exactly as when the
        answered request was raised. Keyed by the line's code alone, the raise finds that request
        («already») and the position stays pending for good."""
        spec = await self._spec({A: "fa", B: UNKNOWN_FINGERPRINT})
        assert spec.reasons == (REASON_CODE_CHANGED,)
        assert spec.code_signature == code_signature([A, B], awaiting_comparison(
            CodeCheck(commit="P", fingerprints={A: "fa", B: UNKNOWN_FINGERPRINT}), line_code,
        ))
        assert spec.code_signature != code_signature([A, B], line_code)

    async def test_an_unknown_identity_unmeasured_on_the_line_is_still_a_change(
        self, line_code: dict[str, str | None],
    ) -> None:
        line_code[B] = None
        spec = await self._spec({A: "fa", B: UNKNOWN_FINGERPRINT})
        assert spec.reasons == (REASON_CODE_CHANGED,), "glued to «unmeasured», the check would read as unchanged"

    async def test_a_finished_check_keeps_the_key_it_always_had(self, line_code: dict[str, str | None]) -> None:
        spec = await self._spec({A: "fa", B: "fb-then"})
        assert spec.code_signature == code_signature([A, B], line_code)

    def test_awaiting_comparison_spells_only_the_unknown_identities(self) -> None:
        check = CodeCheck(commit="P", fingerprints={A: "fa-then", B: UNKNOWN_FINGERPRINT})
        assert awaiting_comparison(check, {A: "fa", B: "fb"}) == {A: "fa", B: UNKNOWN_FINGERPRINT}
