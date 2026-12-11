"""Every cross-queue dispatch the build's workflows make, discovered rather than listed.

Two gates ask different questions of the same roster — how many payloads a dispatch sends
(``test_a_cross_queue_dispatch_carries_one_payload``) and whether that payload declares a
contract version (``test_a_cross_queue_payload_declares_its_version``) — and the fragile half
of both is the same: recognising a dispatch at all. An earlier version of this predicate saw
only ``workflow.execute_activity(..., task_queue=…)`` and none of the six sites that go
through the out-of-band helper, so a second copy of it is a second place to make that mistake
in silence.

What is deliberately NOT here: activities on the workflow's OWN queue. Those are passed by
reference, so the signature is checked when the orchestrator's own image imports them, and
both halves ship together.
"""

from __future__ import annotations

import ast
import dataclasses
import pathlib

from tests.unit.test_orchestrator.build_population import label, source_path, workflow_modules

#: The helper every out-of-band dispatch goes through. It forwards ``*args`` to
#: ``execute_activity``, so its call sites carry payloads exactly the same way.
HELPER = "execute_out_of_band_activity"

#: A payload list that could not be determined statically — an ``args=`` that is not a
#: literal list. Treated as a violation by every caller, not as a skip: a computed list is
#: the shape that hid the worst instance this roster exists to catch.
UNCOUNTABLE = -1


@dataclasses.dataclass(frozen=True)
class Dispatch:
    """One cross-queue dispatch, as the source spells it."""

    module: str
    line: int
    activity: str
    #: The payload expressions, or ``None`` when the argument list is not a literal.
    payloads: tuple[ast.expr, ...] | None
    #: The dispatching module's full name and the file it was read from.
    qualified: str = ""
    path: pathlib.Path = pathlib.Path()

    @property
    def count(self) -> int:
        return UNCOUNTABLE if self.payloads is None else len(self.payloads)

    def __str__(self) -> str:
        return f"{self.module}:{self.line} -> {self.activity}"


def _payloads(call: ast.Call, *, positional_offset: int) -> tuple[ast.expr, ...] | None:
    """The data arguments of *call*, or ``None`` if they cannot be read statically.

    ``positional_offset`` is how many leading positional arguments name the activity rather
    than carry data. It is ONE for both forms, and that is worth stating because the gate
    this roster was extracted from had it as two for the helper, on the belief that the
    helper takes the queue first. It does not — ``execute_out_of_band_activity(activity,
    *args, task_queue=...)`` takes the queue as a KEYWORD. The consequence was not cosmetic:
    a positional dispatch through the helper had its first payload counted as part of the
    name, so it reported one payload fewer than it sends and named the payload as the
    activity. A two-payload positional dispatch — the exact defect that gate exists to catch
    — would have read as one and passed.
    """
    args_kw = next((kw for kw in call.keywords if kw.arg == "args"), None)
    if args_kw is not None:
        if isinstance(args_kw.value, (ast.List, ast.Tuple)):
            return tuple(args_kw.value.elts)
        return None
    return tuple(call.args[positional_offset:])


def dispatches_in(
    tree: ast.AST, *, module: str, qualified: str = "", path: pathlib.Path = pathlib.Path(),
) -> list[Dispatch]:
    """Every cross-queue dispatch in one parsed module.

    Both dispatch forms are matched. The raw ``workflow.execute_activity(..., task_queue=…)``
    is the obvious one; the other is the out-of-band helper, through which EVERY
    ``ai-council-agent-jobs`` and scan-flavour dispatch travels.
    """
    found: list[Dispatch] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name == "execute_activity":
            if not any(kw.arg == "task_queue" for kw in node.keywords):
                continue
            offset = 1
        elif name == HELPER:
            offset = 1
        else:
            continue
        activity = ast.unparse(node.args[0]) if node.args else "<unknown>"
        found.append(Dispatch(
            module=module,
            line=node.lineno,
            activity=activity,
            payloads=_payloads(node, positional_offset=offset),
            qualified=qualified,
            path=path,
        ))
    return found


def all_dispatches() -> list[Dispatch]:
    """The whole roster, walked from every workflow module the build's worker runs."""
    sites: list[Dispatch] = []
    for module in workflow_modules():
        path = source_path(module)
        if module.__name__ == "orchestrator_service.workflows.out_of_band":
            continue  # the helper's own definition, not a call site
        tree = ast.parse(path.read_text(encoding="utf-8"))
        sites.extend(dispatches_in(tree, module=label(module), qualified=module.__name__, path=path))
    return sites
