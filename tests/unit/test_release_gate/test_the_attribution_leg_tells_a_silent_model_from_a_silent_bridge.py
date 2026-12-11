"""Section 16l tells a model that never answered from a bridge that never named the session.

WHAT THIS DOES NOT DO: the client is scripted. A fake `claude` writes a transcript in the shape the
real client wrote on 2026-09-15 and makes its requests through the leg's real recording proxy to a fake
mcp-server, so nothing here proves the real bridge or the real hook work (their own tests and the live
leg do). It pins what the leg CONCLUDES from a run. It also reads one transcript format: claude-code
with deferred MCP tools, which records the offer as a `deferred_tools_delta` attachment. A client that
stops writing that attachment makes every silent run read as "never offered", which is a FAIL: the gate
errs toward alarm, never toward a skip.

## Why it exists — measured 2026-09-15, the aborted release-2026-09-15-2142-x86-64-v2

One red line out of 136 stopped the release:

    FAIL  the client's requests did not carry its own session id
          transcript: c27d755d-9eda-4cd7-8428-9bf954f9f564
          verdict:    unnamed initialize,notifications/initialized,resources/list,tools/list,prompts/list

Nothing on the attribution road was broken. The client's own transcript holds the prompt (22:12:55), a
`deferred_tools_delta` whose `addedNames` include `mcp__ai-council__list_projects`, and then nothing: no
assistant turn at all. The SessionStart hook wrote the right marker at 22:12:55.8, mcp-server answered
all six handshake requests within the second, and `timeout 180` ended the client (the next cell started
at 22:15:56). Three minutes later, in the same leg, cell C called the tool and the bridge named its
conversation on `tools/call`.

The recorder cannot tell those worlds apart: a client waiting on the model sends exactly the requests a
client with a broken bridge sends before its marker exists. The client's transcript can, because the
client writes it whether or not the bridge names anything:

    the client called the tool and nothing carried the id   FAIL  the bridge had its chance
    the tool was never offered to the client                FAIL  the road itself is broken
    the tool was offered and the model never called it      cell A runs once more, then a DECLARED skip

The skip cannot hide a broken bridge: it needs the client's own record that the bridge delivered the
tool, and a bridge that names nothing on a call it carried is the first row, not the third.
"""
from __future__ import annotations

import json
import re
import subprocess
import textwrap
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from tests.council_hooks_program import program
from tests.hook_invocation_gate import current_state_root

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "mcp-attribution-leg.sh"

#: The tool the leg asks the model to call, read off the leg's own grant so the fixtures below cannot
#: drift from what the client is allowed to call.
TOOL = re.search(r"^_ATTR_TOOL='([^']+)'", LEG.read_text(), re.M)
TOOL_NAME = TOOL.group(1) if TOOL else "mcp__ai-council__list_projects"

ASK = "Call the list_projects tool once, then reply with the single word done."
ASK_AGAIN = "Call the list_projects tool AGAIN, right now, then reply with the single word done."


def _prompt(text: str) -> dict:
    return {"type": "user", "message": {"role": "user", "content": text}}


def _offer(*names: str, removed: tuple[str, ...] = ()) -> dict:
    return {"type": "attachment", "attachment": {
        "type": "deferred_tools_delta", "addedNames": list(names), "removedNames": list(removed),
        "readdedNames": [], "failedMcpServers": [], "pendingMcpServers": [],
    }}


def _call(name: str = TOOL_NAME) -> dict:
    return {"type": "assistant", "message": {
        "role": "assistant", "stop_reason": "tool_use",
        "content": [{"type": "tool_use", "id": "toolu_1", "name": name, "input": {}}],
    }}


def _answer(text: str = "done") -> dict:
    return {"type": "assistant", "message": {
        "role": "assistant", "stop_reason": "end_turn", "content": [{"type": "text", "text": text}],
    }}


