"""The second pass at ten times the largest review measured: every part under the walls, every
finding judged or named (ADR-169).

The pass re-checks a run's findings against the change. Until ADR-169 it was ONE ask carrying every
finding and the whole diff. At ten times big-crm's largest run — 199 calls of up to
`MAX_FINDINGS` findings each, x 10 = 5 970 findings over 2 700 files, and 10 106 280 bytes of diff
(1 010 628 x 10, a quarter non-ASCII) — that one ask is ~15 MB against a 2 MiB start wall and a
4 MiB frontend. This drives the real judge against a double of `SecondPassWorkflow` that refuses a
start at either wall with the measured sentence and otherwise answers like a judge.

Seen red against the tree before ADR-169: the one ask was refused at the 4 MiB wall and the whole
pass came back unreadable. The ADR-169 names below are read off their module at the point of use
so that the same file runs against a tree that lacks them.

**What this does NOT establish.** Whether the judge is right, or how long 200 model calls take:
the parts run `REVIEW_CALLS_IN_FLIGHT` at a time, and the double answers at once.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from ai_council_shared.agent_budgets import REVIEW_CALLS_IN_FLIGHT
from ai_council_shared.agent_job_contract import (
    SECOND_PASS_FIELDS,
    SECOND_PASS_REFUTED_KEY,
    SecondPassInput,
)
from ai_council_shared.workflows.second_pass import SecondPassOutcome
from review_service import second_pass_judge
from review_service.domain.anchoring import Hunk
from review_service.domain.finding import Place, ReviewFinding
from review_service.domain.reply import MAX_FINDINGS
from temporalio.converter import DataConverter
from temporalio.service import RPCError, RPCStatusCode

from tests.scale_profile import (
    BIG_CRM,
    HEADROOM,
    TEMPORAL_BLOB_LIMIT,
    TEMPORAL_BLOB_REFUSAL,
    TEMPORAL_GRPC_LIMIT,
    TEMPORAL_GRPC_REFUSAL,
    diff_lines,
)

_FILES = BIG_CRM.review_files * HEADROOM
_FINDINGS = BIG_CRM.review_calls * MAX_FINDINGS * HEADROOM
_DIFF_BYTES = BIG_CRM.review_diff_bytes * HEADROOM
_LARGEST = BIG_CRM.largest_file_diff_bytes * HEADROOM
_NONASCII = BIG_CRM.review_diff_nonascii_bytes / BIG_CRM.review_diff_bytes


def _world() -> tuple[tuple[ReviewFinding, ...], list[Hunk]]:
    paths = [f"modules/m{i // 10:03d}/src/file_{i}.py" for i in range(_FILES)]
    each = (_DIFF_BYTES - _LARGEST) // (_FILES - 1)
    hunks = [
        Hunk(
            file_path=path, new_start=1,
            lines=diff_lines(_LARGEST if i == 0 else each, nonascii=_NONASCII, seed=i),
        )
        for i, path in enumerate(paths)
    ]
    findings = tuple(
        ReviewFinding(
            rule="layering",
            judgement=f"finding {n}: сервисный слой обращается к репозиторию напрямую",
            reasoning="the handler builds the query itself instead of asking the port",
            places=(Place(file_path=paths[n % _FILES], line=2),),
        )
        for n in range(_FINDINGS)
    )
    return findings, hunks


class _JudgeAtTheWalls:
    def __init__(self) -> None:
        self.starts: list[int] = []
        self.refused: list[int] = []
        self.asks: list[SecondPassInput] = []
        self.in_flight = 0
        self.most_in_flight = 0

    async def execute_workflow(self, _name: str, ask: object, **_: object) -> SecondPassOutcome:
        assert isinstance(ask, SecondPassInput)
        payloads = await DataConverter.default.encode([ask])
        size = sum(len(p.data) for p in payloads)
        if size > TEMPORAL_GRPC_LIMIT:
            self.refused.append(size)
            raise RPCError(TEMPORAL_GRPC_REFUSAL, RPCStatusCode.RESOURCE_EXHAUSTED, b"")
        if size > TEMPORAL_BLOB_LIMIT:
            self.refused.append(size)
            raise RPCError(TEMPORAL_BLOB_REFUSAL, RPCStatusCode.INVALID_ARGUMENT, b"")
        self.starts.append(size)
        self.asks.append(ask)
        self.in_flight += 1
        self.most_in_flight = max(self.most_in_flight, self.in_flight)
        try:
            await asyncio.sleep(0)
            line = next(ln[1:].strip() for ln in ask.hunks.splitlines() if ln.startswith("+"))
            return SecondPassOutcome(reply=json.dumps({SECOND_PASS_REFUTED_KEY: [{
                SECOND_PASS_FIELDS["index"]: 1, SECOND_PASS_FIELDS["evidence"]: line,
            }]}))
        finally:
            self.in_flight -= 1


@pytest.fixture(scope="module")
def measured() -> dict[str, Any]:
    findings, hunks = _world()
    server = _JudgeAtTheWalls()
    judge = second_pass_judge.TemporalSecondPassJudge(host="h", namespace="n", task_queue="q")
    judge._client = server  # type: ignore[assignment]  # noqa: SLF001 - the seam
    verdict = asyncio.run(judge(findings, hunks))
    return {"findings": findings, "server": server, "verdict": verdict}


def test_no_part_reaches_a_wall(measured: dict[str, Any]) -> None:
    server = measured["server"]
    assert server.refused == [], (
        f"Temporal refused {len(server.refused)} ask(s) of up to {max(server.refused)} bytes"
    )
    assert max(server.starts) <= second_pass_judge.SECOND_PASS_ASK_CAP_BYTES


def test_every_finding_is_judged_or_named(measured: dict[str, Any]) -> None:
    server = measured["server"]
    verdict = measured["verdict"]
    asked = sum(len(ask.findings) for ask in server.asks)
    assert asked + len(verdict.unchecked) == _FINDINGS
    # What stands unchecked is exactly the findings on the file too heavy for any ask.
    heavy = measured["findings"][0].places[0].file_path
    on_heavy = {n for n, f in enumerate(measured["findings"]) if f.places[0].file_path == heavy}
    assert verdict.unchecked == frozenset(on_heavy)
    assert heavy in verdict.unreadable_reason


def test_the_parts_refute_by_the_runs_own_numbers(measured: dict[str, Any]) -> None:
    """Every part refuted its first finding; each lands on a distinct finding of the run."""
    server = measured["server"]
    verdict = measured["verdict"]
    assert len(verdict.refuted) == len(server.asks)
    assert not verdict.refuted & verdict.unchecked


def test_no_more_than_a_wave_is_in_flight(measured: dict[str, Any]) -> None:
    assert measured["server"].most_in_flight <= REVIEW_CALLS_IN_FLIGHT
