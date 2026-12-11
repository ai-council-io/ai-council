"""A Temporal heartbeat inside a loop is paced by a clock, never issued once per item (ADR-169).

Temporal's SDK keeps an activity's heartbeat details in a local queue of 1 000 (temporalio
1.31.0) and drains it only when the activity yields to the event loop. A loop whose iterations do
not yield — messages already buffered on a stream — fills it: `parse_project` beat once per
streamed file, and the review load world's 5 640 small files raised ``asyncio.QueueFull`` in one
second, failing the analysis with an empty cause.

The population is DERIVED: every ``activity.heartbeat(...)`` call in the services and packages
that sits inside a ``for``, ``async for`` or ``while``. Each must be in a loop that awaits a
pause of known length (``asyncio.sleep``, or ``asyncio.wait_for`` with a timeout) — a pulse on a
timer — and a loop over work items beats through
`ai_council_shared.pacing.Paced` instead, which this gate does not flag because it is not a
direct call.

**What it does NOT see.** A heartbeat handed down as a callback and called per item somewhere
else (the branch sweep's ``_beat``, called between awaited git processes) is not a direct call
inside a loop. Whether such a caller yields between items is a property of what it awaits, which
no AST walk can decide.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _is_timed_wait(node: ast.AST) -> bool:
    """An awaited pause of known length: ``asyncio.sleep(...)``, or ``asyncio.wait_for(...)``
    with a timeout — the analysis worker's pulse waits on its stop event for thirty seconds."""
    if not (isinstance(node, ast.Await) and isinstance(node.value, ast.Call)):
        return False
    call = node.value
    if not isinstance(call.func, ast.Attribute):
        return False
    if call.func.attr == "sleep":
        return True
    return call.func.attr == "wait_for" and (
        len(call.args) > 1 or any(k.arg == "timeout" for k in call.keywords)
    )


def _heartbeats_in_loops() -> list[tuple[str, int, bool]]:
    """(file, line, whether the enclosing loop awaits a timed pause) per heartbeat in a loop."""
    found: list[tuple[str, int, bool]] = []
    for base in (ROOT / "services", ROOT / "packages"):
        for path in base.rglob("*.py"):
            if "/tests/" in path.as_posix() or "proto-gen" in path.as_posix():
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            parents = {
                child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)
            }
            for node in ast.walk(tree):
                if not (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "heartbeat"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "activity"
                ):
                    continue
                loop = parents.get(node)
                while loop is not None and not isinstance(
                    loop, ast.For | ast.AsyncFor | ast.While | ast.FunctionDef | ast.AsyncFunctionDef,
                ):
                    loop = parents.get(loop)
                if not isinstance(loop, ast.For | ast.AsyncFor | ast.While):
                    continue
                timed = any(_is_timed_wait(inner) for inner in ast.walk(loop))
                found.append((path.relative_to(ROOT).as_posix(), node.lineno, timed))
    return found


def test_the_gate_sees_heartbeats_in_loops() -> None:
    """The population is not empty: the timed pulse loops are in it (clone, prepare, dispatch)."""
    assert len(_heartbeats_in_loops()) >= 5  # noqa: PLR2004


def test_every_heartbeat_in_a_loop_is_on_a_timer() -> None:
    per_item = [f"{file}:{line}" for file, line, timed in _heartbeats_in_loops() if not timed]
    assert not per_item, (
        "activity.heartbeat inside a loop that awaits no timed pause — one beat per item "
        "overflows the SDK's 1 000-entry heartbeat queue on a loop that never yields; pace it "
        f"with ai_council_shared.pacing.Paced: {per_item}"
    )
