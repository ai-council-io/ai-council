"""What the ledger keeps once its process is gone — and what it must NOT keep.

The plan's first property has two halves. The domain already holds one::

    test_an_interrupted_run_keeps_what_it_did   the second pass reuses the first's
                                                work — inside ONE Ledger

and could not hold the other, because nothing in it survived the process. These
tests are that half: compose the ledger into nodes, read them back the way a later
run will, and check the reconciliation reaches the same verdict it would have
reached in memory.

**The load-bearing test in this file is the one about a FAILED unit.** A writer
that stored every recorded outcome passes every round-trip assertion here — the
reviewed units really do come back — and is wrong in exactly one direction: a unit
that failed comes back REUSED, therefore COVERED, so a truncated run heals itself
into a complete one on the next pass with nothing to report it. That is the
run-level rule *a truncation must not pass for completeness* one layer down, where no
surface would see it.

**No graph.** These are composed nodes, not written ones. The write is the
caller's, and so is reading `BatchUpsertResponse` to learn how many landed;
nothing here should be read as saying a node has reached Neo4j.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TypedDict

from ai_council_shared.overlays import OVERLAY_AUTHORED
from review_service.domain.persist import (
    STATE_LABEL,
    UNIT_LABEL,
    OverlayNode,
    compose_run,
    coverage_reasons,
    restore_results,
    state_address,
    stored_result,
)
from review_service.domain.reconcile import (
    REVIEWED_OUTCOMES,
    Ledger,
    Outcome,
    decide_reuse,
)
from review_service.domain.unit_identity import (
    DiffFile,
    Fingerprint,
    ReviewUnit,
    UnitKey,
    select_units,
    unit_key,
)


class _Line(TypedDict):
    """The line's address, TYPED: a `dict[str, str]` unpacked with `**` type-checks against
    EVERY keyword parameter of the callee, so the day `compose_run` took a mapping
    (`rechecked_because`) this dict claimed a string could land there."""

    project_id: str
    repo_id: str
    branch: str


_LINE: _Line = {"project_id": "pid", "repo_id": "repo", "branch": "feat/x"}


def _filed_print(stored: dict, lookup_paths: Sequence[str]) -> str:
    """The fingerprint the plan compares against — `stored_result`, reduced to it."""
    found = stored_result(stored, lookup_paths)
    return found.fingerprint if found is not None else ""



def _run(
    *files: DiffFile,
) -> tuple[Ledger, dict[UnitKey, Fingerprint]]:
    """A ledger over ``files`` with a distinct usable fingerprint per unit."""
    units = select_units(files)
    ledger = Ledger(units)
    prints = {
        unit.key: Fingerprint(value=f"fp-{unit.key.path}") for unit in units
    }
    return ledger, prints


def _modified(*paths: str) -> tuple[DiffFile, ...]:
    return tuple(DiffFile(operation="modified", path=p) for p in paths)


def _rows(nodes: tuple[OverlayNode, ...]) -> list[dict[str, str]]:
    """The stored rows, DERIVED from what the writer emitted.

    Hand-written rows would test the reader against the author's belief about the
    writer, which is the one thing a fixture cannot check. Deriving them means a
    property the writer stops emitting fails here rather than in production.
    """
    return [
        dict(node.properties) for node in nodes if node.label == UNIT_LABEL
    ]


# --- the round trip, and its two controls -----------------------------------


def test_a_checked_unit_is_reused_by_a_later_run() -> None:
    """The property the whole module exists for, end to end.

    Compose what a finished run leaves behind, read it back as a fresh process
    would, and ask the reconciliation the question it will actually ask.
    """
    ledger, prints = _run(*_modified("src/a.py", "src/b.py"))
    for unit in ledger.selected:
        ledger.record(unit.key, Outcome.CHECKED)

    nodes = compose_run(
        reach=None,
        **_LINE, incarnation="1", ledger=ledger, fingerprints=prints)
    stored = restore_results(_rows(nodes))

    for unit in ledger.selected:
        decision = decide_reuse(
            stored=_filed_print(stored, unit.lookup_paths()),
            current=prints[unit.key],
            allow_reuse=True,
            stored_awaits_second_pass=False,
        )
        assert decision.reuse is True, unit.key.token()


def test_a_moved_input_is_refused_by_the_same_stored_result() -> None:
    """The control without which the test above is vacuous.

    A lookup returning a constant — or one always equal to what it
    is compared against — satisfies the round trip and would make every unit
    reusable forever. Only an input whose fingerprint MOVED separates the two.
    """
    ledger, prints = _run(*_modified("src/a.py"))
    unit = ledger.selected[0]
    ledger.record(unit.key, Outcome.CHECKED)

    stored = restore_results(_rows(
        compose_run(**_LINE, incarnation="1", ledger=ledger, fingerprints=prints, reach=None)))
    decision = decide_reuse(
        stored=_filed_print(stored, unit.lookup_paths()),
        current=Fingerprint(value="the rules moved"),
        allow_reuse=True,
        stored_awaits_second_pass=False,
    )

    assert decision.reuse is False
    assert decision.reason == "the stored result was computed from different inputs"


def test_two_units_do_not_share_one_stored_result() -> None:
    """The second control: an address that ignored its input would file every
    unit under one key, and the round trip above would still pass — each unit
    would find A fingerprint, just not its own."""
    ledger, prints = _run(*_modified("src/a.py", "src/b.py"))
    for unit in ledger.selected:
        ledger.record(unit.key, Outcome.CHECKED)

    nodes = compose_run(
        reach=None,
        **_LINE, incarnation="1", ledger=ledger, fingerprints=prints)
    unit_nodes = [n for n in nodes if n.label == UNIT_LABEL]
    stored = restore_results(_rows(nodes))

    # The ADDRESSES, not just the restored map. `restore_results` keys on the
    # `path` PROPERTY, so two nodes sharing one FQN still produce two entries
    # here — while `BatchUpsert` MERGEs on FQN and would collapse them into one
    # node, losing a unit's result with nothing to say so. That collision is
    # unreachable through the reader, which is why it is asserted on the writer.
    assert len({n.fqn for n in unit_nodes}) == 2, "two units share one address"
    assert len(stored) == 2
    assert len({result.fingerprint for result in stored.values()}) == 2


# --- the load-bearing rule: only a REVIEWED unit stores a result ------------


def test_a_failed_unit_stores_nothing_so_it_cannot_come_back_reused() -> None:
    """The discriminating input for the whole module.

    A writer that stored every recorded outcome is green on every test above —
    the checked units really are reusable — and wrong only here. The failure it
    produces has no symptom: the next run reads a stored fingerprint for a unit
    nobody reviewed, reuses it, and counts it as covered.
    """
    ledger, prints = _run(*_modified("src/ok.py", "src/broken.py"))
    ok, broken = ledger.selected
    ledger.record(ok.key, Outcome.CHECKED)
    ledger.record(broken.key, Outcome.FAILED, reason="the model refused")

    stored = restore_results(_rows(
        compose_run(**_LINE, incarnation="1", ledger=ledger, fingerprints=prints, reach=None)))

    assert set(stored) == {"src/ok.py"}, "a failed unit was offered to the next run"
    assert decide_reuse(
        stored=_filed_print(stored, broken.lookup_paths()),
        current=prints[broken.key],
        allow_reuse=True,
        stored_awaits_second_pass=False,
    ).reuse is False


def test_a_waived_unit_stores_nothing_either() -> None:
    """Waived is a DECISION of one run under one policy, not a result.

    Kept apart from the test above because the two reach the rule by different
    routes: a failure is an attempt that did not produce a verdict, a waiver is a
    verdict never attempted. An implementation excluding only `FAILED` passes
    there and quietly makes a policy permanent here.
    """
    ledger, prints = _run(*_modified("vendor/lib.py"))
    unit = ledger.selected[0]
    ledger.record(unit.key, Outcome.WAIVED, reason="vendored, not ours to review")

    stored = restore_results(_rows(
        compose_run(**_LINE, incarnation="1", ledger=ledger, fingerprints=prints, reach=None)))

    assert stored == {}


def test_a_unit_the_run_never_reached_stores_nothing() -> None:
    """Truncation, by the route it actually takes.

    An unreached unit is never RECORDED — `finalise` sweeps it into `failed` for
    the report. So this is a different code path from the test above, and an
    implementation composing from `finalise`'s counts rather than from recorded
    outcomes would store a result for a unit nobody looked at.
    """
    ledger, prints = _run(*_modified("src/a.py", "src/b.py", "src/c.py"))
    ledger.record(ledger.selected[0].key, Outcome.CHECKED)

    nodes = compose_run(
        reach=None,
        **_LINE, incarnation="1", ledger=ledger, fingerprints=prints,
        truncated="the run's time budget ran out",
    )
    stored = restore_results(_rows(nodes))
    state = next(n for n in nodes if n.label == STATE_LABEL)

    assert set(stored) == {"src/a.py"}
    assert state.properties["failed"] == "2"
    assert state.properties["truncated"] == "the run's time budget ran out"
    assert state.properties["verdict"] == "partial"


def test_a_reviewed_unit_with_an_unusable_fingerprint_stores_nothing() -> None:
    """Reviewed and unidentifiable is possible, and it is not storable.

    The model can judge a unit whose fingerprint could not be computed — the
    overlay watermark was incomplete, say. The verdict is real; what is missing is
    any statement of the conditions it holds under. Offering it is offering a
    verdict with no conditions, which is what `decide_reuse` exists to refuse.
    """
    ledger, prints = _run(*_modified("src/a.py"))
    unit = ledger.selected[0]
    prints[unit.key] = Fingerprint(
        unusable_reason="the overlay watermark is incomplete")
    ledger.record(unit.key, Outcome.CHECKED)

    nodes = compose_run(
        reach=None,
        **_LINE, incarnation="1", ledger=ledger, fingerprints=prints)

    # Asserted on what the WRITER emitted, not on what `restore_results` hands
    # back: the reader drops a row with an empty fingerprint, so a writer that
    # stored this node anyway is invisible from the restored map. That is the
    # reader's filter masking the writer's defect — measured, not supposed: this
    # test passed against exactly that mutation until it was moved here.
    assert [n.label for n in nodes] == [STATE_LABEL]
    assert restore_results(_rows(nodes)) == {}


def test_the_reviewed_set_partitions_every_outcome() -> None:
    """Structural, because the interesting failure is a FUTURE outcome.

    The two sets answer one question from opposite sides. Written out twice they
    drift on the first outcome somebody adds, and the drift is invisible: each
    list reads correctly alone, and the only symptom is a unit nobody reviewed
    coming back reused.
    """
    assert {Outcome.REUSED, Outcome.CHECKED} == REVIEWED_OUTCOMES
    assert set(Outcome) > REVIEWED_OUTCOMES
    assert REVIEWED_OUTCOMES | {Outcome.FAILED, Outcome.WAIVED} == set(Outcome)


# --- presence is the answer -------------------------------------------------


def test_a_run_over_an_empty_diff_still_writes_its_state() -> None:
    """Why the read side can have three answers rather than two.

    A run that selected nothing is `covered` with `selected = 0` — correct, and
    byte-identical from the counts to a line nobody has reviewed. The node's
    PRESENCE is what separates them, so a writer that skipped an empty run would
    make the two collapse and `never_reviewed` would start meaning both.
    """
    ledger, prints = _run()

    nodes = compose_run(
        reach=None,
        **_LINE, incarnation="1", ledger=ledger, fingerprints=prints)

    assert [n.label for n in nodes] == [STATE_LABEL]
    assert nodes[0].properties["selected"] == "0"
    assert nodes[0].properties["verdict"] == "covered"


def test_a_failed_unit_s_reason_survives_being_stored() -> None:
    """`failed` crossed to the reader and the REASONS did not — measured live.

    2026-09-11 on this deployment, `GET /review-state` for a real branch review
    answered `failed: 5` with `reasons: {}`. Five units were not reviewed and the
    report could not say why, which is the one thing `Coverage.reasons` exists to
    prevent — its own proto comment says so: *a failed bucket with no reasons
    sends the reader to the logs, which is the one place a report exists to save
    them from.*

    The cause is not a lost field in transit: `_state_node` never wrote it, so the
    graph reader honestly had nothing to read and hard-coded `{}`. Everything
    beside it — five counters, the verdict, the rule reach, the unmeasurable
    reason — is written and explained at the site. `reasons` alone was absent with
    no comment, which is the shape this project names as indistinguishable from an
    oversight. It was one.

    Neo4j node properties hold no map, so the index is stored ENCODED and the
    round trip is what this asserts — a writer that stores something the reader
    cannot parse back is the same defect wearing a fuller node.
    """
    ledger, prints = _run(*_modified("src/a.py", "src/b.py"))
    ledger.record(ledger.selected[0].key, Outcome.CHECKED)
    ledger.record(
        ledger.selected[1].key, Outcome.FAILED, reason="the model never answered",
    )

    nodes = compose_run(
        reach=None,
        **_LINE, incarnation="1", ledger=ledger, fingerprints=prints)
    state = next(n for n in nodes if n.label == STATE_LABEL)

    # DERIVED from what the writer emitted, never a hand-written row: a row typed
    # here would check the reader against my belief about the writer, which is the
    # one thing a fixture cannot contradict.
    assert coverage_reasons(dict(state.properties)) == {
        "the model never answered": 1,
    }


def test_a_run_where_nothing_failed_stores_no_reason_index() -> None:
    """The control, and it decides whether the assertion above means anything.

    A writer that stored an index unconditionally would satisfy the round trip
    with `{}` on every clean run, and the absence would stop being a fact. It is
    one: no reasons means nothing was left unexplained, and that must be
    distinguishable from a node written before the field existed.
    """
    ledger, prints = _run(*_modified("src/a.py"))
    ledger.record(ledger.selected[0].key, Outcome.CHECKED)

    nodes = compose_run(
        reach=None,
        **_LINE, incarnation="1", ledger=ledger, fingerprints=prints)
    state = next(n for n in nodes if n.label == STATE_LABEL)

    assert "failure_reasons" not in state.properties
    assert coverage_reasons(dict(state.properties)) == {}


def test_a_reason_index_that_cannot_be_read_does_not_report_none() -> None:
    """Unreadable is not "nothing failed" — the same rule `_rule_reach` follows.

    A `{}` here would tell a reader that every unit was accounted for, about a
    node whose index we failed to parse. The honest answer names the failure of
    the READ, so the reader still learns that something is unexplained.
    """
    unreadable = coverage_reasons({"failed": "3", "failure_reasons": "{not json"})

    assert unreadable != {}
    assert sum(unreadable.values()) == 3  # noqa: PLR2004 — the failed count above
    assert any("could not be read" in cause for cause in unreadable)


def test_every_written_node_carries_the_authored_stamp() -> None:
    """Without it the orphan sweep takes them, on somebody else's schedule.

    A ledger node describes no file and has no edges — the exact signature of the
    stub the sweep exists to remove. Correct until the next overlay recompute,
    then gone, and the line silently reads as never reviewed.
    """
    ledger, prints = _run(*_modified("src/a.py"))
    ledger.record(ledger.selected[0].key, Outcome.CHECKED)

    nodes = compose_run(
        reach=None,
        **_LINE, incarnation="1", ledger=ledger, fingerprints=prints)

    assert len(nodes) == 2
    assert all(n.properties.get(OVERLAY_AUTHORED) == "true" for n in nodes)


# --- the incarnation is in the address --------------------------------------


def test_a_recycled_branch_name_cannot_read_the_dead_line_s_results() -> None:
    """D7, and the reason the incarnation is in the address rather than beside it.

    `branch_overlay_id` does not carry the incarnation, so a name that comes back
    from `deleted` reuses the dead line's overlay id. A property plus a comparison
    would work and can be forgotten at exactly one read — and the direction of
    that mistake is "already checked".
    """
    ledger, prints = _run(*_modified("src/a.py"))
    unit = ledger.selected[0]
    ledger.record(unit.key, Outcome.CHECKED)

    dead = compose_run(
        reach=None,
        **_LINE, incarnation="1", ledger=ledger, fingerprints=prints)
    reborn = compose_run(
        reach=None,
        **_LINE, incarnation="2", ledger=ledger, fingerprints=prints)

    assert len(dead) == len(reborn) == 2, (
        "the second run composed nothing to compare — an empty ledger here made "
        "the unit address untested, which is how this test passed while the "
        "incarnation was not in it at all"
    )
    assert {n.fqn for n in dead}.isdisjoint({n.fqn for n in reborn}), (
        "a node of the dead line is addressable under the new incarnation, so a "
        "recycled branch name would read its verdicts as its own"
    )


def test_two_branches_of_one_repo_do_not_share_a_state_node() -> None:
    """The control for the address: an id ignoring its inputs would give every
    line one node, and the incarnation test above would pass for the wrong
    reason — two addresses differing only where the test happens to look."""
    here = state_address(**_LINE, incarnation="1")
    there = state_address(
        project_id="pid", repo_id="repo", branch="feat/y", incarnation="1")
    other_repo = state_address(
        project_id="pid", repo_id="other", branch="feat/x", incarnation="1")

    assert len({here, there, other_repo}) == 3


# --- a rename finds what was said under the old name ------------------------


def test_a_renamed_file_reuses_the_result_stored_under_its_old_name() -> None:
    """Why the address hashes the PATH and not the whole key.

    A refactor that renames a thousand untouched files must land in REUSED, which
    is the reason `UnitKey` excludes the old path in the first place. Storing by
    key would file the result where the renamed unit never looks.
    """
    before, prints = _run(*_modified("src/old.py"))
    before.record(before.selected[0].key, Outcome.CHECKED)
    stored = restore_results(_rows(compose_run(
        reach=None,
        **_LINE, incarnation="1", ledger=before, fingerprints=prints)))

    renamed = ReviewUnit(
        key=unit_key("renamed", "src/new.py"), previous_path="src/old.py")

    assert _filed_print(stored, renamed.lookup_paths()) == "fp-src/old.py"


def test_a_rename_prefers_what_is_filed_under_the_current_name() -> None:
    """Order matters, and only a fixture with BOTH filed can show it.

    `lookup_paths` gives the current name first for a reason: if something was
    stored under the new path, it describes this unit as it is now. A reader
    checking the previous path first would answer with the older statement and
    look correct on every single-entry fixture.
    """
    ledger, prints = _run(*_modified("src/new.py", "src/old.py"))
    for unit in ledger.selected:
        ledger.record(unit.key, Outcome.CHECKED)
    stored = restore_results(_rows(compose_run(
        reach=None,
        **_LINE, incarnation="1", ledger=ledger, fingerprints=prints)))

    renamed = ReviewUnit(
        key=unit_key("renamed", "src/new.py"), previous_path="src/old.py")

    assert _filed_print(stored, renamed.lookup_paths()) == "fp-src/new.py"


def test_a_path_nobody_stored_reads_as_no_stored_result() -> None:
    """The miss must be `None`, not an exception and not a plausible default — the
    plan then hands `decide_reuse` the empty string, which it reads as "no stored
    result for this file" and gives its own reason, distinct from a genuine change."""
    assert stored_result({}, ("src/never-seen.py",)) is None
    assert _filed_print({}, ["src/never-seen.py"]) == ""
    assert decide_reuse(
        stored="", current=Fingerprint(value="x"), allow_reuse=True,
        stored_awaits_second_pass=False,
    ).reason == "no stored result for this file"
