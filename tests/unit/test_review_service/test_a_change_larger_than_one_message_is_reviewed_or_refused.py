"""A change too big for one Temporal message is reviewed wave by wave; a file too big for one call
is refused by name, alone (ADR-169).

Tracker 5.M.4 asked the question and ADR-169 changed the answer. Until 2026-09-25 a whole run was
ONE workflow start, so a change was reviewed or refused as a whole by the size of that one
message: a road whose hunks travel hit the 2 MiB wall at ~48 files of 43 KB, and the road whose
hunks stay behind at ~8 900 files. Production then showed a third wall none of this measured — the
frontend's 4 MiB gRPC limit, hit by rule bodies rather than hunks. Now the sender bounds every
message by construction:

* a call weighs at most `REVIEW_CALL_CAP_BYTES` on the wire. The domain cuts a heavier call by its
  units (`domain.run._fit_the_wire`), and a unit that alone weighs more is refused BY NAME — its
  own path, its own weight, the cap — without costing any other file;
* a dispatch is one wave of `REVIEW_CALLS_IN_FLIGHT` calls, so it weighs at most
  `REVIEW_DISPATCH_CAP_BYTES`, under both walls, whatever the size of the change.

So the property under test is no longer "one road refuses, the other judges". It is: **the size of
the change never decides whether it is reviewed; only the size of ONE FILE's diff can, and only
for that file, and only on a road that carries diffs.** Every assertion runs on material that is
over one message as a whole — on a three-line diff every version passes and proves nothing.

## What this gate does NOT establish. Read this before any number below

**The bytes are `DataConverter.default`'s, which is the wire only because nobody passes a
converter.** `TemporalGroupJudge._get_client` builds its client with no ``data_converter``, so the
default IS the encoding, and production's own `_weigh` measures the same way. A payload codec added
later (compression, encryption) moves the real walls and moves neither this arithmetic nor the
weights production prints: they would be wrong together. Held, as far as enumeration can hold it,
by ``tests/unit/test_shared/test_the_encoding_the_byte_gate_measures_is_the_one_on_the_wire.py``.

**There is no Temporal server here.** The double refuses at the two walls `tests/scale_profile.py`
records, with the two sentences measured on production and on the stand. A deployment that moves
either limit moves the real wall and not these numbers. And the double weighs the PAYLOAD, while the
gRPC frontend weighs the whole request (the payload plus the workflow id, type, queue and headers) —
lenient by a few hundred bytes, which the judge's own cap, half a megabyte under either wall, makes
immaterial.

**The file-count axis lives next door.** At ten times the largest run measured, with the rulebook's
real shape, in ``test_a_review_dispatch_at_ten_times_big_crm_fits_every_wall.py``. This file owns the
HUNKS axis: what one change's diff weighs.

## The instrument, and why it is not "the test decided"

The double is a Temporal client that refuses on the ENCODED SIZE of what it was handed and on
nothing else. It is never told which arm is calling, and the same class answers both. Its refusing
direction is exercised on its own below (`test_the_double_refuses_at_either_wall`), so an acceptance
here is a measurement rather than a double that cannot say no.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from typing import TypedDict

import pytest
from ai_council_shared.agent_budgets import REVIEW_CALLS_IN_FLIGHT
from ai_council_shared.agent_job_contract import (
    REVIEW_CALL_CAP_BYTES,
    REVIEW_FINDING_FIELDS,
    REVIEW_FINDINGS_KEY,
    ReviewGroupInput,
    ReviewUnitInput,
    review_call_wire_bytes,
    wrap_review_answer,
)
from ai_council_shared.git_branches.diff_text import ChangedFile
from ai_council_shared.workflows.review_groups import (
    ReviewGroupOutcome,
    ReviewGroupsInput,
    ReviewMaterialAddress,
)
from review_service.domain.anchoring import Hunk
from review_service.domain.grouping import MAX_UNITS_PER_CALL
from review_service.domain.run import (
    GroupJudgement,
    HunkReading,
    RunReport,
    run_review,
)
from review_service.domain.unit_identity import (
    DiffFile,
    OverlayWatermark,
    ReviewerIdentity,
    RuleIdentity,
    measured_files,
    supplied_files,
)
from review_service.group_judge import REVIEW_DISPATCH_CAP_BYTES, TemporalGroupJudge
from review_service.rules_reader import DeliveredRule, RuleSet
from temporalio.converter import DataConverter
from temporalio.service import RPCError, RPCStatusCode

from tests.scale_profile import (
    TEMPORAL_BLOB_LIMIT,
    TEMPORAL_BLOB_REFUSAL,
    TEMPORAL_GRPC_LIMIT,
    TEMPORAL_GRPC_REFUSAL,
)


class _LineArgs(TypedDict):
    """The line both arms run on, TYPED — the neighbouring file's lesson.

    A plain ``dict[str, str]`` unpacked with ``**`` type-checks against any signature whose
    remaining keyword parameters are strings, and silently stops doing so the moment one is not:
    `run_review` grew a callable once already and six call sites went quietly wrong.
    """

    project_id: str
    repo_id: str
    branch: str
    incarnation: str


_LINE: _LineArgs = {
    "project_id": "pid", "repo_id": "repo", "branch": "feat/big", "incarnation": "1",
}
_REVIEWER = ReviewerIdentity(reviewer_class="review", prompt_text="judge the diff")
_OVERLAY = OverlayWatermark(tip_sha="tip1", base_sha="base1")
#: The SIGHTED address: the shipped arm is the branch road, which cannot exist without one, and
#: the address is part of what every dispatch weighs.
_ADDRESS = ReviewMaterialAddress(
    project_id="pid", repo_id="repo", base_sha="base1", head_sha="tip1",
)

_QUOTE = "self._rows.append(row)  # generated, do not edit by hand"
_LINE_TEXT = f"+    {_QUOTE}"


def _paths(count: int) -> list[str]:
    """One file per directory, so every file is its own group — and its own call.

    The pessimistic shape for the file-count axis (a group frame per file), and the one that
    makes the number of dispatches exactly ``ceil(files / REVIEW_CALLS_IN_FLIGHT)``.
    """
    return [f"src/pkg{i}/generated_{i}.py" for i in range(count)]


def _hunk(path: str, *, lines: int) -> Hunk:
    return Hunk(file_path=path, new_start=1, lines=tuple([_LINE_TEXT] * lines))


def _changed(paths: Sequence[str]) -> list[ChangedFile]:
    """What git said, which is all the branch road has before it judges."""
    return [
        ChangedFile(
            operation="modified", path=path, blob_sha=f"sha{i:040d}", mode="100644",
        )
        for i, path in enumerate(paths)
    ]


def _rules(paths: Sequence[str]) -> dict[str, RuleSet]:
    rule = DeliveredRule(
        identity=RuleIdentity(fqn="convention/thin-gateway", content_hash="h1"),
        text="a gateway is a thin proxy" * 4,
    )
    return {path: RuleSet(path=path, rules=(rule,)) for path in paths}


def _reply_for(group: ReviewGroupInput, *, raises: bool) -> str:
    """One finding on the group's first unit, or a clean bill."""
    if not raises or not group.units:
        return json.dumps({REVIEW_FINDINGS_KEY: []})
    return json.dumps({REVIEW_FINDINGS_KEY: [{
        REVIEW_FINDING_FIELDS["file_path"]: group.units[0].path,
        REVIEW_FINDING_FIELDS["fragment"]: _QUOTE,
        REVIEW_FINDING_FIELDS["comment"]: "a generated file is edited by hand",
        REVIEW_FINDING_FIELDS["category"]: "layering",
        REVIEW_FINDING_FIELDS["severity"]: "high",
    }]})


