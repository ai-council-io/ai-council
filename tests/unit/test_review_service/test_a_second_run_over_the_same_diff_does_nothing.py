"""The run's headline promise, and the input on which it is worth nothing.

    "Byte for byte the same diff: every unit is «reused», the model is not called."

That assertion is necessary and, alone, **structurally unable to fail for the
reason it is written**. A fingerprint that ignored the rules, the prompt, the
reviewer class and the overlay watermark behaves IDENTICALLY on a byte-identical
diff — nothing it wrongly omits has moved. So the file that closes this property
has to carry the opposite input too: the same diff with exactly ONE input shifted,
and exactly the units that input reaches must come back as work.

Both halves are here, and the second is what makes the first mean anything.

**The stored side is a real round trip, never a hand-built map.** The first run's
ledger goes through `compose_run` — the writer — and its node properties come back
through `restore_results` — the reader. A test that assembled `{path: fingerprint}`
by hand would be checking its author's belief about what gets stored, and this
project has measured what that costs: four mutations survived a sibling file
because every assertion went through a reader with its own filter.
"""

from __future__ import annotations

from typing import TypedDict

from review_service.domain.persist import compose_run, restore_results
from review_service.domain.plan import plan_run
from review_service.domain.reconcile import Ledger, Outcome
from review_service.domain.unit_identity import (
    DiffFile,
    OverlayWatermark,
    ReviewerIdentity,
    RuleIdentity,
    fingerprint,
    select_units,
)


class _Line(TypedDict):
    """The line's address, TYPED: a `dict[str, str]` unpacked with `**` type-checks against
    EVERY keyword parameter of the callee, so the day `compose_run` took a mapping
    (`rechecked_because`) this dict claimed a string could land there."""

    project_id: str
    repo_id: str
    branch: str


_LINE: _Line = {"project_id": "pid", "repo_id": "repo", "branch": "feat/x"}
_PROMPT = ReviewerIdentity(reviewer_class="claude", prompt_text="review this")
_OVERLAY = OverlayWatermark(tip_sha="tip1", base_sha="base1")

#: Four files of one line of development. `gateway.py` and `routes.py` share a
#: rule; `worker.py` has its own; `docs.md` has none — a unit with an empty rule
#: set is an ordinary answer, not a refusal.
_FILES = ("api/gateway.py", "api/routes.py", "svc/worker.py", "docs/notes.md")

_RULE_A = RuleIdentity(fqn="p::convention/thin-gateway", content_hash="ha")
_RULE_B = RuleIdentity(fqn="p::convention/no-god-service", content_hash="hb")

_RULES: dict[str, tuple[RuleIdentity, ...]] = {
    "api/gateway.py": (_RULE_A,),
    "api/routes.py": (_RULE_A,),
    "svc/worker.py": (_RULE_B,),
    "docs/notes.md": (),
}


def _units(paths: tuple[str, ...] = _FILES) -> tuple:
    return select_units([
        DiffFile(operation="modified", path=p) for p in paths
    ])


def _prints(
    units: tuple,
    *,
    rules: dict[str, tuple[RuleIdentity, ...]] | None = None,
    reviewer: ReviewerIdentity = _PROMPT,
    overlay: OverlayWatermark = _OVERLAY,
    material: dict[str, str] | None = None,
) -> dict:
    """Fingerprints from the REAL identity function, one input at a time movable.

    `material` is an opaque identity for what the unit is judged on, not diff
    text: the producer decides what identifies its material — a hunk body on the
    supplied road, a blob sha on the branch road — and `fingerprint` only hashes
    whatever it is handed. A per-path default keeps the units distinguishable,
    which is all this file's arithmetic needs.
    """
    rules = rules if rules is not None else _RULES
    material = material or {}
    return {
        u.key: fingerprint(
            key=u.key,
            material=material.get(u.key.path, f"@@ {u.key.path} @@"),
            rules=rules.get(u.key.path, ()),
            reviewer=reviewer,
            group_anchor=u.key.path.rsplit("/", 1)[0],
            overlay=overlay,
        )
        for u in units
    }


def _stored_from_a_completed_run(units: tuple, prints: dict) -> dict:
    """What a finished run leaves behind, through the writer and the reader.

    Not a dict literal: the properties come from `compose_run` and are read back
    by `restore_results`, so a change to either end shows up here rather than in
    production.
    """
    ledger = Ledger(units)
    for unit in units:
        ledger.record(unit.key, Outcome.CHECKED)
    nodes = compose_run(**_LINE, incarnation="1", ledger=ledger, fingerprints=prints, reach=None)
    return restore_results([n.properties for n in nodes])


def _pending_paths(plan) -> set[str]:  # noqa: ANN001 - RunPlan, imported at use
    return {p.unit.key.path for p in plan.pending}


