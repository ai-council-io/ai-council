"""The address leaves review-service — or the sighted posture is unreachable.

`ReviewGroupsWorkflow` has equipped a run with a checkout and a token since
2026-09-02, and until this wiring existed the branch never executed: the caller
built `ReviewGroupsInput(groups=...)` with no address, so `wants_a_checkout` was
false on every run ever made and the reviewer was blind on every road.

## What is asserted, and why it is asserted HERE

Two seams, one property each:

    ReviewRunner        the address is composed from the line the run is ALREADY
                        reviewing — its project, its repository, and the two ends
                        of its overlay watermark. Nothing new is asked of any
                        caller, so no road can forget to supply it.
    TemporalGroupJudge  that address reaches `ReviewGroupsInput`, which is the
                        only thing the workflow can read.

The pairing is the point. A runner that composed a perfect address and a judge
that dropped it would pass the first test alone; a judge that forwarded whatever
it was given would pass the second alone. The reviewer is sighted only if both
hold.

## The I4 case is a test, not an omission

`review_supplied` sends an EMPTY address on purpose, and that is asserted rather
than left implicit — an empty address and a lost address are byte-identical, so
the road that is blind BY DESIGN must be seen choosing it.
"""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from ai_council_shared.agent_job_contract import (
    REVIEW_FINDING_FIELDS,
    REVIEW_FINDINGS_KEY,
    ReviewGroupInput,
)
from ai_council_shared.workflows.review_groups import (
    ReviewGroupsInput,
    ReviewMaterialAddress,
)
from review_service.domain.anchoring import Hunk
from review_service.domain.run import GroupJudgement, HunkReading
from review_service.domain.unit_identity import (
    DiffFile,
    OverlayWatermark,
    ReviewerIdentity,
)
from review_service.graph_writer import StoreOutcome
from review_service.group_judge import TemporalGroupJudge
from review_service.runner import Material, ReviewRunner

_REVIEWER = ReviewerIdentity(reviewer_class="claude-opus-5", prompt_text="review this")
#: Not the default, so a runner that dropped its language for English cannot pass.
_LANGUAGE = "ru"


class _RecordingJudge:
    """Records the address it was handed, and answers with no findings."""

    def __init__(self) -> None:
        self.addresses: list[ReviewMaterialAddress] = []

    async def __call__(
        self,
        groups: Sequence[ReviewGroupInput],
        *,
        address: ReviewMaterialAddress,
        rules_project_id: str = "",
    ) -> Sequence[GroupJudgement]:
        self.addresses.append(address)
        return [
            GroupJudgement(reply=json.dumps({REVIEW_FINDINGS_KEY: []}))
            for _ in groups
        ]


class _Rules:
    async def rules_for(
        self, *, project_id: str, repo_id: str, branch: str, paths: Sequence[str],
    ) -> Mapping[str, object]:
        return {}


