"""A review at ten times the largest one measured reaches every file through every wall (ADR-169).

Production, 2026-09-25 (``knowledge/note/051d7b47…``): the first review of a real big-crm branch —
270 files, 199 reviewer calls — went to Temporal as ONE start of 12 939 026 bytes and was refused
at the gRPC frontend's 4 MiB wall. Nothing was reviewed, and the run said "could not reach the
model". This drives the same path — the real runner, the real domain, the real judge, faked only
at the Temporal socket — at ten times that run (`tests/scale_profile.py`, ``HEADROOM``), with the
rulebook's real shape:

    files     2 700 (270 x 10), ten to a directory, as a real tree groups them
    rules     1 420 (142 x 10), 52 % of their text Cyrillic — six bytes a character on
              Temporal's wire — and EVERY one reaching EVERY file: the heaviest a call's rule
              list can be
    answers   79 760 bytes each as Temporal carries them (the largest measured, 7 976, x 10),
              their findings in Russian

It asserts what each wall asks: every dispatch accepted — under 2 MiB and 4 MiB as Temporal
encodes it, which the double measures and refuses at with each wall's measured sentence — every
dispatch's RESULT under the 2 MiB result ceiling, every file judged, and exactly one dispatch per
wave of calls.

Seen red, 2026-09-26, with this file run against the tree before ADR-169 (commit 06ef1906 copied
by ``git archive`` into a scratch directory, its ``src`` roots first on ``PYTHONPATH``, the copy
proven to be what imports): ONE start of 4 828 954 bytes for the whole run, refused at the 4 MiB
wall, 0 of 2 700 files checked, and every unit's reason "the review run could not reach the
model: grpc: received message after decompression larger than max 4194304" — production's
sentence of 2026-09-25, reproduced. All six tests red. That is why the ADR-169 names below are
read off their modules at the point of use rather than imported: the same file has to run
against a tree that lacks them.

## What this does NOT establish

* **No Temporal server.** The walls and their sentences are `tests/scale_profile.py`'s, measured on
  production and on the stand; a deployment that moves a limit moves the real wall and not these
  numbers. The double weighs the payload; the frontend weighs the whole request — a few hundred
  bytes more, which the judge's cap, half a megabyte under either wall, makes immaterial.
* **No host worker.** Its half — reading the bodies by name, capping its answer — is held by
  ``tests/unit/test_agent_job_worker/test_a_review_group_reads_its_rules_by_name.py``; the
  staging of the bodies by ``tests/unit/test_orchestrator/test_a_review_dispatch_stages_its_rules_first.py``.
* **Bytes and counts, not time.** How long each dispatch is waited out is
  ``test_a_review_is_dispatched_one_wave_at_a_time.py``; how long the rules take to read at this
  volume, on a real Neo4j, is ``tests/integration/test_rules_for_many_paths_neo4j.py``.
* **The history.** Each dispatch's history is estimated from its input and its result (every
  group's input appears again as its activity's input), not read off a server.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Sequence
from typing import Any

import pytest
from ai_council_shared import agent_budgets, agent_job_contract
from ai_council_shared.agent_job_contract import (
    REVIEW_EXAMINED_FIELDS,
    REVIEW_EXAMINED_KEY,
    REVIEW_FINDING_FIELDS,
    REVIEW_FINDINGS_KEY,
    ReviewGroupInput,
    ReviewVerdict,
)
from ai_council_shared.git_branches.diff_text import ChangedFile
from ai_council_shared.workflows.review_groups import ReviewGroupOutcome, ReviewGroupsInput
from review_service import group_judge
from review_service.domain.anchoring import Hunk
from review_service.domain.grouping import units_per_call
from review_service.domain.persist import StoredResult
from review_service.domain.run import HunkReading
from review_service.domain.unit_identity import (
    DiffFile,
    OverlayWatermark,
    RuleIdentity,
    measured_files,
)
from review_service.graph_writer import StoreOutcome
from review_service.rules_reader import DeliveredRule, RuleSet
from review_service.runner import Material, ReviewRunner
from temporalio.converter import DataConverter
from temporalio.service import RPCError, RPCStatusCode

from tests.scale_profile import (
    BIG_CRM,
    HEADROOM,
    REVIEW_REPLY_BYTES,
    TEMPORAL_BLOB_LIMIT,
    TEMPORAL_BLOB_REFUSAL,
    TEMPORAL_GRPC_LIMIT,
    TEMPORAL_GRPC_REFUSAL,
    TEMPORAL_HISTORY_LIMIT,
    cyrillic_share,
    rule_text,
)

PID = "ad000000-5f57-44b1-ad65-f833eccb8d0f"
_FILES = BIG_CRM.review_files * HEADROOM
_RULES = (BIG_CRM.entity_rules + BIG_CRM.project_rules) * HEADROOM
_RULE_CHARS = BIG_CRM.rule_chars // (BIG_CRM.entity_rules + BIG_CRM.project_rules)
_ANSWER_BYTES = REVIEW_REPLY_BYTES * HEADROOM
_FILES_PER_DIRECTORY = 10
_QUOTE = "return self._repository.save(entity)"


def _paths() -> list[str]:
    return [
        f"modules/area{d // 10:02d}/module{d:03d}/src/service_{f}.py"
        for d in range(_FILES // _FILES_PER_DIRECTORY)
        for f in range(_FILES_PER_DIRECTORY)
    ]


def _rulebook() -> tuple[DeliveredRule, ...]:
    share = cyrillic_share(BIG_CRM)
    rules = []
    for index in range(_RULES):
        text = rule_text(index, chars=_RULE_CHARS, cyrillic=share)
        rules.append(DeliveredRule(
            identity=RuleIdentity(
                fqn=f"{PID}::convention/rule-{index:04d}",
                content_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            ),
            text=text,
        ))
    return tuple(rules)


class _EveryRuleOnEveryFile:
    def __init__(self) -> None:
        self.rules = _rulebook()

    async def rules_for(self, *, paths: Sequence[str], **_: Any) -> dict[str, RuleSet]:  # noqa: ANN401
        return {path: RuleSet(path=path, rules=self.rules) for path in paths}


class _NothingStored:
    async def read_unit_results(self, **_: Any) -> dict[str, StoredResult]:  # noqa: ANN401
        return {}


class _Writer:
    def __init__(self) -> None:
        self.nodes = 0

    async def store(self, *, nodes: Sequence[Any], **_: Any) -> StoreOutcome:  # noqa: ANN401
        self.nodes += len(nodes)
        return StoreOutcome(requested=len(nodes), written=len(nodes))


async def _late_hunks(files: Sequence[DiffFile], *, address: Any) -> HunkReading:  # noqa: ANN401
    """The branch road reads hunks afterwards, for the files a finding named."""
    return HunkReading(hunks=tuple(
        Hunk(file_path=file.path, new_start=10, lines=(f"+        {_QUOTE}",)) for file in files
    ))


def _reply(group: ReviewGroupInput, *, filler: int) -> str:
    """A v10 answer: a verdict per file, and one finding in Russian carrying *filler* sentences."""
    comment = "Сервисный слой обращается к репозиторию напрямую, минуя порт домена. " * filler
    return json.dumps({
        REVIEW_FINDINGS_KEY: [{
            REVIEW_FINDING_FIELDS["title"]: "Обход порта домена",
            REVIEW_FINDING_FIELDS["file_path"]: group.units[0].path,
            REVIEW_FINDING_FIELDS["fragment"]: _QUOTE,
            REVIEW_FINDING_FIELDS["comment"]: comment,
            REVIEW_FINDING_FIELDS["category"]: "layering",
            REVIEW_FINDING_FIELDS["severity"]: "medium",
        }],
        REVIEW_EXAMINED_KEY: [
            {
                REVIEW_EXAMINED_FIELDS["file_path"]: unit.path,
                REVIEW_EXAMINED_FIELDS["verdict"]: ReviewVerdict.REVIEWED,
                REVIEW_EXAMINED_FIELDS["reason"]: "",
            }
            for unit in group.units
        ],
    })


def _answer(group: ReviewGroupInput, *, target: int) -> str:
    """The group's answer in the host worker's envelope, grown to *target* bytes on the wire.

    Grown by measuring rather than by arithmetic: a Cyrillic character in a reply is escaped once
    by the reply's JSON, again by the envelope's and again by Temporal's, and a formula for that
    would be a second implementation of the encoding (`review_answer_wire_bytes` is the first).
    The size found for one shape of group is reused for every group of that shape.
    """
    wrap = agent_job_contract.wrap_review_answer
    weigh = agent_job_contract.review_answer_wire_bytes
    read = len(group.rules) + len(group.rule_refs)
    shape = (len(group.units), read, target)
    if shape not in _FILLER:
        low, high = 1, 4096
        while low < high:
            middle = (low + high + 1) // 2
            wrapped = wrap(_reply(group, filler=middle), ["claude-opus-5-5"], rules_read=read)
            if weigh(wrapped) <= target:
                low = middle
            else:
                high = middle - 1
        _FILLER[shape] = low
    return wrap(_reply(group, filler=_FILLER[shape]), ["claude-opus-5-5"], rules_read=read)


_FILLER: dict[tuple[int, int, int], int] = {}


class _TemporalAtTheMeasuredWalls:
    """A Temporal client that refuses a start at each wall with that wall's measured sentence,
    answers every group like the host worker would, and refuses a RESULT over the result ceiling
    the way the server terminates such a workflow."""

    def __init__(self) -> None:
        self.starts: list[int] = []
        self.refused: list[int] = []
        self.results: list[int] = []
        self.groups = 0
        self.answer_bytes: list[int] = []

    async def execute_workflow(self, name: str, arg: object, **_: object) -> list[ReviewGroupOutcome]:
        assert isinstance(arg, ReviewGroupsInput)
        size = await _encoded(arg)
        if size > TEMPORAL_GRPC_LIMIT:
            self.refused.append(size)
            raise RPCError(TEMPORAL_GRPC_REFUSAL, RPCStatusCode.RESOURCE_EXHAUSTED, b"")
        if size > TEMPORAL_BLOB_LIMIT:
            self.refused.append(size)
            raise RPCError(TEMPORAL_BLOB_REFUSAL, RPCStatusCode.INVALID_ARGUMENT, b"")
        self.starts.append(size)
        self.groups += len(arg.groups)
        outcomes = []
        for group in arg.groups:
            reply = _answer(group, target=_ANSWER_BYTES)
            self.answer_bytes.append(agent_job_contract.review_answer_wire_bytes(reply))
            outcomes.append(ReviewGroupOutcome(anchor=group.anchor, reply=reply))
        result = await _encoded(outcomes)
        self.results.append(result)
        if result > TEMPORAL_BLOB_LIMIT:
            msg = (
                "BadScheduleActivityAttributes: CompleteWorkflowExecutionCommandAttributes."
                "Result exceeds size limit."
            )
            raise RuntimeError(msg)
        return outcomes


async def _encoded(value: object) -> int:
    payloads = await DataConverter.default.encode([value])
    return sum(len(payload.data) for payload in payloads)


@pytest.fixture(scope="module")
def measured() -> dict[str, Any]:
    """One run of the whole path at ten times big-crm — every assertion below reads it."""
    import asyncio

    server = _TemporalAtTheMeasuredWalls()
    judge = group_judge.TemporalGroupJudge(
        host="temporal:7233", namespace="ai-council", task_queue="ai-council-orchestrator",
    )
    judge._client = server  # type: ignore[assignment]  # noqa: SLF001 - the seam
    writer = _Writer()
    runner = ReviewRunner(
        rules=_EveryRuleOnEveryFile(),  # type: ignore[arg-type]
        results=_NothingStored(),  # type: ignore[arg-type]
        writer=writer,  # type: ignore[arg-type]
        judge=judge,
        model="claude-opus-5-5",
        language="ru",
        hunks=_late_hunks,
    )
    changed = [
        ChangedFile(operation="modified", path=path, blob_sha=f"{i:040x}", mode="100644")
        for i, path in enumerate(_paths())
    ]
    outcome = asyncio.run(runner.run(
        project_id=PID, repo_id="rid", branch="PROJ-10387", incarnation="1",
        material=Material(files=measured_files(changed)),
        overlay=OverlayWatermark(tip_sha="796ec23f9", base_sha="2c670ecc"),
    ))
    return {"server": server, "report": outcome.report, "writer": writer}


def test_no_start_reaches_either_wall(measured: dict[str, Any]) -> None:
    server = measured["server"]
    assert server.refused == [], (
        f"Temporal refused {len(server.refused)} start(s) of {max(server.refused)} bytes — "
        f"the run went out in messages its sender did not bound"
    )
    cap = group_judge.REVIEW_DISPATCH_CAP_BYTES
    assert max(server.starts) <= cap < TEMPORAL_BLOB_LIMIT


def test_every_file_is_judged(measured: dict[str, Any]) -> None:
    coverage = measured["report"].coverage
    assert (coverage.checked, coverage.failed) == (_FILES, 0), sorted(coverage.reasons)[:3]


def test_one_dispatch_per_wave(measured: dict[str, Any]) -> None:
    """Calls are what the sighted posture makes of ten files a directory; dispatches are waves."""
    server = measured["server"]
    per_directory = math.ceil(_FILES_PER_DIRECTORY / units_per_call(in_tree=True))
    assert server.groups == (_FILES // _FILES_PER_DIRECTORY) * per_directory
    assert len(server.starts) == math.ceil(server.groups / agent_budgets.REVIEW_CALLS_IN_FLIGHT)


def test_every_answer_comes_back_under_the_result_ceiling(measured: dict[str, Any]) -> None:
    server = measured["server"]
    assert min(server.answer_bytes) > _ANSWER_BYTES * 0.95, (
        "the answers are smaller than ten times the largest measured; this proves less than it says"
    )
    assert max(server.answer_bytes) <= agent_job_contract.REVIEW_REPLY_CAP_BYTES
    assert max(server.results) <= TEMPORAL_BLOB_LIMIT


def test_no_dispatch_history_approaches_its_ceiling(measured: dict[str, Any]) -> None:
    server = measured["server"]
    heaviest = max(
        2 * start + result for start, result in zip(server.starts, server.results, strict=True)
    )
    assert heaviest * 10 < TEMPORAL_HISTORY_LIMIT


def test_the_rule_bodies_ride_no_message(measured: dict[str, Any]) -> None:
    """The weight that sank production: 1 420 bodies of ~3.5 KB each on the wire would be ~5 MB
    in ANY message that carried them once. The heaviest dispatch is far below one rulebook."""
    rulebook_bytes = sum(
        len(json.dumps(rule.text).encode("utf-8")) for rule in _rulebook()
    )
    assert rulebook_bytes > TEMPORAL_GRPC_LIMIT, "the rulebook no longer outweighs the wall"
    assert max(measured["server"].starts) < rulebook_bytes // 3
