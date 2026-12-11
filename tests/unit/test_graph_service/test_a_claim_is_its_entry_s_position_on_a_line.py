"""The pure half of knowledge claims (ADR-195, KC-2.2, KC-2.19): what an operation may say, how a
position is addressed and hashed, and what a reader is told.

A position is what review FOUND about an entry on a line — never a restatement of it (KC-2.19): it
holds a kind, the code checked and, where the code departs, the mark's words. A position a pair task
wrote names no kind and no code: it is there only for the marks between two entries.

The graph half — positions per line, nearest-line reads, relations, compare-and-set, undo, the code
on a line — runs against a real Neo4j in
`tests/integration/test_a_claim_is_its_entry_s_position_on_a_line_neo4j.py`.

WHAT TURNS THESE RED: a label read from the claim alone rather than against the reader's code (a
claim checked on other code then reads as verified); an absent symbol compared as equal; a decision
that diverges reported before the code it was judged on is compared; a mark set on other code read
as a plain check; a position addressed without its line's incarnation; a label about an earlier text
of the entry read as about this one; what a verdict READ (KR-10) hashed into the position's state —
every position written before it would then fail its compare-and-set — or cut through a quote.
"""

from __future__ import annotations

import json

import pytest
from graph_service.domain.claims import (
    GROUNDS_JSON_LIMIT,
    MARK_WORDS_LIMIT,
    ClaimContent,
    ClaimOp,
    CodeCheck,
    Dispute,
    Ground,
    ReaderClaim,
    StoredClaim,
    Supersession,
    claim_fqn_for,
    compared_identities,
    entity_identity,
    invalid_reason,
    is_outdated,
    label_for,
    named_identities,
    names_in_text,
    reader_claims,
    state_hash,
    stored_claim,
    stored_grounds,
)
from graph_service.domain.claims import Provenance as ClaimProvenance

from tests.scale_profile import HEADROOM, WHOLE_SHOWN_TO_ONE_READER_IN_A_DAY

pytestmark = pytest.mark.requirement("R-KR-09", "R-KR-13", "R-KR-14")

ENTRY = "p::knowledge/note/a"


def _content(**overrides: object) -> ClaimContent:
    fields: dict[str, object] = {
        "kind": "code_description",
        "check": CodeCheck(commit="c1", fingerprints={"python_function/m.f": "fp1"}),
    }
    fields.update(overrides)
    return ClaimContent(**fields)  # type: ignore[arg-type]


def _op(**overrides: object) -> ClaimOp:
    fields: dict[str, object] = {
        "op": "add", "entry_fqn": ENTRY, "entry_hash_read": "h", "content": _content(),
    }
    fields.update(overrides)
    return ClaimOp(**fields)  # type: ignore[arg-type]


def _stored(**overrides: object) -> StoredClaim:
    fields: dict[str, object] = {
        "fqn": "p::claim/a/b", "entry_fqn": ENTRY, "line_fqn": "p::branch/r/main",
        "kind": "code_description", "entry_hash": "h1", "outdated": False,
        "check": CodeCheck(commit="c1", fingerprints={"python_function/m.f": "fp1"}),
        "measured_at": "", "diverges_since": "", "divergence": "", "code_committed_at": "",
        "written_at": "", "archived_at": "", "archive_reason": "",
        "provenance": ClaimProvenance(review_run="r", model="m"), "state_hash": "s",
        "updated_at": "2026-10-01T00:00:00+00:00",
    }
    fields.update(overrides)
    return StoredClaim(**fields)  # type: ignore[arg-type]


