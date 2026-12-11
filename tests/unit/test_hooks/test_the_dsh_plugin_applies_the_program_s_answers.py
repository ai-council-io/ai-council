"""Council's plugin for DeepSeek Harness hands each registered event to the program and applies its answers.

The plugin (``scripts/hooks/ai-council-conventions/dsh_plugin/ai-council.js``) is a Cordis plugin: dsh
imports it and calls ``apply(ctx)``, and each listener gets the event as dsh hands it — measured on
``@deepseek-ai/dsh`` 0.2.2-rc.5 (HK-6.8, ``knowledge/note/6df4fced99ac4bb2a2dedf155b3e5498``): a waterfall
``(event, next)`` on ``agent/pre-step`` and ``tools/pre-execute``, ``(exec, result, next)`` on
``tools/post-execute``, an ``agent.steer`` on ``agent/turn-stopping``. A message the plugin adds names its own
source kind: the session format refuses the retired ``plugin`` wrapper.

The plugin is driven as dsh drives it: imported by node, given a ``ctx`` with ``on``, its listeners called
with events of the recorded shape. The program is a stand-in that keeps what it was handed and prints what
each hook would — the program's own answers are held by ``council-hooks/tests/dsh_dialect.rs``.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

PLUGIN = Path(__file__).resolve().parents[3] / "scripts/hooks/ai-council-conventions/dsh_plugin/ai-council.js"

DRIVER = """
const plugin = await import(process.argv[2]);
const scene = process.argv[3];
const handlers = {};
plugin.apply({ on: (name, handler) => { handlers[name] = handler; } });
const steered = [];
const agent = { session: { header: { id: "session-1", cwd: "/work" } }, steer: (m) => steered.push(m) };
const user = { role: "user", source: { kind: "user" }, content: [{ type: "text", text: "do it" }] };
let out;
if (scene === "listeners") out = Object.keys(handlers).sort();
if (scene === "prompt") out = await handlers["agent/pre-step"]({ agent, messages: [user] },
  async () => ({ kind: "enter", messages: [user] }));
if (scene === "reject") out = await handlers["agent/pre-step"]({ agent, messages: [user] },
  async () => ({ kind: "reject" }));
if (scene === "deny") out = await handlers["tools/pre-execute"](
  { agent, name: "bash", arguments: { command: "ls" }, callId: "toolu_0" }, async () => ({ kind: "next" }));
if (scene === "after") out = await handlers["tools/post-execute"](
  { agent, name: "read", arguments: { file_path: "a.txt" }, callId: "toolu_1" },
  { isError: false, content: [{ type: "text", text: "1: one" }] },
  async () => ({ kind: "keep", additionalContexts: [{ id: "theirs" }] }));