class _NoStored:
    async def read_unit_results(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> dict[str, Any]:
        return {}


class _Writer:
    async def store(
        self, *, project_id: str, repo_id: str, branch: str, nodes: object,
        retire: object = None,
    ) -> StoreOutcome:
        # The REAL outcome type, not a stand-in object: a hand-made `_Ok` carried
        # only the fields its author knew about and broke the runner the day the
        # outcome grew one (`retire_reason`).
        sent = list(nodes)  # type: ignore[call-overload]
        return StoreOutcome(requested=len(sent), written=len(sent))


class _RecordingReader:
    """Records the address the LATE hunk read was bound to."""

    def __init__(self) -> None:
        self.addresses: list[ReviewMaterialAddress] = []

    async def __call__(
        self,
        files: Sequence[DiffFile],
        *,
        address: ReviewMaterialAddress,
    ) -> HunkReading:
        self.addresses.append(address)
        return HunkReading(hunks=())


def _runner(
    judge: _RecordingJudge, hunks: _RecordingReader | None = None,
) -> ReviewRunner:
    return ReviewRunner(
        rules=_Rules(),  # type: ignore[arg-type]
        results=_NoStored(),  # type: ignore[arg-type]
        writer=_Writer(),  # type: ignore[arg-type]
        judge=judge,
        model=_REVIEWER.reviewer_class,
        language=_LANGUAGE,
        hunks=hunks,
    )


class _FindingJudge(_RecordingJudge):
    """Answers with one finding, because a clean reply costs no hunk read.

    The late read happens only for the groups that raised something — that is the
    whole reason it is late — so a judge that finds nothing leaves the reader
    untouched and every assertion about it would pass vacuously.
    """

    async def __call__(
        self,
        groups: Sequence[ReviewGroupInput],
        *,
        address: ReviewMaterialAddress,
        rules_project_id: str = "",
    ) -> Sequence[GroupJudgement]:
        self.addresses.append(address)
        # Keyed through `REVIEW_FINDING_FIELDS` rather than by the names I
        # believe the contract uses: a reply the reader cannot parse raises
        # nothing, the late read never fires, and the assertion below would
        # fail for a reason that has nothing to do with the address.
        finding = {
            REVIEW_FINDING_FIELDS["file_path"]: "src/a.py",
            REVIEW_FINDING_FIELDS["fragment"]: "added",
            REVIEW_FINDING_FIELDS["comment"]: "reaches the database",
            REVIEW_FINDING_FIELDS["category"]: "layering",
            REVIEW_FINDING_FIELDS["severity"]: "high",
        }
        return [
            GroupJudgement(reply=json.dumps({REVIEW_FINDINGS_KEY: [finding]}))
            for _ in groups
        ]


def _material() -> Material:
    """One file with a real hunk.

    The hunk is load-bearing, not decoration: `run_review` refuses to dispatch a
    unit it has no material for, so a file with no hunks would leave the judge
    uncalled and every assertion below would pass over an empty list.
    """
    return Material(
        files=[DiffFile(path="src/a.py", operation="modified")],
        hunks=(Hunk(file_path="src/a.py", new_start=1, lines=("+added",)),),
    )


@pytest.mark.asyncio
async def test_the_run_names_its_line_and_both_ends_of_the_change() -> None:
    """Composed from what the run already holds — no caller had to be taught.

    The two shas come from the OVERLAY WATERMARK, which `run_review` reads from
    the graph at the moment it is true. That is the only pair review-service can
    honestly name: a caller-supplied base and head would be a claim wearing the
    product's authority, and the watermark is already what the fingerprints are
    signed with.
    """
    judge = _RecordingJudge()
    await _runner(judge).run(
        project_id="pid",
        repo_id="rid",
        branch="feature/x",
        incarnation="inc-1",
        material=_material(),
        overlay=OverlayWatermark(tip_sha="head-sha", base_sha="base-sha"),
    )

    assert len(judge.addresses) == 1
    address = judge.addresses[0]
    assert address.project_id == "pid"
    assert address.repo_id == "rid"
    assert address.base_sha == "base-sha"
    assert address.head_sha == "head-sha"
    assert address.wants_a_checkout


@pytest.mark.asyncio
async def test_a_diff_over_a_named_base_stands_at_that_base() -> None:
    """The pre-commit road (I5) names the commit its diff applies to, and stands there.

    The watermark above is the pair a MEASURED change was taken between; a diff the
    caller measured was taken against its own base, which the caller has already
    shown Council's review clone can see. Standing anywhere else would put the
    reviewer in front of code the hunks were not written against — and on a line with
    no overlay (a default branch, a line never analysed) there would be nowhere to
    stand at all.
    """
    judge = _RecordingJudge()
    await _runner(judge).run(
        project_id="pid",
        repo_id="rid",
        branch="stable",
        incarnation="inc-1",
        material=Material(
            files=_material().files, hunks=_material().hunks, base_sha="caller-base",
        ),
        overlay=OverlayWatermark(tip_sha="", base_sha=""),
    )

    address = judge.addresses[0]
    assert (address.base_sha, address.head_sha) == ("caller-base", "caller-base")
    assert address.ends_resolved


@pytest.mark.asyncio
async def test_the_supplied_diff_road_asks_for_no_tree_at_all() -> None:
    """Source I4 is blind BY CONSTRUCTION, and says so rather than falling into it."""
    judge = _RecordingJudge()
    await _runner(judge).review_supplied(project_id="pid", material=_material())

    assert len(judge.addresses) == 1
    assert judge.addresses[0] == ReviewMaterialAddress()
    assert not judge.addresses[0].wants_a_checkout


class _GroupRecordingJudge(_RecordingJudge):
    """Keeps the groups too — what the host worker will be told to run."""

    def __init__(self) -> None:
        super().__init__()
        self.groups: list[ReviewGroupInput] = []

    async def __call__(
        self,
        groups: Sequence[ReviewGroupInput],
        *,
        address: ReviewMaterialAddress,
        rules_project_id: str = "",
    ) -> Sequence[GroupJudgement]:
        self.groups.extend(groups)
        return await super().__call__(groups, address=address)


@pytest.mark.asyncio
async def test_each_road_signs_with_the_posture_its_reviewer_is_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The identity follows the ADDRESS, the fact the workflow reads to give a tree.

    Until 2026-09-22 every road signed the blind instruction, so the sighted half of
    the prompt moved no fingerprint: a verdict from a reviewer with no tree and one
    from a reviewer with a tree were the same verdict to the reuse check. Read off
    what the runner actually hands `run_review`, because that is where the identity
    stops being an intention and starts signing units.
    """
    from review_service import runner as runner_module
    from review_service.runner import reviewer_for

    signed: list[ReviewerIdentity] = []
    real = runner_module.run_review

    async def _spy(**kwargs: Any) -> Any:  # noqa: ANN401
        signed.append(kwargs["reviewer"])
        return await real(**kwargs)

    monkeypatch.setattr(runner_module, "run_review", _spy)
    judge = _GroupRecordingJudge()

    await _runner(judge).run(
        project_id="pid", repo_id="rid", branch="feature/x", incarnation="inc-1",
        material=_material(),
        overlay=OverlayWatermark(tip_sha="head-sha", base_sha="base-sha"),
    )
    await _runner(judge).review_supplied(project_id="pid", material=_material())

    assert signed == [
        reviewer_for(_REVIEWER.reviewer_class, language=_LANGUAGE, in_tree=True),
        reviewer_for(_REVIEWER.reviewer_class, language=_LANGUAGE, in_tree=False),
    ]


@pytest.mark.asyncio
async def test_every_group_carries_the_model_its_verdicts_are_signed_with() -> None:
    """The host worker runs `claude --model <group.model>`. Until 2026-09-22 it ran its
    own configured model instead, so a run signed "claude-opus-5" was judged by
    "claude-sonnet-5" — measured on the reviewer's own command line.

    The language travels the same way (ADR-165): the worker writes the instruction
    from `group.language`, so a group without it would be judged in English under a
    signature that says Russian."""
    judge = _GroupRecordingJudge()

    await _runner(judge).run(
        project_id="pid", repo_id="rid", branch="feature/x", incarnation="inc-1",
        material=_material(),
        overlay=OverlayWatermark(tip_sha="head-sha", base_sha="base-sha"),
    )
    await _runner(judge).review_supplied(project_id="pid", material=_material())

    assert judge.groups, "no group was dispatched, so nothing here was asserted"
    assert {(g.model, g.language) for g in judge.groups} == {
        (_REVIEWER.reviewer_class, _LANGUAGE),
    }


@pytest.mark.asyncio
async def test_the_judge_puts_the_address_where_the_workflow_reads_it() -> None:
    """The last hop, asserted on the workflow's INPUT object.

    Read off what `execute_workflow` was actually called with, because that is
    the only thing the workflow ever sees. A judge that stored the address on
    itself, or logged it, would satisfy any weaker assertion and still leave
    every run blind.
    """
    captured: dict[str, Any] = {}

    class _Client:
        async def execute_workflow(
            self, _name: str, arg: ReviewGroupsInput, **kwargs: Any,
        ) -> list[Any]:
            captured["input"] = arg
            return []

    judge = TemporalGroupJudge(host="h", namespace="n", task_queue="q")
    judge._client = _Client()  # type: ignore[assignment]  # noqa: SLF001 - the seam under test

    address = ReviewMaterialAddress(
        project_id="pid", repo_id="rid", base_sha="b", head_sha="h",
    )
    groups = [ReviewGroupInput(anchor="src", units=[], rules=[])]
    await judge(groups, address=address, rules_project_id="pid")

    assert captured["input"].address == address
    # And the project whose rules the groups NAME, which the workflow stages first (ADR-169).
    assert captured["input"].rules_project_id == "pid"


@pytest.mark.asyncio
async def test_two_addresses_over_one_diff_are_not_one_dispatch() -> None:
    """The id derives from everything that changes the answer, the tree included.

    Two runs of an identical diff at different bases read DIFFERENT code, so they
    are different questions. Sharing an id would make Temporal refuse the second
    as a duplicate of the first while the first is still running — reported to
    the reader as "this exact review is already running", which it is not.
    """
    ids: list[str] = []

    class _Client:
        async def execute_workflow(
            self, _name: str, _arg: ReviewGroupsInput, **kwargs: Any,
        ) -> list[Any]:
            ids.append(str(kwargs["id"]))
            return []

    judge = TemporalGroupJudge(host="h", namespace="n", task_queue="q")
    judge._client = _Client()  # type: ignore[assignment]  # noqa: SLF001 - the seam under test
    groups = [ReviewGroupInput(anchor="src", units=[], rules=[])]

    for base in ("base-one", "base-two"):
        await judge(groups, address=ReviewMaterialAddress(
            project_id="pid", repo_id="rid", base_sha=base, head_sha="head",
        ), rules_project_id="pid")

    assert ids[0] != ids[1]


@pytest.mark.asyncio
async def test_the_late_hunk_read_stands_in_the_tree_the_run_was_judged_in() -> None:
    """One address, two consumers — and the pair is the assertion.

    The findings come back from a model that judged a checkout at these two ends;
    the hunks that PLACE them are fetched afterwards. Read at a different pair the
    fetch would answer about other content, and every quote would either miss or —
    worse — match a line that exists there and not here. So the reader is bound to
    the same object the judge was, and this asserts the identity rather than each
    field, which a second composition could satisfy while drifting.
    """
    judge, reader = _FindingJudge(), _RecordingReader()
    await _runner(judge, reader).run(
        project_id="pid",
        repo_id="rid",
        branch="feature/x",
        incarnation="inc-1",
        material=Material(files=[DiffFile(path="src/a.py", operation="modified")]),
        overlay=OverlayWatermark(tip_sha="head-sha", base_sha="base-sha"),
    )

    assert reader.addresses, (
        "the run raised a finding and never fetched the hunks to place it"
    )
    assert reader.addresses == judge.addresses


@pytest.mark.asyncio
async def test_a_run_with_no_reader_is_not_a_run_with_an_empty_tree() -> None:
    """No reader configured must not become an address-less read.

    The supplied roads have their hunks in hand and there is nothing to read back;
    an empty `ReviewMaterialAddress` sent to a reader would ask the orchestrator to
    diff a range nobody named, and the refusal would be reported as unplaceable
    findings on a run whose material was never missing.
    """
    judge = _FindingJudge()
    report = await _runner(judge).run(
        project_id="pid",
        repo_id="rid",
        branch="feature/x",
        incarnation="inc-1",
        material=Material(
            files=[DiffFile(path="src/a.py", operation="modified")],
            hunks=(Hunk(file_path="src/a.py", new_start=1, lines=("+added",)),),
        ),
        overlay=OverlayWatermark(tip_sha="head-sha", base_sha="base-sha"),
    )

    assert report.report.hunks_unreadable == ""


@pytest.mark.asyncio
async def test_the_supplied_diff_road_reads_back_no_hunks_either() -> None:
    """I4 is blind on BOTH asks, not only on the judge's.

    A reader bound to `review_supplied`'s empty address would be the one place the
    addressless road still reached for a tree — and it would reach with nothing to
    name it.
    """
    judge, reader = _FindingJudge(), _RecordingReader()
    await _runner(judge, reader).review_supplied(
        project_id="pid", material=_material(),
    )

    assert reader.addresses == []
