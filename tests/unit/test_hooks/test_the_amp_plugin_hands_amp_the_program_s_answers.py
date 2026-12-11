"""Council's Amp plugin hands each registered hook to the program and hands Amp what it printed.

Amp's plugins export a default function given ``amp``; ``amp.on(event, handler)`` registers a handler, and
a request event (``agent.start``, ``tool.call``, ``tool.result``, ``agent.end``) takes the handler's
result as its answer (``@ampcode/plugin`` types, HK-7.35 part 10, HK-D24). The plugin sends the program
one payload per hook, joins the messages ``agent.start``'s hooks answered into one, hands ``agent.end``
the first answer given, adds what Amp's own helpers say a tool call does (``shell``, ``files``), and runs
the hooks under ``plugin.setup`` once, when Amp loads it.

The plugin is driven by node with a stand-in ``amp`` whose ``on`` records the handlers and whose helpers
answer as Amp's do for the call they are given; the run inside Amp's own plugin runtime is recorded in
``council-hooks/tests/payloads/amp``. The program is a stand-in that writes down its arguments and its
stdin and answers as told — the program's own answers are held by ``council-hooks/tests``.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[3] / "scripts/hooks/ai-council-conventions/amp_plugin/ai-council.js"

DRIVER = """
const plugin = (await import(process.argv[2])).default;
const handlers = {};
const amp = {
  system: { workspaceRoot: { fsPath: "/work" } },
  on: (name, handler) => { handlers[name] = handler; },
  helpers: {
    shellCommandFromToolCall: (e) =>
      e.tool === "shell_command" ? { command: e.input.command, dir: e.input.workdir } : null,
    filesModifiedByToolCall: (e) => e.tool === "create_file" ? [{ fsPath: e.input.path }] : null,
    filePathFromURI: (uri) => uri.fsPath,
  },
};
plugin(amp);
const thread = { id: "T-1" };
const answers = {};
if (handlers["agent.start"]) answers.start = await handlers["agent.start"]({ thread, message: "do it", id: 1 });
const shell = { thread, toolUseID: "t1", tool: "shell_command", input: { command: "make", workdir: "/work" } };
if (handlers["tool.result"]) answers.shell = await handlers["tool.result"]({ ...shell, status: "done", output: "ok" });
const create = { thread, toolUseID: "t2", tool: "create_file", input: { path: "/work/a.md", content: "x" } };
if (handlers["tool.result"]) await handlers["tool.result"]({ ...create, status: "done", output: "ok" });
const end = { thread, message: "do it", id: 1, status: "done", messages: [] };
if (handlers["agent.end"]) answers.end = await handlers["agent.end"](end);
process.stdout.write(JSON.stringify({ registered: Object.keys(handlers).sort(), answers }));
"""


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not on PATH: the plugin is JavaScript, run by Amp's own runtime")
    return node


def _plugin(tmp_path: Path, hooks: dict[str, list[str]], answers: dict[str, str] | None = None,
            program: Path | None = None) -> Path:
    """The plugin as the installer lays it out — one file in the plugins directory, its registration
    beside it — with a program that records each call to ``calls/`` and prints the answer named for its
    hook in ``answers``."""
    calls = tmp_path / "calls"
    calls.mkdir()
    if program is None:
        program = tmp_path / "council-hooks"
        for hook, text in (answers or {}).items():
            (tmp_path / f"answer-{hook}.json").write_text(text)
        program.write_text(f'#!/bin/sh\nf="{calls}/$(date +%s%N)-$$"\nprintf \'%s \' "$@" > "$f.args"\n'
                           f'cat > "$f.stdin"\nfor last; do :; done\n'
                           f'[ -f "{tmp_path}/answer-$last.json" ] && cat "{tmp_path}/answer-$last.json"\nexit 0\n')
        program.chmod(0o755)
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    shutil.copyfile(PLUGIN, plugins / "ai-council.js")
    registration = {"program": str(program), "agent": "amp", "timeout_s": 5, "hooks": hooks}
    (plugins / "ai-council.json").write_text(json.dumps(registration))
    (tmp_path / "driver.mjs").write_text(DRIVER)
    return plugins / "ai-council.js"


def _drive(tmp_path: Path, plugin: Path) -> dict:
    done = subprocess.run([_node(), str(tmp_path / "driver.mjs"), plugin.as_uri()],
                          capture_output=True, text=True, timeout=30, check=True)
    return json.loads(done.stdout)


def _calls(tmp_path: Path) -> list[tuple[str, dict]]:
    calls = sorted((tmp_path / "calls").glob("*.stdin"))
    return [((path.with_suffix(".args")).read_text().strip(), json.loads(path.read_text())) for path in calls]


def test_the_messages_of_agent_start_s_hooks_join_into_one(tmp_path: Path) -> None:
    hooks = {"agent.start": ["update-notice", "doc-reminder"]}
    answers = {"update-notice": json.dumps({"message": {"content": "a notice", "display": False}}),
               "doc-reminder": json.dumps({"message": {"content": "a reminder", "display": False}})}
    seen = _drive(tmp_path, _plugin(tmp_path, hooks, answers))
    assert seen["answers"]["start"] == {"message": {"content": "a notice\n\na reminder", "display": False}}
    assert [args for args, _ in _calls(tmp_path)] == ["--agent amp update-notice", "--agent amp doc-reminder"]


def test_a_hold_is_handed_to_agent_end_as_amp_s_continue(tmp_path: Path) -> None:
    hold = {"action": "continue", "userMessage": "[AI Council: the end of the turn was held]\nthe checklist"}
    hooks = {"agent.end": ["completion-check", "finish-analysis"]}
    seen = _drive(tmp_path, _plugin(tmp_path, hooks, {"completion-check": json.dumps(hold)}))
    assert seen["answers"]["end"] == hold
    [(_, payload), _] = _calls(tmp_path)
    assert payload == {"hook_event_name": "agent.end", "session_id": "T-1", "cwd": "/work",
                       "event": {"thread": {"id": "T-1"}, "message": "do it", "id": 1, "status": "done",
                                 "messages": []}}


def test_a_tool_event_carries_what_amp_s_helpers_say_the_call_does(tmp_path: Path) -> None:
    seen = _drive(tmp_path, _plugin(tmp_path, {"tool.result": ["reanalyze"], "plugin.setup": ["self-update"]}))
    assert seen["registered"] == ["tool.result"], "plugin.setup is the plugin's own moment"
    assert seen["answers"].get("shell") is None, "no answer: the tool's result stands"
    calls = _calls(tmp_path)
    assert [args for args, _ in calls] == ["--agent amp self-update", "--agent amp reanalyze",
                                           "--agent amp reanalyze"]
    assert calls[0][1] == {"hook_event_name": "plugin.setup", "session_id": "", "cwd": "/work", "event": {}}
    assert calls[1][1]["event"]["shell"] == {"command": "make", "dir": "/work"}
    assert calls[2][1]["event"]["files"] == ["/work/a.md"]


def test_a_missing_program_gives_amp_no_answer(tmp_path: Path) -> None:
    seen = _drive(tmp_path, _plugin(tmp_path, {"agent.start": ["update-notice"]}, program=tmp_path / "nope"))
    assert seen["answers"].get("start") is None
