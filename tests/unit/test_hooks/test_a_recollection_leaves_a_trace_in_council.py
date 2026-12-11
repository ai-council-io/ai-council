"""A recollection the hook offered leaves a row in Council — and only when it was offered.

The recall hook (`council-hooks recall-trigger`) works: when the agent has named a subject several
times in its OWN words and the base holds an entry on it, the hook says so. The hint reached the model through
`additionalContext` and NOWHERE else: Claude Code does not print it to the person,
`/knowledge-similar` writes no telemetry, `client_hook_event` held no recall row, and MCP Live
therefore could not show one. Measured 2026-10-14 — a working recall and a mechanism that never
fires looked identical to an operator, which the convention
`admin-observability-lives-in-the-council-ui` forbids.

## The two things these tests are actually about

**1. The row exists only where the hint did.** A recall has four outcomes and only one of them
is a recollection: the entry was already met, the term stepped aside, the base answered nothing,
or a hint went out. Filing a row for any of the first three would make the panel count
CONSIDERATIONS as recollections — the same defect as a delivery event emitted when a response is
built rather than when a reader gets it (21 % of those were provable ghosts).

**2. The row carries no term.** The word is one the AGENT typed in its own reasoning, so it is
project content in the sense the telemetry contract forbids. The identifier rule already refuses
a branch name OUTRIGHT, rather than hashing it, because a free-text token routinely carries a
customer's name or a ticket id; a recall term is drawn from freer text than a branch name is.
These tests hold that absence by asserting on the body the hook WRITES, not on a fixture of it.

## Why the hook files and does not send

The hook is INJECTED — the agent waits for the hint — and the hook-discipline convention forbids
a hook that is half injected and half fire-and-forget. So the awaited hook FILES a complete body
and the telemetry hook (the program's `agent-telemetry` since HK-3.1), which is `async` and
detaches anyway, posts it on `PostToolUse` of the same tool call. That is the arrangement
the context hook uses for its render reports. The last test here drives the sender, because a
body nobody ships is the same silence with more moving parts.

## WHAT TURNS THESE RED

    file the body on every pass, not only where a hint went out  -> the three silence tests
    put the term into the payload                                 -> ..._carries_no_term...
    drop `carried` in council-hooks/src/hooks/agent_telemetry.rs  -> ..._sender_ships...
"""

from __future__ import annotations

import http.server
import json
import os
import shutil
import subprocess
import threading
import uuid
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from ai_council_shared.hook_events import client_postable_event_types, payload_keys_for
from ai_council_shared.telemetry.identifiers import safe_identifier

from tests.council_hooks_program import program
from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks.program_place import place
from tests.unit.test_hooks.render_sender import sink_url
from tests.waiting import json_records, wait_for_value_blocking

REPO = Path(__file__).resolve().parents[3]

#: The subject the agent will keep naming. An identifier, which is what the hook counts.
TERM = "format_context"
#: Comfortably over the default threshold of 5.
USES = 7

ANSWER: dict = {"results": []}
ANSWER_BY_TERM: dict[str, dict] = {}