class _TemporalWithBothWalls:
    """A Temporal client that judges a start by its SIZE and nothing else.

    It encodes what it was handed with the converter that would encode it for real and refuses
    the way each wall refuses — the gRPC frontend over 4 MiB, ``limit.blobSize.error`` over 2 MiB,
    each with its own status and sentence — or answers the way the workflow answers: one outcome
    per group in the host worker's v10 envelope, saying it read every rule the group named. A
    double that skipped that count would fail every group as "read 0 of 1 rules", for a reason
    that has nothing to do with size.

    Only the FIRST group of the RUN raises a finding, however many dispatches the run takes. That
    is what makes the late read observable on the shipped arm: `run_review` fetches hunks for the
    groups that said something, so a reader that never ran and one that ran and found nothing
    would otherwise print the same report.
    """

    def __init__(self) -> None:
        self.refused: list[int] = []
        self.accepted: list[int] = []
        self.sent: list[ReviewGroupInput] = []

    async def execute_workflow(
        self, name: str, arg: object, **kwargs: object,
    ) -> list[ReviewGroupOutcome]:
        assert isinstance(arg, ReviewGroupsInput)
        payloads = await DataConverter.default.encode([arg])
        size = sum(len(payload.data) for payload in payloads)
        if size > TEMPORAL_GRPC_LIMIT:
            self.refused.append(size)
            raise RPCError(TEMPORAL_GRPC_REFUSAL, RPCStatusCode.RESOURCE_EXHAUSTED, b"")
        if size > TEMPORAL_BLOB_LIMIT:
            self.refused.append(size)
            raise RPCError(TEMPORAL_BLOB_REFUSAL, RPCStatusCode.INVALID_ARGUMENT, b"")
        first_of_the_run = not self.sent
        self.accepted.append(size)
        self.sent.extend(arg.groups)
        return [
            ReviewGroupOutcome(
                anchor=group.anchor,
                # In the worker's v10 envelope, built by the function the worker calls.
                reply=wrap_review_answer(
                    _reply_for(group, raises=first_of_the_run and index == 0), [],
                    rules_read=len(group.rules) + len(group.rule_refs),
                ),
            )
            for index, group in enumerate(arg.groups)
        ]


