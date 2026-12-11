"""The rulebook marker means one thing — the rulebook went out — and the window can say so too.

A marker in the reader's window (`council-hooks/src/rulebook.rs`) answers "is the project rulebook
in this reader's window?". The delivery hook (`council-hooks deliver-to-agent`) fetches the rulebook
once, hands it over through a PreToolUse deny and writes the marker; `council-hooks completion-check`
reads the same marker to decide whether the checkpoint may leave the MUST bodies out. Two defects bent that answer.

**1. The marker was written for a delivery that carried no rulebook.** It went down whenever the
run delivered ANYTHING, and a run whose rulebook fetch failed, whose rulebook a neighbouring run
had claimed, or whose person had switched the rulebook off (ADR-149) still drained the queue.
The marker then said "delivered", the rulebook never came for the rest of the session, and the
checkpoint told the server `rules_delivered=1`. ADR-149 promises the opposite in so many words:
a switched-off rulebook is not marked, so switching it back on delivers it.

**2. The marker lived shorter than the window.** SessionEnd removes the session's state, while
`claude --resume` restores the transcript — rulebook included — under the same session id, so
the first tool call after a resume pushed the whole rulebook in again (35–180 KB). A marker lost
any other way (a write that failed, an idle session swept after two hours) did the same. The
window itself is the authority: the transcript records every delivery and every compaction, and
the KB gate already opens from it as a second signal. The rulebook now does the same.

The transcript records are built in the shape Claude Code writes them — measured on a live
transcript (client 2.1.283, 2026-09-28): a denial is a `user` record whose content block is an
erroring `tool_result` carrying `PreToolUse:<Tool> hook error: <the hook's reason>`, and a
compaction is a `system` record with `subtype: compact_boundary`. The reason itself is never
typed here: it is taken from the hook's own output.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
import weakref
from pathlib import Path

import pytest

from tests.council_hooks_program import program_beside
from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks.context_program import FileContextServer
from tests.unit.test_hooks.program_place import place, rulebook_marker

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"
RULE_TEXT = "RULEBOOK-MARKER-a-rule-body-nobody-else-writes"
QUEUED_TEXT = "QUEUED-ITEM-a-parked-render-nobody-else-writes"


class _Stand:
    """The hook package in a sandbox and the program beside it, against a stand-in mcp-server that
    serves the rulebook route held to the limits; every request of that route is a line of `fetch_log`."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.hooks = tmp_path / "hooks"
        shutil.copytree(HOOKS, self.hooks)
        self.state_root = tmp_path / "state"
        self.state_root.mkdir()
        self.session = "sess-" + uuid.uuid4().hex[:8]
        self.project_id = str(uuid.uuid4())
        self.project_name = f"aicouncil-marker-{self.project_id[:8]}"
        (self.hooks / "config.json").write_text(
            json.dumps({
                "api_url": "http://127.0.0.1:1", "api_token": "tok",
                "timeout": 10, "connect_timeout": 1, "retries": 1, "retry_delay": 1,
                "projects": {self.project_name: self.project_id},
            }),
            encoding="utf-8",
        )
        rulebook = tmp_path / "rulebook.json"
        rulebook.write_text(
            json.dumps([
                {"name": "a-rule", "severity": "must", "description": RULE_TEXT,
                 "fqn": "convention/a-rule", "scope": "project"},
            ]),
            encoding="utf-8",
        )
        self.rulebook_status = tmp_path / "rulebook.status"
        self.rulebook_status.write_text("200", encoding="utf-8")
        self.limits = tmp_path / "limits.json"
        self.set_limits()
        self.fetch_log = tmp_path / "fetches.log"
        empty = tmp_path / "file-context.json"
        empty.write_text("{}", encoding="utf-8")
        self.council = FileContextServer(empty, asked=self.fetch_log, limits=self.limits,
                                         rulebook=rulebook, rules_status=self.rulebook_status)
        weakref.finalize(self, self.council.close)
        (tmp_path / "home").mkdir()
        self.tree = tmp_path / "checkout"
        self.tree.mkdir()
        self.transcript = tmp_path / "transcript.jsonl"

    # -- the world -------------------------------------------------------------------------

    def set_limits(self, **limits: int | None) -> None:
        self.limits.write_text(json.dumps({k: limits.get(k) for k in (
            "rules_per_prompt", "rulebook_at_start", "file_conventions", "file_knowledge",
            "session_total", "knowledge_redelivery_minutes",
        )}), encoding="utf-8")

    def rulebook_fails(self) -> None:
        self.rulebook_status.write_text("500", encoding="utf-8")

    def rulebook_works(self) -> None:
        self.rulebook_status.write_text("200", encoding="utf-8")

    def agent_dir(self) -> Path:
        """Asked of the program itself, so the test cannot drift from the hooks."""
        return place("agent", self.session, "", env=self._env())

    def transcript_of(self, agent: str = "") -> Path:
        """The reader's own transcript: a subagent's sits in `<session>/subagents/`, as the client keeps it."""
        if not agent:
            return self.transcript
        path = self.transcript.with_suffix("") / "subagents" / f"agent-{agent}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def marker(self, agent: str = "") -> Path:
        """Asked of the program too: the marker lives in the reader's current WINDOW (7a)."""
        window = place("window", self.session, agent, str(self.transcript), env=self._env())
        return rulebook_marker(window, self.project_id)

    def queue(self, text: str = QUEUED_TEXT) -> None:
        queue_dir = self.agent_dir() / "pending-delivery"
        queue_dir.mkdir(parents=True, exist_ok=True)
        (queue_dir / f"context-{uuid.uuid4().hex[:8]}").write_text(text, encoding="utf-8")

    def record_denial(self, reason: str, tool: str = "Read", agent: str = "") -> None:
        """Append the denial exactly as the client records it (see the module docstring)."""
        self._append({
            "type": "user",
            "message": {"role": "user", "content": [{
                "type": "tool_result",
                "content": f"PreToolUse:{tool} hook error: {reason}",
                "is_error": True,
                "tool_use_id": "toolu_" + uuid.uuid4().hex[:24],
            }]},
            "toolDenialKind": "permission-rule",
            "sessionId": self.session,
        }, agent)

    def record_compaction(self, agent: str = "") -> None:
        self._append({"type": "system", "subtype": "compact_boundary",
                      "content": "Conversation compacted", "level": "info",
                      "sessionId": self.session}, agent)
        # The main agent's compaction fires SessionStart(compact); a subagent's fires nothing.
        if not agent:
            self._lifecycle({"hook_event_name": "SessionStart", "source": "compact"})

    def end_session(self) -> None:
        self._lifecycle({"hook_event_name": "SessionEnd", "reason": "prompt_input_exit"})

    def _append(self, record: dict[str, object], agent: str = "") -> None:
        with self.transcript_of(agent).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _lifecycle(self, body: dict[str, object]) -> None:
        subprocess.run(  # noqa: S603
            [str(program_beside(self.hooks)), "--agent", "claude-code", "cleanup-dedup"],
            input=json.dumps({**body, "session_id": self.session,
                              "transcript_path": str(self.transcript)}),
            capture_output=True, text=True, check=False, timeout=60, env=self._env(),
        )

    # -- the hook --------------------------------------------------------------------------

    def _env(self) -> dict[str, str]:
        return {
            "HOME": str(self.tmp / "home"),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            **hook_isolation_env(),
            "AI_COUNCIL_STATE_ROOT": str(self.state_root),
            "CLAUDE_PROJECT_DIR": str(self.tree),
            "AI_COUNCIL_PROJECT_NAME": self.project_name,
            "AI_COUNCIL_TOKEN": "tok",
            "AI_COUNCIL_API_TOKEN": "tok",
            "AI_COUNCIL_URL": "http://127.0.0.1:1",
            "AI_COUNCIL_MCP_URL": self.council.mcp_url,
            "AI_COUNCIL_RETRIES": "0",
            "AI_COUNCIL_TELEMETRY_ENABLED": "false",
            # A fresh read of the limits on every call, so a switch takes effect on the next one.
            "AI_COUNCIL_DELIVERY_LIMITS_TTL_S": "0",
        }

    def run(self, agent: str = "") -> str:
        """One tool call through the delivery hook; the reason it handed over, or ''.

        A subagent's payload carries its PARENT's `transcript_path` and its own `agent_id`
        (measured, `knowledge/note/727c3d5539134da08e0dfa745250470c`).
        """
        body = {
            "hook_event_name": "PreToolUse",
            "session_id": self.session,
            "cwd": str(self.tree),
            "transcript_path": str(self.transcript),
            "tool_name": "Read",
            "tool_input": {"file_path": str(self.tree / "x.py")},
            **({"agent_id": agent, "agent_type": "Explore"} if agent else {}),
        }
        proc = subprocess.run(  # noqa: S603
            [str(program_beside(self.hooks)), "--agent", "claude-code", "deliver-to-agent"],
            input=json.dumps(body), capture_output=True, text=True, check=False, timeout=60,
            env=self._env(),
        )
        if not proc.stdout.strip():
            return ""
        return str(json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecisionReason"])

    def fetches(self) -> int:
        if not self.fetch_log.exists():
            return 0
        return len([ln for ln in self.fetch_log.read_text(encoding="utf-8").splitlines() if ln])


@pytest.fixture
def stand(tmp_path: Path) -> _Stand:
    return _Stand(tmp_path)


# ---------------------------------------------------------------------------------------------
# 1. The marker is written for the rulebook, not for whatever else travelled with it
# ---------------------------------------------------------------------------------------------


def test_control_a_delivery_carrying_the_rulebook_marks_it(stand: _Stand) -> None:
    """Everything below asserts a marker is ABSENT, which a hook that never writes one would
    also satisfy — so first the case where it must be present."""
    stand.queue()
    reason = stand.run()
    assert RULE_TEXT in reason
    assert QUEUED_TEXT in reason
    assert stand.marker().exists()
    assert RULE_TEXT not in stand.run(), "…and the marker is what keeps it from coming twice"


def test_a_failed_fetch_does_not_mark_the_rulebook_delivered(stand: _Stand) -> None:
    stand.rulebook_fails()
    stand.queue()
    reason = stand.run()
    assert QUEUED_TEXT in reason, "control: the queue travels whatever happens to the rulebook"
    assert RULE_TEXT not in reason
    assert not stand.marker().exists(), (
        "the queue went out, the rulebook did not, and the marker said it had — so the rulebook "
        "is not fetched again for the rest of the session"
    )

    stand.rulebook_works()
    assert RULE_TEXT in stand.run(), "the rulebook never arrived after its one failed fetch"


def test_a_rulebook_a_neighbour_is_fetching_is_not_marked_by_this_run(stand: _Stand) -> None:
    """The run that claimed the rulebook owns its marker. If that run dies before delivering,
    a marker written by the neighbour that only carried the queue silences the rulebook."""
    # The claim sits beside the marker it guards, in the reader's window.
    claim = stand.marker().with_name(stand.marker().name + ".claim")
    claim.mkdir(parents=True)
    stand.queue()
    reason = stand.run()
    assert QUEUED_TEXT in reason
    assert RULE_TEXT not in reason, "control: a fresh claim belongs to a live run"
    assert not stand.marker().exists()

    claim.rmdir()  # the claiming run went away without delivering
    assert RULE_TEXT in stand.run()


def test_a_switched_off_rulebook_comes_back_after_a_queue_delivery(stand: _Stand) -> None:
    """ADR-149: 'a person who switches the rulebook back on mid-session is promised it'. The
    existing test of that promise drains an empty queue, which is the one case that worked."""
    stand.set_limits(rulebook_at_start=0)
    stand.queue()
    reason = stand.run()
    assert QUEUED_TEXT in reason
    assert RULE_TEXT not in reason
    assert not stand.marker().exists()

    stand.set_limits()
    assert RULE_TEXT in stand.run(), "switched back on, and it never came"


# ---------------------------------------------------------------------------------------------
# 2. The window is read from the transcript when the marker cannot answer
# ---------------------------------------------------------------------------------------------


def test_the_delivery_names_its_project(stand: _Stand) -> None:
    """What lets the transcript be read back: a rulebook delivery says whose rulebook it was.
    A session can move between projects, which is why the marker is keyed by project too."""
    assert stand.project_id in stand.run()


def test_a_resumed_session_is_not_sent_the_rulebook_again(stand: _Stand) -> None:
    reason = stand.run()
    assert RULE_TEXT in reason, "control: the first call delivers it"
    stand.record_denial(reason)
    stand.end_session()
    assert not stand.marker().exists(), "control: SessionEnd removed the session's state"

    assert RULE_TEXT not in stand.run(), (
        "the resumed window still holds the rulebook, and it was pushed in a second time"
    )
    # Asked, and not sent: the server answers first, because only it knows the person's limit on
    # the rulebook (HK-1.2); asking the window first would read the whole transcript on every call
    # of a session whose rulebook is switched off.
    assert stand.fetches() == 2, "control: the resumed window's call asked the server"
    assert stand.marker().exists(), (
        "the window's answer is written back, so the next call is a file test again"
    )


def test_after_a_compaction_the_rulebook_comes_back(stand: _Stand) -> None:
    """The control for the case above: a compaction empties the window, and a transcript
    reader that stopped at the delivery would keep the agent without rules until the end."""
    reason = stand.run()
    stand.record_denial(reason)
    stand.record_compaction()
    assert RULE_TEXT in stand.run()


def test_a_delivery_after_the_compaction_counts_again(stand: _Stand) -> None:
    reason = stand.run()
    stand.record_denial(reason)
    stand.record_compaction()
    again = stand.run()
    assert RULE_TEXT in again
    stand.record_denial(again)
    stand.end_session()
    assert RULE_TEXT not in stand.run(), "only the LAST window matters, and it holds the rulebook"


def test_another_project_s_rulebook_does_not_count(stand: _Stand) -> None:
    reason = stand.run()
    assert stand.project_id in reason, "precondition: the delivery names its project"
    stand.record_denial(reason.replace(stand.project_id, str(uuid.uuid4())))
    stand.end_session()
    assert RULE_TEXT in stand.run(), "a different project's rules were taken for this one's"


def test_a_quoted_mention_is_not_a_delivery(stand: _Stand) -> None:
    """Sessions that work on these hooks talk about the rulebook; only the hook's own denial is
    evidence. A failing command whose output quotes the phrase must not silence the rules."""
    reason = stand.run()
    stand.end_session()
    stand._append({
        "type": "user",
        "message": {"role": "user", "content": [{
            "type": "tool_result", "is_error": True, "tool_use_id": "toolu_x",
            "content": f"Exit code 1\ngrep: matched: {reason[:300]}",
        }]},
    })
    assert RULE_TEXT in stand.run()


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_a_marker_that_cannot_be_written_does_not_mean_every_call(stand: _Stand) -> None:
    """`MARKER NOT WRITTEN` used to mean the whole rulebook on every tool call for the rest of
    the session, as the log line itself warned. The transcript bounds that to one delivery."""
    directory = stand.agent_dir()
    directory.chmod(0o555)
    try:
        first = stand.run()
        assert RULE_TEXT in first, "control: the rulebook still goes out once"
        assert not stand.marker().exists(), "precondition: the marker really could not be written"
        stand.record_denial(first)
        assert RULE_TEXT not in stand.run(), "delivered again because a file could not be written"
    finally:
        directory.chmod(0o755)


# ---------------------------------------------------------------------------------------------
# 7a. A subagent's compaction fires no hook, and its window is emptied all the same
# ---------------------------------------------------------------------------------------------

SUBAGENT = "a1b2c3d4e5f6a7b8c"


def test_a_subagent_s_own_compaction_brings_its_rulebook_back(stand: _Stand) -> None:
    """Measured 2026-09-28: 24 of ~330 subagents compacted and made 279 tool calls afterwards, every
    one of them told by a marker from before that the rulebook was in a window that no longer held
    it. Nothing fires on a subagent's compaction; its own transcript records it."""
    main = stand.run()
    assert RULE_TEXT in main, "precondition: the main agent receives the rulebook"
    stand.record_denial(main)
    first = stand.run(SUBAGENT)
    assert RULE_TEXT in first, "precondition: the subagent receives its own copy"
    stand.record_denial(first, agent=SUBAGENT)
    assert RULE_TEXT not in stand.run(SUBAGENT), "control: not twice inside one window"
    stand.record_compaction(agent=SUBAGENT)
    assert RULE_TEXT in stand.run(SUBAGENT), (
        "the subagent's window was compacted and the rulebook did not come back — the marker "
        "outlived the window it described"
    )
    assert RULE_TEXT not in stand.run(), "the parent did not compact, and was sent the rulebook again"