class TestWhatAnOperationMaySay:
    def test_a_well_formed_add_passes(self) -> None:
        assert invalid_reason(_op()) == ""

    def test_a_position_without_verdict_may_hold_the_code_its_entry_was_written_on(self) -> None:
        """KC-2.20: a pair verdict keeps the position it found — the code the entry was written on —
        and adds its relation; refusing the check would refuse every pair verdict on such a position."""
        assert invalid_reason(_op(content=_content(kind=""))) == ""

    @pytest.mark.parametrize(
        ("overrides", "fragment"),
        [
            pytest.param({"op": "rewrite"}, "unknown operation", id="unknown-op"),
            pytest.param({"entry_hash_read": ""}, "content_hash", id="no-entry-hash"),
            pytest.param({"claim_hash_read": "x"}, "does not hold", id="add-that-read-a-claim"),
            pytest.param({"op": "change"}, "state_hash", id="change-that-read-nothing"),
            pytest.param({"content": None}, "carries the claim's content", id="add-without-content"),
            pytest.param(
                {"content": _content(diverges_since="c0", divergence="x" * (MARK_WORDS_LIMIT + 1))},
                "at most 400", id="long-mark",
            ),
            pytest.param(
                {"content": _content(kind="", diverges_since="c0", divergence="f adds two")},
                "no divergence or date", id="position-without-verdict-with-a-mark",
            ),
            pytest.param(
                {"content": _content(kind="", measured_at="2026-10-01")},
                "no divergence or date", id="position-without-verdict-with-a-date",
            ),
            pytest.param({"content": _content(kind="opinion")}, "kind is one of", id="bad-kind"),
            pytest.param(
                {"content": _content(kind="measurement")}, "its date", id="measurement-without-date",
            ),
            pytest.param(
                {"content": _content(diverges_since="c0")}, "what the code does", id="divergence-unsaid",
            ),
            pytest.param(
                {"content": _content(divergence="the code drops nothing")}, "diverges_since",
                id="divergence-without-commit",
            ),
            pytest.param(
                {"content": _content(
                    kind="measurement", measured_at="2026-09-29", diverges_since="c0", divergence="x",
                )},
                "never diverges", id="measurement-diverges",
            ),
            pytest.param(
                {"content": _content(check=CodeCheck(commit=""))}, "commit", id="no-commit",
            ),
            pytest.param(
                {"supersedes": (Supersession("x", "c"), Supersession("x", "c"))},
                "named once", id="target-twice",
            ),
            pytest.param({"disputes": (Dispute("x", "  "),)}, "wording", id="dispute-without-words"),
            pytest.param(
                {"supersedes": (Supersession("x", "c"),), "superseded_by": (Supersession("x", "c"),)},
                "named once", id="replaces-and-replaced-by-one-claim",
            ),
        ],
    )
    def test_a_malformed_operation_says_why(self, overrides: dict[str, object], fragment: str) -> None:
        assert fragment in invalid_reason(_op(**overrides))

    def test_a_description_and_a_decision_may_diverge_and_say_how(self) -> None:
        """A description the code no longer matches is replaced by what the code does (R-KR-13); a
        decision is kept and labelled (R-KR-14). Both carry the commit and the reviewer's words."""
        for kind in ("code_description", "decision"):
            content = _content(kind=kind, diverges_since="c0", divergence="the code keeps blank lines")
            assert invalid_reason(_op(content=content)) == ""

    def test_a_position_a_pair_task_wrote_checks_no_code(self) -> None:
        """A pair task compares two entries; it read no code, so its position names none (KC-2.19)."""
        assert invalid_reason(_op(content=_content(kind="", check=CodeCheck(commit="")))) == ""

    @pytest.mark.parametrize(("kind", "committed_at", "written_at", "outdated"), [
        pytest.param("code_description", "2026-10-01T10:00:00Z", "2026-09-29T00:00:00Z", True,
                     id="description-on-newer-code"),
        pytest.param("code_description", "2026-09-29T00:00:00Z", "2026-10-01T10:00:00Z", False,
                     id="description-on-older-code"),
        pytest.param("code_description", "", "2026-10-01T10:00:00Z", False, id="order-unknown"),
        pytest.param("decision", "2026-10-01T10:00:00Z", "2026-09-29T00:00:00Z", False,
                     id="decision"),
    ])
    def test_outdated_is_a_description_the_newer_code_departs_from(
        self, kind: str, committed_at: str, written_at: str, outdated: bool,
    ) -> None:
        """Stored beside the position so a statement can ask it — the R-KR-49 dismissal reads it."""
        content = _content(
            kind=kind, diverges_since="c1", divergence="w", code_committed_at=committed_at,
            written_at=written_at,
        )
        assert is_outdated(content) is outdated

    @pytest.mark.requirement("R-KR-26")
    def test_a_retire_carries_a_reason_and_no_content(self) -> None:
        retire = _op(op="retire", claim_hash_read="s", content=None)
        assert "why the claim was false" in invalid_reason(retire)
        assert invalid_reason(_op(op="retire", claim_hash_read="s", reason="never true")) != ""
        assert invalid_reason(
            _op(op="retire", claim_hash_read="s", content=None, reason="never true"),
        ) == ""


