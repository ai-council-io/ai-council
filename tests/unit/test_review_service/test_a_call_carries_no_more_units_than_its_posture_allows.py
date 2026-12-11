"""A model call carries no more units than one reviewer pass can judge inside its budget.

`split_for_transport` and `MAX_UNITS_PER_CALL` were built as a leaf and never called, so
`run_review` sent each DIRECTORY to the model as one call, however many files it held —
while the per-call budget (`REVIEW_GROUP_BUDGET_SECONDS`) justified its number with "the
ask is bounded by ``MAX_UNITS_PER_CALL`` units". The bound did not exist.

It stayed invisible while the reviewer was blind: one pass over a prompt answers in
seconds whatever it holds. The sighted reviewer (ADR-130) explores the tree for every
unit it is given, so its time grows with the units. Measured 2026-09-23 on the host
worker (in a checkout, 55-57 rules, 168 000-181 000 prompt characters):

    one unit     167.0 s over 7 turns, 239 s, 294.4 s over 11 turns
    two units    timed out at 299 s with an empty reply -> the run reported 50 % coverage

    probe: grep -E "run_review_group: [0-9]+ unit|agent_runner: claude (took|timed out)" /tmp/ajw.log

So the cap is the POSTURE's: a sighted call carries at most
`REVIEW_UNITS_PER_SIGHTED_CALL` units, a blind one keeps `MAX_UNITS_PER_CALL`. And it is
a transport number, not an identity: the pieces keep their group's anchor, so moving the
cap re-reviews nothing (`split_for_transport`'s own property, now exercised by the run).
"""

from __future__ import annotations

import json
from typing import Any, cast

import pytest
from ai_council_proto.ai_council.review.v1 import ReviewRunHandle
from ai_council_shared.agent_budgets import REVIEW_UNITS_PER_SIGHTED_CALL
from ai_council_shared.agent_job_contract import REVIEW_FINDINGS_KEY, review_instruction
from review_service.domain.anchoring import Hunk
from review_service.domain.grouping import MAX_UNITS_PER_CALL, units_per_call
from review_service.domain.persist import restore_results
from review_service.domain.review_settings import ReviewerOffer, ReviewSettings
from review_service.domain.run import GroupJudgement, RunReport, run_review
from review_service.domain.unit_identity import DiffFile, supplied_files
from review_service.runner import ReviewRunner
from review_service.servicer import ReviewServicer

from ._project_settings import NoChoice
from .test_a_run_composes_its_pieces_in_the_only_order_that_works import (
    _LINE,
    _OVERLAY,
    _REVIEWER,
    _hunk,
    _Judge,
    _rules,
)
from .test_each_review_road_decides_once_whether_its_hunks_travel import (
    _DRIVERS,
    _Measurer,
    _Reader,
    _Results,
    _Rules,
    _servicer,
    _Writer,
)

#: Five changed files in one directory and one alone in another: the smallest change on
#: which "one call per directory" and "calls of at most two" give different answers.
_SVC = [f"svc/m{i}.py" for i in range(1, 6)]
_OTHER = ["other/x.py"]


def _change(paths: list[str]) -> tuple[list[DiffFile], list[Hunk]]:
    hunks = [_hunk(p) for p in paths]
    return [DiffFile(operation="modified", path=p) for p in paths], hunks


async def _run(
    paths: list[str], *, cap: int, judge: _Judge, stored: dict | None = None,
) -> RunReport:
    files, hunks = _change(paths)
    return await run_review(
        **_LINE, files=supplied_files(files, hunks), hunks=hunks, rules=_rules(*paths),
        reviewer=_REVIEWER, overlay=_OVERLAY, stored=stored or {}, judge=judge,
        allow_reuse=True, units_per_call=cap,
        tree=_OVERLAY, whole_change=False,
    )


@pytest.mark.asyncio
async def test_a_directory_is_cut_into_calls_of_the_cap() -> None:
    judge = _Judge()

    await _run(_SVC + _OTHER, cap=2, judge=judge)

    by_anchor: dict[str, list[int]] = {}
    for call in judge.asked:
        by_anchor.setdefault(call.anchor, []).append(len(call.units))
    assert sorted(by_anchor["svc"]) == [1, 2, 2]
    assert by_anchor["other"] == [1]


@pytest.mark.asyncio
async def test_every_unit_is_judged_exactly_once() -> None:
    """The cut must neither drop the tail of a directory nor send a unit twice."""
    judge = _Judge()

    await _run(_SVC + _OTHER, cap=2, judge=judge)

    sent = [unit.path for call in judge.asked for unit in call.units]
    assert sorted(sent) == sorted(_SVC + _OTHER)