def _source(tmp_path: Path, body: str) -> str:
    driver = tmp_path / "driver.sh"
    driver.write_text(f"set -uo pipefail\nexport SMOKE_HOOK_PROGRAM={program()}\nsource {LEG}\n{body}\n")
    proc = subprocess.run(  # noqa: S603
        ["bash", str(driver)], capture_output=True, text=True, timeout=60, check=False,  # noqa: S607
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout.strip()


def _record(tmp_path: Path, entries: list[dict], prompt: str = ASK) -> str:
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("".join(json.dumps(e) + "\n" for e in entries))
    return _source(tmp_path, f"_attr_client_record {transcript} {prompt!r}")


def test_the_leg_grants_the_tool_it_judges() -> None:
    """One name for the grant and the judgement: a call to a tool the client may not use proves nothing."""
    assert TOOL, "the leg no longer declares _ATTR_TOOL — the transcript is judged against nothing"
    assert '--allowedTools "$_ATTR_TOOL"' in LEG.read_text()


class TestTheClientsOwnRecord:
    def test_the_measured_failure_is_a_silent_model_that_had_the_tool(self, tmp_path: Path) -> None:
        """c27d755d: the prompt, the offer, and then no assistant turn at all."""
        assert _record(tmp_path, [_prompt(ASK), _offer(TOOL_NAME)]) == "silent offered"

    def test_a_call_is_seen(self, tmp_path: Path) -> None:
        entries = [_prompt(ASK), _offer(TOOL_NAME), _call("ToolSearch"), _call(), _answer()]
        assert _record(tmp_path, entries) == "called offered"

    def test_another_tool_is_not_the_call(self, tmp_path: Path) -> None:
        """The client loads a deferred tool through ToolSearch first; that is not the Council call."""
        entries = [_prompt(ASK), _offer(TOOL_NAME), _call("ToolSearch"), _answer()]
        assert _record(tmp_path, entries) == "silent offered"

    def test_a_tool_never_offered_is_not_offered(self, tmp_path: Path) -> None:
        entries = [_prompt(ASK), _offer("mcp__other__thing"), _answer("I have no such tool")]
        assert _record(tmp_path, entries) == "silent not-offered"

    def test_a_tool_withdrawn_later_is_not_offered(self, tmp_path: Path) -> None:
        entries = [_prompt(ASK), _offer(TOOL_NAME), _offer(removed=(TOOL_NAME,)), _answer()]
        assert _record(tmp_path, entries) == "silent not-offered"

    def test_continue_is_judged_from_its_own_prompt(self, tmp_path: Path) -> None:
        """`--continue` appends to the same transcript: the first run's call must not vouch for the second."""
        entries = [_prompt(ASK), _offer(TOOL_NAME), _call(), _answer(), _prompt(ASK_AGAIN), _answer()]
        assert _record(tmp_path, entries, ASK_AGAIN) == "silent offered"
        assert _record(tmp_path, entries, ASK) == "called offered"

    def test_the_same_prompt_twice_is_judged_from_its_last_run(self, tmp_path: Path) -> None:
        """If a cell ever resumes with the prompt it started with, the earlier call still must not count."""
        entries = [_prompt(ASK), _offer(TOOL_NAME), _call(), _answer(), _prompt(ASK), _answer()]
        assert _record(tmp_path, entries) == "silent offered"

    def test_a_missing_transcript_is_silent_and_not_offered(self, tmp_path: Path) -> None:
        """A leg may never return non-zero: under the smoke's `set -e` that ends the whole gate."""
        out = _source(tmp_path, f"_attr_client_record {tmp_path / 'absent.jsonl'} {ASK!r}")
        assert out == "silent not-offered"


class TestWhatACellMayConclude:
    @pytest.mark.parametrize(("verdict", "record", "attempt", "outcome"), [
        ("named tools/call a,b", "called offered", "first", "pass"),
        ("named tools/call a,b", "silent not-offered", "last", "pass"),
        ("misnamed 9b15 a,b", "silent offered", "first", "fail"),
        ("unverified-source env a,b", "called offered", "last", "fail"),
        ("unnamed a,b", "called offered", "first", "fail"),
        ("unnamed a,b", "silent not-offered", "first", "fail"),
        ("unnamed a,b", "silent offered", "first", "retry"),
        ("unnamed a,b", "silent offered", "last", "skip"),
    ])
    def test_the_table(self, tmp_path: Path, verdict: str, record: str, attempt: str, outcome: str) -> None:
        out = _source(tmp_path, f"_attr_cell_outcome {verdict!r} {record!r} {attempt}")
        assert out.split()[0] == outcome, out

    def test_a_failure_names_which_world_it_is(self, tmp_path: Path) -> None:
        called = _source(tmp_path, "_attr_cell_outcome 'unnamed a' 'called offered' last")
        offered = _source(tmp_path, "_attr_cell_outcome 'unnamed a' 'silent not-offered' last")
        assert called == "fail called-unnamed", called
        assert offered == "fail not-offered", offered


# ----------------------------------------------------------------------------------------------
# The whole leg, with only the client and mcp-server scripted.

_FAKE_CLAUDE = """\
#!/usr/bin/env python3
# Plays the claude client for one invocation of the leg: takes the next action off the plan,
# connects through the configured registration, and writes a transcript shaped like the real one.
import json, os, pathlib, re, sys, urllib.request, uuid

TOOL = {tool!r}
args = sys.argv[1:]
prompt = args[args.index("-p") + 1]
entry = json.load(open(args[args.index("--mcp-config") + 1]))["mcpServers"]["ai-council"]
stdio = entry.get("type") == "stdio"
url = entry["env"]["AI_COUNCIL_MCP_URL"] if stdio else entry["url"]
resume = "--continue" in args

plan_file = pathlib.Path(os.environ["FAKE_CLAUDE_PLAN"])
plan = plan_file.read_text().split()
action = plan[0] if plan else "call"
plan_file.write_text(" ".join(plan[1:]))
with open(os.environ["FAKE_CLAUDE_PLAN"] + ".taken", "a") as taken:
    taken.write(action + "\\n")

project = pathlib.Path(os.environ["HOME"], ".claude", "projects", re.sub(r"[^A-Za-z0-9]", "-", os.getcwd()))
project.mkdir(parents=True, exist_ok=True)
existing = sorted(project.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
if resume and existing:
    transcript = existing[-1]
else:
    transcript = project / (str(uuid.uuid4()) + ".jsonl")
conversation = transcript.stem


def post(method, headers=None):
    body = json.dumps({{"jsonrpc": "2.0", "id": 1, "method": method}}).encode()
    request = urllib.request.Request(url, data=body, method="POST",
                                     headers={{"content-type": "application/json", **(headers or {{}})}})
    urllib.request.urlopen(request, timeout=10).read()


for method in ("initialize", "notifications/initialized", "tools/list"):
    post(method)

# Every record of the real client names the directory it ran in (measured 2026-09-22).
entries = [{{"type": "user", "cwd": os.getcwd(), "message": {{"role": "user", "content": prompt}}}}]
if not resume and action != "silent-no-tools":
    entries.append({{"type": "attachment", "attachment": {{"type": "deferred_tools_delta",
                    "addedNames": [TOOL], "removedNames": []}}}})
if action in ("call", "call-unnamed"):
    entries.append({{"type": "assistant", "message": {{"role": "assistant", "stop_reason": "tool_use",
                    "content": [{{"type": "tool_use", "name": TOOL, "input": {{}}}}]}}}})
    named = action == "call" and stdio
    post("tools/call", {{"X-AI-Council-Session-ID": conversation,
                         "X-AI-Council-Session-Source": "hook"}} if named else {{}})
    entries.append({{"type": "assistant", "message": {{"role": "assistant", "stop_reason": "end_turn",
                    "content": [{{"type": "text", "text": "done"}}]}}}})
with transcript.open("a") as handle:
    for item in entries:
        handle.write(json.dumps(item) + "\\n")
if action.startswith("silent"):
    print("API Error: the model did not answer (scripted)")
    sys.exit(124)
"""


@pytest.fixture
def fake_mcp_server() -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler's contract
            request = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
            result: dict[str, object] = {}
            if request.get("method") == "tools/list":
                result = {"tools": [{"name": "list_projects"}]}
            body = json.dumps({"jsonrpc": "2.0", "id": request.get("id"), "result": result}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — BaseHTTPRequestHandler's contract
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/mcp"
    server.shutdown()


def _leg(tmp_path: Path, upstream: str, plan: str) -> tuple[str, list[str]]:
    """Run the real leg; `plan` is one action per client invocation, in the order the leg makes them.

    Returns the leg's output and the actions the client actually took.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    claude = bin_dir / "claude"
    claude.write_text(_FAKE_CLAUDE.format(tool=TOOL_NAME))
    claude.chmod(0o755)
    (tmp_path / "home").mkdir(exist_ok=True)
    (tmp_path / "tmp").mkdir()
    plan_file = tmp_path / "plan"
    plan_file.write_text(plan)
    driver = tmp_path / "leg.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -uo pipefail
        export PATH={bin_dir}:$PATH HOME={tmp_path / 'home'} TMPDIR={tmp_path / 'tmp'}
        export AI_COUNCIL_API_TOKEN=smoke-token SMOKE_MCP_URL={upstream} FAKE_CLAUDE_PLAN={plan_file}
        export SMOKE_HOOK_PROGRAM={program()}
        warn() {{ echo "WARN: $*"; }}
        c() {{ shift; echo "$*"; }}
        PASS=0
        FAIL=0
        ERRORS=""
        source {LEG}
        mcp_attribution_leg
        echo "PASS_COUNT=$PASS FAIL_COUNT=$FAIL"
    """))
    proc = subprocess.run(  # noqa: S603
        ["bash", str(driver)], capture_output=True, text=True, timeout=240, check=False,  # noqa: S607
    )
    taken = (tmp_path / "plan.taken").read_text().split() if (tmp_path / "plan.taken").exists() else []
    return proc.stdout + proc.stderr, taken


