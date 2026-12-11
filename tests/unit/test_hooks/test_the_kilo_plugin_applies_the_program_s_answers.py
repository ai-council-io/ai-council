"""Council's Kilo Code plugin hands each registered hook to the program and applies what it printed.

Kilo Code carries the opencode V1 plugin API: a plugin is a function returning hooks, each called with
``(input, output)`` and free to edit ``output``; the bus events (``session.created``, ``session.idle``)
come through one ``event`` hook (measured on CLI 7.8.40, HK-7.35 part 11). The plugin sends the program
one payload per hook, appends the ``parts`` it answered to the person's message (the channel that
reaches the model and stays in the history) and runs the hooks under ``plugin.setup`` once, when Kilo
loads it.

The plugin is driven as Kilo drives it: imported by node, its export called with a ``ctx``, its hooks
called with the arguments Kilo 7.8.40 passed (recorded, ``council-hooks/tests/payloads/kilo-code``).
The program is a stand-in that writes down its arguments and its stdin and answers as told — the
program's own answers are held by ``council-hooks/tests``.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[3] / "scripts/hooks/ai-council-conventions/kilo_plugin/ai-council.js"

DRIVER = """
const mod = await import(process.argv[2]);
const factories = Object.values(mod).filter((value) => typeof value === "function");
const hooks = await factories[0]({ directory: "/work", worktree: "/", project: { id: "global" } });
const parts = [{ type: "text", text: "do it", id: "prt_1", messageID: "msg_1", sessionID: "ses_1" }];
const message = { input: { sessionID: "ses_1", model: { providerID: "p", modelID: "m" } },
                  output: { message: { id: "msg_1" }, parts } };
const system = { input: { sessionID: "ses_1", model: {} }, output: { system: ["You are Kilo"] } };
const after = { input: { tool: "write", sessionID: "ses_1", callID: "c1", args: { filePath: "a.md" } },
                output: { title: "a.md", output: "Wrote file successfully.", metadata: {} } };
if (hooks["chat.message"]) await hooks["chat.message"](message.input, message.output);
const transform = hooks["experimental.chat.system.transform"];
if (transform) await transform(system.input, system.output);
if (hooks["tool.execute.after"]) await hooks["tool.execute.after"](after.input, after.output);
await hooks.event?.({ event: { type: "session.idle", properties: { sessionID: "ses_1" } } });
await hooks.event?.({ event: { type: "message.updated", properties: { sessionID: "ses_1" } } });
process.stdout.write(JSON.stringify({ hooks: Object.keys(hooks).sort(), parts: message.output.parts,
                                      system: system.output.system, after: after.output.output }));
"""


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not on PATH: the plugin is JavaScript, run by Kilo's own runtime")
    return node


def _plugin(tmp_path: Path, hooks: dict[str, list[str]], answer: str = "", program: Path | None = None) -> Path:
    """The plugin as the installer lays it out — one file in the plugin directory, its registration
    beside it — with a program that records each call to ``calls/`` and prints ``answer``."""
    calls = tmp_path / "calls"
    calls.mkdir()
    if program is None:
        program = tmp_path / "council-hooks"
        (tmp_path / "answer.json").write_text(answer)
        program.write_text(f'#!/bin/sh\nf="{calls}/$(date +%s%N)-$$"\nprintf \'%s \' "$@" > "$f.args"\n'
                           f'cat > "$f.stdin"\ncat "{tmp_path}/answer.json"\n')
        program.chmod(0o755)
    plugins = tmp_path / "plugin"
    plugins.mkdir()
    shutil.copyfile(PLUGIN, plugins / "ai-council.js")
    registration = {"program": str(program), "agent": "kilo-code", "timeout_s": 5, "hooks": hooks}
    (plugins / "ai-council.json").write_text(json.dumps(registration))
    (tmp_path / "driver.mjs").write_text(DRIVER)
    return plugins / "ai-council.js"


def _drive(tmp_path: Path, plugin: Path) -> dict:
    done = subprocess.run([_node(), str(tmp_path / "driver.mjs"), plugin.as_uri()],
                          capture_output=True, text=True, timeout=30, check=True)
    return json.loads(done.stdout)


def _calls(tmp_path: Path) -> list[tuple[str, dict]]:
    """Each finished call, in order: its arguments and the payload it read."""
    calls = sorted((tmp_path / "calls").glob("*.stdin"))
    return [((path.with_suffix(".args")).read_text().strip(), json.loads(path.read_text())) for path in calls]


def test_the_parts_the_program_answers_join_the_person_s_message_as_kilo_s_own(tmp_path: Path) -> None:
    answer = json.dumps({"parts": [{"type": "text", "text": "AI Council: a notice"}]})
    plugin = _plugin(tmp_path, {"chat.message": ["update-notice"]}, answer=answer)
    seen = _drive(tmp_path, plugin)
    assert seen["parts"][1] == {"type": "text", "text": "AI Council: a notice", "id": "prt_1c1",
                                "messageID": "msg_1", "sessionID": "ses_1"}
    assert len(seen["parts"]) == 2
    [(args, payload)] = _calls(tmp_path)
    assert args == "--agent kilo-code update-notice"
    assert payload == {"hook_event_name": "chat.message", "session_id": "ses_1", "cwd": "/work",
                       "event": {"sessionID": "ses_1", "model": {"providerID": "p", "modelID": "m"},
                                 "messageID": "msg_1", "parts": [{"type": "text", "text": "do it", "id": "prt_1",
                                                                  "messageID": "msg_1", "sessionID": "ses_1"}]}}


def test_each_registered_hook_runs_and_an_unregistered_one_is_not_handed_to_kilo(tmp_path: Path) -> None:
    hooks = {"plugin.setup": ["self-update"], "tool.execute.after": ["reanalyze"],
             "session.idle": ["finish-analysis"]}
    seen = _drive(tmp_path, _plugin(tmp_path, hooks))
    assert seen["hooks"] == ["event", "tool.execute.after"], "plugin.setup is the plugin's own moment"
    calls = _calls(tmp_path)
    assert [args for args, _ in calls] == ["--agent kilo-code self-update", "--agent kilo-code reanalyze",
                                           "--agent kilo-code finish-analysis"]
    assert calls[1][1]["event"] == {"tool": "write", "sessionID": "ses_1", "callID": "c1",
                                    "args": {"filePath": "a.md"}, "title": "a.md",
                                    "output": "Wrote file successfully."}
    assert calls[2][1] == {"hook_event_name": "session.idle", "session_id": "ses_1", "cwd": "/work",
                           "event": {"type": "session.idle", "sessionID": "ses_1", "directory": "/work"}}
    assert seen["after"] == "Wrote file successfully.", "an answer after a call is not applied"


def test_a_system_answer_reaches_one_model_call(tmp_path: Path) -> None:
    answer = json.dumps({"system": ["AI Council: for this call"]})
    seen = _drive(tmp_path, _plugin(tmp_path, {"experimental.chat.system.transform": ["x"]}, answer=answer))
    assert seen["system"] == ["You are Kilo", "AI Council: for this call"]


def test_a_missing_program_or_an_answer_that_is_not_json_leaves_kilo_s_event_as_it_was(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    missing.mkdir()
    seen = _drive(missing, _plugin(missing, {"chat.message": ["update-notice"]}, program=missing / "nope"))
    assert len(seen["parts"]) == 1
    garbled = tmp_path / "garbled"
    garbled.mkdir()
    seen = _drive(garbled, _plugin(garbled, {"chat.message": ["update-notice"]}, answer="not json"))
    assert len(seen["parts"]) == 1