@pytest.mark.asyncio
async def test_a_cap_as_large_as_the_directory_sends_it_whole() -> None:
    """The control: without it an implementation that cut every unit into its own call
    would pass both tests above."""
    judge = _Judge()

    await _run(_SVC, cap=MAX_UNITS_PER_CALL, judge=judge)

    assert [len(call.units) for call in judge.asked] == [len(_SVC)]


@pytest.mark.asyncio
async def test_moving_the_cap_re_reviews_nothing() -> None:
    """The cap is a transport number. A run stored under one cap is reused WHOLE by a
    run under another, because every piece signs with its group's anchor — so tuning the
    cap to the reviewer's measured speed can never cost a re-review of unchanged work."""
    first = await _run(_SVC, cap=MAX_UNITS_PER_CALL, judge=_Judge())
    stored = restore_results([node.properties for node in first.nodes])
    assert stored, "the first run stored nothing, so this test would prove nothing"

    judge = _Judge()
    second = await _run(_SVC, cap=2, judge=judge, stored=stored)

    assert judge.asked == [], "a unit was re-reviewed only because the cap moved"
    assert second.coverage.reused == len(_SVC)


@pytest.mark.asyncio
async def test_a_call_is_filled_with_units_that_need_a_model() -> None:
    """The cut happens AFTER reused units are gone. Cutting the whole directory first
    would put the two changed files into two half-empty calls — double the prompt for
    the same work — because each would land in a piece whose other member was reused.

    Three files reviewed and stored, then two of the five changed: the input on which
    "cut, then drop the reused" and "drop the reused, then cut" disagree."""
    first = await _run(_SVC, cap=MAX_UNITS_PER_CALL, judge=_Judge())
    stored = restore_results([node.properties for node in first.nodes])
    moved = {"svc/m2.py", "svc/m4.py"}
    files = [DiffFile(operation="modified", path=p) for p in _SVC]
    hunks = [
        _hunk(p, body="+cursor.execute(sql)  # moved") if p in moved else _hunk(p)
        for p in _SVC
    ]
    judge = _Judge()

    await run_review(
        **_LINE, files=supplied_files(files, hunks), hunks=hunks, rules=_rules(*_SVC),
        reviewer=_REVIEWER, overlay=_OVERLAY, stored=stored, judge=judge,
        allow_reuse=True, units_per_call=2,
        tree=_OVERLAY, whole_change=False,
    )

    assert [sorted(u.path for u in call.units) for call in judge.asked] == [
        sorted(moved),
    ], "the two changed files did not travel together in one call"


@pytest.mark.asyncio
async def test_the_report_counts_the_calls_the_model_was_given() -> None:
    """`GroupingCounts` says which units went to the model TOGETHER, and its lone share
    exists to catch a run "judged beside its neighbours" that judged its units alone.
    Counted over the directories, a sighted run over five files in one directory
    reported five grouped and none alone while the model saw them in calls of two, two
    and one — the one overstatement the number was added to make impossible."""
    report = await _run(_SVC + _OTHER, cap=2, judge=_Judge())

    assert report.grouping is not None
    assert (report.grouping.grouped_units, report.grouping.lone_units) == (4, 2), (
        "svc's five files went as 2 + 2 + 1 and other/x.py alone, so four units had a "
        "neighbour in their call and two had none"
    )


@pytest.mark.asyncio
async def test_a_run_that_sent_nothing_reports_no_share() -> None:
    """Everything reused: nothing went to the model, so there is no share to state —
    absent, not a zero that reads as "nothing was judged alone"."""
    first = await _run(_SVC, cap=MAX_UNITS_PER_CALL, judge=_Judge())
    stored = restore_results([node.properties for node in first.nodes])

    second = await _run(_SVC, cap=2, judge=_Judge(), stored=stored)

    assert second.grouping is not None
    assert (second.grouping.grouped_units, second.grouping.lone_units) == (0, 0)
    assert second.grouping.lone_share is None


@pytest.mark.asyncio
async def test_a_cap_below_one_is_refused() -> None:
    """Zero cuts every group into no pieces — a run that reviews nothing and says so
    nowhere. Refused by the cutting function itself rather than clamped here."""
    with pytest.raises(ValueError, match="at least one unit"):
        await _run(_SVC, cap=0, judge=_Judge())


