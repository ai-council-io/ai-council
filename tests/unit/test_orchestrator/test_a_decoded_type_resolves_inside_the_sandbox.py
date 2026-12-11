"""A type a workflow decodes must still resolve when only the sandbox's modules exist.

Temporal resolves a dataclass's field annotations with ``get_type_hints`` INSIDE the
workflow sandbox, and the sandbox's ``sys.modules`` is not the interpreter's. Passthrough
inserts **only the module that was named and its parents**
(``temporalio/worker/workflow_sandbox/_importer.py``, the ``sys.modules[full_name] =
passthrough_mod`` branch); the modules that module imports do not come along, because
``importlib.__import__`` finds the real module already loaded and does not execute it
again. So a transitive import is worth nothing here, and the rule is narrower than it
looks: **the workflow module itself must name the module that defines every dataclass it
decodes.**

Getting it wrong does not raise where anyone can see it. ``_convert_payloads`` runs before
the coroutine resumes, so no ``try/except`` in the workflow can catch it; the workflow TASK
fails, Temporal retries it about once a minute forever, and the run neither finishes nor
errors. On a test that reads as a hang, on the stand as "the sweep that has been going for
three days". ``BranchOverlaySweepWorkflow`` hung exactly that way until its module imported
``BranchSyncResult`` — the comment at ``workflows/branch_overlay_sweep.py:56`` is that
incident, and this gate is the same statement made about every workflow instead of one.

Measured while writing this, with the real converter:

    BranchSyncResult, defining module hidden -> NameError: name 'StaleOverlaySpec'

**even with an empty list** in the nested field. Nothing about the data makes it safe; only
the import does.

## How the roster is derived

Off the build, never listed. Every workflow module the build's worker runs (the open
``orchestrator_service.workflows`` and the extension's, ``build_population``) is walked for
``execute_activity`` / ``execute_child_workflow`` / ``start_child_workflow``, the callee is
resolved BY OBJECT in that module (a name-based lookup is what let a sibling gate
miss ``export_subgraph``, whose workflow is called ``apoc_export_debouncer``), and its
declared return type is what Temporal will decode. Each workflow's own ``run`` signature
joins the roster too: its input is decoded by the same sandbox, from the same
``sys.modules``.

The requirement is then checked by the mechanism that breaks rather than by reading imports:
``sys.modules`` is cut down to what the sandbox would hold — this module's direct imports,
their parents, and everything that is not first-party — and the closure of dataclasses is
resolved under it. First-party means "its file lives in this repository", which is a fact
about the tree rather than a list somebody maintains.

## What the gate cannot claim

That every decode is exercised. It proves the annotation RESOLVES; whether the payload
matches the annotation is the neighbouring gate,
``test_an_activity_result_must_decode_in_the_workflow.py``. Both failures end the same way —
a workflow task that cannot activate — and they are separate because they are fixed
differently: one by an import, the other by widening a hint.
"""

from __future__ import annotations

import ast
import contextlib
import dataclasses
import importlib
import inspect
import pathlib
import sys
import types
import typing
from collections.abc import Iterator

import orchestrator_service.workflows as workflows_pkg
import pytest

from tests.unit.test_orchestrator.build_population import workflow_modules

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]

#: The three ways a workflow asks for something whose result it then decodes. Local
#: activities are absent from this package today; they are listed so adding one is covered
#: by construction rather than by somebody remembering this file.
_INVOCATIONS = (
    "execute_activity",
    "execute_local_activity",
    "execute_child_workflow",
    "start_child_workflow",
    "start_activity",
)


def _is_first_party(module: types.ModuleType) -> bool:
    """Whether the module's code lives in this repository rather than in the venv.

    Derived from where the file is, so a package added tomorrow is covered without an
    edit here. Namespace packages and C extensions have no usable ``__file__`` and are
    treated as third-party — they are never the subject of this defect.
    """
    path = getattr(module, "__file__", None)
    if not path:
        return False
    resolved = pathlib.Path(path).resolve()
    if ".venv" in resolved.parts or "site-packages" in resolved.parts:
        return False
    return REPO_ROOT in resolved.parents


def _with_parents(name: str) -> set[str]:
    parts = name.split(".")
    return {".".join(parts[: i + 1]) for i in range(len(parts))}


def _type_checking_only(tree: ast.Module) -> set[ast.stmt]:
    """Imports under ``if TYPE_CHECKING:`` — they do not run, so they do not count."""
    hidden: set[ast.stmt] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and "TYPE_CHECKING" in ast.unparse(node.test):
            for inner in ast.walk(node):
                if isinstance(inner, (ast.Import, ast.ImportFrom)):
                    hidden.add(inner)
    return hidden


