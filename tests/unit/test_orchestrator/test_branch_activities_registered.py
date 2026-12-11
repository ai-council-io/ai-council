"""Guard: what a workflow runs, and the workflow itself, must be registered.

An unregistered activity is invisible until runtime, and then it fails inside a
workflow that a human triggered by pressing a button — the sweep reports an
error about a branch, and nothing points at the worker's registration list.

Caught for real on 2026-08-02: the overlay recompute was wired into
``SyncBranchesWorkflow`` while ``plan_overlay_recompute``, ``export_branch_tree``
and ``cleanup_branch_export`` were never added to the worker. Every unit test
passed.

## The population is GLOBBED, and it used to be one hard-coded path

Until 2026-09-02 this file named ``sync_branches.py`` and read nothing else.
Measured when that was widened: **35 workflow modules call ``execute_activity``
and the guard read 1**, so thirty-four workflows were registered by their
authors' care rather than by a mechanism — including one added the same night.

That is this project's own recorded rule arriving one axis over. The predecessor
of this guard named a single ACTIVITY and could not see the sibling that shipped
four weeks later; the fix named a single WORKFLOW and could not see the
thirty-four that came after. **A test that names its subject cannot catch the
subject nobody added to it**, whichever axis the name is on.

## Widening it exposed a hole in the exclusion, and that half matters more

An activity dispatched to another service's queue is registered THERE, and is
named by string so that importing it does not pull that service's dependencies
into this one. The old filter skipped a string LITERAL — but two workflows hold
the name in a module-level constant:

    _BACKUP_ACTIVITY_NAME = "run_neo4j_backup_script"        backup_workflows.py
    _RESTORE_TEST_ACTIVITY_NAME = "run_neo4j_restore_test_script"

Those reach ``execute_activity`` as an ``ast.Name``, indistinguishable by shape
from a local activity function. Globbed without resolving them, the guard turns
red on two correct workflows — and a guard that refuses correct work is worse
than no guard, because the next person makes it refuse nothing. So a Name bound
to a string constant is resolved and treated as what it is: a string.

## The WORKFLOW roster is the same trap one level up

``workflows=[...]`` is a second hand-maintained list, and until 2026-09-08 it was
guarded in one direction only: a name registered there had to be defined under
``workflows/``. The other direction — a workflow class that EXISTS and was never
registered — is the direction that actually fails, and it fails the way an
unregistered activity does, except louder: the caller's `execute_workflow` is
refused outright because no worker on the queue knows the name.

Measured when the check was added: 39 classes carry ``@workflow.defn`` and 39 are
registered, so the list was complete by its authors' care alone. That is the
condition this project's own rule names — a registry whose completeness is
required for correctness gets option 2, a gate that derives the truth.
"""
from __future__ import annotations

import ast
import pathlib

from tests.unit.test_orchestrator.build_population import (
    extension_activities,
    extension_workflows,
    source_path,
    workflow_modules,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
ORCHESTRATOR = (
    REPO_ROOT / "services" / "orchestrator" / "src" / "orchestrator_service"
)
WORKER = ORCHESTRATOR / "worker.py"
#: The open lists the worker registers; the build's extension adds its own after them.
_REGISTERED = {"workflows": "OPEN_WORKFLOWS", "activities": "OPEN_ACTIVITIES"}
WORKFLOW_DIR = ORCHESTRATOR / "workflows"

#: Floor on the globbed population. It catches a walk that finds NOTHING — a
#: renamed directory, a moved package — and it is deliberately not the whole
#: control: a floor cannot tell "all of them" from "five sevenths", so the
#: cross-check below derives the same population a second way, from worker.py.
_MIN_WORKFLOW_MODULES = 20


def _module_paths() -> list[pathlib.Path]:
    """The file of every workflow module the build's worker runs — open, then the extension's."""
    return [source_path(module) for module in workflow_modules()]


def _extension_names(kwarg: str) -> set[str]:
    """What the build's extension registers as ``<kwarg>=``, by the name a workflow calls it."""
    registered = extension_workflows() if kwarg == "workflows" else extension_activities()
    return {getattr(item, "__name__", "") for item in registered}


def _worker_kwarg_names(kwarg: str) -> set[str]:
    """Names the worker passes as ``<kwarg>=``: the open list read from worker.py, and the extension's."""
    tree = ast.parse(WORKER.read_text(encoding="utf-8"))
    names: set[str] = _extension_names(kwarg)
    for node in tree.body:
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == _REGISTERED[kwarg]
            and isinstance(node.value, ast.Tuple | ast.List)
        ):
            names.update(
                element.id
                for element in node.value.elts
                if isinstance(element, ast.Name)
            )
    return names


def _string_constants(tree: ast.Module) -> set[str]:
    """Module-level names bound to a string literal.

    ``_BACKUP_ACTIVITY_NAME = "run_neo4j_backup_script"`` is an activity named by
    string for another worker's queue. Passed to ``execute_activity`` it is an
    ``ast.Name`` and looks exactly like a local activity function; resolving the
    binding is the only thing that separates them.
    """
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            if isinstance(node.value.value, str):
                names.update(
                    target.id
                    for target in node.targets
                    if isinstance(target, ast.Name)
                )
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            names.add(node.target.id)
    return names