def _addressed(server: _TemporalWithBothWalls):  # noqa: ANN202 - a closure, as in the runner
    """The REAL judge, faked only at the socket, bound to the line as `ReviewRunner._addressed`
    binds it. Everything that decides what crosses — the cut into dispatches, their weight, the
    classification of a refusal — is production code here."""
    judge = TemporalGroupJudge(
        host="temporal:7233", namespace="ai-council",
        task_queue="ai-council-orchestrator",
    )
    judge._client = server  # type: ignore[assignment]  # noqa: SLF001 - the seam

    async def call(groups: Sequence[ReviewGroupInput]) -> Sequence[GroupJudgement]:
        return await judge(groups, address=_ADDRESS, rules_project_id="pid")

    return call


async def _hunks_travel(
    lines_per_file: Sequence[int], *, server: _TemporalWithBothWalls,
    paths: Sequence[str] | None = None, units_per_call: int = MAX_UNITS_PER_CALL,
) -> RunReport:
    """The road whose diff TRAVELS — sources I4 and I5, whose diff may exist only on the
    caller's machine, so the reviewer cannot read it anywhere else. `_request` fills every
    `ReviewUnitInput.hunks` from ``hunks``."""
    paths = list(paths) if paths is not None else _paths(len(lines_per_file))
    hunks = [_hunk(path, lines=lines) for path, lines in zip(paths, lines_per_file, strict=True)]
    files = [DiffFile(operation="modified", path=path) for path in paths]
    return await run_review(
        **_LINE, files=supplied_files(files, hunks), hunks=hunks,
        rules=_rules(paths), reviewer=_REVIEWER, overlay=_OVERLAY, stored={},
        judge=_addressed(server), allow_reuse=True,
        units_per_call=units_per_call,
        tree=_OVERLAY, whole_change=False,
    )