class TestTheLeg:
    def test_the_control_a_healthy_run_passes_all_three_cells(self, tmp_path: Path, fake_mcp_server: str) -> None:
        out, taken = _leg(tmp_path, fake_mcp_server, "call call call call")

        assert "PASS_COUNT=3 FAIL_COUNT=0" in out, out
        assert taken == ["call", "call", "call", "call"], taken

    def test_the_measured_failure_retries_cell_a_and_passes(self, tmp_path: Path, fake_mcp_server: str) -> None:
        """The 2026-09-15 shape: the model never answers once, then does."""
        out, taken = _leg(tmp_path, fake_mcp_server, "silent call call call call")

        assert "PASS_COUNT=3 FAIL_COUNT=0" in out, out
        assert taken == ["silent", "call", "call", "call", "call"], taken
        assert "running cell A once more" in out, out
        assert "exit 124" in out, out

    def test_a_model_silent_twice_is_a_declared_skip_not_a_failure(
        self, tmp_path: Path, fake_mcp_server: str,
    ) -> None:
        out, taken = _leg(tmp_path, fake_mcp_server, "silent silent call call call")

        assert "FAIL_COUNT=0" in out, out
        assert "WARN: a fresh run made no tool call twice" in out, out
        assert "UNVERIFIED" in out, out
        assert "API Error: the model did not answer (scripted)" in out, "the client's own words must reach the reader"
        assert taken == ["silent", "silent", "call", "call", "call"], taken

    def test_a_call_the_bridge_did_not_name_fails_without_a_retry(
        self, tmp_path: Path, fake_mcp_server: str,
    ) -> None:
        out, taken = _leg(tmp_path, fake_mcp_server, "call-unnamed call call call")

        assert "FAIL_COUNT=1" in out, out
        assert "called the tool" in out, out
        assert taken == ["call-unnamed", "call", "call", "call"], taken

    def test_a_tool_never_offered_fails_without_a_retry(self, tmp_path: Path, fake_mcp_server: str) -> None:
        out, taken = _leg(tmp_path, fake_mcp_server, "silent-no-tools call call call")

        assert "FAIL_COUNT=1" in out, out
        assert "never offered" in out, out
        assert taken == ["silent-no-tools", "call", "call", "call"], taken

    def test_continue_that_made_no_call_is_a_declared_skip(self, tmp_path: Path, fake_mcp_server: str) -> None:
        """Offered in the conversation's first run, silent in the resumed one: nothing to judge there."""
        out, _ = _leg(tmp_path, fake_mcp_server, "call call call silent")

        assert "PASS_COUNT=2 FAIL_COUNT=0" in out, out
        assert "WARN: the --continue case made no tool call" in out, out

    def test_continue_that_called_and_was_not_named_fails(self, tmp_path: Path, fake_mcp_server: str) -> None:
        out, _ = _leg(tmp_path, fake_mcp_server, "call call call call-unnamed")

        assert "FAIL_COUNT=1" in out, out
        assert "--continue" in out and "called the tool" in out, out


