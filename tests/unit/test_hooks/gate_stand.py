"""The world the KB-first gate reads, built on disk, and one real run of the gate against it —
`council-hooks kb-gate`, the program where an installation puts it (HK-3.2).

For tests that drive the gate itself rather than a model of it: a copy of the hook package, a
project the package resolves by name (no network), a HOME whose `~/.claude.json` registers the
ai-council server — without it the gate fails open and no refusal could be observed — and the
parent transcript a payload names, with its subagents' transcripts beside it, where the client
writes them.
"""

from __future__ import annotations

import functools
import importlib.util
import json
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

from tests.council_hooks_program import kb_gate
from tests.hook_invocation_gate import hook_isolation_env

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"
#: Where the delivery instrument lives: a tool of the checkout, not a file the hooks ship.
INTERNAL = REPO / "scripts" / "internal"
PROJECT = "a1000000-0000-4000-8000-00000000ab06"


class GateStand:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.hooks = tmp_path / "hooks"
        shutil.copytree(HOOKS, self.hooks, ignore=shutil.ignore_patterns("__pycache__"))
        self.proj = tmp_path / "proj"
        for rel in ("services/api/x.py", "node_modules/lib/index.js", "node_modules/lib/package.json",
                    "uv.lock", "generated/model.py", ".git/config"):
            (self.proj / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.proj / rel).write_text("x\n", encoding="utf-8")
        config = json.loads((self.hooks / "config.json").read_text(encoding="utf-8"))
        config.update({"api_url": "http://127.0.0.1:1", "projects": {self.proj.name: PROJECT}})
        (self.hooks / "config.json").write_text(json.dumps(config), encoding="utf-8")
        self.home = tmp_path / "home"
        (self.home / ".claude").mkdir(parents=True)
        (self.home / ".claude.json").write_text(json.dumps({"mcpServers": {"ai-council": {
            "type": "http", "url": "http://127.0.0.1:18090/mcp"}}}), encoding="utf-8")
        self.session = "sess-" + uuid.uuid4().hex[:8]
        self.parent = tmp_path / "transcripts" / f"{self.session}.jsonl"
        self.parent.parent.mkdir()
        self.parent.write_text("", encoding="utf-8")

    def subagent_transcript(self, agent_id: str) -> Path:
        """Where the client writes a subagent's own transcript: beside its parent's."""
        return self.parent.with_suffix("") / "subagents" / f"agent-{agent_id}.jsonl"

    @staticmethod
    def write(path: Path, *records: dict) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            for record in records:
                fh.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        return path

    def env(self, **extra: str) -> dict[str, str]:
        return {
            "PATH": "/usr/bin:/bin", "HOME": str(self.home),
            "CLAUDE_PROJECT_DIR": str(self.proj), "AI_COUNCIL_URL": "http://127.0.0.1:1",
            "AI_COUNCIL_TELEMETRY_ENABLED": "false",
            **hook_isolation_env(), **extra,
        }

    def run(self, tool: str, tool_input: dict, *, agent_id: str = "", agent_type: str = "",
            **env: str) -> dict:
        """One PreToolUse through the real gate: its hookSpecificOutput, or {} when it said nothing."""
        body = {
            "hook_event_name": "PreToolUse", "session_id": self.session,
            "transcript_path": str(self.parent), "cwd": str(self.proj),
            "tool_name": tool, "tool_input": tool_input,
        }
        if agent_id:
            body.update({"agent_id": agent_id, "agent_type": agent_type or "general-purpose"})
        proc = subprocess.run(  # noqa: S603
            kb_gate(self.hooks),
            input=json.dumps(body), capture_output=True, text=True, check=False, timeout=60,
            cwd=str(self.proj), env=self.env(**env),
        )
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)["hookSpecificOutput"] if proc.stdout.strip() else {}


def refused(out: dict) -> bool:
    return out.get("permissionDecision") == "deny"


def _gate_mark() -> str:
    source = (REPO / "council-hooks" / "src" / "hooks" / "kb_gate.rs").read_text(encoding="utf-8")
    found = re.search(r'^pub const PHRASE: &str = "([^"]+)";', source, re.M)
    assert found, "council-hooks/src/hooks/kb_gate.rs no longer defines PHRASE — the gate's sentence has moved"
    return found.group(1)


#: The sentence the gate is recognised by, in the transcript and by a reader of its text — as the
#: program defines it.
GATE_MARK = _gate_mark()


@functools.cache
def _instrument() -> Any:  # noqa: ANN401 — a module loaded from a path
    spec = importlib.util.spec_from_file_location("delivery_audit_for_gate_stand", INTERNAL / "delivery_audit.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def carrier(reason: str) -> str:
    """A refusal's own text, its provenance header stepped over — read by the instrument
    (`delivery_audit.carrier`), whose copy of the program's rule
    `test_a_refusal_names_its_own_sender.py` runs on the real refusals."""
    return str(_instrument().carrier(reason))


def gate_refused(reason: str) -> bool:
    """Did the KB-first gate refuse, judged the way the readers of a refusal judge it?

    The gate's sentence is not the first line of the refusal: every refusal opens with a
    provenance header naming the hook that sent it, because a subagent read a headerless refusal
    as a prompt injection (`knowledge/note/2b8178b5a9644927a1ecf9df6078fcce`). So the header is
    stepped over (`carrier`), and the sentence must open what is left — a `GATE_MARK` found further
    down would be the gate's text quoted by the material it carries.
    """
    return carrier(reason).startswith(GATE_MARK)


def read_of(path: Path | str) -> dict:
    return {"file_path": str(path)}


def bash(command: str) -> dict:
    return {"command": command}