if (scene === "stop") { await handlers["agent/turn-stopping"]({ agent }); out = steered; }
process.stdout.write(JSON.stringify(out ?? null));
"""

EVENTS = ("agent/created", "agent/pre-step", "tools/pre-execute", "tools/post-execute",
          "agent/turn-stopping", "agent/disposed")


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not on PATH: the plugin is JavaScript, run by DeepSeek Harness's own runtime")
    return node


def _plugin(tmp_path: Path, answers: dict[str, dict], events: tuple[str, ...] = EVENTS,
            program: Path | None = None) -> Path:
    """The plugin as the installer lays it out, with a program that keeps its stdin and answers per hook."""
    kept = tmp_path / "kept"
    kept.mkdir()
    if program is None:
        program = tmp_path / "council-hooks"
        cases = "\n".join(f"  {name}) printf '%s\\n' '{json.dumps(answer)}' ;;" for name, answer in answers.items())
        program.write_text(f'#!/bin/sh\ncat >"{kept}/$3.json"\ncase "$3" in\n{cases}\n  *) ;;\nesac\n')
        program.chmod(0o755)
    plugin = tmp_path / "ai-council-hooks" / "ai-council"
    plugin.mkdir(parents=True)
    shutil.copyfile(PLUGIN, plugin / "index.js")
    hooks = {event: list(answers) for event in events}
    registration = {"program": str(program), "agent": "deepseek-harness", "timeout_s": 5, "hooks": hooks}
    (plugin / "registration.json").write_text(json.dumps(registration))
    (tmp_path / "driver.mjs").write_text(DRIVER)
    return plugin / "index.js"


def _run(tmp_path: Path, index: Path, scene: str) -> Any:  # noqa: ANN401 — the JSON a scene printed
    done = subprocess.run([_node(), str(tmp_path / "driver.mjs"), index.as_uri(), scene],
                          capture_output=True, text=True, timeout=30, check=True)
    return json.loads(done.stdout)


def test_listeners_are_set_only_for_the_events_the_registration_names(tmp_path: Path) -> None:
    index = _plugin(tmp_path, {"update-notice": {}}, events=("agent/pre-step", "agent/disposed"))
    assert _run(tmp_path, index, "listeners") == ["agent/disposed", "agent/pre-step"]


def test_the_program_is_handed_the_event_under_dsh_s_names(tmp_path: Path) -> None:
    index = _plugin(tmp_path, {"update-notice": {}})
    _run(tmp_path, index, "prompt")
    handed = json.loads((tmp_path / "kept" / "update-notice.json").read_text())
    assert handed == {"hook_event_name": "agent/pre-step", "session_id": "session-1", "cwd": "/work",
                      "event": {"sources": ["user"], "prompt": "do it"}}
    _run(tmp_path, index, "after")
    handed = json.loads((tmp_path / "kept" / "update-notice.json").read_text())
    assert handed["event"] == {"name": "read", "arguments": {"file_path": "a.txt"}, "callId": "toolu_1",
                               "isError": False, "result": "1: one"}


def test_every_hook_s_context_joins_the_step_as_one_message_of_council_s_own_source(tmp_path: Path) -> None:
    index = _plugin(tmp_path, {"update-notice": {"context": "replaced: x"}, "agent-telemetry": {},
                               "doc-reminder": {"context": "store knowledge"}})
    answer = _run(tmp_path, index, "prompt")
    assert answer["kind"] == "enter"
    first, ours = answer["messages"]
    assert first["source"] == {"kind": "user"}
    assert ours["role"] == "user" and ours["source"] == {"kind": "ai-council"} and ours["id"]
    assert ours["content"] == [{"type": "text", "text": "replaced: x\n\nstore knowledge"}]


def test_a_step_the_agent_does_not_enter_is_left_as_it_decided(tmp_path: Path) -> None:
    index = _plugin(tmp_path, {"update-notice": {"context": "replaced: x"}})
    assert _run(tmp_path, index, "reject") == {"kind": "reject"}


def test_a_tool_s_answer_gets_the_context_before_what_others_added(tmp_path: Path) -> None:
    index = _plugin(tmp_path, {"knowledge-tree": {"context": "kept in the tree"}})
    answer = _run(tmp_path, index, "after")
    assert answer["kind"] == "keep"
    ours, theirs = answer["additionalContexts"]
    assert ours["content"] == [{"type": "text", "text": "kept in the tree"}] and theirs == {"id": "theirs"}


def test_a_refusal_denies_the_call_with_its_reason_and_silence_lets_it_go(tmp_path: Path) -> None:
    index = _plugin(tmp_path, {"kb-gate": {"deny": "ask the knowledge base first"}})
    assert _run(tmp_path, index, "deny") == {"kind": "deny", "reason": "ask the knowledge base first"}
    quiet = tmp_path / "quiet"
    quiet.mkdir()
    assert _run(quiet, _plugin(quiet, {"kb-gate": {}}), "deny") == {"kind": "next"}


def test_a_hold_steers_the_turn_on_with_its_text(tmp_path: Path) -> None:
    index = _plugin(tmp_path, {"completion-check": {"steer": "finish the checklist"}})
    (steered,) = _run(tmp_path, index, "stop")
    assert steered["content"] == [{"type": "text", "text": "finish the checklist"}]
    assert steered["source"] == {"kind": "ai-council"}


def test_a_program_that_is_missing_changes_nothing_and_throws_nothing(tmp_path: Path) -> None:
    index = _plugin(tmp_path, {"update-notice": {"context": "x"}}, program=tmp_path / "no-such-program")
    answer = _run(tmp_path, index, "prompt")
    assert answer == {"kind": "enter", "messages": [{"role": "user", "source": {"kind": "user"},
                                                     "content": [{"type": "text", "text": "do it"}]}]}
    assert _run(tmp_path, index, "deny") == {"kind": "next"}
