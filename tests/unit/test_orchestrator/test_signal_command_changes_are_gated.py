"""Adding a command to a signal that had none must sit behind a patch gate.

ADR-047 rule 1 says a command-sequence change is gated AT INTRODUCTION. Signal
handlers are the easiest place to forget it, because adding an activity there
looks like adding a line to a function rather than changing a workflow's shape.

The rule is about CHANGE, not about scheduling: ``cancel_turn`` /
``answer_permission`` / ``answer_question`` have dispatched since they existed,
so no history was ever recorded without those events and they need no gate. What
needs one is a handler that used to schedule nothing and now does.

The same three are now LEGACY — new control frames go straight from the
orchestrator servicer to agent-gateway, because a Temporal signal cannot carry
the agent's verdict back to the person who typed the answer. They still have to
be here, unchanged, and the last test in this file is what says so: every live
history that received one of those signals recorded the dispatch activity it
scheduled, and code that no longer schedules it diverges on replay.

``submit_user_prompt`` used to schedule NOTHING — it appended to a
list — so every live history has a signal event with no activity after it. The
mid-turn interjection shipped an ``execute_activity`` into that handler ungated
and every running task workflow began failing its workflow task with

    [TMPRL1100] Nondeterminism error: Non-deprecated patch marker encountered
    for change run-prompt-dispatch-terminalizes, but there is no corresponding
    change command!

and — because this workflow keeps Temporal's default infinite retry rather than
failing fast — it did not die loudly. It zombified: the task looked alive, the
user's message sat undelivered, and the only visible symptom was silence
(2026-08-05, task ddc545bb).

This test reads the source rather than driving Temporal because the failure mode
is a REPLAY of history recorded by older code, which a fresh test environment
never has. Asserting on the shape is what a new signal handler will trip over.
"""
from __future__ import annotations

import ast
import pathlib

import pytest

_WORKFLOW = (
    pathlib.Path(__file__).resolve().parents[3]
    / "services/orchestrator/src/orchestrator_service/workflows/task_lifecycle.py"
)


def _signal_handlers() -> list[ast.AsyncFunctionDef]:
    tree = ast.parse(_WORKFLOW.read_text(encoding="utf-8"))
    handlers: list[ast.AsyncFunctionDef] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.AsyncFunctionDef):
            continue
        for deco in node.decorator_list:
            target = deco.func if isinstance(deco, ast.Call) else deco
            if (
                isinstance(target, ast.Attribute)
                and target.attr == "signal"
            ):
                handlers.append(node)
    return handlers


def _calls_named(node: ast.AST, name: str) -> bool:
    return any(
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == name
        for n in ast.walk(node)
    )


def _resolve(fn: ast.AsyncFunctionDef, tree: ast.Module) -> list[ast.AST]:
    """The handler plus every method it calls on ``self`` — an activity one hop
    down is still an activity this signal schedules."""
    bodies: list[ast.AST] = [fn]
    called = {
        n.func.attr
        for n in ast.walk(fn)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id == "self"
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name in called:
            bodies.append(node)
    return bodies


def test_the_workflow_file_is_where_we_think_it_is() -> None:
    assert _WORKFLOW.is_file()


def test_at_least_one_signal_handler_was_found() -> None:
    """A parser that silently matches nothing would make every assertion below
    vacuously true."""
    assert len(_signal_handlers()) >= 3


def test_submit_user_prompt_gates_everything_it_schedules() -> None:
    """The handler that grew a command, and the one this file exists for.

    It enqueued and nothing else for the whole life of the workflow, so EVERY
    live history has a bare signal event. Anything it schedules now has to be
    reachable only through a gate.
    """
    tree = ast.parse(_WORKFLOW.read_text(encoding="utf-8"))
    handler = next(
        h for h in _signal_handlers() if h.name == "submit_user_prompt"
    )
    bodies = _resolve(handler, tree)

    if not any(_calls_named(b, "execute_activity") for b in bodies):
        pytest.fail(
            "submit_user_prompt no longer schedules anything — if the "
            "interjection was removed, remove this test with it",
        )
    assert any(_calls_named(b, "patched") for b in bodies), (
        "submit_user_prompt schedules an activity with no workflow.patched(...) "
        "gate. Every history recorded before this change has no such event; "
        "replaying it here diverges, and this workflow retries nondeterminism "
        "forever instead of failing — the task zombies rather than errors. "
        "See ADR-047 rule 1."
    )


def test_the_gate_is_checked_before_the_activity_is_scheduled() -> None:
    """A gate evaluated after the dispatch has already been scheduled gates
    nothing — Python's ``and`` short-circuit is what makes this correct, so the
    order of the operands is load-bearing."""
    src = _WORKFLOW.read_text(encoding="utf-8")
    gate = src.index("workflow.patched(HUMAN_INTERJECTION_PATCH)")
    call = src.index("await self._interject(")

    assert gate < call, "the patch gate must short-circuit before the dispatch"


def test_the_user_message_gate_is_checked_before_its_persist() -> None:
    """Same load-bearing order for the question-row persist: the gate must
    precede the call that schedules ``record_user_message``."""
    src = _WORKFLOW.read_text(encoding="utf-8")
    gate = src.index("workflow.patched(USER_MESSAGE_PERSIST_PATCH)")
    call = src.index("await self._persist_user_message_row(")

    assert gate < call, "the patch gate must precede the persist it guards"


#: The control-frame signals kept for REPLAY only. Deleting one (or emptying its
#: body) is silent: nothing calls them any more, so no test of new behaviour
#: breaks — the damage lands on histories recorded before 2026-08-20, days later,
#: as a zombied task rather than an error.
_REPLAY_ONLY_SIGNALS = ("cancel_turn", "answer_permission", "answer_question")


@pytest.mark.parametrize("name", _REPLAY_ONLY_SIGNALS)
def test_a_legacy_control_signal_still_schedules_its_dispatch(name: str) -> None:
    """These handlers are dead code that must keep working.

    New answers, decisions and cancels are dispatched by the orchestrator
    servicer, which is the only place that can return the AGENT's verdict to the
    caller (``orchestrator_service/agent_control.py``). But every history that
    ever received one of these signals contains the ``dispatch_to_agent``
    activity the handler scheduled. Removing the handler — the obvious cleanup
    once nothing calls it — makes the replay of those histories schedule nothing
    where history says an activity was scheduled. This workflow keeps Temporal's
    default infinite retry, so that does not fail loudly: it zombies a real
    task at roughly one workflow task per minute, and workspace tasks live for
    days.
    """
    tree = ast.parse(_WORKFLOW.read_text(encoding="utf-8"))
    handler = next(
        (h for h in _signal_handlers() if h.name == name), None,
    )
    assert handler is not None, (
        f"the @workflow.signal handler {name!r} is gone. It is replay-only and "
        f"nothing calls it, but histories recorded before 2026-08-20 replay "
        f"through it — see the module docstring."
    )
    bodies = _resolve(handler, tree)
    assert any(_calls_named(b, "execute_activity") for b in bodies), (
        f"{name} no longer schedules an activity. Histories that received this "
        f"signal recorded one; a replay that schedules nothing diverges, and "
        f"this workflow zombies on nondeterminism instead of failing."
    )
