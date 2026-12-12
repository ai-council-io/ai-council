"""Every hook a subagent can reach must keep its per-conversation state out of the shared path.

The population is DERIVED, twice over, and neither half is a list anybody maintains:

* which hooks exist and on which events — by EXECUTING ``HOOK_DEFS`` (the installer's own table),
  never by matching it. A regex over that table missed three hooks while this file was being
  written — the knowledge-base marker, knowledge provenance and the session link, all three
  reachable by a subagent — and the marker is the hook the project already recorded as invisible
  to exactly that mistake.
* which events a subagent produces — measured on 6184 payloads from the hook log, 87 of them
  from subagents (``knowledge/note/727c3d5539134da08e0dfa745250470c``): ``PreToolUse`` and
  ``PostToolUse``, and nothing else. So a hook on ``Stop`` / ``UserPromptSubmit`` /
  ``SessionStart`` is main-agent-only BY CONSTRUCTION, not by anyone's decision, and this file
  asserts that too — if a subagent ever reaches one, the split it assumes has moved.

What is checked: run a hook with a subagent payload, and every path it creates under the
session's directory must be under ``agents/<agent_id>/`` — or carry a DECLARED reason for being
shared. An undeclared shared write is the defect this block exists to remove: context delivered
to one agent closing another's dedup, a rulebook marker set by one silencing the rest.

The declaration is deliberately a dict of reasons rather than a bare allow-list: an omission you
can read is a decision, and an omission you cannot is indistinguishable from an oversight.

**What this gate does NOT cover.** A hook only writes what this stand lets it reach. Offline,
with no queued delivery and no prior refusal, most of them exit before touching any state — so a
green case here means EITHER "keyed correctly" OR "never got that far", and the two are not
distinguished per case. `test_the_stand_reaches_the_state_writing_code` keeps that honest: if
the stand stops reaching the writers, it fails instead of going quietly green. Widening the stand —
a queued delivery for `council-hooks deliver-to-agent`, a recorded denial for `council-hooks
kb-gate` — would raise the covered fraction and is not done here.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from tests.hook_invocation_gate import hook_isolation_env

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_hook_discipline import _registrations  # noqa: E402 — derived population, same loader

from tests.council_hooks_program import command_for  # noqa: E402

# Events a subagent's turn actually produces. Measured, not assumed; see the module docstring.
SUBAGENT_EVENTS = frozenset({"PreToolUse", "PostToolUse"})

# A subagent id in the shape the log recorded: 17 hex characters.
AGENT_ID = "ad4cfebcf6309a7d0"

# Session-level paths a hook may still write WHILE a subagent is calling, each with the reason.
# Everything absent from here must live under `agents/<id>/`.
SHARED_BY_DESIGN: dict[str, str] = {
    "render-outbox": (
        "a fact about a DELIVERY, not about a conversation — a report must outlive the session "
        "that made it (`council-hooks/src/purge.rs` hands it to the next session's sender), or a "
        "delivery that happened is filed as one that did not"
    ),
    "render-parked": "the same, for a delivery still queued rather than shown",
    "tree-of-cwd": (
        "caches which git tree a DIRECTORY is in — a fact about the filesystem that every "
        "agent in the conversation would compute identically, so sharing it costs nothing and "
        "saves a `git rev-parse` per agent"
    ),
    "delivered-chars": (
        "the conversation's running count against the person's session total — the limit is "
        "set on the conversation, so every agent in it draws on one allowance (ADR-149)"
    ),
    "context-delivery-spent-announced": (
        "that the session total ran out is said ONCE per conversation, not once per agent"
    ),
    "telemetry-reported": (
        "whether THIS CONVERSATION's events reached Council — the sweep of an abandoned session "
        "files its end from this mark (`council-hooks/src/purge.rs`), and every agent in the "
        "conversation reports into the same session; a per-agent mark would leave the sweep "
        "unable to tell a reported conversation from one that never reached Council"
    ),
}


class _Stand:
    """The hook package in a sandbox: its own state root, its own HOME, a recording `curl`."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.hooks = tmp_path / "hooks"
        shutil.copytree(HOOKS, self.hooks)
        self.state_root = tmp_path / "state"
        self.state_root.mkdir()
        self.session = "sess-" + uuid.uuid4().hex[:8]
        self.project_id = str(uuid.uuid4())
        self.project_name = f"aicouncil-agents-{self.project_id[:8]}"
        (self.hooks / "config.json").write_text(
            json.dumps({
                "api_url": "http://127.0.0.1:1",
                "api_token": "tok",
                "timeout": 1, "connect_timeout": 1, "retries": 1, "retry_delay": 1,
                "projects": {self.project_name: self.project_id},
            }),
            encoding="utf-8",
        )
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        # Offline: every network call answers nothing, quickly. A hook that needs the server
        # still runs its state-writing preamble, which is what this gate reads.
        (self.bin / "curl").write_text("#!/bin/bash\nexit 7\n")
        (self.bin / "curl").chmod(0o755)
        self.tree = tmp_path / "checkout"
        self.tree.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.tree)], check=True, timeout=30)  # noqa: S607
        (self.tree / "mod.py").write_text("x = 1\n", encoding="utf-8")
        (tmp_path / "home").mkdir()

    def payload(self, event: str, *, agent: str | None) -> str:
        body = {
            "hook_event_name": event,
            "session_id": self.session,
            "cwd": str(self.tree),
            "transcript_path": str(self.tmp / "transcript.jsonl"),
            "tool_name": "Read",
            "tool_input": {"file_path": str(self.tree / "mod.py")},
        }
        if agent:
            body["agent_id"] = agent
            body["agent_type"] = "general-purpose"
        return json.dumps(body)

    def run(self, name: str, script: Path, event: str, *, agent: str | None) -> None:
        # The SANDBOX copy, never the repository's own file: `HOOK_DEFS` names the repo path,
        # and a hook run from there sources the repo's `config.json` — which does not know this
        # stand's synthetic project. The first cut of this gate did exactly that and every hook
        # exited at "no project_id" before writing a byte, so all twelve cases passed without
        # exercising anything. A hook on the program reads the sandbox's `config.json` the same way
        # (`program_beside`).
        command = command_for(script, tuple(name.split()[1:]), "claude-code", self.hooks)
        env = {
            "HOME": str(self.tmp / "home"),
            "PATH": f"{self.bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            **hook_isolation_env(),
            "AI_COUNCIL_STATE_ROOT": str(self.state_root),
            "CLAUDE_PROJECT_DIR": str(self.tree),
            "AI_COUNCIL_PROJECT_NAME": self.project_name,
            "AI_COUNCIL_API_TOKEN": "tok",
            "AI_COUNCIL_TOKEN": "tok",
            "AI_COUNCIL_URL": "http://127.0.0.1:1",
            "AI_COUNCIL_TELEMETRY_ENABLED": "false",
            "GIT_CEILING_DIRECTORIES": str(self.tmp),
        }
        subprocess.run(  # noqa: S603
            command,
            input=self.payload(event, agent=agent),
            capture_output=True, text=True, env=env, check=False, timeout=60,
        )

    def paths_under_session(self) -> set[str]:
        """Every path the hooks created inside this session's directory, relative to it."""
        session_dir = self.state_root / self.session
        if not session_dir.is_dir():
            return set()
        return {
            str(p.relative_to(session_dir))
            for p in session_dir.rglob("*")
        }


