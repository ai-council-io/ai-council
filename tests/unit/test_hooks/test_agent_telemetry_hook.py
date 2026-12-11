"""The telemetry hook — the hook program's `agent-telemetry` since HK-3.1 — as Claude Code runs it.

It fires on every prompt, every Read and every Edit, and it feeds `client_hook_event`, which is
what `edited_files` and the whole dev-assist measurement chain are derived from. Two things matter
about it: the payload it puts on the wire, and how long it holds the executor before detaching.

The boundary stood in for is the real external one — Council, a server that records each body it
is POSTed (`render_sender.sink_url`). Everything else runs: the program, its payload reading, its
event dispatch. The bash hook's own tests of its parsing (one `python3`, the `jq` fallback, the
`EPOCHREALTIME` clock) went with it: the program has none of those parts.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from tests.council_hooks_program import program
from tests.hook_invocation_gate import hook_path
from tests.unit.test_hooks.render_sender import sink_url
from tests.waiting import json_records, wait_for_value_blocking


def _hook() -> list[str]:
    """The registration Claude Code runs, as the installer writes it."""
    return [str(program()), "--agent", "claude-code", "agent-telemetry"]

#: The id a resolving hook would have cached for the test's project directory.
COUNCIL_PROJECT_ID = "5f0c1e2d-0000-4000-8000-00000000c0de"

#: How long a run that must send NOTHING is given to send something anyway. A quiet window, not a
#: wait: nothing arriving can end it early, so its length is both the cost and the strength of the
#: check. The stand-in records a body within milliseconds of the detach; a control that is sure to
#: arrive after the silence is stronger still (`test_outside_a_council_project_nothing_leaves_the_machine`).
_QUIET_S = 1.0


def _record_council_project(env: dict[str, str]) -> None:
    """Make the run's directory a Council project the way the hooks learn it: a cached resolution.

    The hook reports only on Council projects. It learns that from the config override or from a
    resolution some hook has already cached — every hook resolves the project on its first call —
    and never asks the network for it on a Read or a prompt.
    """
    directory = env.get("CLAUDE_PROJECT_DIR", "/proj")
    name = env.get("AI_COUNCIL_PROJECT_NAME") or Path(directory).name
    cache = hook_path("hook_project_resolution_file", directory, name)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(COUNCIL_PROJECT_ID, encoding="utf-8")


def _run(
    payload: dict,
    tmp_path: Path,
    *,
    env_extra: dict[str, str] | None = None,
    expect: int = 1,
    council_project: bool = True,
    wait: bool = True,
) -> list[dict]:
    """Drive the hook against a stand-in Council; return the POSTed JSON bodies.

    The hook detaches the POST, so the body appears slightly after the hook exits — that
    asynchrony is the feature under test, so the read polls for it rather than assuming it has
    landed.

    ``expect`` is how many bodies the caller is waiting for; ``expect=0`` says the run must send
    nothing, and reads the record once `_QUIET_S` has passed. ``council_project`` makes the
    directory one Council knows (the default, as for every hook that has anything to say);
    ``wait=False`` fires the hook and returns at once, for a caller that reads the bodies after a
    later run.
    """
    captured = tmp_path / "posted.jsonl"
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "AI_COUNCIL_URL": _sink(captured),
        "AI_COUNCIL_TOKEN": "test-token",
        "CLAUDE_PROJECT_DIR": "/proj",
        **(env_extra or {}),
    }
    if council_project:
        _record_council_project(env)
    subprocess.run(  # noqa: S603 — the hook program
        _hook(),
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=30,
    )
    if not wait:
        return []
    if expect == 0:
        time.sleep(_QUIET_S)
        return json_records(captured)

    # Wait for the EXPECTED number of bodies, not for the file to be non-empty.
    # One Bash command can write several files (AF-331), and "any content yet" lets
    # the read land between the first and second POST — which failed only under the
    # full suite, where the machine is loaded enough for the gap to open.
    return wait_for_value_blocking(
        lambda: json_records(captured), lambda bodies: len(bodies) >= expect,
        f"{expect} POSTed body(ies) in {captured.name}",
    )


_SINKS: dict[Path, str] = {}


def _sink(captured: Path) -> str:
    """One stand-in Council per record file, so runs of one test land in one record."""
    if captured not in _SINKS:
        _SINKS[captured] = sink_url(captured)
    return _SINKS[captured]


# ---------------------------------------------------------------------------
# The payload contract
# ---------------------------------------------------------------------------


def test_prompt_event_sends_byte_count_and_never_the_text(tmp_path: Path) -> None:
    bodies = _run(
        {
            "hook_event_name": "UserPromptSubmit",
            "session_id": "s-1",
            "prompt": "refactor the auth module please",
        },
        tmp_path,
    )
    assert bodies, "no telemetry event was POSTed"
    body = bodies[0]
    assert body["event_type"] == "user_prompt_length"
    assert body["session_id"] == "s-1"
    assert body["payload"]["byte_count"] == str(len("refactor the auth module please"))
    assert "refactor the auth module" not in json.dumps(body), "prompt text leaked"


def test_byte_count_is_utf8_bytes_not_characters(tmp_path: Path) -> None:
    """A Russian prompt is ~2 bytes per character; counting characters under-reports."""
    prompt = "привет"
    bodies = _run(
        {"hook_event_name": "UserPromptSubmit", "session_id": "s-2", "prompt": prompt},
        tmp_path,
    )
    assert bodies
    assert bodies[0]["payload"]["byte_count"] == str(len(prompt.encode("utf-8")))


def test_an_apostrophe_in_the_prompt_does_not_break_the_post(tmp_path: Path) -> None:
    """The bash hook interpolated the body into a single-quoted `-d` argument, where a `'` would
    have ended the quote and the POST silently. The program sends JSON it encodes; this pins that
    an apostrophe still costs nothing."""
    bodies = _run(
        {"hook_event_name": "UserPromptSubmit", "session_id": "s-3",
         "prompt": "don't break the quoting"},
        tmp_path,
    )
    assert bodies, "an apostrophe in the prompt silently killed the POST"
    assert bodies[0]["payload"]["byte_count"] == str(len("don't break the quoting"))


def test_read_event_reports_the_project_relative_path(tmp_path: Path) -> None:
    bodies = _run(
        {
            "hook_event_name": "PostToolUse",
            "tool_name": "Read",
            "session_id": "s-4",
            "tool_input": {"file_path": "/proj/services/api/main.py"},
        },
        tmp_path,
    )
    assert bodies
    assert bodies[0]["event_type"] == "file_read"
    assert "services/api/main.py" in json.dumps(bodies[0])
    assert "/proj/" not in json.dumps(bodies[0]), "absolute path sent instead of relative"


def test_edit_event_is_classified_as_an_edit(tmp_path: Path) -> None:
    bodies = _run(
        {
            "hook_event_name": "PostToolUse",
            "tool_name": "Edit",
            "session_id": "s-5",
            "tool_input": {"file_path": "/proj/a.py"},
        },
        tmp_path,
    )
    assert bodies
    assert bodies[0]["event_type"] == "file_edit"


def test_post_tool_use_without_a_path_sends_nothing(tmp_path: Path) -> None:
    bodies = _run(
        {"hook_event_name": "PostToolUse", "tool_name": "Read", "session_id": "s-6",
         "tool_input": {}},
        tmp_path,
        expect=0,
    )
    assert bodies == [], f"expected no event, got {bodies}"


def test_an_unknown_event_is_ignored(tmp_path: Path) -> None:
    bodies = _run(
        {"hook_event_name": "SomethingNew", "session_id": "s-7"}, tmp_path, expect=0,
    )
    assert bodies == []


def test_the_hook_sends_its_own_clock(tmp_path: Path) -> None:
    """The event carries WHEN IT FIRED, not when the gateway happened to read it.

    Until this field existed the body had no time in it at all and api-gateway
    stamped `int(time.time())` on arrival, so `occurred_at` held a receipt time for
    40 011 rows while every reader treated it as the client's (AF-93). The lag
    histogram then measured that route's truncation to whole seconds — 0.48 s mean
    on the live stand — and could not have reported a real delay if there had been
    one.

    Checked against a window rather than a fixed value, and in MILLISECONDS: second
    grain is what the defect was made of, so a stamp that has been floored back to a
    whole second is a regression this must catch.
    """
    before_ms = int(time.time() * 1000)
    bodies = _run(
        {"hook_event_name": "PostToolUse", "tool_name": "Read", "session_id": "s-8",
         "tool_input": {"file_path": "/proj/a.py"}},
        tmp_path,
    )
    after_ms = int(time.time() * 1000)

    assert len(bodies) == 1, bodies
    stamped = bodies[0]["occurred_at_ms"]
    assert isinstance(stamped, int), f"must be a number, got {stamped!r}"
    assert before_ms <= stamped <= after_ms, (
        f"{stamped} outside [{before_ms}, {after_ms}] — the hook is not stamping "
        "its own clock at the moment it fires"
    )
    assert stamped % 1000 != 0 or (after_ms - before_ms) < 2, (
        "stamp landed exactly on a second boundary; if that is systematic the hook "
        "has lost sub-second precision, which is the whole defect"
    )


def test_malformed_json_does_not_crash_the_hook(tmp_path: Path) -> None:
    """A hook that fails loudly at a tool boundary is worse than one that skips."""
    proc = subprocess.run(  # noqa: S603 — the hook program
        _hook(),
        input="{not json at all",
        capture_output=True,
        text=True,
        env={**os.environ, "HOME": str(tmp_path), "AI_COUNCIL_TOKEN": "t",
             "AI_COUNCIL_URL": "http://127.0.0.1:9"},
        check=False,
        timeout=30,
    )
    assert proc.returncode == 0, f"hook exited {proc.returncode}: {proc.stderr[-300:]}"


# ---------------------------------------------------------------------------
# The discipline: a telemetry hook must not hold the boundary
# ---------------------------------------------------------------------------


def test_the_hook_returns_fast_enough_to_be_invisible(tmp_path: Path) -> None:
    """It runs on every prompt, so its cost is paid more than any other hook's."""
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "AI_COUNCIL_URL": _slow_council(),
        "AI_COUNCIL_TOKEN": "t",
        "CLAUDE_PROJECT_DIR": "/proj",
    }
    # A Council project, so the run reaches the detach it is here to time: outside one the hook
    # returns before sending anything, and this test would pass without measuring a thing.
    _record_council_project(env)
    payload = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "s",
                          "prompt": "hello"})

    start = time.monotonic()
    subprocess.run(_hook(), input=payload, capture_output=True,  # noqa: S603 — the hook program
                   text=True, env=env, check=False, timeout=30)
    elapsed = time.monotonic() - start

    # Council answers after 2s; if the hook waited for it, this would be >2s. The budget is
    # generous so the test is not flaky on a loaded machine — it is asserting
    # "detached and cheap", not a precise number.
    assert elapsed < 1.5, (
        f"the hook held the executor for {elapsed:.2f}s — it must detach the POST "
        "and return, and must not do expensive work before detaching"
    )


