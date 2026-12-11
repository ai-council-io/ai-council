"""Council's opencode plugin runs the hooks registered under ``plugin.setup`` once, when opencode loads it.

opencode V2 hands a plugin no event at a session's start (measured on 2.3.2, HK-6.7), so the install was
never checked for a newer version on a machine where opencode is the only agent (HK-7.34). The one moment
the plugin has is its own load: opencode calls ``setup(ctx)`` when it starts. The plugin runs the hooks
under ``plugin.setup`` there — ``self-update`` — and does not wait for them: the program detaches its
work and leaves, and opencode's start must not depend on Council.

The plugin is driven as opencode drives it: imported by node, ``setup`` called with a ``ctx`` whose hook
registrars record what was registered. The program is a stand-in that writes down its arguments and its
stdin — the program's own answers are held by ``council-hooks/tests``.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[3] / "scripts/hooks/ai-council-conventions/opencode_plugin/ai-council.js"

DRIVER = """
const plugin = (await import(process.argv[2])).default;
const registered = [];
const registrar = (domain) => ({ hook: async (name) => { registered.push(`${domain}.${name}`); } });
const ctx = { location: { directory: "/work" }, session: registrar("session"),
              permission: registrar("permission"), tool: registrar("tool") };
await plugin.setup(ctx);
process.stdout.write(JSON.stringify(registered));
"""


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not on PATH: the plugin is JavaScript, run by opencode's own runtime")
    return node


def _plugin(tmp_path: Path, hooks: dict[str, list[str]], program: Path | None = None) -> Path:
    """The plugin as the installer lays it out, with a program that records each call to ``calls/``."""
    calls = tmp_path / "calls"
    calls.mkdir()
    if program is None:
        program = tmp_path / "council-hooks"
        program.write_text(f'#!/bin/sh\nf="{calls}/$$"\nprintf \'%s \' "$@" > "$f.args"\ncat > "$f.stdin"\n')
        program.chmod(0o755)
    plugin = tmp_path / "plugins" / "ai-council"
    plugin.mkdir(parents=True)
    shutil.copyfile(PLUGIN, plugin / "index.js")
    registration = {"program": str(program), "agent": "opencode", "timeout_s": 5, "hooks": hooks}
    (plugin / "registration.json").write_text(json.dumps(registration))
    (tmp_path / "driver.mjs").write_text(DRIVER)
    return plugin / "index.js"


def _setup(tmp_path: Path, index: Path) -> list[str]:
    done = subprocess.run([_node(), str(tmp_path / "driver.mjs"), index.as_uri()],
                          capture_output=True, text=True, timeout=30, check=True)
    return json.loads(done.stdout)


def _calls(tmp_path: Path) -> list[tuple[str, dict]]:
    """Each finished call: its arguments and the payload it read. node waits for its children."""
    calls = sorted((tmp_path / "calls").glob("*.stdin"))
    return [((path.with_suffix(".args")).read_text().strip(), json.loads(path.read_text())) for path in calls]


def test_the_setup_hooks_run_once_with_the_agent_named_and_the_directory_given(tmp_path: Path) -> None:
    index = _plugin(tmp_path, {"plugin.setup": ["self-update"], "session.prompt": ["agent-telemetry"]})
    registered = _setup(tmp_path, index)
    assert registered == ["session.prompt"], "plugin.setup is the plugin's own moment, not an opencode hook"
    assert _calls(tmp_path) == [("--agent opencode self-update",
                                 {"hook_event_name": "plugin.setup", "session_id": "", "cwd": "/work",
                                  "event": {}})]


def test_without_setup_hooks_loading_the_plugin_runs_nothing(tmp_path: Path) -> None:
    index = _plugin(tmp_path, {"session.prompt": ["agent-telemetry"]})
    assert _setup(tmp_path, index) == ["session.prompt"]
    assert _calls(tmp_path) == []


def test_a_missing_program_does_not_stop_opencode_loading_the_plugin(tmp_path: Path) -> None:
    index = _plugin(tmp_path, {"plugin.setup": ["self-update"], "session.prompt": ["agent-telemetry"]},
                    program=tmp_path / "no-such-program")
    assert _setup(tmp_path, index) == ["session.prompt"]