def _sandbox_modules(module: types.ModuleType) -> set[str]:
    """Module names the sandbox would hold after importing ``module``.

    Its own direct imports and their parents — and, for ``from pkg import name``, ``pkg.name``
    when that name is itself a module, because Python's fromlist handling imports it and the
    sandbox therefore passes it through too.
    """
    source = inspect.getsource(module)
    tree = ast.parse(source)
    skip = _type_checking_only(tree)
    names = {module.__name__} | _with_parents(module.__name__)
    for node in ast.walk(tree):
        if node in skip:
            continue
        if isinstance(node, ast.Import):
            for alias in node.names:
                names |= _with_parents(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names |= _with_parents(node.module)
            for alias in node.names:
                candidate = f"{node.module}.{alias.name}"
                if candidate in sys.modules:
                    names.add(candidate)
    return names


@contextlib.contextmanager
def _only(allowed: set[str]) -> Iterator[None]:
    """Hide every first-party module the sandbox would not have.

    Third-party and stdlib modules stay: the sandbox passes those through wholesale, and
    hiding them would make this test fail for reasons that have nothing to do with the
    defect.
    """
    hidden = {
        name: mod
        for name, mod in list(sys.modules.items())
        if name not in allowed and isinstance(mod, types.ModuleType) and _is_first_party(mod)
    }
    for name in hidden:
        del sys.modules[name]
    try:
        yield
    finally:
        sys.modules.update(hidden)


def _dataclass_closure(hint: object, seen: set[type] | None = None) -> set[type]:
    """Every dataclass reachable from ``hint``, itself included.

    Walked in the unrestricted interpreter, where the annotations do resolve — the
    restriction is applied afterwards, to the classes this found.
    """
    seen = set() if seen is None else seen
    if isinstance(hint, type) and dataclasses.is_dataclass(hint):
        if hint in seen:
            return seen
        seen.add(hint)
        with contextlib.suppress(Exception):
            for field_hint in typing.get_type_hints(hint).values():
                _dataclass_closure(field_hint, seen)
        return seen
    for arg in typing.get_args(hint):
        _dataclass_closure(arg, seen)
    return seen


def _resolve(module: types.ModuleType, expression: ast.expr) -> object:
    """The object a call's expression names, looked up in the workflow module itself."""
    text = ast.unparse(expression)
    if not all(part.isidentifier() for part in text.split(".")):
        return None
    current: object = module
    for part in text.split("."):
        current = getattr(current, part, None)
        if current is None:
            return None
    return current


def _returned_type(target: object) -> object:
    if not callable(target):
        return None
    with contextlib.suppress(Exception):
        return typing.get_type_hints(target).get("return")
    return None


def _decoded_by(module: types.ModuleType) -> set[type]:
    """Types this module's sandbox has to resolve: call results, plus its own run signature."""
    found: set[type] = set()
    for node in ast.walk(ast.parse(inspect.getsource(module))):
        if not isinstance(node, ast.Call):
            continue
        if ast.unparse(node.func).split(".")[-1] not in _INVOCATIONS:
            continue
        hint = None
        if node.args:
            hint = _returned_type(_resolve(module, node.args[0]))
        if hint is None:
            declared = next(
                (kw.value for kw in node.keywords if kw.arg == "result_type"), None,
            )
            if declared is not None:
                hint = _resolve(module, declared)
        found |= _dataclass_closure(hint)

    for value in vars(module).values():
        defn = getattr(value, "__temporal_workflow_definition", None)
        run_fn = getattr(defn, "run_fn", None)
        if run_fn is None:
            continue
        with contextlib.suppress(Exception):
            for hint in typing.get_type_hints(run_fn).values():
                found |= _dataclass_closure(hint)
    return found


def _subjects() -> list[tuple[str, str]]:
    """``(workflow module name, dotted dataclass path)`` for everything decoded anywhere."""
    pairs: set[tuple[str, str]] = set()
    for module in workflow_modules():
        for cls in _decoded_by(module):
            pairs.add((module.__name__, f"{cls.__module__}.{cls.__qualname__}"))
    return sorted(pairs)


def _load(dotted: str) -> type:
    module_name, _, qualname = dotted.rpartition(".")
    return getattr(importlib.import_module(module_name), qualname)


_SUBJECTS = _subjects()


def test_the_roster_is_not_empty() -> None:
    """A parametrised gate over an empty roster is a green test that checks nothing."""
    assert _SUBJECTS, (
        "no decoded dataclass was found in any workflow module of this build — the call "
        "shape this gate matches on has drifted, and it is now checking nothing"
    )


def test_the_roster_includes_a_nested_dataclass() -> None:
    """The subject is the NESTED annotation; a roster of flat dataclasses proves little.

    A flat dataclass resolves against empty globals just fine, so a roster that lost every
    nested one would keep this file green while checking the harmless half.
    """
    nested = [
        dotted
        for _, dotted in _SUBJECTS
        if any(
            typing.get_args(hint) and _dataclass_closure(hint) - {_load(dotted)}
            for hint in typing.get_type_hints(_load(dotted)).values()
        )
    ]
    assert nested, (
        f"none of the {len(_SUBJECTS)} decoded types has a dataclass-valued field, so "
        "nothing in this roster can exhibit the failure it guards"
    )


@pytest.mark.parametrize(
    ("workflow_module", "dotted"),
    _SUBJECTS,
    ids=[f"{m.rsplit('.', 1)[-1]}->{d.rsplit('.', 1)[-1]}" for m, d in _SUBJECTS],
)
def test_a_decoded_type_resolves_from_the_sandbox_alone(
    workflow_module: str, dotted: str,
) -> None:
    module = importlib.import_module(workflow_module)
    allowed = _sandbox_modules(module)
    cls = _load(dotted)

    with _only(allowed):
        for member in _dataclass_closure(cls):
            try:
                typing.get_type_hints(member)
            except Exception as exc:  # noqa: BLE001 — the failure mode IS "anything"
                pytest.fail(
                    f"{workflow_module} decodes {dotted}, and resolving "
                    f"{member.__module__}.{member.__qualname__} fails with the sandbox's "
                    f"modules alone: {type(exc).__name__}: {exc}. Temporal resolves these "
                    "annotations INSIDE the workflow sandbox, where only the modules this "
                    "module NAMES in an import exist — a transitive import does not carry "
                    f"over. Import {member.__module__} in {workflow_module} (inside its "
                    "`workflow.unsafe.imports_passed_through()` block) and say why. "
                    "Left alone this does not raise anywhere catchable: the workflow task "
                    "fails and Temporal retries it forever.",
                )


class TestTheGateAgreesWithTemporal:
    """Two controls: the rule must be able to fail, and it must fail where Temporal does."""

    def test_hiding_the_defining_module_breaks_resolution(self) -> None:
        """The control case. Without it, a gate that resolved nothing would look green."""
        from orchestrator_service.activities.sync_branches import BranchSyncResult

        allowed = _sandbox_modules(
            importlib.import_module(
                "orchestrator_service.workflows.branch_overlay_sweep",
            ),
        ) - {"orchestrator_service.activities.sync_branches"}

        with _only(allowed), pytest.raises(NameError):
            typing.get_type_hints(BranchSyncResult)

    def test_the_real_converter_fails_on_the_same_input(self) -> None:
        """The restriction is a stand-in for the sandbox, so it is checked against Temporal.

        Resolving hints is not what Temporal literally calls; its payload converter is. If
        those two ever stop agreeing, this gate would be measuring its own model instead of
        the product's failure.
        """
        from orchestrator_service.activities.sync_branches import (
            BranchSyncResult,
            StaleOverlaySpec,
        )
        from temporalio.converter import DataConverter

        converter = DataConverter.default.payload_converter
        payloads = converter.to_payloads(
            [BranchSyncResult(stale_overlays=[StaleOverlaySpec(repo_id="r", branch="b")])],
        )
        assert converter.from_payloads(payloads, [BranchSyncResult])[0].repos_synced == 0

        allowed = _sandbox_modules(
            importlib.import_module(
                "orchestrator_service.workflows.branch_overlay_sweep",
            ),
        ) - {"orchestrator_service.activities.sync_branches"}
        with _only(allowed), pytest.raises(Exception, match="StaleOverlaySpec"):
            converter.from_payloads(payloads, [BranchSyncResult])

    def test_the_restriction_leaves_third_party_modules_alone(self) -> None:
        """Hiding the venv would fail every subject for a reason that is not the defect."""
        with _only(set()):
            assert "temporalio" in sys.modules
            assert "typing" in sys.modules

    def test_sys_modules_is_restored(self) -> None:
        before = set(sys.modules)
        with _only(set()):
            pass
        assert set(sys.modules) >= before


def test_the_first_party_predicate_separates_the_tree_from_the_venv() -> None:
    """Guards the knob the restriction turns: if it said "nothing is ours", nothing hides."""
    import temporalio

    assert _is_first_party(sys.modules[workflows_pkg.__name__])
    assert not _is_first_party(temporalio)


def test_every_workflow_module_was_readable() -> None:
    """`inspect.getsource` failing would silently shrink the roster instead of failing."""
    unreadable: list[str] = []
    for module in workflow_modules():
        try:
            inspect.getsource(module)
        except OSError:  # pragma: no cover — a module without a file is not our shape
            unreadable.append(module.__name__)
    assert not unreadable, f"source unavailable for {unreadable}, so they were not checked"
