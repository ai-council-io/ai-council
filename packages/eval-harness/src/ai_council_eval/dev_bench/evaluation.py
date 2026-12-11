"""The series' hidden tests — layer 1 of the measurement's quality — run after the whole series.

While a series runs, no hidden test file and no class compiled from one is in the VM: the agent of task 2 would
find task 1's tests in `target/`. So the evaluation runs once the series is over, on a VM restored to the
reference snapshot (no agent state, the base's local Maven repository), with the series' last bundle fetched
into the tree. Task by task, at its accepted commit, the kit's `evaluate.sh` (in the VM, as `dev`):

- builds offline every module the task changed since the base, and every module an earlier task in this
  evaluation installed — a module installed for task 1 and untouched by task 2 would otherwise carry task 1's
  jar into task 2's distribution — plus `quarkus/server` and `quarkus/dist`, which the test framework starts;
- puts the task's hidden tests in place, runs them, then the task's regression tests, and takes the hidden
  files out again.

- last, puts every test file the task added or changed onto the code its agent STARTED from — the base for the
  first task, the previous task's accepted commit for a later one, as `run.json`'s `previous` records it — with
  each module the task changed installed back at that commit, and runs the task's test classes: `own`. Here red
  is the good outcome — a test that passes without the change does not test it (layer 1 of the plan). A test
  that cannot even compile without the change leaves its module with no report: "did not run", not a verdict on
  the test. Put onto the series' base instead, task 2's tests would not compile for want of task 1's code.

What it reads, and keeps apart: a build that failed; tests that did not run (no report — the agent's own tests in
the module do not compile, or the pattern matched nothing); tests that ran, each named passed, failed, errored or
skipped; a task that wrote no tests at all. The places list (layer 2) and the review (layer 3) are not here.
"""

from __future__ import annotations

import json
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from xml.etree import ElementTree

from ai_council_eval.dev_bench.series import Kit, Prepared, SeriesRefusedError, forget_vm, load_series

#: `own` is the task's own tests on the code its agent started from: there, red means the test tests the change.
SUITES = ("hidden", "regression", "own")


@dataclass(frozen=True)
class EvalTask:
    ticket: str
    commit: str
    task_dir: Path
    hidden_dir: Path
    #: The series' base: the modules to build are those changed since it.
    base: str
    #: The commit the task's agent started from: its own tests are judged on it.
    start: str


class EvaluationMachine(Protocol):
    async def prepare(self, snapshot: str, council: bool) -> Prepared: ...
    async def load_bundle(self, bundle: Path) -> None: ...
    async def evaluate_task(self, task: EvalTask, to: Path) -> None: ...


def _members(archive: Path) -> dict[str, str]:
    """Every regular file of the archive by its path, without a leading `./`."""
    out = {}
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar.getmembers():
            handle = tar.extractfile(member) if member.isfile() else None
            if handle is not None:
                out[member.name.removeprefix("./")] = handle.read().decode(errors="replace")
    return out


def _cases(report: str) -> list[tuple[str, str]]:
    """(name, how) per test case of one surefire report; the reports are the evaluation's own output."""
    out = []
    for case in ElementTree.fromstring(report).iter("testcase"):  # noqa: S314 — written by our own build in the VM
        name = f"{str(case.get('classname') or '').rsplit('.', 1)[-1]}.{case.get('name')}"
        how = next((tag for tag in ("failure", "error", "skipped") if case.find(tag) is not None), "passed")
        out.append((name, how))
    return out


def _suite(files: dict[str, str], suite: str) -> dict[str, Any]:
    if files.get("build.rc", "").strip() != "0":
        return {"outcome": "not run: the build failed"}
    if f"{suite}.none" in files:
        return {"outcome": "the task added or changed no tests"}
    rc = files.get(f"{suite}.rc", "").strip() or "missing"
    cases = [c for path, text in sorted(files.items()) if path.startswith(f"{suite}/") and path.endswith(".xml")
             for c in _cases(text)]
    if not cases:
        return {"outcome": f"did not run (exit {rc}, no report)"}
    named = {how: sorted(n for n, h in cases if h == how) for how in ("passed", "failure", "error", "skipped")}
    return {"outcome": "ran", "exit": rc, "tests": len(cases), "passed": named["passed"],
            "failed": named["failure"], "errored": named["error"], "skipped": len(named["skipped"])}


