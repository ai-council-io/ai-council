"""A payload crossing a task-queue boundary carries the version of the contract it speaks.

One payload is not the same as one VERSIONED payload, and the difference is what
``test_a_cross_queue_dispatch_carries_one_payload`` cannot see. That gate counts arguments,
so it passed — justly — three dispatches that sent a single argument with no version in it:
a ``list[dict]`` to the judge, a ``str`` to the branch-name job, a ``str`` to the vectorizer.

## Why a version, when the object already removed the arity problem

Temporal's JSON converter **silently ignores unknown fields**. Sending one object made adding
a field backward-compatible, which is the whole point — and it also removed the accident that
used to catch a stale worker, namely arity. A worker one release behind no longer fails on the
call; it drops the new field without a word and does the WRONG thing. That is the worse of the
two outcomes, and the version field is the only thing that turns it back into a refusal:
``require_contract`` on the receiving side reads it and raises a non-retryable error naming
the remedy.

A version can only travel on an object. A bare string or a bare list has nowhere to put one,
which is why "one payload" and "one versioned payload" are different requirements and need
different checks.

## Why the population is discovered

The roster is walked out of the workflow package (``_dispatch_roster``), the same predicate
the payload-count gate uses. A list of "activities that need a version" would be written by
whoever forgot one — and AF-254 named exactly one of the three instances that walk found.

## What is exempt, and why that is a decision

A dispatch with NO payload. ``describe_scan_worker`` is the scan queue's version PROBE: it
asks the worker what it speaks, so requiring it to declare a version would be circular. It is
recognised by carrying no arguments rather than by name, so a probe that grew a payload would
stop being exempt automatically.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib
import inspect
import pathlib
import sys
import typing
from types import ModuleType

import pytest

from tests.unit.test_orchestrator._dispatch_roster import Dispatch, all_dispatches

_SRC = pathlib.Path(__file__).resolve().parents[3] / "services/orchestrator/src"
if str(_SRC) not in sys.path:  # pragma: no cover - import side effect
    sys.path.insert(0, str(_SRC))

#: The field every cross-queue payload must declare.
VERSION_FIELD = "contract_version"


def _module_ast(dispatch: Dispatch) -> ast.Module:
    return ast.parse(dispatch.path.read_text(encoding="utf-8"))


def _enclosing_function(
    tree: ast.Module, line: int,
) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    """The innermost function whose body contains *line*."""
    best: ast.FunctionDef | ast.AsyncFunctionDef | None = None
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        end = node.end_lineno or node.lineno
        if node.lineno <= line <= end and (best is None or node.lineno > best.lineno):
            best = node
    return best


def _annotation_name(annotation: ast.expr) -> str | None:
    """The bare type name an annotation states, ignoring any subscript or module prefix."""
    if isinstance(annotation, ast.Name):
        return annotation.id
    if isinstance(annotation, ast.Attribute):
        return annotation.attr
    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        try:
            return _annotation_name(ast.parse(annotation.value, mode="eval").body)
        except SyntaxError:  # pragma: no cover - a malformed annotation is not this gate's job
            return None
    return None


def _constructed_type(expr: ast.expr, tree: ast.Module) -> str | None:
    """The name of the type *expr* evaluates to, or ``None`` if it cannot be read statically.

    Two shapes are resolved. A constructor at the call site (``DocumentIngestInput(...)``) is
    the common one. A bare name (``job``) is followed to whichever of two places states its
    type: the enclosing function's PARAMETER ANNOTATION, or an assignment in the module. Both
    paths are needed, and the first was found by being wrong — ``run_sonarqube_scan`` receives
    its payload as an annotated parameter, and a resolver that followed only assignments failed
    that compliant call site — refusing to look would fail a compliant call site, and a gate that
    fails what is correct gets edited until it stops failing anything.
    """
    if isinstance(expr, ast.Call):
        func = expr.func
        if isinstance(func, ast.Name):
            return func.id
        if isinstance(func, ast.Attribute):
            return func.attr
        return None
    if isinstance(expr, ast.Name):
        enclosing = _enclosing_function(tree, expr.lineno)
        if enclosing is not None:
            for arg in (
                *enclosing.args.posonlyargs, *enclosing.args.args, *enclosing.args.kwonlyargs,
            ):
                if arg.arg == expr.id and arg.annotation is not None:
                    return _annotation_name(arg.annotation)
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
                if expr.id in targets:
                    return _constructed_type(node.value, tree)
            if (
                isinstance(node, ast.AnnAssign)
                and isinstance(node.target, ast.Name)
                and node.target.id == expr.id
                and node.value is not None
            ):
                return _constructed_type(node.value, tree)
    return None


def _workflow_module(dispatch: Dispatch) -> ModuleType:
    return importlib.import_module(dispatch.qualified)


def _verdict(dispatch: Dispatch) -> str:
    """``""`` when this dispatch is fine, else why it is not."""
    if dispatch.payloads is None:
        return "the argument list is built elsewhere, so its type cannot be read here"
    if not dispatch.payloads:
        return ""  # a probe — see the module docstring
    tree = _module_ast(dispatch)
    name = _constructed_type(dispatch.payloads[0], tree)
    if name is None:
        return f"sends `{ast.unparse(dispatch.payloads[0])}`, which is not a contract object"
    resolved = getattr(_workflow_module(dispatch), name, None)
    if resolved is None:
        return f"sends `{name}`, a name this module does not import"
    if inspect.isfunction(resolved):
        # A builder (`_overlay_input(...)`) states what it returns as plainly as a constructor does: judge the
        # type it declares. One that declares none cannot be read, and is refused below as not a dataclass.
        resolved = typing.get_type_hints(resolved).get("return", resolved)
    if not dataclasses.is_dataclass(resolved):
        return f"sends `{name}`, which is not a dataclass"
    if VERSION_FIELD not in {f.name for f in dataclasses.fields(resolved)}:
        return f"sends `{name}`, which declares no `{VERSION_FIELD}`"
    return ""


ROSTER = all_dispatches()


def test_the_roster_reaches_the_payloads() -> None:
    """Without this, a walk that resolved nothing would make the check below vacuous.

    Two floors, because two different things can silently stop working: finding the dispatches
    at all, and reading the type of what they send. A roster full of unresolvable payloads
    would report every site as a violation, which is loud — but a roster whose payloads all
    resolve to nothing checked would be quiet, and that is the failure worth a control.
    """
    assert len(ROSTER) >= 10, f"only {len(ROSTER)} cross-queue dispatches found"
    versioned = [d for d in ROSTER if d.payloads and not _verdict(d)]
    assert len(versioned) >= 6, (
        f"only {len(versioned)} dispatches resolved to a versioned contract object — the type "
        "resolution has drifted and this gate is judging almost nothing"
    )


@pytest.mark.parametrize("dispatch", ROSTER, ids=str)
def test_every_cross_queue_payload_declares_its_version(dispatch: Dispatch) -> None:
    problem = _verdict(dispatch)
    assert not problem, (
        f"{dispatch} {problem}.\n"
        "A worker one release behind drops a field it does not know about in SILENCE, so the "
        f"receiving side must be able to read a `{VERSION_FIELD}` and refuse. Send one "
        "dataclass from the queue's contract module — `ai_council_shared.agent_job_contract`, "
        "`analysis_contract` or the workflow's own `source_scan` — with that field on it."
    )