# --- the headline, and it cannot fail alone ----------------------------------


def test_a_byte_identical_rerun_has_nothing_left_to_do() -> None:
    """Every unit reused, no work, and the model is never reached.

    `nothing_to_do` is the assertion a runner acts on. There is no model call to
    count here because this module deliberately makes none — the promise "the
    model was not called" is this plan producing no pending units, and whoever
    builds the runner asserts the other half against it.
    """
    units = _units()
    prints = _prints(units)
    stored = _stored_from_a_completed_run(units, prints)

    plan = plan_run(units, fingerprints=prints, stored=stored, allow_reuse=True)

    assert plan.nothing_to_do
    assert plan.pending == ()
    assert plan.reused == len(_FILES)
    # `finalise` is safe here and ONLY here: it sweeps every unreached unit into
    # `failed`, so calling it on a plan that still has pending units would report
    # work in flight as work that failed. Nothing is pending, so the sweep reaches
    # nothing and the verdict is the run's real one.
    coverage = plan.ledger.finalise(reach=None)
    assert (coverage.reused, coverage.failed) == (len(_FILES), 0)
    assert coverage.verdict == "covered"


# --- the opposite input, one axis at a time ----------------------------------


def test_editing_one_rule_leaves_exactly_the_units_it_binds_to() -> None:
    """The discriminating half.

    The diff has not moved a byte. A fingerprint that omitted the rules would
    reuse all four here and pass the test above at the same time — which is
    exactly why that test is not enough on its own.
    """
    units = _units()
    stored = _stored_from_a_completed_run(units, _prints(units))

    edited = dict(_RULES)
    moved = RuleIdentity(fqn=_RULE_A.fqn, content_hash="ha-v2")
    edited["api/gateway.py"] = (moved,)
    edited["api/routes.py"] = (moved,)

    plan = plan_run(
        units, fingerprints=_prints(units, rules=edited),
        stored=stored, allow_reuse=True,
    )

    assert _pending_paths(plan) == {"api/gateway.py", "api/routes.py"}
    assert plan.reused == 2
    assert all("different inputs" in p.reason for p in plan.pending)


def test_one_edited_file_costs_one_unit_and_not_the_diff() -> None:
    """Property 2 of the plan, as arithmetic rather than as prose: a second push
    costs what moved, not what the diff contains."""
    units = _units()
    stored = _stored_from_a_completed_run(units, _prints(units))

    plan = plan_run(
        units,
        fingerprints=_prints(units, material={"svc/worker.py": "@@ new content @@"}),
        stored=stored, allow_reuse=True,
    )

    assert _pending_paths(plan) == {"svc/worker.py"}
    assert plan.reused == 3


def test_a_new_prompt_reaches_every_unit() -> None:
    """One text, all units — the axis whose blast radius is the whole line."""
    units = _units()
    stored = _stored_from_a_completed_run(units, _prints(units))

    plan = plan_run(
        units,
        fingerprints=_prints(units, reviewer=ReviewerIdentity(
            reviewer_class="claude", prompt_text="review this, but harder")),
        stored=stored, allow_reuse=True,
    )

    assert _pending_paths(plan) == set(_FILES)
    assert plan.reused == 0


def test_an_overlay_recompute_reaches_every_unit() -> None:
    """A fact about the LINE, not about a unit — and the axis that moves without
    anybody touching the diff, which is why the fingerprint carries it."""
    units = _units()
    stored = _stored_from_a_completed_run(units, _prints(units))

    plan = plan_run(
        units,
        fingerprints=_prints(units, overlay=OverlayWatermark(
            tip_sha="tip2", base_sha="base1")),
        stored=stored, allow_reuse=True,
    )

    assert _pending_paths(plan) == set(_FILES)


def test_a_rule_nobody_binds_to_moves_nothing() -> None:
    """Coverage, not "something changed".

    Without this a fingerprint that staled on ANY rulebook edit would satisfy
    every assertion above, because it would stale everything.
    """
    units = _units()
    stored = _stored_from_a_completed_run(units, _prints(units))
    unbound = dict(_RULES)  # the rulebook grew a rule bound to no unit here

    plan = plan_run(
        units, fingerprints=_prints(units, rules=unbound),
        stored=stored, allow_reuse=True,
    )

    assert plan.nothing_to_do


# --- the buckets stay honest -------------------------------------------------


