"""A workspace task registers the Council hooks it takes exactly as the installer registers them.

A task's Claude Code gets its hooks from the stand's `.claude/settings.json`, which
`claude_bridge.task_settings` writes; the agent's user has no global registration (ADR-223). So
the task's table is a second registry beside `HOOK_DEFS` in `scripts/install-hooks.sh`, and until
2026-11-12 nothing compared the two: `context.sh` stayed on PostToolUse for Read after `HOOK_DEFS`
moved it to PreToolUse, `reanalyze.sh` lost its `async`, and the drain of the delivery queue
(`deliver-to-agent.sh`) was never registered, so every context larger than the inline channel was
queued and never handed over (`knowledge/note/57064792b4d74f29bd652c2d94af208c`).

The expectation is derived from the other side of the seam: `HOOK_DEFS` is EXECUTED
(`test_hook_discipline._registrations`), and the task side is read off the settings the real
builder produces — not off the table the builder reads.
"""

from __future__ import annotations

import re
import tempfile
from collections import defaultdict
from functools import cache
from pathlib import Path

from claude_bridge import task_settings
from claude_bridge.task_settings import build_task_settings_json

from tests.unit.test_hooks.test_hook_discipline import _registrations

REPO = Path(__file__).resolve().parents[3]
#: The context hook as the installer and a task name it since HK-3.2: a subcommand of the program.
CONTEXT_HOOK = "council-hooks context"
DRAIN_HOOK = "council-hooks deliver-to-agent"
CONVENTIONS_DIR = REPO / "scripts" / "hooks" / "ai-council-conventions"

Shape = tuple[str, str, int, bool]  # event, matcher, timeout, async


def _installer_shapes() -> dict[str, set[Shape]]:
    shapes: dict[str, set[Shape]] = defaultdict(set)
    for r in _registrations():
        shapes[r.script].add((r.event, r.matcher or "", r.timeout, r.is_async))
    return dict(shapes)


@cache
def _hooks_root() -> Path:
    """A hooks root as a machine has it: the package (a link to this tree's), and the program beside
    it, which the builder registers a hook on only when it is there."""
    root = Path(tempfile.mkdtemp(prefix="task-hooks-"))
    (root / "ai-council-conventions").symlink_to(CONVENTIONS_DIR)
    program = root / task_settings.PROGRAM_DIR / task_settings.PROGRAM
    program.parent.mkdir()
    program.write_text("#!/bin/sh\n", encoding="utf-8")
    program.chmod(0o755)
    return root


def _hook_name(hook: dict[str, object], conventions: Path, program: Path) -> str | None:
    """The hook a settings entry runs, named as the installer names it — or None for an entry that is
    not the package's (the inline backgrounding refusal)."""
    command = str(hook["command"])
    if command == str(program):
        args = [str(a) for a in hook.get("args", [])]  # type: ignore[union-attr]
        assert args[:2] == ["--agent", "claude-code"], f"{args}: a task's hook on the program names Claude Code"
        return " ".join([task_settings.PROGRAM, *args[2:]])
    if command.startswith(f"{conventions}/"):
        return command.rsplit("/", 1)[-1]
    return None


def _task_shapes() -> dict[str, set[Shape]]:
    """What the real builder registers, per hook, read off its output."""
    conventions = _hooks_root() / "ai-council-conventions"
    program = _hooks_root() / task_settings.PROGRAM_DIR / task_settings.PROGRAM
    settings = build_task_settings_json(
        task_id="t-1", project_name="p", conventions_hooks_dir=str(conventions),
    )
    shapes: dict[str, set[Shape]] = defaultdict(set)
    for event, groups in settings["hooks"].items():
        for group in groups:
            for hook in group["hooks"]:
                name = _hook_name(hook, conventions, program)
                if name is not None:
                    shapes[name].add((event, group.get("matcher", ""), hook["timeout"], bool(hook.get("async"))))
    return dict(shapes)