async def _hunks_stay(
    count: int, *, lines: int, server: _TemporalWithBothWalls,
) -> RunReport:
    """The branch road: `measured_files` carries git's blob sha and no material, so every
    `ReviewUnitInput.hunks` crosses as "". The diff is read afterwards, only for what raised
    something."""
    paths = _paths(count)

    async def read(files: Sequence[DiffFile]) -> HunkReading:
        return HunkReading(
            hunks=tuple(_hunk(file.path, lines=lines) for file in files),
        )

    return await run_review(
        **_LINE, files=measured_files(_changed(paths)), hunks=(),
        rules=_rules(paths), reviewer=_REVIEWER, overlay=_OVERLAY, stored={},
        judge=_addressed(server), allow_reuse=True, read_hunks=read,
        units_per_call=MAX_UNITS_PER_CALL,
        tree=_OVERLAY, whole_change=False,
    )


# --- the discriminating input: 48 files of 43 399 B, over one message as a whole ------


@pytest.mark.asyncio
async def test_a_change_over_one_message_is_judged_wave_by_wave_when_its_hunks_travel() -> None:
    """The road that used to be REFUSED on this input — every unit FAILED, the 2 MiB wall named
    — is judged now, because no message carries the change: each carries one wave of it.

    Before ADR-169 this input was one start of 2 127 931 B, refused at the 2 MiB wall with
    ``checked == 0`` — measured 2026-09-09 and carried in this file's table until ADR-169. What
    makes it red now is a mutation, not the old tree: see the ADR's record of mutations.
    """
    server = _TemporalWithBothWalls()

    report = await _hunks_travel([700] * 48, server=server)

    assert sum(server.accepted) > TEMPORAL_BLOB_LIMIT, (
        "the change fits one message; this input no longer discriminates"
    )
    assert server.refused == []
    assert len(server.accepted) == math.ceil(48 / REVIEW_CALLS_IN_FLIGHT)
    assert max(server.accepted) <= REVIEW_DISPATCH_CAP_BYTES
    assert report.coverage.failed == 0
    assert report.coverage.checked == 48
    assert len(report.findings) == 1
    assert report.placement is not None
    assert report.placement.placed == 1


@pytest.mark.asyncio
async def test_the_same_change_is_judged_when_its_hunks_stay_behind() -> None:
    """The shipped road on the SAME material: an ordinary run, the finding placed.

    The placement is the half that matters. A road that merely got its messages through and then
    had nothing to quote would report clean coverage over a diff nobody read — the defect 5.M.2.g
    fixed — and would satisfy every other assertion here.
    """
    server = _TemporalWithBothWalls()

    report = await _hunks_stay(48, lines=700, server=server)

    assert server.refused == []
    assert max(server.accepted) * 100 < TEMPORAL_BLOB_LIMIT, (
        "a dispatch of the road that sends no hunks grew toward the wall, so hunks are crossing"
    )
    assert report.coverage.failed == 0
    assert report.coverage.checked == 48
    assert len(report.findings) == 1
    assert report.placement is not None
    assert report.placement.placed == 1, (
        "the finding was not placed, so the late read never delivered the line the model quoted"
    )
    assert report.findings[0].places[0].file_path == "src/pkg0/generated_0.py"


# --- what one FILE's diff can decide ---------------------------------------------


