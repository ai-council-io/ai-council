"""The recall trigger speaks to ONE agent, so it must count that agent's words and no one else's.

The whole hook rests on a single distinction, measured: counting what was HANDED to an agent gives
2 % precision, counting what the agent SAID gives 75 %. A subagent's payload carries its PARENT's
`transcript_path` and its parent's `session_id` — measured, with no `agent_transcript_path` on a
tool event — so in a subagent the hook was counting somebody else's speech and calling it "your own
reasoning". That is the delivery-vs-attention confusion the hook exists to avoid, reintroduced
through the identity of the reader rather than through the kind of record.

Two halves, and they fail differently:

**The words.** A subagent has its own context window and holds none of the parent's reasoning. Told
"You have used `X` 12 times in your own reasoning" about a term it has never written, it is being
handed a false statement about itself — and the term is the parent's, so the recalled entry is
about whatever the parent was doing.

**The state.** `recall-pos`, `recall-offset`, `recall-counts`, `recall-shown` and `recall-met` were
keyed by session alone, so the parent and every subagent it spawned shared one reading position
over one file. Whichever ran first consumed the bytes; the others saw "transcript unchanged" and
went silent. The hook that fires most is the one that silences the rest, which is the exact shape
of the per-session-state defect one level down.
"""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import threading
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.council_hooks_program import program
from tests.hook_invocation_gate import hook_isolation_env, hook_path

REPO = Path(__file__).resolve().parents[3]
HOOK = REPO / "scripts/hooks/ai-council-conventions/recall-trigger.sh"

TERM = "provisional_until"
AGENT = "ad4cfebcf6309a7d0"
OTHER_AGENT = "bbbbbbbbbbbbbbbbb"

#: What the stub base answers, and what it was asked. Rebound per test by the fixture.
ANSWER: dict = {"results": []}
ASKED: list[str] = []


class _Base(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        ASKED.append(self.path)
        body = json.dumps(ANSWER).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002, N802 — base class spelling
        """Silence: the stub's access log would otherwise land in pytest's captured stderr."""


class _Stand:
    """The real hook against a real socket, with the state root and the transcript under tmp."""

    def __init__(self, tmp_path: Path, base_url: str) -> None:
        self.tmp = tmp_path
        self.base_url = base_url
        self.session = f"recall-agent-{uuid.uuid4()}"
        self.project_name = f"recall-proj-{uuid.uuid4().hex[:12]}"
        self.project_id = str(uuid.uuid4())
        self.state_root = tmp_path / "state"
        self.state_root.mkdir()
        # `hook_resolve_project` reads this cache before it asks the API — how the stand gets a
        # project id without touching the shared config.json. Asked of the library under the
        # stand's own root, which is where the hook will look for it.
        self.cache = hook_path(
            "hook_project_resolution_file", str(REPO), self.project_name,
            env={"AI_COUNCIL_STATE_ROOT": str(self.state_root)},
        )
        self.cache.write_text(self.project_id)
        self.transcript = tmp_path / "parent.jsonl"
        self.transcript.write_text("", encoding="utf-8")

    def cleanup(self) -> None:
        self.cache.unlink(missing_ok=True)

    def parent_says(self, term: str, times: int = 12) -> None:
        self.transcript.write_text(
            "\n".join(_say(f"about {term} again ({n})") for n in range(times)) + "\n",
            encoding="utf-8",
        )

    def subagent_says(self, agent: str, term: str, times: int = 12) -> None:
        own = self.tmp / "parent" / "subagents"
        own.mkdir(parents=True, exist_ok=True)
        (own / f"agent-{agent}.jsonl").write_text(
            "\n".join(_say(f"about {term} again ({n})") for n in range(times)) + "\n",
            encoding="utf-8",
        )

    def run(self, agent: str | None = None) -> str:
        payload: dict[str, object] = {
            "hook_event_name": "PreToolUse",
            "session_id": self.session,
            "transcript_path": str(self.transcript),
            "tool_name": "Bash",
            "tool_input": {"command": "ls"},
        }
        if agent:
            payload["agent_id"] = agent
            payload["agent_type"] = "general-purpose"
        proc = subprocess.run(  # noqa: S603
            [str(program()), "--agent", "claude-code", "recall-trigger"],
            input=json.dumps(payload), capture_output=True, text=True, check=False, timeout=60,
            env={
                **os.environ,
                **hook_isolation_env(),
                # The program reads its key beside the hooks root: a private one, never the machine's.
                "AI_COUNCIL_HOOKS_ROOT": str(self.state_root.parent / "hooks-root"),
                "AI_COUNCIL_URL": self.base_url,
                "AI_COUNCIL_PROJECT_NAME": self.project_name,
                "AI_COUNCIL_STATE_ROOT": str(self.state_root),
                "CLAUDE_PROJECT_DIR": str(REPO),
                "AI_COUNCIL_TELEMETRY_ENABLED": "false",
            },
        )
        assert proc.returncode == 0, (
            "a PreToolUse hook must never exit non-zero for its own reasons — that would BLOCK "
            f"the agent's tool call. stderr: {proc.stderr[:400]}"
        )
        return proc.stdout

    def session_files(self) -> list[str]:
        d = self.state_root / self.session
        return sorted(p.name for p in d.iterdir()) if d.is_dir() else []

    def agent_files(self, agent: str) -> list[str]:
        d = self.state_root / self.session / "agents" / agent
        return sorted(p.name for p in d.iterdir()) if d.is_dir() else []


def _say(text: str) -> str:
    """One assistant turn — the agent's OWN words."""
    return json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})