def _executed_activity_names(path: pathlib.Path) -> set[str]:
    """Activities this module runs on the ORCHESTRATOR's own queue.

    Excluded, and each exclusion says what it ALSO subtracts:

    * ``task_queue=`` — dispatched to another worker (the overlay recompute runs
      on analysis-worker's queue) and registered there. It also subtracts a local
      activity someone routes explicitly to our own queue by name; that costs a
      missed check, never a false alarm.
    * a string literal, or a Name bound to one — an activity addressed by name
      rather than by reference, which by construction lives in another service.
      It also subtracts a local activity whose reference someone rebinds to a
      module-level string, which no call site does today.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    by_string = _string_constants(tree)
    names: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "execute_activity"
            and node.args
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id not in by_string
            and not any(keyword.arg == "task_queue" for keyword in node.keywords)
        ):
            names.add(node.args[0].id)
    return names


def test_the_guard_reads_every_workflow_module() -> None:
    """A guard that parses nothing passes forever — and so does one reading one file."""
    modules = _module_paths()
    assert len(modules) >= _MIN_WORKFLOW_MODULES, (
        f"only {len(modules)} workflow modules found under {WORKFLOW_DIR}; the "
        "walk is broken, and a broken walk passes every assertion below"
    )
    executed = {name for path in modules for name in _executed_activity_names(path)}
    assert "sync_project_branches" in executed, (
        "the branch sweep's own activity is missing from the executed set — the "
        "walk reads the files but does not understand them"
    )
    # …and the same known answer PER MODULE, because the set above is a union: the analysis
    # pipeline dispatches `sync_project_branches` too, so it stays in `executed` even when
    # sync_branches.py contributes nothing at all. Measured 2026-09-16: three dispatches there
    # moved behind a helper that took the activity as an argument, every call site reached this
    # walk as that helper's parameter name, and the union above did not notice — the guard's
    # only complaint was a false alarm about a parameter called `activity`.
    swept = _executed_activity_names(WORKFLOW_DIR / "sync_branches.py")
    assert {"resolve_repos_to_sync", "refresh_branch_refs", "sync_project_branches"} <= swept, (
        f"sync_branches.py contributes {sorted(swept)} — a step this workflow runs on our own "
        "queue is no longer visible to this walk, so nothing checks the worker registers it"
    )
    assert _worker_kwarg_names("activities")


def test_the_globbed_population_covers_every_registered_workflow() -> None:
    """A second, independent derivation of the same population.

    The floor above catches an empty walk and is blind to a partial one. This
    reads worker.py instead of the directory: every workflow class the worker
    registers must be DEFINED in a module the glob found. A workflow that moved
    out of ``workflows/`` — or a glob that stopped reaching part of it — fails
    here, rather than quietly shrinking what the guard above checks.
    """
    defined: set[str] = set()
    for path in _module_paths():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        defined.update(
            node.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ClassDef)
        )
    unreachable = sorted(_worker_kwarg_names("workflows") - defined)
    assert not unreachable, (
        f"{unreachable} are registered as workflows in worker.py but are defined "
        f"in no module under {WORKFLOW_DIR}. Whatever activities they execute "
        "are outside this guard's reach."
    )


def _workflow_defn_classes() -> dict[str, str]:
    """Every ``@workflow.defn`` class under ``workflows/``, by module.

    Decided by the DECORATOR rather than by a name suffix or a base class: a
    workflow is what Temporal will register, and Temporal reads the decorator.
    Both spellings count — bare ``@workflow.defn`` and the called form that
    carries ``failure_exception_types``, which is the one every fail-fast
    workflow in this package uses.
    """
    found: dict[str, str] = {}
    for path in _module_paths():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            for decorator in node.decorator_list:
                func = (
                    decorator.func
                    if isinstance(decorator, ast.Call)
                    else decorator
                )
                if (
                    isinstance(func, ast.Attribute)
                    and func.attr == "defn"
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "workflow"
                ):
                    found[node.name] = path.name
    return found


def test_every_workflow_that_exists_is_registered() -> None:
    """The other direction, and the one that actually breaks a run.

    An unregistered workflow is not a degraded run — the caller's
    ``execute_workflow`` is refused because no worker on the queue answers to
    that name, and the person who pressed the button sees a transport error
    naming nothing.
    """
    defined = _workflow_defn_classes()
    assert len(defined) >= _MIN_WORKFLOW_MODULES, (
        f"only {len(defined)} workflow classes found under {WORKFLOW_DIR}; the "
        "decorator walk is broken, and a broken walk passes the assertion below"
    )
    missing = sorted(
        f"{name} ({defined[name]})"
        for name in defined.keys() - _worker_kwarg_names("workflows")
    )
    assert not missing, (
        f"{missing} carry @workflow.defn but are never passed to the Worker in "
        "worker.py. Nothing dispatches to them until a caller tries, and then "
        "Temporal refuses the start with a message about the queue."
    )


def test_every_activity_a_workflow_runs_is_registered() -> None:
    registered = _worker_kwarg_names("activities")
    missing: dict[str, list[str]] = {}
    for path in _module_paths():
        gap = sorted(_executed_activity_names(path) - registered)
        if gap:
            missing[path.name if path.parent == WORKFLOW_DIR else str(path)] = gap

    assert not missing, (
        f"{missing} are executed by a workflow but never passed to the Worker — "
        "worker.py's open list, or the build extension's activities(). Temporal only "
        "finds out at runtime, inside a run a human is watching."
    )