class TestTheLegLeavesNothingInTheClaudeHome:
    """A real `claude` run writes its conversation into the operator's Claude home, and `rm -rf $tmp`
    does not reach it: 314 transcript folders (47 MB) had piled up by 2026-09-22, three per gate run."""

    def test_a_run_takes_its_own_conversations_and_nothing_else(self, tmp_path: Path, fake_mcp_server: str) -> None:
        projects = tmp_path / "home" / ".claude" / "projects"
        operator = projects / "-home-operator-work"
        operator.mkdir(parents=True)
        (operator / "op.jsonl").write_text(json.dumps({"type": "user", "cwd": "/home/operator/work"}) + "\n")

        out, _taken = _leg(tmp_path, fake_mcp_server, "call call call call")

        assert "PASS_COUNT=3 FAIL_COUNT=0" in out, out
        assert sorted(p.name for p in projects.iterdir()) == ["-home-operator-work"], out

    def test_a_folder_goes_only_when_every_run_in_it_was_the_legs(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        run = tmp_path / "t" / "tmp.AbC123"
        run.mkdir(parents=True)
        projects = home / ".claude" / "projects"
        mangled = re.sub(r"[^A-Za-z0-9]", "-", str(run))
        own = projects / f"{mangled}-work-a"
        mixed = projects / f"{mangled}-work-b"
        other = projects / "-home-operator-work"
        for folder, session, cwd in (
            (own, "s-own", f"{run}/work-a"),
            (mixed, "s-mixed", "/home/operator/work"),
            (other, "s-other", "/home/operator/work"),
        ):
            folder.mkdir(parents=True)
            (folder / f"{session}.jsonl").write_text(json.dumps({"type": "user", "cwd": cwd}) + "\n")
            (home / ".claude" / "session-env" / session).mkdir(parents=True)
        root = Path(current_state_root())
        for session in ("s-own", "s-mixed"):
            (root / session).mkdir(parents=True, exist_ok=True)

        _source(tmp_path, f"export HOME={home}\n_smoke_forget_claude_runs {run} {REPO}")

        assert not own.exists(), "the leg's own conversation stayed in the Claude home"
        assert mixed.exists(), "a folder named like the run but holding someone else's run was removed"
        assert other.exists()
        assert sorted(p.name for p in (home / ".claude" / "session-env").iterdir()) == ["s-mixed", "s-other"]
        assert not (root / "s-own").exists(), "the hook state of the leg's session stayed behind"
        assert (root / "s-mixed").exists()
