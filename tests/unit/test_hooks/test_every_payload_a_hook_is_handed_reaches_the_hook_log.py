"""Every payload Claude Code hands a registered hook is written to the hook log by SOME hook, so the
corpus of the parity instrument (HK-2.3, ``tests/hook_parity``) grows for every hook before that hook
is moved into the program — and keeps growing when a matcher widens or a hook is added.

The writers are found by RUNNING each registered hook on a minimal payload of each (event, tool) it
takes (``tests/hook_parity/coverage.py``), not by grepping the source for where a hook logs its input:
``update-notice`` logs its input only while a notice waits. Claude Code hands every hook of an event the same
payload, so one writer per (event, tool) is enough.

What it does not see: a hook that logs its input only on a path a minimal payload does not reach
reads as not writing — this gate errs towards red. And it says nothing about how LONG the corpus
lives: the log rolls at 32 MB (``council-hooks/src/log.rs``); ``python -m tests.hook_parity corpus``
keeps what a reading found.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from tests.council_hooks_program import program
from tests.hook_parity import trees
from tests.hook_parity.coverage import Probe, input_writers, uncovered
from tests.hook_table import Registration, registrations


def _council_tool_names() -> tuple[str, ...]:
    """The MCP tool names a regex matcher over the Council server can match."""
    root = Path(__file__).resolve().parents[3]
    generator = root / "scripts" / "gen_skill_sections.py"
    spec = importlib.util.spec_from_file_location("gen_skill_sections_for_hook_log_gate", generator)
    assert spec is not None and spec.loader is not None, f"cannot load {generator}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return tuple(f"mcp__ai-council__{tool.name}" for tool in module.load_registry().tools)


def test_every_event_and_tool_a_hook_takes_is_logged_by_some_hook(tmp_path: Path) -> None:
    root = trees.with_program(trees.tree_copy(tmp_path / "tree"), program())
    table = registrations(root)
    known = _council_tool_names()
    writers = input_writers(root, table, tmp_path / "work", known)
    assert "council-hooks context" in writers[Probe("PreToolUse", "Read")], (
        "control: the context hook logs the Read it is handed"
    )
    assert "council-hooks update-notice" not in writers.get(Probe("UserPromptSubmit", ""), set()), (
        "control: update-notice logs its input only while a notice waits"
    )
    missing = uncovered(table, writers, known)
    assert not missing, (
        "no hook writes these payloads into the hook log, so the parity corpus can never hold one "
        "(event, tool -> the hooks that take it). Log the input in one of them (`HookLog::input` right "
        "after the hook reads its payload):\n" + "\n".join(f"  {p.event} {p.tool or '(any)'} -> {', '.join(s)}"
                                                  for p, s in missing.items())
    )


def test_a_probe_no_hook_writes_is_named_with_every_hook_that_takes_it() -> None:
    table = (
        Registration("PreToolUse", "Read|Grep", "kb-gate.sh", 10, False),
        Registration("PreToolUse", "Read", "context.sh", 35, False),
        Registration("Stop", "", "finish.sh", 5, True),
    )
    writers = {Probe("PreToolUse", "Read"): {"context.sh"}}
    assert uncovered(table, writers) == {
        Probe("PreToolUse", "Grep"): ("kb-gate.sh",),
        Probe("Stop", ""): ("finish.sh",),
    }
    assert uncovered(table, {**writers, Probe("PreToolUse", "Grep"): {"kb-gate.sh"},
                             Probe("Stop", ""): {"finish.sh"}}) == {}
