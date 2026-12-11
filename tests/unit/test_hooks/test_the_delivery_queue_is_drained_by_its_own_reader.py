"""The queue a render is parked in is the queue that gets drained — and a drain loses nothing.

Two properties, one file, because they are two halves of the same handover: the context hook
(`council-hooks context`) parks a render too large to print inline, and the delivery hook
(`council-hooks deliver-to-agent`) carries it to the agent through a PreToolUse deny. Nothing but
agreement on a directory name makes those two meet.

**1. Same reader, same queue.** The context hook parks under the calling AGENT's directory. A drain
that read the SESSION's queue would leave a subagent's render parked forever while handing the
main agent's parked text to whoever drained next — the same shape as the gate/marker handoff that
`test_the_gate_rearms_on_new_territory.py` pins.

**2. A drain deletes only what it carried.** Anything queued between the drain's last read and its
delete, or anything it could not read, is not delivered and must stay queued; deleting it destroys
the delivery UNREAD, silently.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from tests.council_hooks_program import program_beside
from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks.program_place import place

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"
AGENT_ID = "ad4cfebcf6309a7d0"


class _Stand:
    """The hook package in a sandbox, with its own state root and no network."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.hooks = tmp_path / "hooks"
        shutil.copytree(HOOKS, self.hooks)
        self.state_root = tmp_path / "state"
        self.state_root.mkdir()
        self.session = "sess-" + uuid.uuid4().hex[:8]
        self.project_id = str(uuid.uuid4())
        self.project_name = f"aicouncil-queue-{self.project_id[:8]}"
        (self.hooks / "config.json").write_text(
            json.dumps({
                "api_url": "http://127.0.0.1:1", "api_token": "tok",
                "timeout": 1, "connect_timeout": 1, "retries": 1, "retry_delay": 1,
                "projects": {self.project_name: self.project_id},
            }),
            encoding="utf-8",
        )
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        (self.bin / "curl").write_text("#!/bin/bash\nexit 7\n")
        (self.bin / "curl").chmod(0o755)
        (tmp_path / "home").mkdir()
        self.tree = tmp_path / "checkout"
        self.tree.mkdir()

    def dir_for(self, agent: str | None) -> Path:
        """Where this caller's state lives — asked of the program itself, never rebuilt here.

        Deriving the path in the test would let both sides drift together: the test would keep
        agreeing with a helper that had stopped agreeing with the hooks.
        """
        return place("agent", self.session, agent or "", env=self._places())

    def window_for(self, agent: str | None) -> Path:
        """Where this caller's WINDOW state lives (ledgers, throttle) — asked of the program too (7a)."""
        return place("window", self.session, agent or "", str(self.tmp / "t.jsonl"), env=self._places())

    def _places(self) -> dict[str, str]:
        return {**hook_isolation_env(), "AI_COUNCIL_STATE_ROOT": str(self.state_root)}

    def queue(self, agent: str | None, name: str, text: str) -> Path:
        queue_dir = self.dir_for(agent) / "pending-delivery"
        queue_dir.mkdir(parents=True, exist_ok=True)
        path = queue_dir / name
        path.write_text(text, encoding="utf-8")
        return path

    def run(self, agent: str | None) -> str:
        body = {
            "hook_event_name": "PreToolUse",
            "session_id": self.session,
            "cwd": str(self.tree),
            "transcript_path": str(self.tmp / "t.jsonl"),
            "tool_name": "Read",
            "tool_input": {"file_path": str(self.tree / "x.py")},
        }
        if agent:
            body["agent_id"] = agent
            body["agent_type"] = "general-purpose"
        proc = subprocess.run(  # noqa: S603
            [str(program_beside(self.hooks)), "--agent", "claude-code", "deliver-to-agent"],
            input=json.dumps(body), capture_output=True, text=True, check=False, timeout=60,
            env={
                "HOME": str(self.tmp / "home"),
                "PATH": f"{self.bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                **hook_isolation_env(),
                "AI_COUNCIL_STATE_ROOT": str(self.state_root),
                "CLAUDE_PROJECT_DIR": str(self.tree),
                "AI_COUNCIL_PROJECT_NAME": self.project_name,
                "AI_COUNCIL_TOKEN": "tok",
                "AI_COUNCIL_API_TOKEN": "tok",
                "AI_COUNCIL_URL": "http://127.0.0.1:1",
                # No network: every address the hooks know is a dead port.
                "AI_COUNCIL_MCP_URL": "http://127.0.0.1:1/mcp",
                "AI_COUNCIL_RETRIES": "0",
                "AI_COUNCIL_TELEMETRY_ENABLED": "false",
            },
        )
        return proc.stdout