class _Base(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        term = (parse_qs(urlsplit(self.path).query).get("q") or [""])[0]
        body = json.dumps(ANSWER_BY_TERM.get(term, ANSWER)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002, N802
        """Silence: the stub's access log would land in pytest's captured stderr."""


@pytest.fixture
def base() -> Iterator[str]:
    """A real HTTP server on a real socket, so the hook's HTTP client runs for real."""
    ANSWER["results"] = []
    ANSWER_BY_TERM.clear()
    server = http.server.HTTPServer(("127.0.0.1", 0), _Base)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def session(tmp_path: Path) -> Iterator[tuple[str, str, str, Path]]:
    """A session id, a project name, its id, and a transcript — unique, and cleaned up.

    The uniqueness is not decoration: an earlier hook test keyed its session on `tmp_path.name`,
    which pytest REUSES across runs, and passed on state the previous run had left.
    """
    session_id = f"recall-trace-{uuid.uuid4()}"
    project_name = f"recall-trace-proj-{uuid.uuid4().hex[:12]}"
    project_id = str(uuid.uuid4())
    # Resolution without a network: the hook reads this cache before asking the API, which is
    # how the test gets a project id without touching the shared config.json.
    cache = place("project-resolution", str(REPO), project_name)
    cache.write_text(project_id)
    transcript = tmp_path / "transcript.jsonl"
    try:
        yield session_id, project_name, project_id, transcript
    finally:
        cache.unlink(missing_ok=True)
        state = _session_dir(session_id)
        if state.exists():
            shutil.rmtree(state, ignore_errors=True)


def _session_dir(session_id: str) -> Path:
    return place("session", session_id)


def _say(text: str) -> str:
    """One assistant turn — the agent's OWN words, which is all this hook counts."""
    return json.dumps({
        "type": "assistant",
        "message": {"content": [{"type": "text", "text": text}]},
    })


def _heard(text: str) -> str:
    """One tool result — words HANDED to the agent. This is what marks an entry as MET."""
    return json.dumps({
        "type": "user",
        "message": {"content": [{"type": "tool_result", "content": text}]},
    })


def _found(title: str, fqn: str) -> dict:
    return {"results": [{"title": title, "fqn": fqn, "score": 0.71}]}


def _run(
    session: tuple[str, str, str, Path],
    base_url: str,
    *,
    env: dict[str, str] | None = None,
) -> str:
    session_id, project_name, _project_id, transcript = session
    payload = json.dumps({
        "session_id": session_id,
        "transcript_path": str(transcript),
        "tool_name": "Bash",
        "tool_use_id": "toolu_recall",
        "tool_input": {"command": "ls"},
    })
    done = subprocess.run(  # noqa: S603
        [str(program()), "--agent", "claude-code", "recall-trigger"],
        input=payload, capture_output=True, text=True, check=False,
        env={
            **os.environ,
            **hook_isolation_env(),
            # The program reads its key beside the hooks root: a private one, never the machine's.
            "AI_COUNCIL_HOOKS_ROOT": str(transcript.parent / "hooks-root"),
            "AI_COUNCIL_URL": base_url,
            "AI_COUNCIL_PROJECT_NAME": project_name,
            "CLAUDE_PROJECT_DIR": str(REPO),
            **(env or {}),
        },
    )
    assert done.returncode == 0, (
        "a PreToolUse hook must never exit non-zero for its own reasons — it would BLOCK the "
        f"agent's call. stderr: {done.stderr[:400]}"
    )
    return done.stdout


def _filed(session_id: str) -> list[dict]:
    """The bodies the hook left for the detached sender, parsed."""
    outbox = _session_dir(session_id) / "hook-event-outbox"
    if not outbox.exists():
        return []
    return [
        json.loads(path.read_text(encoding="utf-8")) for path in sorted(outbox.glob("*.json"))
    ]


def _transcript_where_the_agent_kept_saying_it(transcript: Path, term: str = TERM) -> None:
    transcript.write_text(
        "\n".join(_say(f"I am looking at {term} again, pass {n}") for n in range(USES)) + "\n",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# The row exists only where the hint did
# ---------------------------------------------------------------------------


def test_a_hint_that_went_out_files_a_row(
    session: tuple[str, str, str, Path], base: str,
) -> None:
    """The case the mechanism exists for, end to end through the real script."""
    session_id, _name, project_id, transcript = session
    _transcript_where_the_agent_kept_saying_it(transcript)
    ANSWER_BY_TERM[TERM] = _found("The renderer's tiers", f"knowledge/decision/{'a' * 32}")

    out = _run(session, base)
    assert "[Recall]" in out, f"the hint itself did not go out; stdout={out[:200]}"

    bodies = _filed(session_id)
    assert len(bodies) == 1, f"a recollection left no trace in Council: {bodies}"
    body = bodies[0]
    assert body["session_id"] == session_id
    assert body["event_type"] in client_postable_event_types(), (
        f"the hook files an event type the gateway will refuse: {body['event_type']!r}. "
        "A fire-and-forget send gets a 400 and nothing ever notices."
    )
    # A plausible epoch, not merely a positive number: a clock read in the wrong unit stamps every
    # row 1970-01-01, refused by the store and logged nowhere a test looks.
    assert body["occurred_at_ms"] > 1_700_000_000_000, (
        f"the clock is not an epoch in milliseconds: {body['occurred_at_ms']} — the row would be "
        "stamped in 1970 and refused by the store"
    )
    payload = body["payload"]
    assert payload["project_id"] == project_id
    # Checked against the REAL consumer of this value, never against the shape this test typed.
    #   The hook sent the SHORT address an agent passes to `get_knowledge`; `safe_identifier`
    #   requires the `<project>::` prefix and returns "" without it, so every live row carried
    #   `recalled: ""` while this file was green.
    for address in payload["recalled"].split(","):
        assert safe_identifier(address), (
            f"the gateway's sanitiser refuses {address!r} and stores an empty string — the row "
            "would say a recollection was offered and name nothing"
        )
    assert f"{project_id}::knowledge/decision/{'a' * 32}" == payload["recalled"]
    assert payload["uses"] == str(USES), (
        f"the row does not say how often the agent had said it: {payload['uses']!r}"
    )
    assert payload["hints"] == "1"


def test_the_row_declares_only_keys_the_vocabulary_allows(
    session: tuple[str, str, str, Path], base: str,
) -> None:
    """Derived from the PRODUCER, never from a list of expected fields.

    The gateway strips a payload key its vocabulary does not declare, silently, and an event
    type whose keys are all stripped stores an empty payload — a row that looks like a
    recollection that carried nothing. So the keys are read off the body the hook actually
    writes and checked against the vocabulary, in both directions.
    """
    session_id, _name, _project_id, transcript = session
    _transcript_where_the_agent_kept_saying_it(transcript)
    ANSWER_BY_TERM[TERM] = _found("An entry", f"knowledge/note/{'b' * 32}")

    _run(session, base)
    bodies = _filed(session_id)
    assert bodies, "nothing was filed, so this test would pass vacuously"
    declared = payload_keys_for(bodies[0]["event_type"])
    assert declared is not None, "the event type is not in the vocabulary at all"
    written = set(bodies[0]["payload"])
    assert written <= declared, f"keys the gateway will strip: {sorted(written - declared)}"
    assert written == declared, (
        f"keys the vocabulary declares and the hook never writes: {sorted(declared - written)} — "
        "a declared key with no producer reads as absent data rather than as an unused field"
    )


def test_the_row_carries_no_term_and_no_reasoning(
    session: tuple[str, str, str, Path], base: str,
) -> None:
    """The word the agent used is project content, so it may not reach the table.

    Asserted against the WHOLE body text rather than against the keys: a term smuggled into a
    value, a title, or a key name is the same leak, and a key-by-key assertion would miss it.
    """
    session_id, _name, _project_id, transcript = session
    secret_term = "acme_migration_ticket"
    transcript.write_text(
        "\n".join(
            _say(f"the {secret_term} path keeps coming back, look {n}") for n in range(USES)
        ) + "\n",
        encoding="utf-8",
    )
    ANSWER_BY_TERM[secret_term] = _found(
        "A title that is also content", f"knowledge/note/{'c' * 32}",
    )

    out = _run(session, base)
    assert secret_term in out, "the hint did not name the term, so this test proves nothing"

    bodies = _filed(session_id)
    assert bodies, "nothing was filed, so this test would pass vacuously"
    text = json.dumps(bodies[0], ensure_ascii=False)
    assert secret_term not in text, f"the agent's own word reached telemetry: {text}"
    assert "A title that is also content" not in text, (
        f"the entry's title reached telemetry: {text}"
    )
    assert "keeps coming back" not in text, f"a line of the reasoning reached telemetry: {text}"


def test_an_entry_the_session_already_met_files_nothing(
    session: tuple[str, str, str, Path], base: str,
) -> None:
    """A repetition is not a recollection — and the hook already refuses to print one.

    The row has to agree with the hint: filing here would count every CONSIDERATION as a
    recollection, which is the ghost-event defect one mechanism along.
    """
    session_id, _name, _project_id, transcript = session
    fqn = f"knowledge/decision/{'d' * 32}"
    # Met means HANDED to the agent, which is a tool result naming the entry — not the agent
    # saying the address itself, which is attention and counts the other way.
    transcript.write_text(
        _heard(f"read {fqn} in full") + "\n"
        + "\n".join(_say(f"I am looking at {TERM} again, pass {n}") for n in range(USES)) + "\n",
        encoding="utf-8",
    )
    ANSWER_BY_TERM[TERM] = _found("Already met", f"proj::{fqn}")

    out = _run(session, base)
    assert "[Recall]" not in out, "the hook offered a recollection it should have skipped"
    assert _filed(session_id) == [], "a skipped recollection was recorded as one"


def test_a_base_with_nothing_to_say_files_nothing(
    session: tuple[str, str, str, Path], base: str,
) -> None:
    """Silence is the common case and must leave no row: the agent is thinking about something
    the base has nothing on, which is normal."""
    session_id, _name, _project_id, transcript = session
    _transcript_where_the_agent_kept_saying_it(transcript)
    # ANSWER stays empty — the base answered, and had nothing.

    out = _run(session, base)
    assert "[Recall]" not in out
    assert _filed(session_id) == [], "a term the base knows nothing about was filed as recalled"


def test_below_the_threshold_files_nothing(
    session: tuple[str, str, str, Path], base: str,
) -> None:
    """Said twice is not attention. The control for every test above: the pipeline is capable
    of filing, so an empty outbox here is the threshold's work and not a broken harness."""
    session_id, _name, _project_id, transcript = session
    transcript.write_text(_say(f"a passing mention of {TERM}") + "\n", encoding="utf-8")
    ANSWER_BY_TERM[TERM] = _found("Never asked for", f"knowledge/note/{'e' * 32}")

    _run(session, base)
    assert _filed(session_id) == []


def test_another_session_does_not_see_this_one_s_row(
    session: tuple[str, str, str, Path], base: str,
) -> None:
    """Per-session state, per the convention: a second conversation must not find, ship or
    settle a body this one filed."""
    session_id, _name, _project_id, transcript = session
    _transcript_where_the_agent_kept_saying_it(transcript)
    ANSWER_BY_TERM[TERM] = _found("An entry", f"knowledge/note/{'f' * 32}")
    _run(session, base)
    assert _filed(session_id), "nothing was filed, so this test would pass vacuously"

    assert _filed(f"recall-trace-{uuid.uuid4()}") == []


# ---------------------------------------------------------------------------
# A body nobody ships is the same silence with more moving parts
# ---------------------------------------------------------------------------


def test_the_detached_sender_ships_what_the_awaited_hook_filed(tmp_path: Path) -> None:
    """The telemetry hook carries the filed body on its own detach, and empties the outbox.

    Driven against a stand-in Council, so what is asserted is the body that reaches the wire
    rather than the hook's exit code. The hook is `async`: the POSTs happen in a detached copy,
    one body after another, so the test waits for the RECALL to appear — not for the first record,
    which is the call's own event and arrives before it.
    """
    session_id = f"recall-send-{uuid.uuid4()}"
    # The telemetry hook sends nothing from a directory Council does not know (ADR-175 #11),
    # and that check sits ABOVE its detach — so without a registration this test would assert
    # the gate rather than the shipping, and read as a broken sender. Registered the way the
    # hooks resolve it, with no network.
    project_name = f"recall-send-proj-{uuid.uuid4().hex[:12]}"
    cache = place("project-resolution", str(REPO), project_name)
    cache.write_text(str(uuid.uuid4()))
    state = _session_dir(session_id)
    outbox = state / "hook-event-outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    filed = {
        "session_id": session_id,
        "event_type": "knowledge_recalled",
        "occurred_at_ms": 1_760_000_000_000,
        "payload": {
            "project_id": str(uuid.uuid4()),
            "recalled": f"knowledge/note/{'a' * 32}",
            "uses": "7",
            "hints": "1",
        },
    }
    (outbox / "recall-1.json").write_text(json.dumps(filed), encoding="utf-8")

    seen = tmp_path / "posted.txt"
    council = sink_url(seen)
    home = tmp_path / "home"
    home.mkdir()

    try:
        done = subprocess.run(  # noqa: S603
            [str(program()), "--agent", "claude-code", "agent-telemetry"],
            input=json.dumps({
                "session_id": session_id,
                "hook_event_name": "PostToolUse",
                "tool_name": "Read",
                "transcript_path": str(tmp_path / "t.jsonl"),
                "cwd": str(REPO),
                "tool_input": {"file_path": str(REPO / "README.md")},
            }),
            capture_output=True, text=True, check=False, timeout=60,
            env={
                # `os.environ` already carries this test run's private state root (the
                # hook-invocation fixtures put it there), and `_session_dir` above resolved the
                # outbox through the SAME environment. Overriding it here with a fresh
                # isolation env would point the sender at a different root, and the test would
                # fail for the instrument rather than for the subject.
                **os.environ,
                "HOME": str(home),
                "AI_COUNCIL_URL": council,
                "AI_COUNCIL_TOKEN": "tok",
                "AI_COUNCIL_PROJECT_NAME": project_name,
                "CLAUDE_PROJECT_DIR": str(REPO),
            },
        )
        assert done.returncode == 0, done.stderr[:400]

        posted = wait_for_value_blocking(
            lambda: json_records(seen), _carries_the_recall, "the filed recall to reach the wire",
        )
        recall = next(line for line in posted if line.get("event_type") == "knowledge_recalled")
        assert recall["occurred_at_ms"] == filed["occurred_at_ms"], (
            "the sender replaced the hook's own clock with its own — the row would say the "
            "recall happened when the POST went out"
        )
        assert not list(outbox.glob("*.json")), (
            "the body stayed in the outbox and will be posted again by the next tool call"
        )
    finally:
        cache.unlink(missing_ok=True)
        if state.exists():
            shutil.rmtree(state, ignore_errors=True)


def _carries_the_recall(posted: list[dict]) -> bool:
    return any(line.get("event_type") == "knowledge_recalled" for line in posted)
