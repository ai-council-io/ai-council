"""The client-cap leg (16zb) reads what the client hands a model, and reddens exactly what moved.

The leg runs the real `claude -p` against a recording stand-in for the Anthropic Messages API, with
one MCP server whose tool texts are longer than any cap, and judges the tool definition the client
put into its request to the model (ADR-148). Here the CLIENT is replaced by a scripted one
(`scripted_cap_client.py`) — everything else is the leg's own: the file `source`d under the smoke's
`set -euo pipefail`, its stand-in API, its probe server, its judge. The scripted client cuts the way
the real one was measured to (2 048 characters, then "… [truncated]"; the schema whole), and each
scenario breaks one thing, asserting both that its marker fails and that its neighbours do not:

    the client as measured                        three PASS                            the control
    cuts the description at 1 024                 FAIL client-cap[cut-at-contract]
    cuts the schema's property description        FAIL client-cap[schema-whole]
    never hands the tool to the model             FAIL client-cap[measured]; the rest NOT judged
    loses the tool on the deferred road only      FAIL client-cap[measured], naming that road
    ignores the switch that selects a road        FAIL client-cap[measured]
    keeps the description whole                   three PASS and a declared drift (WARN)
    a claimed cap of 4 096 (the knob)             FAIL client-cap[cut-at-contract]
    a client that dies                            FAIL client-cap[measured], with its exit status
    no client at all                              a declared skip — no PASS, no FAIL

The cap is not restated: the leg reads `CLIENT_DESCRIPTION_CAP` from the server's source, and one
test pins that it does, at exactly the cap and one below it. Two more pin what the leg promises
about the machine it runs on — the client never sees the machine's credentials, HOME or working
tree, and the stand-in never writes down a header.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import textwrap
import urllib.request
from pathlib import Path

import pytest
from mcp_server.tool_contract import CLIENT_DESCRIPTION_CAP

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "client-cap-leg.sh"
STAND_IN = REPO / "scripts" / "internal" / "client-cap" / "fake_messages_api.py"
CLIENT = Path(__file__).with_name("scripted_cap_client.py")

#: Variables the leg reads or the scripted client obeys; cleared from the inherited environment so a
#: developer's shell cannot decide a scenario.
_OWN = {"SMOKE_CLAUDE_BIN", "SMOKE_CLIENT_CAP_EXPECTED", "SMOKE_CLIENT_CAP_TIMEOUT",
        "ENABLE_TOOL_SEARCH"}


@pytest.fixture
def client(tmp_path: Path) -> Path:
    """The scripted client as an executable, the way the leg execs a `claude` binary."""
    wrapper = tmp_path / "claude"
    wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{CLIENT}" "$@"\n', encoding="utf-8")
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
    return wrapper


def _run(binary: Path | str, *, env: dict[str, str] | None = None) -> str:
    """Source the real leg under the smoke's own shell options; return what it printed."""
    driver = textwrap.dedent(f"""\
        set -euo pipefail
        PASS=0; FAIL=0; WARN=0; ERRORS=""; WARNINGS=""
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "WARN  $1 — $2"; WARN=$((WARN + 1)); }}
        source {LEG}
        client_cap_leg
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """)
    environment = {
        key: value for key, value in os.environ.items()
        if key not in _OWN and not key.startswith("CAP_CLIENT_")
    }
    environment.update({"SMOKE_CLAUDE_BIN": str(binary), "SMOKE_CLIENT_CAP_TIMEOUT": "60"})
    environment.update(env or {})
    proc = subprocess.run(
        ["bash", "-c", driver], cwd=str(REPO), env=environment,
        capture_output=True, text=True, timeout=240, check=False,
    )
    return proc.stdout + proc.stderr + f"\nexit={proc.returncode}"


def _line(out: str, marker: str) -> str:
    """The one line the leg printed for a marker, whatever its outcome."""
    lines = [line for line in out.splitlines() if marker in line]
    assert lines, f"{marker} was never printed:\n{out}"
    return lines[0]


