"""Context is suppressed for the FILE just delivered, not for everything beside it.

The skip existed to stop one physical file producing the same delivery twice in a second — an
agent that reads a file and immediately edits it fires this hook twice. It was keyed by the file's
DIRECTORY for two minutes, which is a different claim and a much larger one: `services/x/domain/`
holds a dozen modules whose knowledge, conventions and smells are unrelated, and the first one
touched silenced every other for the next two minutes.

That is the delivery failure this project already measured from the other end — an entry anchored
to `provisional.py` never reached three sessions that spent the night in `knowledge.py` — with the
suppression applied on purpose. The first file of a directory decided what the agent learned about
the rest of it.

Narrowing the key to the file makes the window's job precise, so the window shrinks with it: 60
seconds covers read-then-edit and nothing else. What stops the same RULE repeating is the
redelivery ledger (`conventions-delivered`, 20 minutes, per rule and per agent) — a different
mechanism with a different key, which is why this one no longer has to be wide enough to do both
jobs badly.
"""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from pathlib import Path

import pytest

from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks.context_program import RenderRoute, install_with_project, render
from tests.unit.test_hooks.program_place import place

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts/hooks/ai-council-conventions"
BODY = "CONTEXT-MARKER-a-body-nobody-else-writes"


class _Stand:
    """The context hook — on the program since HK-3.2 — in a sandbox, against a render route that
    serves one canned render and records the query it was asked with."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.hooks = HOOKS
        self.state_root = tmp_path / "state"
        self.state_root.mkdir()
        self.session = "sess-" + uuid.uuid4().hex[:8]
        self.project_id = str(uuid.uuid4())
        self.project_name = f"aicouncil-skip-{self.project_id[:8]}"
        self.program = install_with_project(tmp_path / "hooks-root", self.project_name, self.project_id)
        self.route = RenderRoute(render(BODY))
        (tmp_path / "home").mkdir()
        self.tree = tmp_path / "checkout"
        (self.tree / "services" / "x").mkdir(parents=True)
        for name in ("one.py", "two.py"):
            (self.tree / "services" / "x" / name).write_text("x = 1\n", encoding="utf-8")

    def urls(self) -> list[str]:
        return [path for path in self.route.asked if "hooks/file-context" in path]

    def window(self) -> Path:
        """The main reader's window directory, named by the program (the throttle lives there, 7a)."""
        return place("window", self.session, "", str(self.tmp / "t.jsonl"),
                     env={**hook_isolation_env(), "AI_COUNCIL_STATE_ROOT": str(self.state_root)})

    def run(self, rel: str, agent: str | None = None) -> str:
        body: dict[str, object] = {
            "hook_event_name": "PostToolUse",
            "session_id": self.session,
            "cwd": str(self.tree),
            "transcript_path": str(self.tmp / "t.jsonl"),
            "tool_name": "Read",
            "tool_input": {"file_path": str(self.tree / rel)},
        }
        if agent:
            body["agent_id"] = agent
            body["agent_type"] = "general-purpose"
        proc = subprocess.run(  # noqa: S603 — the program built from this tree
            [str(self.program), "--agent", "claude-code", "context"],
            input=json.dumps(body), capture_output=True, text=True, check=False, timeout=60,
            env={
                "HOME": str(self.tmp / "home"),
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                **hook_isolation_env(),
                "AI_COUNCIL_STATE_ROOT": str(self.state_root),
                "CLAUDE_PROJECT_DIR": str(self.tree),
                "AI_COUNCIL_PROJECT_NAME": self.project_name,
                "AI_COUNCIL_TOKEN": "tok",
                "AI_COUNCIL_URL": self.route.url,
                "AI_COUNCIL_MCP_URL": f"{self.route.url}/mcp",
                "AI_COUNCIL_RETRIES": "0",
                "AI_COUNCIL_TELEMETRY_ENABLED": "false",
            },
        )
        return proc.stdout


@pytest.fixture
def stand(tmp_path: Path) -> object:
    sandbox = _Stand(tmp_path)
    yield sandbox
    sandbox.route.close()


def test_one_file_gets_its_context(stand: _Stand) -> None:
    """The control. Every assertion below is about something being delivered or suppressed, and
    a hook that delivers nothing at all would satisfy half of them."""
    assert BODY in stand.run("services/x/one.py")


def test_the_same_file_twice_running_is_not_repeated(stand: _Stand) -> None:
    """What the skip is FOR: a read followed immediately by an edit of the same file."""
    assert BODY in stand.run("services/x/one.py")
    assert BODY not in stand.run("services/x/one.py")


def test_its_neighbour_in_the_same_directory_is_not_silenced(stand: _Stand) -> None:
    stand.run("services/x/one.py")

    assert BODY in stand.run("services/x/two.py"), (
        "the first file touched in a directory suppressed every other file in it for two "
        "minutes — their knowledge, rules and smells are different, so this is the anchored-"
        "elsewhere delivery failure applied deliberately"
    )


def test_a_subagent_is_not_silenced_by_its_parent(stand: _Stand) -> None:
    """The reader half: a subagent has its own context window and holds none of what the parent
    was shown, so 'already delivered' is a claim about one agent."""
    assert BODY in stand.run("services/x/one.py")
    assert BODY in stand.run("services/x/one.py", agent="ad4cfebcf6309a7d0")


def test_the_window_is_a_minute_not_two(stand: _Stand) -> None:
    """The key narrowed, so the window narrows with it — and the number is asserted where it is
    decided, by ageing the marker rather than by reading the source.

    A marker 90 seconds old is inside the old two-minute window and outside the new one.
    """
    assert BODY in stand.run("services/x/one.py")
    seen = stand.window() / "seen"
    marks = list(seen.iterdir())
    assert len(marks) == 1, f"one touched file, one mark — found {[p.name for p in marks]}"
    aged = int(marks[0].stat().st_mtime) - 90
    os.utime(marks[0], (aged, aged))

    assert BODY in stand.run("services/x/one.py")


class TestTheServerIsToldWhichAgentIsAsking:
    """The other half of the same identity, one hop out.

    The server keeps its own redelivery window — knowledge this reader was already handed,
    withheld for twenty minutes. Keyed by session alone it answers for the CONVERSATION, so a
    subagent inherits its parent's suppressions over material it has never seen. That key is
    fixed server-side, and this is the hop that has to carry the reader's name to it.
    """

    def test_a_subagent_is_named_on_the_wire(self, stand: _Stand) -> None:
        stand.run("services/x/one.py", agent="ad4cfebcf6309a7d0")

        assert stand.urls(), "control: the hook asked the server at all"
        assert "agent_id=ad4cfebcf6309a7d0" in stand.urls()[0]

    def test_the_main_agent_names_no_agent(self, stand: _Stand) -> None:
        stand.run("services/x/one.py")

        assert "agent_id=&" in stand.urls()[0], (
            "empty is the main agent, and it is SENT rather than omitted so the parameter "
            "list has one shape"
        )

    def test_an_id_that_is_not_a_name_costs_the_id_and_not_the_request(
        self, stand: _Stand,
    ) -> None:
        """It goes into a query string unencoded, so anything else would rewrite the URL —
        and a rewritten URL silently changes which file the context is about."""
        stand.run("services/x/one.py", agent="a&path=../../etc/passwd")

        url = stand.urls()[0]
        assert "agent_id=&" in url
        assert "passwd" not in url