def _subagent_reachable() -> list[tuple[str, str, Path]]:
    """(hook name, event, file) for every registration a subagent can trigger — a bash script, or a
    hook on the program (its name is `council-hooks <subcommand>`)."""
    return sorted(
        {(reg.script, reg.event, reg.path) for reg in _registrations()
         if reg.event in SUBAGENT_EVENTS and (reg.on_program or reg.path.exists())},
    )


def _ids(case: tuple[str, str, Path]) -> str:
    return f"{case[0]}:{case[1]}"


def test_the_population_is_not_empty() -> None:
    """A gate whose subjects all vanished passes for the wrong reason.

    It also pins the split itself: if this number ever reaches every hook, `SUBAGENT_EVENTS`
    stopped being a real filter and the rest of this file proves nothing.
    """
    reachable = _subagent_reachable()
    every = {reg.script for reg in _registrations()}
    # Scripts and hooks on the program together: a hook moved onto the program stays in the
    # population (it was counted out, and the floor fell under the count, when the program's hooks
    # were left out as "not bash scripts of this tree").
    assert len(reachable) >= 8, reachable
    assert {name for name, _, _ in reachable} < every, (
        "some hooks must remain out of a subagent's reach, or the measurement behind this "
        "file has moved and the session-scoped half needs re-deciding"
    )


def test_the_stand_reaches_the_state_writing_code(tmp_path: Path) -> None:
    """The positive control, without which every case below passes for the wrong reason.

    The first cut of this file ran the hooks from the REPOSITORY while writing `config.json`
    into a sandbox copy, so every one of them exited at "no project_id" before writing a byte —
    twelve green cases over code that never ran. This asserts the opposite is true now: on a
    MAIN-agent payload the stand produces real session-level state, which is the very state the
    subagent cases then require to have moved.
    """
    wrote: dict[str, list[str]] = {}
    for name, event, script in _subagent_reachable():
        stand = _Stand(tmp_path / f"{name}-{event}")
        stand.run(name, script, event, agent=None)
        paths = sorted(stand.paths_under_session())
        if paths:
            wrote[f"{name}:{event}"] = paths

    assert len(wrote) >= 3, (
        f"only {len(wrote)} registration(s) reached their state-writing code: {wrote}.\n"
        f"The subagent cases below cannot fail on a hook that never writes, so this stand has "
        f"stopped measuring what the file claims."
    )


@pytest.mark.parametrize("case", _subagent_reachable(), ids=_ids)
def test_a_subagent_s_state_lands_under_its_own_directory(
    case: tuple[str, str, Path], tmp_path: Path,
) -> None:
    name, event, script = case
    stand = _Stand(tmp_path)

    stand.run(name, script, event, agent=AGENT_ID)

    stray = sorted(
        path for path in stand.paths_under_session()
        if not path.startswith("agents")
        and path.split("/")[0].partition(".")[0] not in SHARED_BY_DESIGN
    )
    assert not stray, (
        f"{name} on {event} wrote {stray} at the session level while a SUBAGENT was calling.\n"
        f"Every agent in the conversation shares that path — session_id is the parent's — so "
        f"whatever it answers ('seen', 'delivered', 'gate open') it answers for all of them.\n"
        f"Either key it under the agent's own directory (`window::agent_dir`), or declare it in "
        f"SHARED_BY_DESIGN with the reason it is a fact about something other than this "
        f"conversation."
    )