class TestAddressAndHash:
    def test_a_position_is_addressed_by_entry_line_and_incarnation(self) -> None:
        one = claim_fqn_for("p", ENTRY, "p::branch/r/feat", "1")
        assert one == claim_fqn_for("p", ENTRY, "p::branch/r/feat", "1")
        assert one != claim_fqn_for("p", ENTRY, "p::branch/r/feat", "2"), (
            "a reused branch name must not inherit the dead line's positions"
        )
        assert one != claim_fqn_for("p", ENTRY, "p::branch/r/main", "1")
        assert one != claim_fqn_for("p", "p::knowledge/note/b", "p::branch/r/feat", "1")
        assert one.startswith("p::claim/")

    def test_the_state_hash_reads_the_state_and_not_the_timestamps(self) -> None:
        state = {"divergence": "t", "kind": "decision", "updated_at": "a"}
        assert state_hash(state) == state_hash({**state, "updated_at": "b", "created_at": "c"})
        assert state_hash(state) != state_hash({**state, "divergence": "u"})
        assert state_hash(state) != state_hash({**state, "archived_at": "now"})
        assert state_hash(state) != state_hash({**state, "entry_hash": "read-another-body"})

    def test_an_identity_is_the_fqn_without_its_layer(self) -> None:
        overlay = "p::overlay/branch/r/f"
        assert entity_identity(f"{overlay}::python_function/m.f", overlay) == "python_function/m.f"
        assert entity_identity("p::python_function/m.f", "p") == "python_function/m.f"
        assert entity_identity("q::python_function/m.f", "p") == "q::python_function/m.f"


class TestWhatAVerdictRead:
    """KR-10: a position keeps what the verdict that set its check READ — the symbols its reviewer
    named as checked and its verbatim grounds — beside its state, never inside its hash."""

    READING = {
        "checked_symbols": json.dumps(["python_function/m.f"]),
        "grounds_json": json.dumps([{"source": "code", "ref": "m.py", "quote": "def f"}]),
        "grounds_cut": "false",
    }

    def test_what_a_verdict_read_is_not_part_of_the_state_compare_and_set_reads(self) -> None:
        """A position written before KR-10 holds none of it; hashing it would refuse the compare-and-
        set of every one of them, and the undo of every delta journalled before."""
        state = {"kind": "code_description", "verified_commit": "c1", "entry_hash": "h"}
        assert state_hash({**state, **self.READING}) == state_hash(state)

    def test_a_stored_position_reads_back_what_its_verdict_read(self) -> None:
        claim = stored_claim({"fqn": "p::claim/a/b", "kind": "code_description", **self.READING}, "line")
        assert claim.checked_symbols == ("python_function/m.f",)
        assert claim.grounds == (Ground(source="code", ref="m.py", quote="def f"),)
        assert claim.grounds_cut is False

    def test_a_position_written_before_kr10_read_nothing_and_cut_nothing(self) -> None:
        claim = stored_claim({"fqn": "p::claim/a/b", "kind": "code_description"}, "line")
        assert (claim.checked_symbols, claim.grounds, claim.grounds_cut) == ((), (), False)

    def test_grounds_that_fit_are_kept_whole(self) -> None:
        grounds = (Ground("code", "m.py", "def f"), Ground("diff", "", "+    return 1"))
        text, cut = stored_grounds(grounds)
        assert json.loads(text) == [
            {"source": "code", "ref": "m.py", "quote": "def f"},
            {"source": "diff", "ref": "", "quote": "+    return 1"},
        ]
        assert cut is False

    def test_grounds_past_the_ceiling_are_cut_whole_and_said_to_be_cut(self) -> None:
        """A quote cut in half would read as a ground that is not in its source: what does not fit
        is dropped whole, and the position says something was."""
        half = GROUNDS_JSON_LIMIT // 2
        grounds = (Ground("code", "a.py", "a" * 100), Ground("code", "b.py", "b" * half),
                   Ground("code", "c.py", "c" * half))
        text, cut = stored_grounds(grounds)
        assert len(text) <= GROUNDS_JSON_LIMIT
        assert [g["quote"] for g in json.loads(text)] == ["a" * 100, "b" * half]
        assert cut is True


