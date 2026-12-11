"""The project rulebook reaches every agent once — not once per conversation, not twice at once.

Two properties that pull in opposite directions, which is why they are pinned together:

**Every reader gets it.** The marker used to be keyed by session, and a subagent shares its
parent's session id — so the first agent to receive the rulebook silenced it for every other
agent in the conversation. A subagent then worked with none of the project's MUST rules while
the log said the rulebook had been delivered. That is the enforcement half of the same leak the
per-agent split closes elsewhere.

**Nobody gets it twice.** The check is `[ ! -f "$RULES_MARKER" ]` and the write happens after
the fetch and the render, so two hooks firing together both see "not delivered", both fetch, and
both push the whole rulebook into the prompt. It is ~178 KB each time. The base already records
one observed double delivery whose cause was never established (marker written 20:22:23, gone by
20:22:39) — so the fix is not to explain that instance but to make the window unreachable: an
atomic `mkdir` claim, which the filesystem decides, not a check followed by an act.

A claim can outlive its owner (a killed hook, a full disk), so a stale one is TAKEN OVER rather
than trusted forever — otherwise one crash would stop the rulebook reaching that agent at all,
turning a duplicate-delivery bug into a no-delivery one.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
import weakref
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests.council_hooks_program import program_beside
from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks.context_program import FileContextServer
from tests.unit.test_hooks.program_place import place, rulebook_marker

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"
RULE_TEXT = "RULEBOOK-MARKER-a-rule-body-nobody-else-writes"


class _Stand:
    """The hook package in a sandbox and the program beside it, against a stand-in mcp-server whose
    rules route serves one canned rulebook and RECORDS each render: "delivered once" and "fetched
    once" are different claims, and the second is the one a duplicate-suppression must make."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.hooks = tmp_path / "hooks"
        shutil.copytree(HOOKS, self.hooks)
        self.state_root = tmp_path / "state"
        self.state_root.mkdir()
        self.session = "sess-" + uuid.uuid4().hex[:8]
        self.project_id = str(uuid.uuid4())
        self.project_name = f"aicouncil-rules-{self.project_id[:8]}"
        (self.hooks / "config.json").write_text(
            json.dumps({
                "api_url": "http://127.0.0.1:1", "api_token": "tok",
                "timeout": 10, "connect_timeout": 1, "retries": 1, "retry_delay": 1,
                "projects": {self.project_name: self.project_id},
            }),
            encoding="utf-8",
        )
        self.fetch_log = tmp_path / "fetches.log"
        rulebook = tmp_path / "rulebook.json"
        rulebook.write_text(
            json.dumps([
                {"name": "a-rule", "severity": "must", "description": RULE_TEXT,
                 "fqn": "convention/a-rule", "scope": "project"},
            ]),
            encoding="utf-8",
        )
        empty = tmp_path / "file-context.json"
        empty.write_text("{}", encoding="utf-8")
        self.council = FileContextServer(empty, asked=self.fetch_log, rulebook=rulebook)
        weakref.finalize(self, self.council.close)
        (tmp_path / "home").mkdir()
        self.tree = tmp_path / "checkout"
        self.tree.mkdir()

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
            },
        )
        return proc.stdout

    def claim(self, agent: str) -> Path:
        """The rulebook claim of this reader's current window — named by the program (7a)."""
        window = place("window", self.session, agent, str(self.tmp / "t.jsonl"),
                       env={**hook_isolation_env(), "AI_COUNCIL_STATE_ROOT": str(self.state_root)})
        marker = rulebook_marker(window, self.project_id)
        return marker.with_name(marker.name + ".claim")

    def fetches(self) -> int:
        if not self.fetch_log.exists():
            return 0
        return len([ln for ln in self.fetch_log.read_text(encoding="utf-8").splitlines() if ln])


@pytest.fixture
def stand(tmp_path: Path) -> _Stand:
    return _Stand(tmp_path)


def test_one_caller_gets_it(stand: _Stand) -> None:
    """The control. Everything below asserts that something happens at most once, and 'at most
    once' is also what a rulebook that never travels would produce."""
    assert RULE_TEXT in stand.run(None)
    assert stand.fetches() == 1


def test_the_same_caller_does_not_get_it_twice(stand: _Stand) -> None:
    assert RULE_TEXT in stand.run(None)
    assert RULE_TEXT not in stand.run(None)


def test_a_subagent_gets_its_own_copy(stand: _Stand) -> None:
    """A subagent is a different reader with a different context window: the rules its parent
    received are not in it. Keyed by session alone, this is where the rulebook stopped."""
    assert RULE_TEXT in stand.run(None), "control: the main agent gets it"
    assert RULE_TEXT in stand.run("ad4cfebcf6309a7d0"), (
        "the main agent's copy silenced the rulebook for a subagent — they share session_id, so "
        "a marker keyed by session alone hides every project MUST from every agent but the first"
    )


def test_two_agents_do_not_shadow_each_other(stand: _Stand) -> None:
    assert RULE_TEXT in stand.run("aaaaaaaaaaaaaaaaa")
    assert RULE_TEXT in stand.run("bbbbbbbbbbbbbbbbb")
    assert RULE_TEXT not in stand.run("aaaaaaaaaaaaaaaaa"), "…and each still gets it once"


def test_eight_at_once_deliver_it_once(stand: _Stand) -> None:
    """The race, driven rather than hoped for.

    `[ ! -f "$RULES_MARKER" ]` followed by a fetch, a render and only then the write is a
    check-then-act window wide enough to hold an HTTP request. Eight hooks entering it together
    all see "not delivered" and all push ~178 KB into the prompt.
    """
    with ThreadPoolExecutor(max_workers=8) as pool:
        outputs = list(pool.map(lambda _: stand.run("ad4cfebcf6309a7d0"), range(8)))

    delivered = [o for o in outputs if RULE_TEXT in o]
    assert len(delivered) == 1, (
        f"{len(delivered)} of 8 concurrent hooks delivered the whole rulebook. The marker is "
        f"written after the fetch, so a file test cannot close that window — the claim has to be "
        f"something the filesystem decides, like an atomic mkdir."
    )
    assert stand.fetches() == 1, (
        f"{stand.fetches()} fetches for one delivery: the claim must be taken BEFORE the request, "
        f"or eight hooks each pull the rulebook and seven throw it away"
    )


def test_a_stale_claim_is_taken_over(stand: _Stand) -> None:
    """A claim outliving its owner must not silence the rulebook for ever.

    A hook killed between claiming and delivering leaves the directory behind. Trusting it
    forever converts a duplicate-delivery bug into a never-delivered one, which is worse and
    quieter: the agent works without the project's MUST rules and nothing says so.
    """
    stale = stand.claim("ad4cfebcf6309a7d0")
    stale.mkdir(parents=True)
    os.utime(stale, (0, 0))  # 1970 — older than any grace period

    assert RULE_TEXT in stand.run("ad4cfebcf6309a7d0")


def test_a_fresh_claim_is_respected(stand: _Stand) -> None:
    """The control for the case above: a claim taken seconds ago belongs to a live run."""
    stand.claim("ad4cfebcf6309a7d0").mkdir(parents=True)

    assert RULE_TEXT not in stand.run("ad4cfebcf6309a7d0")
    assert stand.fetches() == 0, "a hook that could not claim must not fetch either"