def test_every_installer_hook_is_taken_or_left_out_with_a_reason() -> None:
    installer = set(_installer_shapes())
    taken = set(_task_shapes())
    left_out = set(task_settings.NOT_TAKEN_BY_TASKS)

    assert not taken & left_out, f"taken AND said to be left out: {sorted(taken & left_out)}"
    assert installer - taken - left_out == set(), (
        "registered by HOOK_DEFS, neither taken by a task nor left out with a reason: "
        f"{sorted(installer - taken - left_out)}"
    )
    assert left_out - installer == set(), (
        f"left out of tasks, but HOOK_DEFS no longer registers them: {sorted(left_out - installer)}"
    )
    for script, reason in task_settings.NOT_TAKEN_BY_TASKS.items():
        assert reason.strip(), f"{script} is left out of tasks with no reason"


def test_a_taken_hook_is_registered_in_the_installer_s_shape() -> None:
    installer = _installer_shapes()
    task = _task_shapes()
    for script, shapes in task.items():
        expected = installer.get(script, set())
        assert shapes == expected, (
            f"{script}: a task registers {sorted(shapes)}, HOOK_DEFS registers {sorted(expected)}"
        )


def test_every_registered_hook_is_a_file_of_the_package_or_a_hook_of_the_program() -> None:
    for name in _task_shapes():
        script, _, subcommand = name.partition(" ")
        if script == task_settings.PROGRAM:
            assert subcommand in _program_hooks(), f"a task registers {name}, which the program lacks"
        else:
            assert (CONVENTIONS_DIR / name).is_file(), f"a task registers {name}, which the package lacks"


def test_a_hook_on_the_program_is_left_out_when_the_program_is_not_beside_the_package(tmp_path: Path) -> None:
    (tmp_path / "ai-council-conventions").symlink_to(CONVENTIONS_DIR)
    settings = build_task_settings_json(conventions_hooks_dir=str(tmp_path / "ai-council-conventions"))
    commands = [h["command"] for groups in settings["hooks"].values() for g in groups for h in g["hooks"]]
    assert not [c for c in commands if c.endswith(f"/{task_settings.PROGRAM}")], commands
    with_program = build_task_settings_json(conventions_hooks_dir=_conventions_with_a_program(tmp_path / "with"))
    beside = [h["command"] for groups in with_program["hooks"].values() for g in groups for h in g["hooks"]]
    assert [c for c in beside if c.endswith(f"/{task_settings.PROGRAM}")], f"control: {beside}"


def _conventions_with_a_program(root: Path) -> str:
    """The package with a program beside it, as an install lays them out."""
    (root / "ai-council-conventions").mkdir(parents=True)
    program = root / task_settings.PROGRAM_DIR / task_settings.PROGRAM
    program.parent.mkdir()
    program.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    program.chmod(0o755)
    return str(root / "ai-council-conventions")


def _program_hooks() -> set[str]:
    """The hooks the program has, as its own command table names them (``council-hooks/src/cli.rs``)."""
    cli = (REPO / "council-hooks" / "src" / "cli.rs").read_text(encoding="utf-8")
    return set(re.findall(r'name: "([a-z-]+)",\s*kind: Kind::Hook', cli))


def test_a_task_that_queues_context_takes_the_drain_on_every_call_the_queue_names() -> None:
    """The context hook (`council-hooks context`) parks a context too large for the channel and tells
    the agent it "arrives with your next Read, Bash, Edit, MultiEdit or Write call". Only
    the delivery hook (`council-hooks deliver-to-agent`) hands it over; a task without it queues and never
    delivers, under a promise
    that it will."""
    task = _task_shapes()
    queue_writers = {m for (e, m, _t, _a) in task.get(CONTEXT_HOOK, set()) if e == "PreToolUse"}
    drain = {m for (e, m, _t, _a) in task.get(DRAIN_HOOK, set()) if e == "PreToolUse"}
    assert queue_writers, f"a task no longer takes {CONTEXT_HOOK} — then this test has nothing to hold"
    for matcher in queue_writers:
        for tool in matcher.split("|"):
            assert any(tool in d.split("|") for d in drain), (
                f"{CONTEXT_HOOK} queues on {tool}, and no drain runs on {tool} in a task"
            )