class TestTheSymbolsAReviewerNamed:
    """`named_identities`: which of a check's identities the names a reviewer gave as checked mean —
    by the rule `resolve_names_on_line` resolves a name by, read off the check, no graph asked."""

    CHECK = (
        "python_function/svc.mod.update_task_state",
        "python_function/svc.wf.TaskLifecycleWorkflow._abandon_and_exit",
        "python_function/svc.servicer._read_local_head_branch",
        "python_function/svc.servicer._read_local_head_branch_sync",
        "java_function/com.acme.Owner.getPet@6a453e6b",
        "file/ai-council/ui/nginx-server-common.conf",
    )

    @pytest.mark.parametrize(("names", "expected"), [
        pytest.param(["update_task_state"], ("python_function/svc.mod.update_task_state",), id="bare-name"),
        pytest.param(
            ["TaskLifecycleWorkflow._abandon_and_exit"],
            ("python_function/svc.wf.TaskLifecycleWorkflow._abandon_and_exit",), id="dotted-name",
        ),
        pytest.param(
            ["_read_local_head_branch_sync"], ("python_function/svc.servicer._read_local_head_branch_sync",),
            id="a-longer-name-is-not-its-prefix",
        ),
        pytest.param(
            ["_read_local_head_branch"], ("python_function/svc.servicer._read_local_head_branch",),
            id="a-name-is-not-the-head-of-a-longer-one",
        ),
        pytest.param(["getPet"], ("java_function/com.acme.Owner.getPet@6a453e6b",), id="overload-suffix"),
        pytest.param(["Other.update_task_state"], (), id="dotted-name-of-another-owner"),
        pytest.param(["branches/sync location block"], (), id="a-path-with-no-extension-is-no-file-name"),
        pytest.param(["restock_report"], (), id="a-name-the-check-does-not-hold"),
    ])
    def test_a_name_means_the_check_s_symbol_it_resolves_to(
        self, names: list[str], expected: tuple[str, ...],
    ) -> None:
        assert named_identities(names, self.CHECK) == expected

    @pytest.mark.parametrize(("names", "expected"), [
        pytest.param(["nginx-server-common.conf"], ("file/ai-council/ui/nginx-server-common.conf",), id="file-name"),
        pytest.param(
            ["ui/nginx-server-common.conf"], ("file/ai-council/ui/nginx-server-common.conf",), id="path-to-the-file",
        ),
        pytest.param(["server-common.conf"], (), id="a-name-is-not-the-tail-of-a-longer-file-name"),
        pytest.param(["claims.py"], (), id="a-file-the-check-does-not-hold"),
        pytest.param(
            ["nginx-server-common.conf", "update_task_state"],
            ("file/ai-council/ui/nginx-server-common.conf", "python_function/svc.mod.update_task_state"),
            id="a-file-and-a-symbol",
        ),
    ])
    def test_a_file_name_means_the_check_s_file_it_ends(self, names: list[str], expected: tuple[str, ...]) -> None:
        """A reviewer names a file it read — `nginx-server-common.conf`, `docker-compose.yml` — and the
        check holds a file identity exactly for a file no parser reads and for a whole part (R-KR-56,
        R-KR-57): the name means that file when it is its path or the path's last segments (KR-12)."""
        assert named_identities(names, self.CHECK) == expected

    def test_a_file_name_two_files_end_in_means_neither(self) -> None:
        """Ambiguous is not resolved — as `resolve_names_on_line` leaves a name two symbols carry."""
        check = (*self.CHECK, "file/ai-council/infrastructure/nginx-server-common.conf")
        assert named_identities(["nginx-server-common.conf"], check) == ()
        assert named_identities(["ui/nginx-server-common.conf"], check) == (
            "file/ai-council/ui/nginx-server-common.conf",
        )


