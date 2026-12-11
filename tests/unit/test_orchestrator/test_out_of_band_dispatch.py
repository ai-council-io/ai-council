"""Every dispatch to a worker we do not deploy must bound its wait for a poller.

A lint-style gate, in the shape of ``test_grpc_channel_convention.py``: it derives
the set of cross-queue dispatches from the source instead of listing them, so a
NEW one cannot be added without either honouring the rule or deliberately
declaring its queue in-stack. A comment saying "remember the timeout" would not
survive the next author; this does.

What it prevents, concretely (measured 2026-08-10): ``describe_scan_worker`` was
dispatched to ``ai-council-scan-dotnet-fw`` with only a ``start_to_close_timeout``
— which does not begin until a worker TAKES the task. The box was offline, so
nobody took it, so nothing bounded it: the activity sat in state ``Scheduled`` for
over an hour and would have sat there until the workflow expired four hours in.
Three further dispatches to the host ``ai-council-agent-jobs`` queue had the same
shape, including the one behind an interactive "suggest a branch name" click.

See ``orchestrator_service/workflows/out_of_band.py`` for why in-stack queues are
deliberately NOT bounded this way.
"""
from __future__ import annotations

import ast
from types import ModuleType

from orchestrator_service.workflows.out_of_band import IN_STACK_QUEUES

from tests.unit.test_orchestrator.build_population import label, source_path, workflow_modules

#: The helper's own module: the one place the raw call is correct — it is what adds the bound.
#: Same carve-out as ``grpc_client.py`` in the channel-construction gate.
_HELPER_MODULE = "orchestrator_service.workflows.out_of_band"


def _dispatching_modules() -> list[ModuleType]:
    """Every workflow module the build's worker runs, except the helper's own."""
    return [m for m in workflow_modules() if m.__name__ != _HELPER_MODULE]

#: The helper that applies the pickup bound. A dispatch through this is compliant
#: by construction.
_HELPER = "execute_out_of_band_activity"

#: The one expression that is not a queue NAME at all: the workflow's own queue — the worker
#: running this very code — so waiting on it is waiting on yourself. It has no value to
#: resolve, which is why it is spelled rather than looked up.
_OWN_QUEUE = "workflow.info().task_queue"


def _resolve(rendered: str, module: ModuleType) -> str | None:
    """The queue a ``task_queue=`` expression actually names, or None if unresolvable.

    Until AF-250 this compared the rendered SOURCE against a set holding the string
    ``"ANALYSIS_WORKER_QUEUE"`` — a text match over a name, inside a gate whose whole subject
    is which queue a dispatch reaches. It was right only while every workflow spelled the
    constant with that exact identifier: an import under any alias would have been refused
    though compliant, and the refusal would have read as a real violation.

    Now the NAME is looked up in the module that used it, so what is compared is the value
    the dispatch will actually send.
    """
    if rendered.startswith(('"', "'")):
        return rendered.strip("\"'")
    value = getattr(module, rendered, None)
    return value if isinstance(value, str) else None


def _queue_is_in_stack(rendered: str, module: ModuleType) -> bool:
    """Whether a ``task_queue=`` expression names a queue we deploy ourselves."""
    if rendered == _OWN_QUEUE:
        return True
    resolved = _resolve(rendered, module)
    # Unresolvable reads as OUT of stack: a dispatch whose queue this gate cannot name is
    # exactly the case a person must look at, and silence would be the wrong direction.
    return resolved is not None and resolved in IN_STACK_QUEUES


def _cross_queue_dispatches(tree: ast.AST, module: ModuleType) -> list[tuple[int, str]]:
    """``(line, rendered task_queue)`` for each ``workflow.execute_activity``
    that targets a queue other than one we deploy."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr == "execute_activity"):
            continue
        queue_kw = next(
            (kw for kw in node.keywords if kw.arg == "task_queue"), None)
        if queue_kw is None:
            # No task_queue at all: the workflow's own queue, by definition.
            continue
        rendered = ast.unparse(queue_kw.value)
        if not _queue_is_in_stack(rendered, module):
            found.append((node.lineno, rendered))
    return found


def test_out_of_band_dispatches_go_through_the_helper() -> None:
    """A raw ``workflow.execute_activity`` may not target an out-of-band queue.

    The fix is not "add a timeout here" — it is to route the call through
    :func:`execute_out_of_band_activity`, so the next one cannot forget.
    """
    violations: list[str] = []
    for module in _dispatching_modules():
        tree = ast.parse(source_path(module).read_text(encoding="utf-8"))
        for line, rendered in _cross_queue_dispatches(tree, module):
            violations.append(f"{label(module)}:{line} dispatches to {rendered}")

    assert not violations, (
        "these dispatches target a queue served by a worker outside the compose "
        f"stack and must use {_HELPER}() so an absent worker fails instead of "
        "queueing forever:\n  " + "\n  ".join(violations)
    )


def test_the_helper_is_actually_used_somewhere() -> None:
    """Guards the guard: a typo in the AST match would silently pass everything.

    If no workflow calls the helper, either the codebase stopped dispatching
    out-of-band (in which case delete this suite deliberately) or the check above
    has stopped seeing what it is meant to see.
    """
    users = [
        label(module) for module in _dispatching_modules()
        if _HELPER + "(" in source_path(module).read_text(encoding="utf-8")
    ]
    assert len(users) >= 3, f"expected several out-of-band callers, found {users}"