@pytest.fixture
def base() -> Iterator[str]:
    ANSWER["results"] = [{"title": "The provisional layer is not Draft Mode",
                          "fqn": f"proj::knowledge/decision/{uuid.uuid4().hex}", "score": 0.71}]
    ASKED.clear()
    server = http.server.HTTPServer(("127.0.0.1", 0), _Base)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def stand(tmp_path: Path, base: str) -> Iterator[_Stand]:
    s = _Stand(tmp_path, base)
    try:
        yield s
    finally:
        s.cleanup()


def test_the_main_agent_is_recalled_to_its_own_words(stand: _Stand) -> None:
    """The control. Every assertion below is about the hook staying SILENT, and silence is also
    what a hook that never speaks would produce."""
    stand.parent_says(TERM)

    out = stand.run()

    assert "[Recall]" in out
    assert TERM in out


def test_a_subagent_is_not_told_the_parent_s_words_are_its_own(stand: _Stand) -> None:
    stand.parent_says(TERM)

    out = stand.run(AGENT)

    assert out == "", (
        "the subagent was told it had used a term 12 times 'in your own reasoning' — the count is "
        "the parent's, taken from the parent's transcript, about whatever the parent was working "
        "on. A subagent holds none of that reasoning in its context window"
    )
    assert ASKED == [], "the base must not even be asked about a term this agent never used"


def test_a_subagent_is_recalled_to_its_own_words(stand: _Stand) -> None:
    """The other control: the subagent branch can speak at all, given a transcript of its own."""
    stand.parent_says("something_else_entirely")
    stand.subagent_says(AGENT, TERM)

    out = stand.run(AGENT)

    assert "[Recall]" in out
    assert TERM in out


def test_one_subagent_is_not_recalled_to_another_s_words(stand: _Stand) -> None:
    stand.subagent_says(AGENT, TERM)

    assert stand.run(OTHER_AGENT) == ""


def test_a_subagent_does_not_consume_the_parent_s_unread_transcript(stand: _Stand) -> None:
    """The state half, stated as the loss it causes.

    The reading position was keyed by session, and a subagent's payload carries the parent's
    session id and the parent's transcript path. So the subagent advanced the position over the
    parent's file, and the parent's own next run found "transcript unchanged — nothing new to
    read" and said nothing. Whichever hook fires first silences every other agent in the
    conversation.
    """
    stand.parent_says(TERM)

    stand.run(AGENT)
    out = stand.run()

    assert "[Recall]" in out, (
        "the subagent's run ate the parent's reading position: the parent's own words were "
        "already 'read' by another agent, so its recall went silent for the rest of the session"
    )


def test_each_agent_keeps_its_own_tally(stand: _Stand) -> None:
    """Where the files land, named — the mechanism behind the behaviour above.

    Asserted as well as the behaviour because the five files move together: a fix that re-keyed
    only the position would leave `recall-shown` shared, and one agent's line would then silence
    the same recollection for every other agent.
    """
    stand.parent_says(TERM)
    stand.subagent_says(AGENT, TERM)

    stand.run()
    stand.run(AGENT)

    for name in ("recall-pos", "recall-offset", "recall-counts", "recall-shown", "recall-met"):
        key = f"{name}-{stand.project_id}"
        assert key in stand.session_files(), f"the main agent's {name} belongs to the session"
        assert key in stand.agent_files(AGENT), (
            f"{name} is keyed by session alone, so the subagent shares the parent's {name}"
        )


def test_an_unusable_agent_id_is_not_read_as_the_main_agent(stand: _Stand) -> None:
    """"We cannot name this agent" and "this is the main agent" must not become one answer.

    The tempting shape is a fallback: the id is unusable, so read the conversation's own
    transcript. That hands a subagent the parent's speech again through the one door left open,
    and it opens exactly when something is already wrong with the payload.

    NOT asserted here, because the input cannot tell the versions apart: that a `..` in the id
    escapes the transcript folder. It does not — the id lands inside the `agent-<id>` component,
    so traversing out of it needs `agent-x` to EXIST as a directory, which a payload cannot
    arrange. The traversal guard earns its place on the STATE directory, where `mkdir -p` does
    create the components, and it is pinned there
    (`test_hook_state_is_keyed_by_agent_not_only_session.py::test_it_lands_in_a_named_bucket…`).
    """
    stand.parent_says(TERM)

    assert stand.run("x/../../../parent") == "", (
        "a malformed agent id fell back to the conversation's transcript: the subagent is told "
        "the parent's words are its own, which is the leak the scoping exists to close"
    )