def read_evaluation(archive: Path) -> dict[str, Any]:
    """One task's evaluation, read off the archive `evaluate.sh` left."""
    files = _members(archive)
    build_rc = files.get("build.rc", "").strip() or "missing"
    return {"build": {"outcome": "ok" if build_rc == "0" else "failed", "exit": build_rc,
                      "modules": files.get("modules.txt", "").split()},
            **{suite: _suite(files, suite) for suite in SUITES}}


def _accepted(series_dir: Path, tickets: list[str]) -> dict[str, tuple[str, str]]:
    """(accepted commit, the commit its agent started from) per accepted task."""
    out = {}
    for ticket in tickets:
        path = series_dir / ticket / "run.json"
        record = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        if "accepted" not in record:
            continue
        if not record.get("previous"):
            msg = f"{path} does not say which commit the agent of {ticket} started from: its own tests have no base"
            raise SeriesRefusedError(msg)
        out[ticket] = (record["accepted"]["commit"], record["previous"])
    return out


async def evaluate_series(machine: EvaluationMachine, series_dir: Path, task: str | None = None) -> dict[str, Any]:
    """Every accepted task's hidden and regression tests — or only `task`'s — on a fresh reference VM; written per task.

    One task judged alone reads as it does among the others: the modules it builds are counted from the base, so
    every module left out is at the base in the fresh VM — the code it has at this task's commit, where the whole
    series' evaluation would rebuild it only because an earlier task installed it. The tasks not named keep the
    evaluation they had.
    """
    series = load_series(series_dir)
    kit = Kit.load(Path(series["kit"]))
    accepted = _accepted(series_dir, series["tasks"])
    if not accepted:
        msg = f"the series {series['id']} has nothing accepted to evaluate"
        raise SeriesRefusedError(msg)
    tickets = series["tasks"] if task is None else [_named(series, kit, accepted, task)]
    # The restore below takes the agent's work out of the VM; the next task of the series gets it back first.
    forget_vm(series_dir)
    await machine.prepare(kit.reference_snapshot, council=False)
    await machine.load_bundle(series_dir / list(accepted)[-1] / "accepted.bundle")
    summary: dict[str, Any] = {}
    for ticket in tickets:
        summary[ticket] = await _evaluate_one(machine, series_dir, kit, ticket, accepted.get(ticket))
    return {"series": series["id"], "tasks": summary}


def _task(kit: Kit, ticket: str) -> dict[str, Any]:
    return json.loads((kit.root / "tasks" / ticket / "task.json").read_text(encoding="utf-8"))


def _named(series: dict[str, Any], kit: Kit, accepted: dict[str, tuple[str, str]], task: str) -> str:
    """The one task asked for, or a refusal before the VM is touched when nothing of it can be judged."""
    if task not in series["tasks"]:
        msg = f"{task} is not a task of the series {series['id']}"
    elif task not in accepted:
        msg = f"{task} is not accepted in the series {series['id']}"
    elif not _task(kit, task).get("hidden"):
        msg = f"the kit has no hidden tests for {task}"
    else:
        return task
    raise SeriesRefusedError(msg)


async def _evaluate_one(machine: EvaluationMachine, series_dir: Path, kit: Kit, ticket: str,
                        accepted: tuple[str, str] | None) -> Any:  # noqa: ANN401 — a reading, or why there is none
    if accepted is None:
        return "not accepted"
    commit, start = accepted
    if not _task(kit, ticket).get("hidden"):
        return "no hidden tests in the kit"
    archive = series_dir / ticket / "evaluation.tgz"
    await machine.evaluate_task(EvalTask(ticket, commit, kit.root / "tasks" / ticket, kit.root / "hidden" / ticket,
                                         kit.base, start), archive)
    reading: dict[str, Any] = {"commit": commit, **read_evaluation(archive)}
    (series_dir / ticket / "evaluation.json").write_text(json.dumps(reading, indent=2) + "\n", encoding="utf-8")
    return {suite: {k: reading[suite].get(k) for k in ("outcome", "tests", "failed", "errored")} for suite in SUITES}