def test_the_client_as_measured_passes_all_three(client: Path) -> None:
    """The control: without it, every red below could come from a leg that fails always."""
    out = _run(client)

    assert "PASS  client-cap[measured]" in out, out
    assert "PASS  client-cap[cut-at-contract]" in out, out
    assert "PASS  client-cap[schema-whole]" in out, out
    assert "TOTALS pass=3 fail=0 warn=0" in out, out
    assert "exit=0" in out, out
    measured = _line(out, "client-cap[measured]")
    assert "direct" in measured and "deferred" in measured, measured
    assert "9.9.9" in measured, "the verdict names the client version it measured"


def test_a_client_cutting_shorter_fails_cut_at_contract(client: Path) -> None:
    out = _run(client, env={"CAP_CLIENT_DESCRIPTION_CUT": "1024"})

    assert "FAIL  client-cap[cut-at-contract]" in out, out
    assert "1024" in _line(out, "client-cap[cut-at-contract]"), out
    assert "PASS  client-cap[measured]" in out, out
    assert "PASS  client-cap[schema-whole]" in out, out
    assert "TOTALS pass=2 fail=1" in out, out


def test_a_client_cutting_the_schema_fails_schema_whole(client: Path) -> None:
    out = _run(client, env={"CAP_CLIENT_SCHEMA_CUT": "1000"})

    assert "FAIL  client-cap[schema-whole]" in out, out
    assert "PASS  client-cap[measured]" in out, out
    assert "PASS  client-cap[cut-at-contract]" in out, out
    assert "TOTALS pass=2 fail=1" in out, out


def test_a_client_that_never_hands_the_tool_over_fails_measured_and_judges_nothing(
    client: Path,
) -> None:
    out = _run(client, env={"CAP_CLIENT_NO_TOOL": "1"})

    assert "FAIL  client-cap[measured]" in out, out
    assert "PASS  client-cap" not in out, "nothing was measured, so nothing may pass"
    assert "NOT judged" in out, out
    assert "TOTALS pass=0 fail=1" in out, out


def test_a_road_that_loses_the_tool_is_named(client: Path) -> None:
    """One road measured is not both: `measured` fails naming the road, and the judgements that
    did run say which road they cover — a PASS on one road must not read as coverage of two."""
    out = _run(client, env={"CAP_CLIENT_NO_TOOL_ON": "deferred"})

    assert "FAIL  client-cap[measured]" in out, out
    assert "deferred" in _line(out, "client-cap[measured]"), out
    cut = _line(out, "client-cap[cut-at-contract]")
    assert cut.lstrip().startswith("PASS") and "direct road only" in cut, cut


def test_a_client_ignoring_the_road_switch_fails_measured(client: Path) -> None:
    """Asked for the deferred road, the tool arrived directly: the switch the leg drives the client
    with no longer selects the road, so a green on "both roads" would be a green on one."""
    out = _run(client, env={"CAP_CLIENT_IGNORES_SWITCH": "1"})

    assert "FAIL  client-cap[measured]" in out, out
    assert "ENABLE_TOOL_SEARCH" in _line(out, "client-cap[measured]"), out


def test_a_client_keeping_more_passes_and_declares_the_drift(client: Path) -> None:
    """Keeping more loses nothing the server publishes, so it is not a failure — but the number the
    server is built around no longer describes the client, and that is said out loud."""
    out = _run(client, env={"CAP_CLIENT_DESCRIPTION_CUT": "none"})

    assert "PASS  client-cap[cut-at-contract]" in out, out
    assert "TOTALS pass=3 fail=0 warn=1" in out, out
    assert "stricter than this client needs" in out, out


@pytest.mark.parametrize(
    ("cut", "outcome"),
    [(CLIENT_DESCRIPTION_CAP, "PASS"), (CLIENT_DESCRIPTION_CAP - 1, "FAIL")],
    ids=["exactly-the-cap", "one-below"],
)
def test_the_cap_is_read_from_the_server_source(client: Path, cut: int, outcome: str) -> None:
    out = _run(client, env={"CAP_CLIENT_DESCRIPTION_CUT": str(cut)})

    assert f"{outcome}  client-cap[cut-at-contract]" in out, out


