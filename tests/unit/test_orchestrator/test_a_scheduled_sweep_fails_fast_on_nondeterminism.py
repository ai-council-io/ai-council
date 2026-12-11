"""Every workflow on a Temporal SCHEDULE must fail fast on a replay mismatch.

**What this gate does NOT do.** It says nothing about workflows started by a
person, an RPC or another workflow: those have a caller who sees the failure, and
Temporal's default — retry the workflow task forever, waiting for a human to
deploy a compatible version — is the right behaviour for them. It also cannot
tell a workflow that is safe to fail from one that would lose durable state by
failing; that judgement stays with whoever adds `failure_exception_types`, and
the reason belongs in a comment at the class. What it DOES do is make the
question unavoidable for the one population where the default is wrong.

## Why the scheduled ones are different (ADR-047 rule 4)

A schedule fires into a FIXED workflow id (`<schedule-id>-workflow`). A run stuck
re-attempting a nondeterministic workflow task never completes, and Temporal will
not start the next firing while the previous one is still running — so a single
zombie silently stops the sweep for good. Nothing logs it as a failure, because
from Temporal's point of view the workflow is merely still working. The volume
grows, the stale rows stay, and the first symptom is whatever the sweep existed
to prevent.

Failing fast costs nothing for a sweep, because a sweep holds no durable state:
the next tick re-attempts the whole pass from scratch.

## The population is DERIVED, never listed

The subjects come from `main.py`'s own AST — every
`ScheduleActionStartWorkflow(<Class>.run, ...)`, which is the exact expression
that puts a workflow on a schedule. A sweep added next month is covered without
anyone remembering this file exists, which is the point: a hand-kept list here
would be the very defect the registry convention forbids, one level up.

Two controls, because "the walk found nothing" and "everything is fine" print the
same green: the walk must find a non-trivial number of schedules, and it must
resolve every name it found to a real class.
"""

from __future__ import annotations

import ast
import inspect

import pytest
from temporalio import workflow

from tests.unit.test_orchestrator.build_population import (
    schedule_modules,
    source_path,
    workflow_modules,
)

#: Where the build puts workflows on a schedule — the open ``main`` and the extension's modules.
_MAIN = "main.py and the build extension's modules"

# A floor, not a count: it only has to be high enough that an AST walk which
# silently stopped matching cannot pass. The real number is whatever main.py
# schedules today, and it is expected to grow.
_MINIMUM_SCHEDULES = 10


def _scheduled_workflow_names() -> list[str]:
    """Every class the build puts on a schedule, read off the AST of each module that may."""
    names: list[str] = []
    for node in (
        node
        for module in schedule_modules()
        for node in ast.walk(ast.parse(source_path(module).read_text(encoding="utf-8")))
    ):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Name) and func.id == "ScheduleActionStartWorkflow"):
            continue
        if not node.args:
            continue
        action = node.args[0]
        # `SomeWorkflow.run` — the only shape used here. Anything else (a string
        # workflow name, a bare callable) is reported rather than skipped, so a
        # new spelling cannot slip past unnoticed.
        if isinstance(action, ast.Attribute) and isinstance(action.value, ast.Name):
            names.append(action.value.id)
        else:
            names.append(f"<unresolvable: {ast.dump(action)[:80]}>")
    return names


def _workflow_classes() -> dict[str, type]:
    """Every workflow class defined in a workflow module the build's worker runs."""
    found: dict[str, type] = {}
    for module in workflow_modules():
        for name, obj in inspect.getmembers(module, inspect.isclass):
            if hasattr(obj, "__temporal_workflow_definition"):
                found[name] = obj
    return found


def _fails_fast(cls: type) -> bool:
    definition = getattr(cls, "__temporal_workflow_definition")
    return any(
        issubclass(workflow.NondeterminismError, declared)
        for declared in (definition.failure_exception_types or ())
    )


class TestThePopulationIsReal:
    """Controls — an instrument that matched nothing would otherwise pass."""

    def test_the_walk_finds_the_schedules_main_actually_creates(self) -> None:
        names = _scheduled_workflow_names()
        assert len(names) >= _MINIMUM_SCHEDULES, (
            f"only {len(names)} ScheduleActionStartWorkflow calls found in "
            f"{_MAIN} — the AST walk has stopped matching the production "
            "wiring, so its green means nothing"
        )

    def test_every_scheduled_name_resolves_to_a_workflow_class(self) -> None:
        classes = _workflow_classes()
        assert classes, "no workflow classes discovered — the resolver is broken"
        unresolved = sorted(set(_scheduled_workflow_names()) - set(classes))
        assert not unresolved, (
            f"scheduled workflow(s) {unresolved} could not be resolved to a class "
            "in any workflow module of this build — the gate cannot judge what it "
            "cannot find"
        )


class TestEveryScheduledWorkflowFailsFast:
    def test_no_scheduled_workflow_takes_temporals_retry_forever_default(self) -> None:
        classes = _workflow_classes()
        offenders = sorted(
            name
            for name in set(_scheduled_workflow_names())
            if name in classes and not _fails_fast(classes[name])
        )
        assert not offenders, (
            "scheduled workflow(s) "
            f"{offenders} do not declare failure_exception_types covering "
            "NondeterminismError. A schedule fires into a FIXED workflow id, so a "
            "run stuck re-attempting a nondeterministic task blocks every "
            "subsequent firing silently — the sweep stops and nothing says so. "
            "Add @workflow.defn(failure_exception_types=[workflow.Nondetermin"
            "ismError]) with the reason in a comment (ADR-047 rule 4), or, if "
            "this workflow genuinely must survive a replay mismatch, say why "
            "there instead."
        )

    @pytest.mark.parametrize(
        "name",
        ["TaskSnapshotCleanupSweepWorkflow", "ReviewMaterialCleanupSweepWorkflow"],
    )
    def test_the_predicate_reads_a_real_declaration(self, name: str) -> None:
        """Positive control: the predicate answers True on a class that has it.

        Without this, a `_fails_fast` that always returned True would pass the
        gate above and prove nothing.
        """
        assert _fails_fast(_workflow_classes()[name])