def test_the_cap_follows_the_posture() -> None:
    """One fact decides it — whether the reviewer stands in a tree — the same fact that
    picks its instruction and the workflow's checkout."""
    assert units_per_call(in_tree=True) == REVIEW_UNITS_PER_SIGHTED_CALL
    assert units_per_call(in_tree=False) == MAX_UNITS_PER_CALL
    assert REVIEW_UNITS_PER_SIGHTED_CALL < MAX_UNITS_PER_CALL, (
        "a sighted pass costs more per unit than a blind one; a cap at least as large "
        "as the blind one means the posture no longer bounds anything"
    )


async def _what_reached_run_review(rpc: str) -> dict[str, Any]:
    """Drive one RPC through the real servicer and runner; keep run_review's keywords."""
    import review_service.runner as runner_module

    captured: dict[str, Any] = {}
    real_run_review = runner_module.run_review

    async def watched(**kwargs: Any) -> RunReport:  # noqa: ANN401 — passed through
        captured.update(kwargs)
        return await real_run_review(**kwargs)

    servicer = _servicer([])
    monkey = pytest.MonkeyPatch()
    try:
        monkey.setattr(runner_module, "run_review", watched)
        answer = await _DRIVERS[rpc](servicer)
        if isinstance(answer, ReviewRunHandle) and answer.run_id:
            await servicer.wait_for_run(answer.run_id)
    finally:
        monkey.undo()
    return captured


async def _dispatched(rpc: str) -> list[tuple[Any, Any]]:
    """Drive one RPC; keep every (group, address) pair the judge was handed."""
    asked: list[tuple[Any, Any]] = []

    async def judge(
        groups: Any, *, address: Any, rules_project_id: str,  # noqa: ANN401
    ) -> list[GroupJudgement]:
        asked.extend((group, address) for group in groups)
        return [GroupJudgement(reply=json.dumps({REVIEW_FINDINGS_KEY: []})) for _ in groups]

    def make_runner(*, settings: ReviewSettings) -> ReviewRunner:
        return ReviewRunner(
            rules=cast(Any, _Rules()), results=cast(Any, _Results()),
            writer=cast(Any, _Writer()), judge=judge,
            model=settings.model, language=settings.language,
        )

    servicer = ReviewServicer(
        project_settings=NoChoice(),
        reader=cast(Any, _Reader()), make_runner=make_runner,
        measurer=cast(Any, _Measurer()),
    )
    answer = await _DRIVERS[rpc](servicer)
    if isinstance(answer, ReviewRunHandle) and answer.run_id:
        await servicer.wait_for_run(answer.run_id)
    return asked


@pytest.mark.asyncio
@pytest.mark.parametrize("rpc", ["run_review", "review_branch", "review_supplied_diff"])
async def test_every_group_names_the_tree_its_run_will_stand_in(rpc: str) -> None:
    """The reviewer is told what its tree is by the group's two commits, and the tree
    is written by the workflow from the ADDRESS — so the two must be one fact.

    They were two on the pre-commit road (I5): the address carried the caller's base
    and the group carried the line's watermark. On the base line, which has no
    overlay, the watermark is empty, and the live review of 2026-09-23 read "a
    checkout at commit , the head of the reviewed range; the change is ALREADY
    applied" while it stood in the tree BEFORE the change — it then reported the
    change's own code as missing (three findings, all false)."""
    asked = await _dispatched(rpc)

    assert asked, f"{rpc} dispatched nothing, so this road proves nothing here"
    for group, address in asked:
        assert (group.base_sha, group.head_sha) == (address.base_sha, address.head_sha), (
            f"{rpc}: the group says the tree is at {group.base_sha!r}..{group.head_sha!r} "
            f"while the workflow will write it at {address.base_sha!r}..{address.head_sha!r}"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rpc", "sighted"),
    [("run_review", True), ("review_branch", True), ("review_supplied_diff", False)],
)
async def test_each_road_reads_its_cap_off_the_fact_that_signs_its_reviewer(
    rpc: str, sighted: bool,  # noqa: FBT001 — a parametrized expectation
) -> None:
    """The cap and the reviewer's instruction must come from ONE fact. Read apart, a road
    could send a sighted reviewer twenty units — the exact shape that timed out — while
    signing and instructing it as sighted, and nothing would disagree out loud."""
    captured = await _what_reached_run_review(rpc)

    assert captured, f"{rpc} started no review, so this road proves nothing here"
    # The servicer's store holds no choice, so the reviewer writes in the default.
    language = ReviewSettings(model=ReviewerOffer.built_in().default).language
    assert captured["reviewer"].prompt_text == review_instruction(
        in_tree=sighted, language=language,
    ), (
        f"{rpc} is expected to review {'in a tree' if sighted else 'blind'}; the fixture "
        f"stopped exercising that posture"
    )
    assert captured["units_per_call"] == units_per_call(in_tree=sighted)