def test_a_claimed_larger_cap_goes_red(client: Path) -> None:
    """The knob the leg's header names for seeing it red on a live client."""
    out = _run(client, env={"SMOKE_CLIENT_CAP_EXPECTED": "4096"})

    assert "FAIL  client-cap[cut-at-contract]" in out, out
    assert "4096" in _line(out, "client-cap[cut-at-contract]"), out


def test_an_unreadable_cap_fails_rather_than_passing(client: Path) -> None:
    out = _run(client, env={"SMOKE_CLIENT_CAP_EXPECTED": "x"})

    assert "FAIL  client-cap[cut-at-contract]" in out, out
    assert "PASS  client-cap[measured]" in out, "the measurement does not depend on the cap"


def test_a_client_that_dies_fails_measured_with_its_exit_status() -> None:
    out = _run("/bin/false")

    assert "FAIL  client-cap[measured]" in out, out
    assert "exited 1" in _line(out, "client-cap[measured]"), out
    assert "PASS  client-cap" not in out, out


def test_no_client_is_a_declared_skip(tmp_path: Path) -> None:
    out = _run(tmp_path / "no-such-claude")

    assert "WARN  no `claude` binary" in out, out
    assert "UNVERIFIED" in out, out
    assert "TOTALS pass=0 fail=0 warn=1" in out, out


def test_the_client_runs_away_from_the_machine_s_sign_in_and_tree(
    client: Path, tmp_path: Path,
) -> None:
    """The leg promises the client reaches nothing of the machine: not its credentials (a real
    token in the environment would be sent to whatever the base URL names), not its HOME (where
    `~/.claude` holds the sign-in and hooks), not the working tree (whose `.mcp.json` and project
    settings the client would load). Each road is started with its own HOME and working directory."""
    report = tmp_path / "env.jsonl"
    out = _run(client, env={
        "CAP_CLIENT_ENV_REPORT": str(report),
        "ANTHROPIC_AUTH_TOKEN": "sk-ant-oat01-must-not-travel",
        "CLAUDE_CODE_OAUTH_TOKEN": "must-not-travel-either",
        "CLAUDE_CONFIG_DIR": str(Path.home() / ".claude"),
    })

    assert "TOTALS pass=3 fail=0" in out, out
    runs = [json.loads(line) for line in report.read_text(encoding="utf-8").splitlines()]
    assert sorted(run["enable_tool_search"] for run in runs) == ["false", "true"], runs
    for run in runs:
        assert run["credentials_seen"] == [], run
        assert run["home"] != str(Path.home()) and run["home"], run
        assert not run["cwd"].startswith(str(REPO)), run
    assert runs[0]["home"] != runs[1]["home"], "each road starts from a HOME of its own"


def test_the_stand_in_never_writes_down_a_header(tmp_path: Path) -> None:
    """A client puts its credential in a header; the stand-in records bodies only. The body marker
    is the control — a recorder that wrote nothing would pass the header check for free."""
    requests_file, port_file = tmp_path / "requests.jsonl", tmp_path / "port"
    stand_in = subprocess.Popen(
        [sys.executable, str(STAND_IN), str(requests_file), str(port_file), "mcp__p__t"],
    )
    try:
        for _ in range(100):
            if port_file.exists() and port_file.read_text().strip():
                break
            subprocess.run(["sleep", "0.05"], check=True)
        port = port_file.read_text().strip()
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/messages?beta=true",
            data=json.dumps({"messages": [], "tools": [], "note": "body-marker-7"}).encode(),
            headers={"content-type": "application/json", "x-api-key": "sk-ant-secret-key-9",
                     "authorization": "Bearer secret-token-9"},
        )
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 — local stand-in
            response.read()
    finally:
        stand_in.terminate()
        stand_in.wait(timeout=10)

    recorded = requests_file.read_text(encoding="utf-8")
    assert "body-marker-7" in recorded, "the control: the body was recorded"
    assert "sk-ant-secret-key-9" not in recorded, recorded
    assert "secret-token-9" not in recorded, recorded
