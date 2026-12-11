"""What a unit is judged on, and what SIGNS it, when the hunks are not in hand.

Until now one thing answered both questions: the diff text. A unit with empty
text was waived; a unit's fingerprint was signed over that text. That works for
exactly one shape of caller — one that already holds the whole diff.

The branch road does not. Its file list arrives from git with no hunks at all,
deliberately: reading every hunk of every file up front is what pushes a change
past Temporal's 2 MiB payload ceiling, so the hunks are fetched LATER and only
for the groups that produced findings. Under that caller the old rules fail in
opposite directions and both fail silently:

    waiving on empty text     -> every unit of every branch run is WAIVED,
                                 coverage reports a change nobody reviewed
    signing over empty text   -> every unit signs the same, so a file whose
                                 content changed reuses the previous verdict

So both answers move to the FILE, where the producer states them: `has_material`
(is there anything to read) and `material_id` (what identifies what is read).
Each road fills them from what it actually knows — git's blob sha and mode on
the branch road, the supplied hunks on the other two — and this module reads
only the fields, with no branch of its own.

Every test below is an input where the old rule and the new one disagree.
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
from review_service.domain.anchoring import Hunk
from review_service.domain.finding import ReviewFinding
from review_service.domain.grouping import MAX_UNITS_PER_CALL
from review_service.domain.persist import StoredResult
from review_service.domain.run import (
    NO_MATERIAL,
    GroupJudgement,
    HunkReading,
    RunReport,
    run_review,
)
from review_service.domain.second_pass import PassOutcome, SecondPassVerdict
from review_service.domain.unit_identity import (
    DiffFile,
    OverlayWatermark,
    ReviewerIdentity,
    RuleIdentity,
    supplied_files,
)
from review_service.rules_reader import DeliveredRule, RuleSet


class _LineArgs(TypedDict):
    project_id: str
    repo_id: str
    branch: str
    incarnation: str


_LINE: _LineArgs = {
    "project_id": "pid", "repo_id": "repo", "branch": "feat/x", "incarnation": "1",
}
_REVIEWER = ReviewerIdentity(reviewer_class="review", prompt_text="judge the diff")
_OVERLAY = OverlayWatermark(tip_sha="tip1", base_sha="base1")


def _hunk(path: str, body: str = "+cursor.execute(sql)") -> Hunk:
    return Hunk(file_path=path, new_start=1, lines=(" import os", body))


def _rules(*paths: str) -> dict[str, RuleSet]:
    return {
        path: RuleSet(path=path, rules=(DeliveredRule(
            identity=RuleIdentity(fqn="convention/thin-gateway", content_hash="h1"),
            text="a gateway is a thin proxy",
        ),))
        for path in paths
    }


def _reply(*, file: str, quote: str) -> str:
    return json.dumps({REVIEW_FINDINGS_KEY: [{
        REVIEW_FINDING_FIELDS["file_path"]: file,
        REVIEW_FINDING_FIELDS["fragment"]: quote,
        REVIEW_FINDING_FIELDS["comment"]: "reaches the database",
        REVIEW_FINDING_FIELDS["category"]: "layering",
        REVIEW_FINDING_FIELDS["severity"]: "high",
    }]})


_CLEAN = json.dumps({REVIEW_FINDINGS_KEY: []})


class _Judge:
    def __init__(self, **by_anchor: GroupJudgement) -> None:
        self._script = by_anchor
        self.asked: list[ReviewGroupInput] = []

    async def __call__(
        self, groups: Sequence[ReviewGroupInput],
    ) -> Sequence[GroupJudgement]:
        self.asked.extend(groups)
        return [
            self._script.get(g.anchor.replace("/", "_") or "root",
                             GroupJudgement(reply=_CLEAN))
            for g in groups
        ]


class _Reader:
    """A hunk reader that records WHICH files it was asked to read."""

    def __init__(self, *hunks: Hunk, reason: str = "") -> None:
        self._hunks = hunks
        self._reason = reason
        self.asked: list[tuple[str, ...]] = []
        #: Whole files, not paths — a reader needs both ends of a rename.
        self.given: list[DiffFile] = []

    async def __call__(self, files: Sequence[DiffFile]) -> HunkReading:
        self.asked.append(tuple(sorted(f.path for f in files)))
        self.given.extend(files)
        if self._reason:
            return HunkReading(unreadable_reason=self._reason)
        wanted = {f.path for f in files}
        return HunkReading(
            hunks=tuple(h for h in self._hunks if h.file_path in wanted),
        )


class _SecondPass:
    """Records the material the second pass was handed, and finds nothing to remove."""

    def __init__(self) -> None:
        self.shown: list[tuple[Hunk, ...]] = []

    async def __call__(
        self, findings: Sequence[ReviewFinding], hunks: Sequence[Hunk],
    ) -> SecondPassVerdict:
        self.shown.append(tuple(hunks))
        return SecondPassVerdict()


def _stored(report: RunReport) -> dict[str, StoredResult]:
    """What a next run would find, read back the way the writer wrote it."""
    return {
        node.properties["path"]: StoredResult(
            fingerprint=node.properties["fingerprint"],
            operation=node.properties["operation"],
            outcome=node.properties["outcome"],
        )
        for node in report.nodes
        if node.properties.get("path")
    }


async def _run(
    *,
    files: Sequence[DiffFile],
    hunks: Sequence[Hunk] = (),
    judge: _Judge,
    read_hunks: _Reader | None = None,
    stored: dict | None = None,
    second_pass: _SecondPass | None = None,
) -> RunReport:
    return await run_review(
        **_LINE, files=list(files), hunks=list(hunks),
        rules=_rules(*(f.path for f in files)),
        reviewer=_REVIEWER, overlay=_OVERLAY, stored=stored or {},
        judge=judge, allow_reuse=True, read_hunks=read_hunks,
        units_per_call=MAX_UNITS_PER_CALL,
        tree=_OVERLAY,
        second_pass=second_pass, whole_change=False,
    )


# --- what is WAIVED is what the file says, not what the map holds ------------


@pytest.mark.asyncio
async def test_a_file_that_says_it_has_nothing_to_read_is_waived() -> None:
    """The discriminating half nobody could express before.

    The hunks ARE in the map — a plausible reader of the old rule finds text and
    dispatches. git said the file carries no material (a binary blob), and the
    verdict a model would return about it is a verdict about nothing.
    """
    binary = DiffFile(
        operation="modified", path="src/api/logo.png",
        material_id="sha-1\x1f100644", has_material=False,
    )
    judge = _Judge()

    report = await _run(
        files=[binary], hunks=[_hunk("src/api/logo.png")], judge=judge,
    )

    assert judge.asked == []
    assert report.coverage.waived == 1
    assert NO_MATERIAL in report.coverage.reasons


@pytest.mark.asyncio
async def test_a_file_with_no_hunks_in_hand_is_still_reviewed() -> None:
    """The branch road's whole premise, and the other direction of the same rule.

    Nothing is in the map — the hunks have not been fetched yet — and the file
    says it has material. A reader of the old rule waives it, which would waive
    EVERY unit of EVERY branch run and report the change as deliberately not
    reviewed.
    """
    changed = DiffFile(
        operation="modified", path="src/api/a.py", material_id="sha-a\x1f100644",
    )
    judge = _Judge()

    report = await _run(files=[changed], judge=judge)

    assert [u.path for g in judge.asked for u in g.units] == ["src/api/a.py"]
    assert report.coverage.waived == 0
    assert report.coverage.checked == 1


# --- what SIGNS a unit is the material's identity, not its text --------------


@pytest.mark.asyncio
async def test_the_same_content_at_two_heads_is_reused() -> None:
    """Content-addressed identity is what makes the branch road reusable at all.

    Two runs whose diff TEXT differs — different context lines, a hunk that moved
    — over a file git says is byte-identical. Signing the text re-reviews it;
    signing the blob does not.
    """
    file = DiffFile(
        operation="modified", path="src/api/a.py", material_id="blob-1\x1f100644",
    )
    first = _Judge()
    report = await _run(
        files=[file], hunks=[_hunk("src/api/a.py", "+one")], judge=first,
    )
    stored = _stored(report)

    second = _Judge()
    await _run(
        files=[file], hunks=[_hunk("src/api/a.py", "+quite another line")],
        judge=second, stored=stored,
    )

    assert second.asked == []


@pytest.mark.asyncio
async def test_the_same_text_over_different_content_is_not_reused() -> None:
    """The direction that fails DANGEROUSLY, so it gets its own input.

    Identical diff text, different blob — the shape a rebase produces. Signing
    the text hands back a verdict taken on other bytes, silently and forever.
    """
    before = DiffFile(
        operation="modified", path="src/api/a.py", material_id="blob-1\x1f100644",
    )
    after = DiffFile(
        operation="modified", path="src/api/a.py", material_id="blob-2\x1f100644",
    )
    first = _Judge()
    report = await _run(
        files=[before], hunks=[_hunk("src/api/a.py")], judge=first,
    )
    stored = _stored(report)

    second = _Judge()
    await _run(
        files=[after], hunks=[_hunk("src/api/a.py")], judge=second, stored=stored,
    )

    assert [u.path for g in second.asked for u in g.units] == ["src/api/a.py"]


@pytest.mark.asyncio
async def test_a_file_with_material_and_no_identity_is_never_reused() -> None:
    """The guard on a producer that forgot to answer.

    An empty `material_id` on a file that HAS material is not an identity — it is
    a producer that did not say. Left to sign, every such file would carry the
    same fingerprint and reuse each other's verdicts. Refused instead, by name,
    so the run re-reviews and the cause is readable.
    """
    silent = DiffFile(operation="modified", path="src/api/a.py")
    judge = _Judge()

    report = await _run(
        files=[silent], hunks=[_hunk("src/api/a.py")], judge=judge,
    )

    assert [u.path for g in judge.asked for u in g.units] == ["src/api/a.py"]
    assert [n.properties.get("path") for n in report.nodes] == [None]


# --- the supplied roads answer both questions from their own hunks -----------


def test_a_supplied_file_takes_its_material_from_the_hunks_it_came_with() -> None:
    files = [
        DiffFile(operation="modified", path="src/api/a.py"),
        DiffFile(operation="modified", path="src/api/logo.png"),
    ]
    filled = {f.path: f for f in supplied_files(files, [_hunk("src/api/a.py")])}

    assert filled["src/api/a.py"].has_material is True
    assert filled["src/api/a.py"].material_id != ""
    assert filled["src/api/logo.png"].has_material is False


def test_two_supplied_files_with_different_text_get_different_identities() -> None:
    """Otherwise the supplied road signs one identity for every file it holds."""
    files = [
        DiffFile(operation="modified", path="a.py"),
        DiffFile(operation="modified", path="b.py"),
    ]
    filled = supplied_files(
        files, [_hunk("a.py", "+one"), _hunk("b.py", "+another")],
    )

    assert filled[0].material_id != filled[1].material_id


@pytest.mark.asyncio
async def test_the_supplied_road_still_waives_a_file_with_no_hunks() -> None:
    """The measured regression this whole change could have reintroduced.

    `changed_files` reports a binary file as MODIFIED, `diff_hunks` yields nothing
    for it, and sent anyway the model answers `{"findings": []}` — a binary blob
    stored as reviewed-clean and offered to every later run.
    """
    files = supplied_files(
        [DiffFile(operation="modified", path="src/api/logo.png")], [],
    )
    judge = _Judge()

    report = await _run(files=files, judge=judge)

    assert judge.asked == []
    assert report.coverage.waived == 1


# --- the hunks are fetched AFTER the replies, and only where they are read ---


@pytest.mark.asyncio
async def test_a_group_that_found_something_has_its_hunks_fetched() -> None:
    file = DiffFile(
        operation="modified", path="src/api/a.py", material_id="blob-1\x1f100644",
    )
    judge = _Judge(src_api=GroupJudgement(
        reply=_reply(file="src/api/a.py", quote="cursor.execute(sql)"),
    ))
    reader = _Reader(_hunk("src/api/a.py"))

    report = await _run(files=[file], judge=judge, read_hunks=reader)

    assert reader.asked == [("src/api/a.py",)]
    assert [p.line for f in report.findings for p in f.places] == [2]


@pytest.mark.asyncio
async def test_a_rename_is_fetched_by_both_of_its_ends() -> None:
    """`-M` cannot match a rename asked for by the new path alone.

    Asked that way git prints a whole-file addition, every untouched line becomes
    quotable material, and a finding against one anchors cleanly on a line the
    change never touched.
    """
    moved = DiffFile(
        operation="renamed", path="src/api/new.py", previous_path="src/api/old.py",
        material_id="blob-1\x1f100644",
    )
    judge = _Judge(src_api=GroupJudgement(
        reply=_reply(file="src/api/new.py", quote="cursor.execute(sql)"),
    ))
    reader = _Reader(_hunk("src/api/new.py"))

    await _run(files=[moved], judge=judge, read_hunks=reader)

    assert reader.asked == [("src/api/new.py",)]
    assert [f.previous_path for f in reader.given] == ["src/api/old.py"]


@pytest.mark.asyncio
async def test_a_clean_reply_costs_no_read() -> None:
    """A review that finds nothing must never pay to read the change.

    This is the saving the two-call split exists for: on a healthy branch the
    hunks are never fetched at all.
    """
    file = DiffFile(
        operation="modified", path="src/api/a.py", material_id="blob-1\x1f100644",
    )
    reader = _Reader(_hunk("src/api/a.py"))

    report = await _run(files=[file], judge=_Judge(), read_hunks=reader)

    assert reader.asked == []
    assert report.findings == ()
    assert report.coverage.checked == 1


@pytest.mark.asyncio
async def test_only_the_groups_that_found_something_are_read() -> None:
    """One group speaks, the other is clean — the read covers the first alone."""
    files = [
        DiffFile(operation="modified", path="src/api/a.py",
                 material_id="blob-a\x1f100644"),
        DiffFile(operation="modified", path="src/db/b.py",
                 material_id="blob-b\x1f100644"),
    ]
    judge = _Judge(src_api=GroupJudgement(
        reply=_reply(file="src/api/a.py", quote="cursor.execute(sql)"),
    ))
    reader = _Reader(_hunk("src/api/a.py"), _hunk("src/db/b.py"))

    await _run(files=files, judge=judge, read_hunks=reader)

    assert reader.asked == [("src/api/a.py",)]


@pytest.mark.asyncio
async def test_a_read_that_failed_keeps_the_findings_and_says_why() -> None:
    """The run is not lost, and the cause does not masquerade as a placement.

    Without this the findings come back `FILE_NOT_SUPPLIED` — "that file never
    reached this reviewer" — which is false: it reached the reviewer and could
    not be read BACK.
    """
    file = DiffFile(
        operation="modified", path="src/api/a.py", material_id="blob-1\x1f100644",
    )
    judge = _Judge(src_api=GroupJudgement(
        reply=_reply(file="src/api/a.py", quote="cursor.execute(sql)"),
    ))
    reader = _Reader(reason="the clone could not be stood up")

    report = await _run(files=[file], judge=judge, read_hunks=reader)

    assert len(report.findings) == 1
    assert report.hunks_unreadable == "the clone could not be stood up"


@pytest.mark.asyncio
async def test_a_run_with_no_reader_places_against_what_it_was_given() -> None:
    """The supplied roads are untouched: they hold the hunks and pass no reader."""
    files = supplied_files(
        [DiffFile(operation="modified", path="src/api/a.py")],
        [_hunk("src/api/a.py")],
    )
    judge = _Judge(src_api=GroupJudgement(
        reply=_reply(file="src/api/a.py", quote="cursor.execute(sql)"),
    ))

    report = await _run(files=files, hunks=[_hunk("src/api/a.py")], judge=judge)

    assert [p.line for f in report.findings for p in f.places] == [2]
    assert report.hunks_unreadable == ""


# --- the second pass judges the material the findings were placed against ------


@pytest.mark.asyncio
async def test_the_second_pass_judges_the_hunks_read_late() -> None:
    """On the branch road the request carries NO hunks: they are read after the
    replies, for the groups that found something, and the findings are placed
    against THOSE. The second pass was handed the request's (empty) hunks instead,
    and a judge whose only ground is a diff line answered "no change to judge
    against" — so on the branch road, and therefore for every merge request the
    sweep reviews, the pass could never be performed. Measured live 2026-09-23,
    run 7ad7bccf on git_test: three findings, `second_pass: not_performed`."""
    file = DiffFile(
        operation="modified", path="src/api/a.py", material_id="blob-1\x1f100644",
    )
    judge = _Judge(src_api=GroupJudgement(
        reply=_reply(file="src/api/a.py", quote="cursor.execute(sql)"),
    ))
    late = _hunk("src/api/a.py")
    second = _SecondPass()

    report = await _run(
        files=[file], judge=judge, read_hunks=_Reader(late), second_pass=second,
    )

    assert second.shown == [(late,)], "the pass must see what the findings sit on"
    assert report.second_pass is not None
    assert report.second_pass.outcome == PassOutcome.PERFORMED


@pytest.mark.asyncio
async def test_the_second_pass_on_the_supplied_road_judges_the_supplied_hunks() -> None:
    """The control: a road that arrives WITH its hunks hands those to the pass, as
    before. A version that read only the late hunks would show this pass nothing."""
    supplied = _hunk("src/api/a.py")
    files = supplied_files([DiffFile(operation="modified", path="src/api/a.py")], [supplied])
    judge = _Judge(src_api=GroupJudgement(
        reply=_reply(file="src/api/a.py", quote="cursor.execute(sql)"),
    ))
    second = _SecondPass()

    report = await _run(files=files, hunks=[supplied], judge=judge, second_pass=second)

    assert second.shown == [(supplied,)]
    assert report.second_pass is not None
    assert report.second_pass.outcome == PassOutcome.PERFORMED