@pytest.fixture
def stand(tmp_path: Path) -> _Stand:
    return _Stand(tmp_path)


class TestTheParkedRenderReachesItsOwnReader:
    def test_a_subagent_drains_the_queue_its_own_render_was_parked_in(
        self, stand: _Stand,
    ) -> None:
        stand.queue(AGENT_ID, "context-abc", "PARKED-FOR-THE-SUBAGENT")
        assert "PARKED-FOR-THE-SUBAGENT" in stand.run(AGENT_ID), (
            "the render was parked under the calling agent and the drain read somewhere else; "
            "nothing but a shared directory name joins the two hooks"
        )

    def test_the_main_agent_s_queue_is_not_handed_to_a_subagent(self, stand: _Stand) -> None:
        """The control. A drain that read the session's queue would pass the test above by
        accident on a stand where the two directories happened to coincide."""
        stand.queue(None, "context-main", "PARKED-FOR-THE-MAIN-AGENT")
        assert "PARKED-FOR-THE-MAIN-AGENT" not in stand.run(AGENT_ID)

    def test_the_main_agent_still_drains_its_own(self, stand: _Stand) -> None:
        stand.queue(None, "context-main", "PARKED-FOR-THE-MAIN-AGENT")
        assert "PARKED-FOR-THE-MAIN-AGENT" in stand.run(None)


class TestADrainDeletesOnlyWhatItCarried:
    # A file queued WHILE the drain works is the drain's to leave, not to delete. The program reads
    # its files itself, so nothing a test puts on PATH can reach that moment. It is held where the
    # moment can be reached, between the claim and the debt:
    # `council-hooks/tests/drain_parity.rs::a_file_queued_after_the_claim_is_left_for_the_next_drain`.

    def test_what_was_carried_is_gone(self, stand: _Stand) -> None:
        """The other half: a claimed file must NOT survive, or every tool call re-delivers it."""
        first = stand.queue(AGENT_ID, "first", "FIRST-ITEM")
        assert "FIRST-ITEM" in stand.run(AGENT_ID)
        assert not first.exists()

    @pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file whatever its mode")
    def test_an_item_that_could_not_be_read_stays_queued(self, stand: _Stand) -> None:
        """Only what reached the prompt is delivered.

        A claimed file that could not be read must not vanish as if it had been handed over, nor
        the rules it carries be recorded as held by a reader who never saw them.
        """
        good = stand.queue(None, "context-good", "READABLE-ITEM")
        bad = stand.queue(None, "context-bad", "UNREADABLE-ITEM")
        queue_dir = good.parent
        (queue_dir / ".reg-context-good").write_text("key-of-the-readable-rule\n", encoding="utf-8")
        (queue_dir / ".reg-context-bad").write_text("key-of-the-unread-rule\n", encoding="utf-8")
        bad.chmod(0)
        try:
            out = stand.run(None)
            assert "READABLE-ITEM" in out, "control: the readable item is delivered"
            assert bad.exists(), "the item nobody could read was destroyed as if delivered"
            ledger = stand.window_for(None) / "conventions-delivered"
            held = ledger.read_text(encoding="utf-8") if ledger.exists() else ""
            assert "key-of-the-readable-rule" in held, "control: delivered rules are recorded"
            assert "key-of-the-unread-rule" not in held, (
                "the rules of an item nobody read were recorded as delivered, so they are held "
                "back from the reader for the next twenty minutes"
            )
            assert (queue_dir / ".reg-context-bad").exists(), "its ledger must wait with it"
        finally:
            if bad.exists():
                bad.chmod(0o644)
