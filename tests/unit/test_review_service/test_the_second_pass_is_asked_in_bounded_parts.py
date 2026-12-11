"""The second pass is asked in parts bounded by their own weight, and what one part cannot check
is named rather than lost (ADR-169).

Until ADR-169 the pass was ONE ask: every finding of the run and the whole diff in one Temporal
message — at ten times big-crm's largest run, ~6 000 findings and ~15 MB of diff, far past the
2 MiB wall and past any model's context. The ask stays whole ON PURPOSE where it can (the
`SecondPassInput` docstring: the line that refutes a finding is often in another file), so the
parts are built to keep that:

* every part carries its findings' OWN files first, then as much of the rest of the diff as fits
  `SECOND_PASS_ASK_CAP_BYTES` — on an ordinary run the whole diff fits and the pass is the single
  ask it always was;
* a part carries at most `SECOND_PASS_FINDINGS_PER_ASK` findings, numbered 1.. within it, and its
  refutations come back mapped to the run's own indices;
* at most `REVIEW_CALLS_IN_FLIGHT` parts are in flight;
* a part that fails leaves ITS findings unchecked, and a finding whose own material alone is
  over the cap is unchecked by name; the others stand judged.

The client is faked at the seam; the parts are weighed with Temporal's own converter.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from ai_council_shared.agent_budgets import REVIEW_CALLS_IN_FLIGHT
from ai_council_shared.agent_job_contract import (
    SECOND_PASS_FIELDS,
    SECOND_PASS_REFUTED_KEY,
    SecondPassInput,
)
from ai_council_shared.workflows.second_pass import SecondPassOutcome
from review_service.domain.anchoring import Hunk
from review_service.domain.finding import Place, ReviewFinding
from review_service.second_pass_judge import (
    SECOND_PASS_ASK_CAP_BYTES,
    SECOND_PASS_FINDINGS_PER_ASK,
    TemporalSecondPassJudge,
)
from temporalio.converter import DataConverter


def _hunk(path: str, *, lines: int) -> Hunk:
    return Hunk(
        file_path=path, new_start=1,
        lines=tuple(f"+    step_{path.split('/')[-1][:-3]}_{i}()  # вызов шага" for i in range(lines)),
    )


def _finding(path: str, n: int) -> ReviewFinding:
    return ReviewFinding(
        rule="layering", judgement=f"finding {n}: the handler reaches the repository",
        places=(Place(file_path=path, line=2),),
    )


class _Judge:
    """Answers every part: refutes its FIRST finding, quoting a line of that finding's file."""

    def __init__(self, *, fail: set[int] | None = None) -> None:
        self.asks: list[SecondPassInput] = []
        self.sizes: list[int] = []
        self.in_flight = 0
        self.most_in_flight = 0
        self._fail = fail or set()

    async def execute_workflow(self, _name: str, ask: object, **_: object) -> SecondPassOutcome:
        assert isinstance(ask, SecondPassInput)
        index = len(self.asks)
        self.asks.append(ask)
        payloads = await DataConverter.default.encode([ask])
        self.sizes.append(sum(len(p.data) for p in payloads))
        self.in_flight += 1
        self.most_in_flight = max(self.most_in_flight, self.in_flight)
        try:
            await asyncio.sleep(0)
            if index in self._fail:
                return SecondPassOutcome(reason="the host worker did not answer this part")
            first = ask.findings[0].location.split(":")[0]
            line = next(
                ln[1:] for ln in ask.hunks.splitlines()
                if ln.startswith("+") and f"step_{first.split('/')[-1][:-3]}_" in ln
            )
            return SecondPassOutcome(reply=json.dumps({SECOND_PASS_REFUTED_KEY: [{
                SECOND_PASS_FIELDS["index"]: 1, SECOND_PASS_FIELDS["evidence"]: line.strip(),
            }]}))
        finally:
            self.in_flight -= 1


def _judge(client: _Judge) -> TemporalSecondPassJudge:
    judge = TemporalSecondPassJudge(host="h", namespace="n", task_queue="q")
    judge._client = client  # type: ignore[assignment]  # noqa: SLF001 - the seam
    return judge


@pytest.mark.asyncio
async def test_an_ordinary_run_is_one_ask_with_the_whole_diff() -> None:
    """The behaviour before ADR-169, kept where it fits: the cross-file evidence the single ask
    exists for is still all there."""
    paths = [f"src/m{i}.py" for i in range(5)]
    hunks = [_hunk(p, lines=10) for p in paths]
    findings = tuple(_finding(p, i) for i, p in enumerate(paths))
    client = _Judge()

    verdict = await _judge(client)(findings, hunks)

    assert len(client.asks) == 1
    assert all(f"--- {p} ---" in client.asks[0].hunks for p in paths)
    assert verdict.refuted == frozenset({0})
    assert not verdict.unreadable_reason