def test_a_unit_with_no_fingerprint_is_pending_not_skipped() -> None:
    """The denominator is the point of the five buckets.

    A planner that skipped an unidentifiable unit would shrink the selection and
    report full coverage of a smaller thing. It stays pending, carrying the
    reason, and `_is_storable` is what stops its result being filed afterwards —
    the rule lives at one end, not at both.
    """
    units = _units()
    prints = _prints(units)
    stored = _stored_from_a_completed_run(units, prints)
    del prints[units[0].key]

    plan = plan_run(units, fingerprints=prints, stored=stored, allow_reuse=True)

    assert _pending_paths(plan) == {units[0].key.path}
    assert "could not be identified" in plan.pending[0].reason
    # The denominator is untouched, and the unit is still owed an outcome —
    # read through `outstanding()`, because the run has not ended.
    assert len(plan.ledger.selected) == len(_FILES)
    assert plan.ledger.outstanding() == (units[0].key,)


def test_reuse_refused_by_policy_explains_every_unit_at_once() -> None:
    """`allow_reuse=False` is a statement about the RUN, and its reason has to
    read that way — a per-unit cause would send a reader looking for four
    separate explanations of one decision."""
    units = _units()
    prints = _prints(units)
    stored = _stored_from_a_completed_run(units, prints)

    plan = plan_run(units, fingerprints=prints, stored=stored, allow_reuse=False)

    assert _pending_paths(plan) == set(_FILES)
    assert all("not requested for this run" in p.reason for p in plan.pending)


def test_a_first_run_has_nothing_stored_and_says_so() -> None:
    units = _units()

    plan = plan_run(units, fingerprints=_prints(units), stored={}, allow_reuse=True)

    assert _pending_paths(plan) == set(_FILES)
    assert all("no stored result" in p.reason for p in plan.pending)


def test_an_empty_selection_is_not_the_same_as_no_work_left() -> None:
    """Both report `nothing_to_do`; the ledger is what tells them apart.

    A run over an empty diff and a run that reused everything are opposite facts
    — "there was nothing to review" and "it was all reviewed before" — and a
    caller that read only the flag would print the same sentence for both.
    """
    empty = plan_run((), fingerprints={}, stored={}, allow_reuse=True)
    units = _units()
    prints = _prints(units)
    reused = plan_run(
        units, fingerprints=prints,
        stored=_stored_from_a_completed_run(units, prints), allow_reuse=True,
    )

    assert empty.nothing_to_do and reused.nothing_to_do
    assert len(empty.ledger.selected) == 0
    assert len(reused.ledger.selected) == len(_FILES)
    assert (empty.reused, reused.reused) == (0, len(_FILES))


def test_a_rename_finds_what_was_said_under_the_old_name() -> None:
    """The rename case the unit key exists for: content unmoved, name moved, and
    the stored verdict is still this unit's."""
    before = select_units([DiffFile(operation="modified", path="api/old.py")])
    prints_before = _prints(before, rules={"api/old.py": (_RULE_A,)})
    stored = _stored_from_a_completed_run(before, prints_before)

    after = select_units([
        DiffFile(operation="renamed", path="api/new.py", previous_path="api/old.py"),
    ])
    # Same content, same rules, same anchor — only the name moved. The unit's KEY
    # changed with it, which is why the lookup goes through `lookup_paths`.
    prints_after = {
        after[0].key: fingerprint(
            key=before[0].key,
            material="@@ api/old.py @@",
            rules=(_RULE_A,),
            reviewer=_PROMPT,
            group_anchor="api",
            overlay=_OVERLAY,
        ),
    }

    plan = plan_run(after, fingerprints=prints_after, stored=stored, allow_reuse=True)

    assert plan.nothing_to_do, (
        "a rename with unchanged content re-reviewed the file; a refactor that "
        "renames a thousand untouched files would then cost a thousand units"
    )


def test_the_plan_records_only_the_outcome_it_is_entitled_to() -> None:
    """A planner may write REUSED and nothing else.

    Found by mutation: pre-recording `CHECKED` for pending units killed exactly
    ONE test above, and only incidentally — through the outstanding-units
    assertion in a test written about something else. A planner that claimed
    every unit was checked before any model ran would report full coverage of
    work that has not happened, which is the truncation-healing-itself shape one
    layer up from `_is_storable`.

    Stated as a property over the whole ledger rather than as a count, so any
    future outcome the planner learns to write has to argue for itself here.
    """
    units = _units()
    prints = _prints(units)
    stored = _stored_from_a_completed_run(units, prints)
    del prints[units[0].key]  # one unit unidentifiable, three reusable

    plan = plan_run(units, fingerprints=prints, stored=stored, allow_reuse=True)

    recorded = {outcome for _key, outcome, _reason in plan.ledger.results()}
    assert recorded == {Outcome.REUSED}, (
        f"the plan recorded {sorted(str(o) for o in recorded)} before any unit "
        f"was actually reviewed"
    )
    assert len(plan.ledger.results()) == 3