class TestWhatTheReaderIsTold:
    LINE = {"python_function/m.f": "fp1"}

    def test_no_position_is_not_yet_verified(self) -> None:
        assert label_for(ReaderClaim(ENTRY, "unchecked"), self.LINE).kind == "not_yet_verified"

    def test_the_same_code_is_verified_on_the_check_s_commit(self) -> None:
        label = label_for(ReaderClaim(ENTRY, "current", _stored()), self.LINE)
        assert (label.kind, label.commit, label.comparable) == ("verified_on_code", "c1", True)

    def test_other_code_names_what_differs(self) -> None:
        label = label_for(ReaderClaim(ENTRY, "current", _stored()), {"python_function/m.f": "fp2"})
        assert label.kind == "verified_on_other_code"
        assert label.differs == ("python_function/m.f",)

    def test_an_absent_or_unmeasured_symbol_is_other_code(self) -> None:
        """Absence is not agreement: a symbol gone from the reader's line, or one written before
        the stamp, cannot be shown to be the code the claim was checked on."""
        claim = ReaderClaim(ENTRY, "current", _stored())
        assert label_for(claim, {}).kind == "verified_on_other_code"
        assert label_for(claim, {"python_function/m.f": None}).kind == "verified_on_other_code"

    def test_a_check_that_named_no_code_says_it_cannot_be_compared(self) -> None:
        claim = ReaderClaim(ENTRY, "current", _stored(check=CodeCheck(commit="c1")))
        label = label_for(claim, {})
        assert (label.kind, label.comparable) == ("verified_on_code", False)

    def test_a_diverging_decision_is_reported_on_the_code_it_was_judged_on(self) -> None:
        decision = ReaderClaim(ENTRY, "current", _stored(kind="decision", diverges_since="c0"))
        assert label_for(decision, self.LINE) == label_for(decision, self.LINE)
        assert label_for(decision, self.LINE).kind == "code_diverges"
        assert label_for(decision, self.LINE).commit == "c0"
        elsewhere = label_for(decision, {"python_function/m.f": "fp9"})
        assert (elsewhere.kind, elsewhere.differs) == ("code_diverges", ("python_function/m.f",)), (
            "a mark set on other code stays a mark, and says the code differs (KC-2.19)"
        )

    def test_a_diverging_decision_keeps_its_divergence_when_nothing_can_be_compared(self) -> None:
        """A check that named no fingerprinted code still found the divergence: losing it there
        would tell the reader "verified" about a decision the reviewer saw the code break."""
        decision = ReaderClaim(ENTRY, "current", _stored(
            kind="decision", diverges_since="c0", divergence="it truncates",
            check=CodeCheck(commit="c0"),
        ))
        label = label_for(decision, {})
        assert (label.kind, label.commit, label.comparable, label.divergence) == (
            "code_diverges", "c0", False, "it truncates",
        )

    @pytest.mark.parametrize(("committed_at", "written_at", "kind", "predates"), [
        pytest.param(
            "2026-10-01T10:00:00Z", "2026-09-29T00:00:00Z", "outdated", False, id="code-newer",
        ),
        pytest.param(
            "2026-09-29T00:00:00Z", "2026-10-01T10:00:00Z", "code_diverges", True, id="code-older",
        ),
        pytest.param("", "2026-10-01T10:00:00Z", "code_diverges", None, id="order-unknown"),
    ])
    def test_a_diverging_description_is_outdated_only_on_code_newer_than_it(
        self, committed_at: str, written_at: str, kind: str, predates: bool | None,
    ) -> None:
        """Code older than the entry cannot show it false — it may describe work not committed yet
        (measured 2026-10-01: every description divergence on ai_council was such an entry). Only
        code at least as new replaces the description; otherwise the reader is told the order."""
        description = ReaderClaim(ENTRY, "current", _stored(
            diverges_since="c1", divergence="the code keeps blank lines",
            code_committed_at=committed_at, written_at=written_at,
        ))
        label = label_for(description, self.LINE)
        assert (label.kind, label.commit, label.divergence) == (
            kind, "c1", "the code keeps blank lines",
        )
        assert label.code_predates_entry is predates

    def test_a_decision_is_never_outdated_by_the_code(self) -> None:
        """R-KR-14: on code newer than the decision the reader is told the code diverges — the
        decision is not replaced by what the code does, as a description would be."""
        decision = ReaderClaim(ENTRY, "current", _stored(
            kind="decision", diverges_since="c1", divergence="it truncates",
            code_committed_at="2026-10-01T10:00:00Z", written_at="2026-09-29T00:00:00Z",
        ))
        label = label_for(decision, self.LINE)
        assert (label.kind, label.code_predates_entry) == ("code_diverges", False)

    def test_a_measurement_carries_its_date_whatever_the_code(self) -> None:
        measured = ReaderClaim(ENTRY, "current", _stored(kind="measurement", measured_at="2026-09-29"))
        label = label_for(measured, {})
        assert (label.kind, label.measured_at) == ("measured", "2026-09-29")

    def test_a_position_only_a_pair_task_wrote_says_no_code_was_checked(self) -> None:
        pair = ReaderClaim(ENTRY, "current", _stored(kind="", check=CodeCheck(commit="")))
        assert label_for(pair, self.LINE).kind == "not_checked_on_code"

    def test_a_label_set_on_another_text_of_the_entry_says_so(self) -> None:
        claim = ReaderClaim(ENTRY, "current", _stored(entry_hash="h1"))
        assert label_for(claim, self.LINE, entry_hash_now="h1").of_earlier_text is False
        assert label_for(claim, self.LINE, entry_hash_now="h2").of_earlier_text is True
        assert label_for(claim, self.LINE).of_earlier_text is None, "not asked is not «the same text»"

    def test_superseded_and_archived_are_not_verified_at_all(self) -> None:
        assert label_for(ReaderClaim(ENTRY, "superseded", _stored()), self.LINE).kind == "superseded"
        archived = ReaderClaim(ENTRY, "archived", _stored(archived_at="t", archive_reason="never"))
        label = label_for(archived, self.LINE)
        assert (label.kind, label.archive_reason) == ("archived", "never")

    def test_the_compared_identities_are_every_check_s(self) -> None:
        claims = [
            ReaderClaim(ENTRY, "current", _stored()),
            ReaderClaim("p::knowledge/note/b", "current", _stored(
                check=CodeCheck(commit="c", fingerprints={"python_class/m.C": "x"}),
            )),
            ReaderClaim("p::knowledge/note/c", "unchecked"),
        ]
        assert compared_identities(claims) == ["python_class/m.C", "python_function/m.f"]


