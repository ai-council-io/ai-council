"""Council's OpenClaw plugin hands each registered hook to the program and hands OpenClaw what it printed.

OpenClaw's native plugin is an object whose ``register(api)`` subscribes typed hooks with
``api.on(name, handler, opts)``; a handler gets ``(event, ctx)`` and returns its answer (measured on
2026.12.1, HK-7.35 part 12). The plugin sends the program one payload per hook, joins the
``prependContext`` of an event's hooks into one, keeps the workspace OpenClaw names to its turn hooks for
the tool hooks it does not name it to, and runs the hooks under ``plugin.setup`` once, at registration.

The plugin is driven as OpenClaw drives it: imported by node, ``register`` called with an ``api`` that
records the subscriptions, the handlers called with the events and contexts OpenClaw 2026.12.1 passed
(recorded, ``council-hooks/tests/payloads/openclaw``). The program is a stand-in that writes down its
arguments and its stdin and answers as told — the program's own answers are held by ``council-hooks/tests``.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

PLUGIN_DIR = Path(__file__).resolve().parents[3] / "scripts/hooks/ai-council-conventions/openclaw_plugin"

DRIVER = """
const plugin = (await import(process.argv[2])).default;
const handlers = {};
const options = {};
const on = (name, handler, opts) => { (handlers[name] ??= []).push(handler); options[name] = opts ?? null; };
plugin.register({ on });
const turn = { sessionId: "fix1", sessionKey: "agent:main:explicit:fix1", workspaceDir: "/work" };
const tool = { sessionId: "fix1", sessionKey: "agent:main:explicit:fix1", toolName: "write" };
const call = async (name, event, ctx) => {
  let answer;
  for (const handler of handlers[name] ?? []) answer = (await handler(event, ctx)) ?? answer;
  return answer ?? null;
};
const prepare = await call("agent_turn_prepare", { prompt: "do it", messages: [] }, turn);
const prompt = await call("before_prompt_build", { prompt: "do it", messages: [] }, turn);
const after = await call("after_tool_call",
  { toolName: "write", params: { path: "w.txt" }, result: { content: [] } }, tool);
const finalize = await call("before_agent_finalize", { stopHookActive: false }, turn);
await new Promise((resolve) => setTimeout(resolve, 300));
process.stdout.write(JSON.stringify({ subscribed: Object.keys(handlers).sort(), options, prepare, prompt,
                                      after, finalize }));
"""


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not on PATH: the plugin is JavaScript, run by OpenClaw's own runtime")
    return node


def _plugin(tmp_path: Path, hooks: dict[str, list[str]], answer: str = "") -> Path:
    """The plugin as the installer lays it out — its package in a directory of its own, the registration
    beside it — with a program that records each call to ``calls/`` and prints ``answer``."""
    calls = tmp_path / "calls"
    calls.mkdir()
    program = tmp_path / "council-hooks"
    (tmp_path / "answer.json").write_text(answer)
    program.write_text(f'#!/bin/sh\nf="{calls}/$(date +%s%N)-$$"\nprintf \'%s \' "$@" > "$f.args"\n'
                       f'cat > "$f.stdin"\ncat "{tmp_path}/answer.json"\n')
    program.chmod(0o755)
    package = tmp_path / "ai-council"
    shutil.copytree(PLUGIN_DIR, package)
    registration = {"program": str(program), "agent": "openclaw", "timeout_s": 5, "hooks": hooks}
    (package / "registration.json").write_text(json.dumps(registration))
    (tmp_path / "driver.mjs").write_text(DRIVER)
    return package / "index.js"


def _drive(tmp_path: Path, plugin: Path) -> dict:
    done = subprocess.run([_node(), str(tmp_path / "driver.mjs"), plugin.as_uri()],
                          capture_output=True, text=True, timeout=30, check=True)
    return json.loads(done.stdout)


def _calls(tmp_path: Path) -> list[tuple[str, dict]]:
    """Each finished call, in order: its arguments and the payload it read."""
    calls = sorted((tmp_path / "calls").glob("*.stdin"))
    return [((path.with_suffix(".args")).read_text().strip(), json.loads(path.read_text())) for path in calls]


def test_the_context_of_every_hook_reaches_openclaw_as_one_prepend(tmp_path: Path) -> None:
    answer = json.dumps({"prependContext": "AI Council: a notice"})
    plugin = _plugin(tmp_path, {"before_prompt_build": ["update-notice", "doc-reminder"]}, answer=answer)
    seen = _drive(tmp_path, plugin)
    assert seen["prompt"] == {"prependContext": "AI Council: a notice\n\nAI Council: a notice"}
    assert [args for args, _ in _calls(tmp_path)] == ["--agent openclaw update-notice",
                                                     "--agent openclaw doc-reminder"]


def test_a_tool_hook_names_the_workspace_its_turn_hooks_were_given(tmp_path: Path) -> None:
    plugin = _plugin(tmp_path, {"after_tool_call": ["knowledge-tree"]})
    _drive(tmp_path, plugin)
    [(_, payload)] = _calls(tmp_path)
    assert payload["hook_event_name"] == "after_tool_call"
    assert payload["session_id"] == "fix1"
    assert payload["cwd"] == "/work"
    assert payload["event"]["params"] == {"path": "w.txt"}


def test_hooks_under_plugin_setup_run_at_registration_and_are_no_subscription(tmp_path: Path) -> None:
    plugin = _plugin(tmp_path, {"plugin.setup": ["self-update"], "before_prompt_build": ["update-notice"]})
    seen = _drive(tmp_path, plugin)
    assert "plugin.setup" not in seen["subscribed"]
    calls = _calls(tmp_path)
    assert ("--agent openclaw self-update", "plugin.setup") in [(a, p["hook_event_name"]) for a, p in calls]


def test_each_subscription_is_given_time_for_all_its_hooks(tmp_path: Path) -> None:
    plugin = _plugin(tmp_path, {"before_prompt_build": ["update-notice", "doc-reminder", "agent-telemetry"]})
    seen = _drive(tmp_path, plugin)
    assert seen["options"]["before_prompt_build"] == {"timeoutMs": 3 * 5000 + 1000}


def test_what_the_program_does_not_answer_hands_openclaw_nothing(tmp_path: Path) -> None:
    plugin = _plugin(tmp_path, {"before_prompt_build": ["update-notice"], "before_agent_finalize": ["finish-analysis"]},
                     answer="not json")
    seen = _drive(tmp_path, plugin)
    assert seen["prompt"] is None
    assert seen["finalize"] is None


def test_a_revision_the_program_asks_for_is_handed_over_joined(tmp_path: Path) -> None:
    answer = json.dumps({"action": "revise", "reason": "check it"})
    plugin = _plugin(tmp_path, {"before_agent_finalize": ["finish-analysis", "knowledge-render-report"]},
                     answer=answer)
    seen = _drive(tmp_path, plugin)
    assert seen["finalize"] == {"action": "revise", "reason": "check it\n\ncheck it"}