def _slow_council() -> str:
    """A Council that answers each request two seconds late."""

    class _Slow(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - http.server's name
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            time.sleep(2)
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - http.server's signature
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Slow)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}"


# ---------------------------------------------------------------------------
# Only a Council project is reported
# ---------------------------------------------------------------------------


class TestOnlyACouncilProjectIsReported:
    """The installer registers the hooks for the USER, so they fire in every directory the
    person works in — and every other hook stays silent outside a Council project. This one did
    not: a session in an unrelated repository sent its start and end (with that repository's
    git HEAD), every prompt's size and every file it read, by path, to the Council server
    (agent report 2026-09-23: a probe run from ~/Pet/budget posted session_start,
    user_prompt_length and session_end). Nothing in Council can use them — there is no project
    to attribute them to — and they describe work Council was never asked to see.
    """

    OUTSIDE = [
        {"hook_event_name": "SessionStart", "session_id": "s-out"},
        {"hook_event_name": "UserPromptSubmit", "session_id": "s-out", "prompt": "private work"},
        {"hook_event_name": "PostToolUse", "tool_name": "Read", "session_id": "s-out",
         "tool_input": {"file_path": "/proj/notes/diary.md"}},
        {"hook_event_name": "PostToolUse", "tool_name": "Edit", "session_id": "s-out",
         "tool_input": {"file_path": "/proj/notes/diary.md"}},
        {"hook_event_name": "SessionEnd", "session_id": "s-out"},
    ]

    def test_outside_a_council_project_nothing_leaves_the_machine(self, tmp_path: Path) -> None:
        """All five events first, then one control from a Council project.

        The control is what makes an empty result mean something: the detached POSTs of the
        five were started before it, so by the time the control's body has landed theirs would
        have too — and waiting for "nothing" alone would only prove the wait was short.
        """
        for payload in self.OUTSIDE:
            _run(payload, tmp_path, council_project=False, wait=False)
        bodies = _run(
            {"hook_event_name": "UserPromptSubmit", "session_id": "s-in", "prompt": "control"},
            tmp_path,
        )
        assert [b["session_id"] for b in bodies] == ["s-in"], (
            f"events from a directory that is not a Council project were sent: "
            f"{[b for b in bodies if b['session_id'] != 's-in']}"
        )

    def test_a_council_project_is_still_reported(self, tmp_path: Path) -> None:
        """The control on its own, for every event kind the gate now sits in front of."""
        for index, payload in enumerate(self.OUTSIDE, start=1):
            bodies = _run({**payload, "session_id": "s-in"}, tmp_path, expect=index)
            assert len(bodies) == index, f"{payload['hook_event_name']} stopped being reported"


