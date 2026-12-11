"""Council's extension for pi and oh-my-pi hands the agent the text of EVERY hook of an event.

pi takes one answer per handler, and ``before_agent_start`` is the one event whose message reaches
the model (measured on pi 1.6.0 and oh-my-pi 19.1.0, ``knowledge/note/1f5c7484e7a340b8a58d3b78e2eed0bc``).
Two hooks speak there — ``update-notice`` and ``doc-reminder`` — so an extension that kept only the
last answer would drop the other's text without a word; ``update-notice`` is consumed when printed,
so the person's notice would be lost for good.

The extension is driven as the agent drives it: imported by node, given an object with ``on``, its
handler called with an event and a ``ctx``. The program is a stand-in that prints what each hook
would — the program's own answers are held by ``council-hooks/tests``.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

EXTENSION = Path(__file__).resolve().parents[3] / "scripts/hooks/ai-council-conventions/pi_extension/ai-council.js"

#: What the program prints for each hook on ``before_agent_start``: the shape of ``adapters/pi.rs``.
ANSWERS = {
    "update-notice": {"message": {"customType": "ai-council", "content": "replaced: x.sh", "display": False}},
    "doc-reminder": {"message": {"customType": "ai-council", "content": "store knowledge", "display": False}},
}

DRIVER = """
const ext = (await import(process.argv[2])).default;
const handlers = {};
ext({ on: (name, handler) => { handlers[name] = handler; } });
const ctx = { cwd: "/work", sessionManager: { getSessionId: () => "s-1" } };
const answer = await handlers[process.argv[3]]({ type: process.argv[3], prompt: "go" }, ctx);
process.stdout.write(JSON.stringify(answer ?? null));
"""


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not on PATH: the extension is JavaScript, run by the agent's own runtime")
    return node


def _plugin(tmp_path: Path, hooks: list[str], silent: tuple[str, ...] = ()) -> Path:
    """The extension as the installer lays it out, with a program that answers as ``ANSWERS`` says."""
    program = tmp_path / "council-hooks"
    cases = "\n".join(
        f"  {name}) printf '%s\\n' '{'' if name in silent else json.dumps(answer)}' ;;"
        for name, answer in ANSWERS.items()
    )
    program.write_text(f'#!/bin/sh\ncat >/dev/null\ncase "$3" in\n{cases}\n  *) ;;\nesac\n')
    program.chmod(0o755)
    plugin = tmp_path / "extensions" / "ai-council"
    plugin.mkdir(parents=True)
    shutil.copyfile(EXTENSION, plugin / "index.js")
    registration = {"program": str(program), "agent": "pi", "timeout_s": 5,
                    "hooks": {"before_agent_start": hooks}}
    (plugin / "registration.json").write_text(json.dumps(registration))
    (tmp_path / "driver.mjs").write_text(DRIVER)
    return plugin / "index.js"


def _answer(tmp_path: Path, index: Path) -> object:
    done = subprocess.run([_node(), str(tmp_path / "driver.mjs"), index.as_uri(), "before_agent_start"],
                          capture_output=True, text=True, timeout=30, check=True)
    return json.loads(done.stdout)


def test_two_hooks_that_speak_on_one_event_both_reach_the_agent(tmp_path: Path) -> None:
    index = _plugin(tmp_path, ["update-notice", "agent-telemetry", "doc-reminder"])
    answer = _answer(tmp_path, index)
    assert answer == {"message": {"customType": "ai-council", "content": "replaced: x.sh\n\nstore knowledge",
                                  "display": False}}, answer


def test_one_hook_that_speaks_is_handed_over_as_it_printed(tmp_path: Path) -> None:
    index = _plugin(tmp_path, ["update-notice", "doc-reminder"], silent=("doc-reminder",))
    assert _answer(tmp_path, index) == ANSWERS["update-notice"]


def test_no_hook_that_speaks_answers_nothing(tmp_path: Path) -> None:
    index = _plugin(tmp_path, ["update-notice", "doc-reminder"], silent=("update-notice", "doc-reminder"))
    assert _answer(tmp_path, index) is None