@pytest.mark.asyncio
async def test_a_file_too_heavy_for_one_call_costs_only_itself() -> None:
    """Four ordinary files and one whose diff alone is over the per-call cap.

    The heavy file is refused BY NAME — its path, its weight, the cap, and where it can be
    reviewed instead — and is carried by no dispatch; the four beside it are judged. Before
    ADR-169 the whole change went in one message, so a single heavy file could take every
    other file down with it at the wall.
    """
    server = _TemporalWithBothWalls()
    heavy = "src/pkg4/generated_4.py"

    report = await _hunks_travel([700, 700, 700, 700, 7000], server=server)

    assert report.coverage.checked == 4
    assert report.coverage.failed == 1
    [reason] = report.coverage.reasons
    assert heavy in reason
    assert str(REVIEW_CALL_CAP_BYTES) in reason
    assert "Next step" in reason
    assert heavy not in {unit.path for group in server.sent for unit in group.units}


@pytest.mark.asyncio
async def test_ten_times_the_diff_per_file_is_refused_only_on_the_road_that_carries_it() -> None:
    """Five files, ten times the diff per file: every file is over the per-call cap by itself.

    Where the diff travels, each file is refused by name and NOTHING is sent — there is nothing
    left to send. Where it stays behind, the identical change is judged: the reviewer reads it in
    its tree, so its weight is not the message's.
    """
    travelling = _TemporalWithBothWalls()
    staying = _TemporalWithBothWalls()

    refused = await _hunks_travel([7000] * 5, server=travelling)
    judged = await _hunks_stay(5, lines=7000, server=staying)

    assert (travelling.accepted, travelling.refused) == ([], []), (
        "a call over the per-call cap reached Temporal"
    )
    assert refused.coverage.checked == 0
    assert refused.coverage.failed == 5
    assert all(str(REVIEW_CALL_CAP_BYTES) in r for r in refused.coverage.reasons)
    assert staying.refused == []
    assert judged.coverage.checked == 5


@pytest.mark.asyncio
async def test_a_call_over_the_cap_is_cut_by_its_units_and_keeps_its_group() -> None:
    """Twenty files of one directory on the blind road: one group, one call of twenty units by
    the posture, ~400 KB with its diffs. The domain cuts it by its units until every part is
    under the cap — each part keeping the group's anchor, because a fingerprint is signed by the
    group and a transport cut must not move it — and every file is judged."""
    server = _TemporalWithBothWalls()
    paths = [f"src/one/generated_{i}.py" for i in range(20)]

    report = await _hunks_travel([300] * 20, server=server, paths=paths)

    assert len(server.sent) > 1, "the call was not cut; this input is under the cap"
    assert {group.anchor for group in server.sent} == {server.sent[0].anchor}
    assert all(review_call_wire_bytes(group) <= REVIEW_CALL_CAP_BYTES for group in server.sent)
    assert sorted(unit.path for group in server.sent for unit in group.units) == sorted(paths)
    assert report.coverage.checked == 20
    assert report.coverage.failed == 0


# --- the instrument's other direction ---------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("megabytes", "status", "sentence"),
    [
        (3, RPCStatusCode.INVALID_ARGUMENT, TEMPORAL_BLOB_REFUSAL),
        (5, RPCStatusCode.RESOURCE_EXHAUSTED, TEMPORAL_GRPC_REFUSAL),
    ],
)
async def test_the_double_refuses_at_either_wall(
    megabytes: int, status: RPCStatusCode, sentence: str,
) -> None:
    """Without this the double is only ever seen accepting, and "every dispatch was accepted"
    would be indistinguishable from "this double cannot refuse". It can, at both walls, with
    each wall's own status and sentence — and a probe between the two sees only one of them,
    which is how the 4 MiB wall reached production unmeasured."""
    server = _TemporalWithBothWalls()
    hunks = "+" + "x" * (megabytes * 1024 * 1024)
    oversized = ReviewGroupsInput(groups=[ReviewGroupInput(
        anchor="big", units=[ReviewUnitInput(path="big.py", operation="modified", hunks=hunks)],
    )])

    with pytest.raises(RPCError) as refused:
        await server.execute_workflow("ReviewGroupsWorkflow", oversized)

    assert refused.value.status == status
    assert sentence in str(refused.value)