# ---------------------------------------------------------------------------
# Files written through Bash (AF-331)
# ---------------------------------------------------------------------------
#
# The hook matched tool NAMES, so a file written by `sed -i`, a heredoc or
# `python3 -c` produced no `file_edit` event at all — and everything derived from
# those events was short by exactly those writes. The expensive consumer is
# `cited_files`: a knowledge entry naming a real file looked like an invention,
# because nothing had recorded the write.
#
# Reproduced before it was fixed, with a two-armed control: the same content
# written through the Write tool and through a Bash heredoc, seconds apart. Only
# the tool twin appeared.


def _bash(command: str) -> dict:
    return {
        "hook_event_name": "PostToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "session_id": "s-bash",
    }


def _project_holding(tmp_path: Path, *files: str) -> dict[str, str]:
    """A project directory holding *files*: PostToolUse runs after the command, and a write is
    reported only for a file that is there (`council_hooks::written::written_files`)."""
    project = tmp_path / "proj"
    for name in files:
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text("x\n")
    return {"CLAUDE_PROJECT_DIR": str(project)}


class TestBashWritesAreRecorded:
    def test_a_heredoc_write_becomes_a_file_edit(self, tmp_path: Path) -> None:
        bodies = _run(
            _bash("cat > services/foo/bar.py <<'EOF'\nx\nEOF"),
            tmp_path,
            env_extra=_project_holding(tmp_path, "services/foo/bar.py"),
        )

        assert [b["event_type"] for b in bodies] == ["file_edit"]
        assert bodies[0]["payload"]["file_path"] == "services/foo/bar.py"

    def test_one_command_writing_two_files_emits_two_events(
        self, tmp_path: Path,
    ) -> None:
        """A shell command is not one edit.

        The hook used to carry a single payload, so even once Bash was matched the
        second file would have been dropped — silently, which is the shape of the
        original defect rather than a smaller version of it.
        """
        bodies = _run(
            _bash("printf a > docs/one.md && printf b >> docs/two.md"),
            tmp_path,
            expect=2,
            env_extra=_project_holding(tmp_path, "docs/one.md", "docs/two.md"),
        )

        assert [b["payload"]["file_path"] for b in bodies] == ["docs/one.md", "docs/two.md"]
        assert {b["event_type"] for b in bodies} == {"file_edit"}

    def test_a_python_heredoc_write_is_seen(self, tmp_path: Path) -> None:
        """The shape this repository's agents actually use.

        The path lives inside the heredoc body, not in an argument, so nothing that
        inspects argv can find it — but the whole command IS the string the hook
        receives, and the quoted path is in it.
        """
        bodies = _run(
            _bash(
                "python3 - <<'PY'\n"
                'import pathlib\n'
                'pathlib.Path("packages/shared/x.py").write_text("y")\n'
                "PY",
            ),
            tmp_path,
            env_extra=_project_holding(tmp_path, "packages/shared/x.py"),
        )

        assert [b["payload"]["file_path"] for b in bodies] == ["packages/shared/x.py"]

    @pytest.mark.parametrize(
        "command",
        [
            "grep -n foo services/x.py",
            'sed -n "1,5p" services/x.py',
            "pytest -q 2>&1 | tail -3",
            "ls > /dev/null",
        ],
    )
    def test_a_command_that_only_reads_emits_nothing(
        self, command: str, tmp_path: Path,
    ) -> None:
        """The control, and the reason this looks for writes instead of paths.

        `context.sh`'s `_from_command` returns the first EXISTING path, which for a
        Bash command is usually the one being READ. Recording those as edits would
        poison `cited_files`, where an edit outranks a read — so a read recorded as
        an edit is worse than a read recorded as nothing.
        """
        assert _run(_bash(command), tmp_path, expect=0) == []

    def test_a_path_it_cannot_name_is_silence_not_a_guess(self, tmp_path: Path) -> None:
        """The declared blind spot, pinned so it stays declared.

        A target that never appears literally — `> "$OUT"` — is invisible. That is a
        limit, not a bug to paper over with a guess: emitting the variable NAME as a
        file path would put `$OUT` into provenance.
        """
        assert _run(_bash('cp x "$OUT"'), tmp_path, expect=0) == []


class TestMultiEditWasMatchedAndDropped:
    def test_multiedit_produces_an_event(self, tmp_path: Path) -> None:
        """`MultiEdit` sat in the matcher while the script had no arm for it.

        So every MultiEdit reached the hook and left through `*) ignored tool` —
        matched, invoked, recorded as nothing. Nothing failed, because a hook that
        declines to emit is indistinguishable from one that was never called. Found
        by deriving the expectation from BOTH sides of the seam (the matcher and the
        script's own `case`), not from either alone.
        """
        bodies = _run(
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "MultiEdit",
                "tool_input": {"file_path": "/proj/services/a.py"},
                "session_id": "s-multi",
            },
            tmp_path,
        )

        assert [b["event_type"] for b in bodies] == ["file_edit"]
        assert bodies[0]["payload"]["file_path"] == "services/a.py"