class TestTheNamesInAClaim:
    def test_backticked_names_come_first_and_calls_lose_their_arguments(self) -> None:
        names = names_in_text(
            "`runner.create_plugin_manager()` registers AstFingerprintStamp; see `span_fingerprint(lines, 1, 2)`",
        )
        assert names[:2] == ("runner.create_plugin_manager", "span_fingerprint")
        assert "AstFingerprintStamp" in names

    def test_a_path_is_not_a_name(self) -> None:
        assert names_in_text("lives in `graph_service/domain/claims.py`") == ()

    def test_prose_yields_no_names(self) -> None:
        assert names_in_text("The review runs before the delivery, never after it.") == ()


class TestAReaderAtTenTimesTheLargestDay:
    """`reader_claims` at ten times the most entries one reader was shown whole in a day.

    What grows: the entries a read asks about, and the relations read around them — two rows per
    relation, one from each end. The volume comes from `tests/scale_profile.py`, and the property
    held is the shape of the work rather than a clock: the rows are walked once, not once per
    entry. A walk per entry passes every functional test above and costs entries × rows here —
    6.35 million row visits at this size.
    """

    ENTRIES = HEADROOM * WHOLE_SHOWN_TO_ONE_READER_IN_A_DAY

    class _CountingRows(list[dict[str, object]]):
        """The relation rows, counting every row anything walks."""

        visited = 0

        def __iter__(self):  # noqa: ANN204 — a list iterator, counted
            for row in super().__iter__():
                type(self).visited += 1
                yield row

    def _world(self) -> tuple[list[str], dict[str, tuple[StoredClaim, int]], list[dict[str, object]]]:
        """Half the entries replaced by the other half, one relation per pair, read from both ends."""
        entries = [f"p::knowledge/note/{i}" for i in range(self.ENTRIES)]
        positions = {
            entry: (_stored(fqn=f"p::claim/{i}", entry_fqn=entry), 0) for i, entry in enumerate(entries)
        }
        rows: list[dict[str, object]] = []
        half = self.ENTRIES // 2
        for i in range(half):
            new, old = f"p::claim/{i}", f"p::claim/{i + half}"
            new_props = {"fqn": new, "entry_fqn": entries[i]}
            old_props = {"fqn": old, "entry_fqn": entries[i + half]}
            common = {"relation": "SUPERSEDES", "since_commit": "c", "wording": "", "line_fqn": "l"}
            rows.append({**common, "fqn": new, "outgoing": True, "other": old_props})
            rows.append({**common, "fqn": old, "outgoing": False, "other": new_props})
        return entries, positions, rows

    def test_every_standing_is_read_and_the_rows_are_walked_once(self) -> None:
        entries, positions, rows = self._world()
        counting = self._CountingRows(rows)
        self._CountingRows.visited = 0
        effective = {claim.fqn for claim, _ in positions.values()}

        answer = reader_claims(entries, positions, counting, effective)

        half = self.ENTRIES // 2
        assert [answer[e].standing for e in entries[:half]] == ["current"] * half
        assert [answer[e].standing for e in entries[half:]] == ["superseded"] * half
        assert self._CountingRows.visited <= len(rows), (
            f"{self._CountingRows.visited} row visits for {len(rows)} rows and {self.ENTRIES} "
            "entries: the relations are walked once per entry"
        )
