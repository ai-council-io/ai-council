"""The whole run, on the inputs where a wrong ORDER answers differently.

`run_review` holds no rule of its own — every decision belongs to a module it
calls. What it can get wrong is the sequence, and three constraints leave exactly
one:

    the anchor enters the fingerprint   -> group BEFORE fingerprinting
    the fingerprint decides reuse       -> fingerprint BEFORE planning
    only pending units cost a model     -> plan BEFORE dispatching

The first is the trap and the first test here. Fingerprinting before grouping
signs every unit against an anchor it did not have; the reuse mechanism then looks
implemented and reuses nothing, with no error anywhere — a defect that costs a
model pass per unit per run and reports as healthy.

The judge is a callable, so the whole composition runs at full fidelity with no
Temporal server. What it must NOT be is a place where outcomes are decided: a
group's failure comes back as a REASON, and this file asserts a failed group does
not take the run's other answers with it.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import TypedDict

import pytest
from ai_council_shared.agent_job_contract import (
    REVIEW_FINDING_FIELDS,
    REVIEW_FINDINGS_KEY,
    ReviewGroupInput,
)
from ai_council_shared.staging import staged_rule_name
from review_service.domain.anchoring import Hunk, Unplaceable
from review_service.domain.grouping import MAX_UNITS_PER_CALL
from review_service.domain.persist import StoredResult
from review_service.domain.run import (
    NO_MATERIAL,
    GroupJudgement,
    RunReport,
    SecondPassJudge,
    run_review,
)
from review_service.domain.unit_identity import (
    DiffFile,
    OverlayWatermark,
    ReviewerIdentity,
    RuleIdentity,
    supplied_files,
)
from review_service.rules_reader import DeliveredRule, RuleSet


class _LineArgs(TypedDict):
    """The address every run in this file is about, TYPED.

    A plain `dict[str, str]` unpacked with `**` type-checks against any signature
    whose remaining keyword parameters are strings — and stops the moment one is
    not. That is not pedantry: `**` on a loose dict claims "any of these keys may
    land on any parameter", and the claim became false the day `run_review` grew a
    callable. Six call sites here failed at once, in the same way the production
    runner did.
    """

    project_id: str
    repo_id: str
    branch: str
    incarnation: str


_LINE: _LineArgs = {
    "project_id": "pid", "repo_id": "repo", "branch": "feat/x", "incarnation": "1",
}
_REVIEWER = ReviewerIdentity(reviewer_class="review", prompt_text="judge the diff")
#: BOTH commits, because an overlay is a relation between two — a branch that
#: stands still while its base moves is exactly the state AF-66 measured.
_OVERLAY = OverlayWatermark(tip_sha="tip1", base_sha="base1")


def _hunk(path: str, body: str = "+cursor.execute(sql)") -> Hunk:
    return Hunk(file_path=path, new_start=1, lines=(" import os", body))


def _rules(*paths: str, text: str = "a gateway is a thin proxy") -> dict[str, RuleSet]:
    return {
        path: RuleSet(path=path, rules=(DeliveredRule(
            identity=RuleIdentity(fqn="convention/thin-gateway", content_hash="h1"),
            text=text,
        ),))
        for path in paths
    }


def _reply(*, file: str, quote: str, comment: str = "reaches the database") -> str:
    return json.dumps({REVIEW_FINDINGS_KEY: [{
        REVIEW_FINDING_FIELDS["file_path"]: file,
        REVIEW_FINDING_FIELDS["fragment"]: quote,
        REVIEW_FINDING_FIELDS["comment"]: comment,
        REVIEW_FINDING_FIELDS["category"]: "layering",
        REVIEW_FINDING_FIELDS["severity"]: "high",
    }]})


class _Judge:
    """Records what it was asked and answers from a script keyed by anchor."""

    def __init__(self, **by_anchor: GroupJudgement) -> None:
        self._script = by_anchor
        self.asked: list[ReviewGroupInput] = []

    async def __call__(
        self, groups: Sequence[ReviewGroupInput],
    ) -> Sequence[GroupJudgement]:
        self.asked.extend(groups)
        return [
            self._script.get(g.anchor.replace("/", "_") or "root",
                             GroupJudgement(reply=json.dumps({REVIEW_FINDINGS_KEY: []})))
            for g in groups
        ]


async def _run(
    *,
    files: list[DiffFile],
    hunks: list[Hunk],
    rules: dict[str, RuleSet],
    judge: _Judge,
    stored: dict[str, StoredResult] | None = None,
    allow_reuse: bool = True,
    truncated: str = "",
    second_pass: SecondPassJudge | None = None,
) -> RunReport:
    # Through `supplied_files`, not the bare list, because that is the PRODUCER
    # on this road: it is what the supplied-diff servicer hands `run_review`, and
    # it is what fills `material_id` / `has_material`. A hand-built `DiffFile`
    # would carry the dataclass defaults instead, and every test below would then
    # be judging the run against an input no caller ever sends it.
    return await run_review(
        **_LINE, files=supplied_files(files, hunks), hunks=hunks, rules=rules,
        reviewer=_REVIEWER,
        overlay=_OVERLAY, stored=stored or {}, judge=judge,
        allow_reuse=allow_reuse, truncated=truncated,
        units_per_call=MAX_UNITS_PER_CALL,
        tree=_OVERLAY,
        second_pass=second_pass, whole_change=False,
    )


# --- the order the module exists to get right --------------------------------


@pytest.mark.asyncio
async def test_a_byte_identical_rerun_asks_the_model_nothing() -> None:
    """The property the whole design rests on, end to end.

    It is also the input that catches a fingerprint signed BEFORE grouping: the
    anchor would differ between the two runs' stored and current prints, every
    unit would come back pending, and the reuse mechanism would look implemented
    while reusing nothing.
    """
    files = [DiffFile(operation="modified", path=f"src/api/f{i}.py") for i in range(3)]
    hunks = [_hunk(f.path) for f in files]
    rules = _rules(*(f.path for f in files))

    first = await _run(files=files, hunks=hunks, rules=rules, judge=_Judge())
    stored = {
        node.properties["path"]: StoredResult(
            fingerprint=node.properties["fingerprint"],
            operation=node.properties["operation"],
            outcome=node.properties["outcome"],
        )
        for node in first.nodes
        if node.properties.get("path")
    }

    judge = _Judge()
    second = await _run(files=files, hunks=hunks, rules=rules, judge=judge, stored=stored)

    assert judge.asked == [], "the model was asked about a byte-identical diff"
    assert second.coverage.reused == 3
    assert second.coverage.checked == 0
    assert second.coverage.rate == 1.0


@pytest.mark.asyncio
async def test_editing_one_file_of_three_costs_one_unit() -> None:
    """The input on which a pass and a reconcile diverge visibly."""
    files = [DiffFile(operation="modified", path=f"src/api/f{i}.py") for i in range(3)]
    hunks = [_hunk(f.path) for f in files]
    rules = _rules(*(f.path for f in files))

    first = await _run(files=files, hunks=hunks, rules=rules, judge=_Judge())
    stored = {
        node.properties["path"]: StoredResult(
            fingerprint=node.properties["fingerprint"],
            operation=node.properties["operation"],
            outcome=node.properties["outcome"],
        )
        for node in first.nodes if node.properties.get("path")
    }

    moved = [_hunk("src/api/f1.py", "+something else entirely"), *[
        _hunk(f.path) for f in files if f.path != "src/api/f1.py"
    ]]
    judge = _Judge()
    second = await _run(files=files, hunks=moved, rules=rules, judge=judge, stored=stored)

    assert second.coverage.reused == 2
    assert second.coverage.checked == 1
    sent = [u.path for g in judge.asked for u in g.units]
    assert sent == ["src/api/f1.py"], f"the model was asked about {sent}"


@pytest.mark.asyncio
async def test_only_pending_units_reach_the_model_and_the_group_still_travels() -> None:
    """A reduced group keeps its ANCHOR — which is what enters the fingerprint, so
    the narrowing does not stale the siblings it left behind."""
    files = [DiffFile(operation="modified", path=f"src/api/f{i}.py") for i in range(2)]
    hunks = [_hunk(f.path) for f in files]
    rules = _rules(*(f.path for f in files))

    first = await _run(files=files, hunks=hunks, rules=rules, judge=_Judge())
    stored = {
        node.properties["path"]: StoredResult(
            fingerprint=node.properties["fingerprint"],
            operation=node.properties["operation"],
            outcome=node.properties["outcome"],
        )
        for node in first.nodes
        if node.properties.get("path") == "src/api/f0.py"
    }

    judge = _Judge()
    await _run(files=files, hunks=hunks, rules=rules, judge=judge, stored=stored)

    assert len(judge.asked) == 1
    assert judge.asked[0].anchor == "src/api"
    assert [u.path for u in judge.asked[0].units] == ["src/api/f1.py"]


# --- a group's failure is an outcome, not the run's -------------------------


@pytest.mark.asyncio
async def test_a_failed_group_does_not_take_the_others_answers() -> None:
    """Without this the ledger sweeps every OTHER group's units into `failed` with
    no reason of their own, and coverage reports a number that is true about the
    run and false about every unit in it."""
    files = [
        DiffFile(operation="modified", path="src/api/a.py"),
        DiffFile(operation="modified", path="src/db/b.py"),
    ]
    hunks = [_hunk("src/api/a.py"), _hunk("src/db/b.py")]
    judge = _Judge(
        src_db=GroupJudgement(reason="no agent-job-worker took this group"),
        src_api=GroupJudgement(reply=json.dumps({REVIEW_FINDINGS_KEY: []})),
    )

    report = await _run(
        files=files, hunks=hunks, rules=_rules("src/api/a.py", "src/db/b.py"),
        judge=judge,
    )

    assert (report.coverage.checked, report.coverage.failed) == (1, 1)
    assert report.coverage.selected == 2
    assert "no agent-job-worker" in " ".join(report.coverage.reasons)


@pytest.mark.asyncio
async def test_a_judge_that_answers_short_is_refused_rather_than_zipped() -> None:
    """Outcomes are mapped POSITIONALLY, so a short answer would attribute one
    group's findings to another group's units — findings recorded against files
    nobody reviewed, with nothing anywhere reporting it."""

    async def _short(
        groups: Sequence[ReviewGroupInput],
    ) -> Sequence[GroupJudgement]:
        assert len(groups) == 2
        return [GroupJudgement(reply=json.dumps({REVIEW_FINDINGS_KEY: []}))]

    with pytest.raises(ValueError, match="mapped positionally"):
        await run_review(
            **_LINE,
            files=[
                DiffFile(operation="modified", path="src/api/a.py"),
                DiffFile(operation="modified", path="src/db/b.py"),
            ],
            hunks=[_hunk("src/api/a.py"), _hunk("src/db/b.py")],
            rules=_rules("src/api/a.py", "src/db/b.py"),
            reviewer=_REVIEWER, overlay=_OVERLAY, stored={},
            judge=_short, allow_reuse=True,
            units_per_call=MAX_UNITS_PER_CALL,
            tree=_OVERLAY, whole_change=False,
        )


# --- a finding is placed against what its GROUP saw --------------------------


@pytest.mark.asyncio
async def test_a_finding_is_placed_on_the_line_it_quoted() -> None:
    files = [DiffFile(operation="modified", path="src/api/a.py")]
    judge = _Judge(src_api=GroupJudgement(
        reply=_reply(file="src/api/a.py", quote="cursor.execute(sql)"),
    ))

    report = await _run(
        files=files, hunks=[_hunk("src/api/a.py")],
        rules=_rules("src/api/a.py"), judge=judge,
    )

    assert len(report.findings) == 1
    assert report.findings[0].places[0].file_path == "src/api/a.py"
    assert report.findings[0].unplaceable is None
    assert report.placement is not None
    assert report.placement.placed == 1


@pytest.mark.asyncio
async def test_a_quote_from_a_file_the_group_never_saw_is_not_placed() -> None:
    """The discriminating input for the placement scope.

    Given the WHOLE diff, stage 3 relocates the quote into `src/db/b.py` and the
    finding is reported as placed — pointing at a file this reviewer never read,
    where a match is a coincidence rather than a find. Given only what the group
    saw, the cause is `FILE_NOT_SUPPLIED`, which is the truth.
    """
    files = [
        DiffFile(operation="modified", path="src/api/a.py"),
        DiffFile(operation="modified", path="src/db/b.py"),
    ]
    hunks = [_hunk("src/api/a.py", "+harmless"), _hunk("src/db/b.py", "+the giveaway line")]
    judge = _Judge(
        src_api=GroupJudgement(
            reply=_reply(file="src/db/b.py", quote="the giveaway line"),
        ),
        src_db=GroupJudgement(reply=json.dumps({REVIEW_FINDINGS_KEY: []})),
    )

    report = await _run(files=files, hunks=hunks,
                        rules=_rules("src/api/a.py", "src/db/b.py"), judge=judge)

    assert len(report.findings) == 1
    assert report.findings[0].places == ()
    assert report.findings[0].unplaceable is Unplaceable.FILE_NOT_SUPPLIED
    assert report.placement is not None
    assert report.placement.by_cause == {Unplaceable.FILE_NOT_SUPPLIED: 1}


# --- the rules the model reads are the rules its units are signed with ---------


@pytest.mark.asyncio
async def test_the_group_names_the_rules_its_units_are_signed_with() -> None:
    """Since contract v10 a group NAMES its rules and the host worker reads their bodies by
    those names before the model is called (ADR-169). The model still reads WHOLE bodies —
    a name is never shown to it — and the name is the one thing that must not drift: it is
    derived from the SAME identity the unit's fingerprint signs (``fqn@content_hash``), so an
    edited rule is a different name, and a model can never be handed an old body under a new
    identity or a new body under an old one.

    What this does NOT hold, and who does: that the body behind a name is whole —
    ``test_a_review_dispatch_stages_its_rules_first.py`` (the orchestrator stages it whole) and
    ``test_a_review_group_reads_its_rules_by_name.py`` (the prompt built from names is, byte
    for byte, the prompt built from the bodies).
    """
    judge = _Judge()
    rules = _rules("src/api/a.py", text="a gateway may not reach the database")

    await _run(
        files=[DiffFile(operation="modified", path="src/api/a.py")],
        hunks=[_hunk("src/api/a.py")],
        rules=rules,
        judge=judge,
    )

    identities = rules["src/api/a.py"].identities
    assert identities is not None
    [identity] = identities
    assert judge.asked[0].rule_refs == [staged_rule_name(identity.fqn, identity.content_hash)]
    assert judge.asked[0].rules == [], "a rule body rode the call"


@pytest.mark.asyncio
async def test_a_rule_two_units_share_is_named_once() -> None:
    """Two files of one directory under the same rule: one group, and the rule named ONCE —
    each name is a body the worker reads into the prompt, so a repeat is a rule read twice."""
    judge = _Judge()

    await _run(
        files=[
            DiffFile(operation="modified", path="src/api/a.py"),
            DiffFile(operation="modified", path="src/api/b.py"),
        ],
        hunks=[_hunk("src/api/a.py"), _hunk("src/api/b.py")],
        rules=_rules("src/api/a.py", "src/api/b.py"),
        judge=judge,
    )

    [group] = judge.asked
    assert len(group.units) == 2
    assert len(group.rule_refs) == 1


@pytest.mark.asyncio
async def test_a_unit_whose_rules_could_not_be_read_is_reviewed_not_reused() -> None:
    """An unreadable rule set gives an unusable fingerprint, so the unit is
    checked and its result is NOT offered to a later run — a verdict with no
    conditions attached is what `decide_reuse` exists to refuse."""
    judge = _Judge()

    report = await _run(
        files=[DiffFile(operation="modified", path="src/api/a.py")],
        hunks=[_hunk("src/api/a.py")],
        rules={"src/api/a.py": RuleSet(
            path="src/api/a.py", rules=None, reason="graph-service is down",
        )},
        judge=judge,
    )

    assert report.coverage.checked == 1
    assert [n.properties.get("path") for n in report.nodes] == [None], (
        "a unit reviewed against an unreadable rule set was stored as reusable"
    )


# --- a run that stopped early says so on every unit it never reached ---------


@pytest.mark.asyncio
async def test_a_truncated_run_is_partial_and_never_clean() -> None:
    files = [DiffFile(operation="modified", path=f"src/api/f{i}.py") for i in range(2)]

    async def _stops(
        groups: Sequence[ReviewGroupInput],
    ) -> Sequence[GroupJudgement]:
        assert groups
        return [GroupJudgement(reason="the run ran out of its budget")]

    report = await run_review(
        **_LINE, files=files, hunks=[_hunk(f.path) for f in files],
        rules=_rules(*(f.path for f in files)), reviewer=_REVIEWER,
        overlay=_OVERLAY, stored={}, judge=_stops, allow_reuse=True,
        units_per_call=MAX_UNITS_PER_CALL,
        tree=_OVERLAY,
        truncated="the run was stopped", whole_change=False,
    )

    assert report.coverage.verdict != "clean"
    assert report.coverage.failed == 2
    assert report.coverage.rate == 0.0


# --- a unit with no material is waived, never sent ---------------------------


@pytest.mark.asyncio
async def test_a_unit_with_no_readable_diff_is_waived_rather_than_reviewed() -> None:
    """The fifth instance of one collapse, measured on a real repository.

    `changed_files` reports a binary file as MODIFIED, so it enters the
    denominator; `diff_hunks` yields nothing for it, with no reason, because a
    binary change has no hunks. Sent anyway, the group carries "(the listed files
    carry no hunks)", the model answers `{"findings": []}`, and the unit is
    CHECKED and STORED as reviewed — a binary blob reported as reviewed-clean,
    with the verdict offered to every later run.
    """
    files = [
        DiffFile(operation="modified", path="src/api/a.py"),
        DiffFile(operation="modified", path="src/api/img.bin"),
    ]
    judge = _Judge()

    report = await _run(
        files=files,
        # Only the .py file has hunks — exactly what the readers produce for a
        # binary change.
        hunks=[_hunk("src/api/a.py")],
        rules=_rules("src/api/a.py", "src/api/img.bin"), judge=judge,
    )

    sent = [u.path for g in judge.asked for u in g.units]
    assert sent == ["src/api/a.py"], f"a unit with no material was sent: {sent}"
    assert report.coverage.checked == 1
    assert report.coverage.waived == 1
    assert report.coverage.reasons.get(NO_MATERIAL) == 1


@pytest.mark.asyncio
async def test_a_waived_unit_counts_against_coverage_and_stores_nothing() -> None:
    """Both halves, and each is a separate way to hide the same thing.

    Counting it as covered would report a run that judged half the change as
    complete. Storing a result for it would offer the non-verdict to the next run
    as if a model had answered — and `_is_storable` refuses exactly that, which
    this asserts rather than assumes.
    """
    report = await _run(
        files=[DiffFile(operation="modified", path="src/api/img.bin")],
        hunks=[], rules=_rules("src/api/img.bin"), judge=_Judge(),
    )

    assert report.coverage.selected == 1
    assert report.coverage.rate == 0.0, "a waived unit was counted as covered"
    assert [n.properties.get("path") for n in report.nodes] == [None], (
        "a unit nobody judged was stored as a reusable result"
    )


@pytest.mark.asyncio
async def test_a_group_left_with_no_members_starts_no_pass() -> None:
    """A directory whose every unit is waived must not cost a model call over an
    empty prompt — `build_review_prompt` refuses a group with no units, so this
    would fail loudly rather than silently, but a refused pass is still a pass
    somebody paid to schedule."""
    judge = _Judge()

    await _run(
        files=[DiffFile(operation="modified", path="src/api/img.bin")],
        hunks=[], rules=_rules("src/api/img.bin"), judge=judge,
    )

    assert judge.asked == []