@pytest.mark.asyncio
async def test_a_large_run_goes_in_parts_each_under_the_cap_and_numbered_back() -> None:
    paths = [f"src/pkg{i // 20}/m{i}.py" for i in range(400)]
    hunks = [_hunk(p, lines=60) for p in paths]
    findings = tuple(_finding(p, i) for i, p in enumerate(paths))
    client = _Judge()

    verdict = await _judge(client)(findings, hunks)

    assert len(client.asks) > 1, "this run fits one ask; the input does not discriminate"
    assert max(client.sizes) <= SECOND_PASS_ASK_CAP_BYTES
    assert max(len(a.findings) for a in client.asks) <= SECOND_PASS_FINDINGS_PER_ASK
    assert all(
        [f.number for f in ask.findings] == list(range(1, len(ask.findings) + 1))
        for ask in client.asks
    )
    # Every part refuted its own first finding; each maps back to a distinct run index.
    assert len(verdict.refuted) == len(client.asks)
    firsts = {
        int(ask.findings[0].comment.split(":")[0].removeprefix("finding ")) for ask in client.asks
    }
    assert verdict.refuted == frozenset(firsts)
    assert not verdict.unreadable_reason


@pytest.mark.asyncio
async def test_every_part_carries_its_own_findings_files() -> None:
    paths = [f"src/pkg{i // 20}/m{i}.py" for i in range(400)]
    hunks = [_hunk(p, lines=60) for p in paths]
    findings = tuple(_finding(p, i) for i, p in enumerate(paths))
    client = _Judge()

    await _judge(client)(findings, hunks)

    for ask in client.asks:
        for judged in ask.findings:
            own = judged.location.split(":")[0]
            assert f"--- {own} ---" in ask.hunks, f"{own} was asked about without its material"


@pytest.mark.asyncio
async def test_no_more_parts_are_in_flight_than_a_wave() -> None:
    paths = [f"src/pkg{i // 20}/m{i}.py" for i in range(1200)]
    hunks = [_hunk(p, lines=60) for p in paths]
    findings = tuple(_finding(p, i) for i, p in enumerate(paths))
    client = _Judge()

    await _judge(client)(findings, hunks)

    assert len(client.asks) > REVIEW_CALLS_IN_FLIGHT, "too few parts to show a bound"
    assert client.most_in_flight <= REVIEW_CALLS_IN_FLIGHT


@pytest.mark.asyncio
async def test_a_part_that_fails_leaves_its_findings_unchecked_and_the_rest_judged() -> None:
    paths = [f"src/pkg{i // 20}/m{i}.py" for i in range(400)]
    hunks = [_hunk(p, lines=60) for p in paths]
    findings = tuple(_finding(p, i) for i, p in enumerate(paths))
    client = _Judge(fail={1})

    verdict = await _judge(client)(findings, hunks)

    failed = client.asks[1]
    failed_indices = {
        int(j.comment.split(":")[0].removeprefix("finding ")) for j in failed.findings
    }
    assert verdict.unchecked == frozenset(failed_indices)
    assert verdict.refuted, "the parts that answered lost their refutations"
    assert not verdict.refuted & verdict.unchecked
    assert "the host worker did not answer this part" in verdict.unreadable_reason


@pytest.mark.asyncio
async def test_a_finding_whose_own_material_is_over_the_cap_is_unchecked_by_name() -> None:
    heavy = "src/generated/huge.py"
    hunks = [_hunk("src/a.py", lines=10), _hunk(heavy, lines=12000)]
    findings = (_finding("src/a.py", 0), _finding(heavy, 1))
    client = _Judge()

    verdict = await _judge(client)(findings, hunks)

    assert verdict.unchecked == frozenset({1})
    assert heavy in verdict.unreadable_reason
    assert str(SECOND_PASS_ASK_CAP_BYTES) in verdict.unreadable_reason
    assert verdict.refuted == frozenset({0})
    assert all(f"--- {heavy} ---" not in a.hunks for a in client.asks)


@pytest.mark.asyncio
async def test_a_run_whose_every_part_failed_is_the_old_whole_refusal() -> None:
    """Nothing judged at all is not a partial pass: no refutations, one reason, no unchecked set
    — the verdict shape every failure had before, which `apply_second_pass` reads unchanged."""
    paths = [f"src/m{i}.py" for i in range(3)]
    hunks = [_hunk(p, lines=5) for p in paths]
    findings = tuple(_finding(p, i) for i, p in enumerate(paths))

    verdict = await _judge(_Judge(fail={0}))(findings, hunks)

    assert verdict.refuted == frozenset()
    assert verdict.unchecked == frozenset()
    assert "the host worker did not answer this part" in verdict.unreadable_reason

