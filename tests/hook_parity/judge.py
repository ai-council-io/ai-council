"""Two implementations of one hook over a sample of cases: same, different, unstable or unsettled — and
whether the sample is judged at all.

What it does not do: decide that a difference matters. It errs towards DIFFERENT — a header, a
trailing space in JSON text, a file one run left and the other did not are each reported — and names
the dimension, so the reader decides.

Each case runs the reference, then the candidate, in the same sandbox and against the same Council
double. Equal, it is SAME. Unequal, the reference runs a second time: a dimension it changes on
itself moves with something outside the hook (time, a live directory) and is not held against the
candidate. What differs and does not move is DIFFERENT; when everything that differs also moves, the
case is UNSTABLE. A run whose detached child outlived the wait is UNSETTLED: its requests are not
all in.

A sample is JUDGED only when it carries known-answer cases and the reference answers every one of
them right. A sample without one cannot tell "the same" from "both saw nothing" (convention
`a-check-runs-on-an-input-where-the-broken-version-can-answer-wrongly`).
"""
from __future__ import annotations

import hashlib
import shutil
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from tests.hook_invocation_gate import privately_placed
from tests.hook_parity.double import Answer, CouncilDouble
from tests.hook_parity.run import Case, Expectation, Implementation, Observation, Sandbox

Verdict = Literal["same", "different", "unstable", "unsettled"]
DIMENSIONS = ("exit_code", "stdout", "stderr", "requests", "files")


@dataclass(frozen=True)
class Outcome:
    case: Case
    verdict: Verdict
    dimensions: tuple[str, ...]
    reference: Observation
    candidate: Observation


@dataclass(frozen=True)
class Report:
    outcomes: tuple[Outcome, ...]
    control: tuple[str, ...]
    known: int

    @property
    def judged(self) -> bool:
        return self.known > 0 and not self.control

    def count(self) -> Counter[str]:
        return Counter(outcome.verdict for outcome in self.outcomes)


def compare(
    reference: Implementation, candidate: Implementation, cases: Iterable[Case], *, work: Path,
    answers: dict[tuple[str, str], Answer] | None = None, timeout_s: float = 30.0, settle_s: float = 15.0,
) -> Report:
    """Run every case through both implementations; see the module docstring for the verdicts."""
    places = {*privately_placed(reference.hooks_root), *privately_placed(candidate.hooks_root)}
    sample = [_frozen(case, work / "inputs") for case in cases]
    with CouncilDouble(answers) as double:
        sandbox = Sandbox(work, double, places, settle_s)
        outcomes = tuple(_judge(sandbox, reference, candidate, case, timeout_s) for case in sample)
    shutil.rmtree(work / "sandbox", ignore_errors=True)
    control = tuple(
        f"{outcome.case.label}: {miss}"
        for outcome in outcomes if outcome.case.expect is not None
        for miss in unmet(outcome.case.expect, outcome.reference)
    )
    return Report(outcomes, control, sum(1 for case in sample if case.expect is not None))


def _judge(sandbox: Sandbox, reference: Implementation, candidate: Implementation, case: Case,
           timeout_s: float) -> Outcome:
    first = sandbox.run(reference, case, timeout_s)
    other = sandbox.run(candidate, case, timeout_s)
    if not (first.settled and other.settled):
        return Outcome(case, "unsettled", (), first, other)
    moved = differences(first, other)
    if not moved:
        return Outcome(case, "same", (), first, other)
    again = sandbox.run(reference, case, timeout_s)
    drift = differences(first, again) if again.settled else DIMENSIONS
    held = tuple(name for name in moved if name not in drift)
    if held:
        return Outcome(case, "different", held, first, other)
    return Outcome(case, "unstable", moved, first, other)


def differences(one: Observation, other: Observation) -> tuple[str, ...]:
    return tuple(name for name in DIMENSIONS if getattr(one, name) != getattr(other, name))


def unmet(expect: Expectation, seen: Observation) -> list[str]:
    """What the observation gets wrong of a known answer; empty when it gets it right."""
    misses = []
    if seen.exit_code != expect.exit_code:
        misses.append(f"exit code {seen.exit_code}, expected {expect.exit_code}")
    if expect.stdout is not None and seen.stdout != expect.stdout:
        misses.append(f"stdout {_short(seen.stdout)}, expected {_short(expect.stdout)}")
    if expect.requests is not None:
        sent = tuple(sorted((request.method, request.path) for request in seen.requests))
        if sent != tuple(sorted(expect.requests)):
            misses.append(f"requests {sent}, expected {tuple(sorted(expect.requests))}")
    left = {path for path, _ in seen.files}
    misses += [f"{path} left behind" for path in expect.files_absent if path in left]
    misses += [f"{path} missing" for path in expect.files_present if path not in left]
    if not seen.settled:
        misses.append("a detached child outlived the wait")
    return misses


def _short(value: Any, limit: int = 160) -> str:
    text = repr(value)
    return text if len(text) <= limit else f"{text[:limit]}… ({len(text)} characters)"


def _frozen(case: Case, inputs: Path) -> Case:
    """The case with its transcript copied once, so both implementations read the same bytes while
    the session that wrote it may still be appending. The copy is the transcript alone: a file
    beside it (a subagent's own transcript) is not copied."""
    transcript = case.payload.get("transcript_path")
    if not (isinstance(transcript, str) and transcript and Path(transcript).is_file()):
        return case
    copy = inputs / hashlib.sha256(transcript.encode()).hexdigest()[:16] / Path(transcript).name
    if not copy.exists():
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(transcript, copy)
    return replace(case, payload={**case.payload, "transcript_path": str(copy)})


def render(report: Report, reference: str, candidate: str, limit: int = 20) -> str:
    """The report for a person: the verdict counts, whether it is judged and why not, and the first
    ``limit`` cases that are not the same."""
    counts = report.count()
    lines = [f"{reference} against {candidate}: " + ", ".join(f"{counts[v]} {v}" for v in _VERDICTS)]
    if report.judged:
        lines.append(f"judged: the reference answered all {report.known} known-answer cases right")
    else:
        lines.append(_unjudged(report))
    lines += _listed([outcome for outcome in report.outcomes if outcome.verdict != "same"], limit)
    return "\n".join(lines)


_VERDICTS: Sequence[Verdict] = ("same", "different", "unstable", "unsettled")


def _unjudged(report: Report) -> str:
    if report.known == 0:
        return "NOT JUDGED: the sample has no case whose answer is known before the run"
    return "NOT JUDGED: the reference got known answers wrong —\n  " + "\n  ".join(report.control)


def _listed(outcomes: list[Outcome], limit: int) -> list[str]:
    lines = []
    for outcome in outcomes[:limit]:
        event = outcome.case.payload.get("hook_event_name", "?")
        lines.append(f"- {outcome.verdict} {','.join(outcome.dimensions)} [{event}] {outcome.case.label}")
        for name in outcome.dimensions:
            lines.append(f"    {name}: {_short(getattr(outcome.reference, name))}")
            lines.append(f"    {' ' * len(name)}  {_short(getattr(outcome.candidate, name))}")
    if len(outcomes) > limit:
        lines.append(f"… and {len(outcomes) - limit} more")
    return lines
