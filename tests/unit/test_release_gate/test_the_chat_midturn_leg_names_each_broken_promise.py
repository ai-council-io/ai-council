"""Section 16zm must redden exactly the promise that broke, on evidence its own driver wrote.

The leg (``scripts/internal/chat-midturn-leg.sh``) runs a real ``claude`` through the bridge's
socket handler, which no unit suite hosts whole. What CAN be pinned offline is everything around
the binary:

* the evidence is written by the REAL driver (``chat-midturn-driver.py``) driving the real bridge,
  with only ``claude`` replaced — by a stand-in that replays what claude 2.1.322 actually printed
  when a message was written into its stdin mid-tool (the recorded fixture), waiting for that
  message where the recording received it and answering under the id it was sent with. So the
  fields the judge reads are the fields the driver writes;
* each promise is then broken on its own in a copy of that evidence, and the report must redden
  that marker and leave its three neighbours green.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "chat-midturn-leg.sh"
DRIVER = REPO / "scripts" / "internal" / "chat-midturn-driver.py"
RECORDED = REPO / "tests" / "unit" / "test_claude_bridge" / "fixtures" / "claude_2_1_322_message_taken_mid_tool.jsonl"
#: The id the recording gave the second message; the stand-in answers under the one it is sent.
RECORDED_ID = "11111111-1111-4111-8111-111111111111"

MARKERS = ("kept", "taken", "read", "answered")


def _fake_claude(tmp_path: Path) -> Path:
    """A ``claude`` that replays the recording, taking the second message where the CLI took it."""
    fake = tmp_path / "claude"
    fake.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import json, sys
        lines = open({str(RECORDED)!r}, encoding="utf-8").read().splitlines()
        at = next(i for i, line in enumerate(lines) if {RECORDED_ID!r} in line)
        for line in lines[:at]:
            print(line, flush=True)
        said = {RECORDED_ID!r}
        for raw in sys.stdin:
            try:
                frame = json.loads(raw)
            except ValueError:
                continue
            if frame.get("type") == "user" and frame.get("uuid"):
                said = frame["uuid"]
                break
        for line in lines[at:]:
            print(line.replace({RECORDED_ID!r}, said), flush=True)
        for _ in sys.stdin:
            pass
    """))
    fake.chmod(0o755)
    return fake


@pytest.fixture(scope="module")
def evidence(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    tmp = tmp_path_factory.mktemp("midturn")
    path = tmp / "evidence.json"
    env = {
        **os.environ,
        "AI_COUNCIL_BRIDGE_CLAUDE_BINARY": str(_fake_claude(tmp)),
        "AI_COUNCIL_BRIDGE_MCP_CONFIG_ROOT": str(tmp / "mcp"),
        "AI_COUNCIL_BRIDGE_SCRATCH_ROOT": str(tmp / "scratch"),
        "AI_COUNCIL_BRIDGE_COUNCIL_MCP": "false",
        "AI_COUNCIL_BRIDGE_WAL_PATH": ":memory:",
        "AI_COUNCIL_BRIDGE_JWT_SECRET": "offline-chat-midturn-leg-secret-xxxxxxxxxxx",
    }
    proc = subprocess.run(  # noqa: S603
        [sys.executable, str(DRIVER), str(path), "60"],
        cwd=REPO, env=env, capture_output=True, text=True, timeout=180, check=False,
    )
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
    return json.loads(path.read_text())


def _report(tmp_path: Path, evidence: dict[str, Any]) -> str:
    """Source the real leg and run its report over ``evidence``."""
    path = tmp_path / "judged.json"
    path.write_text(json.dumps(evidence))
    driver = tmp_path / "report.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -euo pipefail
        PASS=0; FAIL=0; ERRORS=""
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "WARN $*"; }}
        source {LEG}
        _chat_midturn_report {path}
        echo "COUNTS pass=$PASS fail=$FAIL"
    """))
    proc = subprocess.run(  # noqa: S603
        ["bash", str(driver)], capture_output=True, text=True, timeout=60, check=False,  # noqa: S607
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout


def _reddened(out: str) -> set[str]:
    return {m for m in MARKERS if f"FAIL  chat-midturn[{m}]" in out}


def _second_id(ev: dict[str, Any]) -> str:
    return [f for f in ev["frames"] if f["type"] == "prompt_request_id"][1]["prompt_request_id"]


def test_the_bridge_keeps_all_four_promises(tmp_path: Path, evidence: dict[str, Any]) -> None:
    out = _report(tmp_path, evidence)
    assert _reddened(out) == set(), out
    assert "COUNTS pass=4 fail=0" in out, out
    assert evidence["second_sent_mid_turn"] is True


def test_a_turn_the_second_message_stopped_reddens_kept(tmp_path: Path, evidence: dict[str, Any]) -> None:
    ev = copy.deepcopy(evidence)
    first = ev["rows"][0]["prompt_request_id"]
    ev["rows"].insert(2, {"kind": "error", "prompt_request_id": first,
                          "content": "Turn interrupted: a newer message replaced this turn."})
    out = _report(tmp_path, ev)
    assert "FAIL  chat-midturn[kept]" in out, out
    assert _reddened(out) == {"kept"}, out


def test_a_message_run_as_a_new_turn_reddens_taken(tmp_path: Path, evidence: dict[str, Any]) -> None:
    ev = copy.deepcopy(evidence)
    for f in ev["frames"]:
        if f["type"] == "prompt_request_id":
            f.pop("queued", None)
    out = _report(tmp_path, ev)
    assert "FAIL  chat-midturn[taken]" in out, out
    assert _reddened(out) == {"taken"}, out


def test_a_message_history_never_shows_as_read_reddens_read(tmp_path: Path, evidence: dict[str, Any]) -> None:
    ev = copy.deepcopy(evidence)
    second = _second_id(ev)
    for r in ev["rows"]:
        if r["kind"] == "user_message" and r["prompt_request_id"] == second:
            r["prompt_request_id"] = "elsewhere"
    out = _report(tmp_path, ev)
    assert "FAIL  chat-midturn[read]" in out, out
    # The answer after it is found by the same row, so it goes with it; the turn itself stood.
    assert _reddened(out) <= {"read", "answered"}, out


def test_a_message_never_answered_reddens_answered(tmp_path: Path, evidence: dict[str, Any]) -> None:
    ev = copy.deepcopy(evidence)
    for r in ev["rows"]:
        if r["kind"] == "assistant_text":
            r["content"] = r["content"].replace("BRAVO", "")
    out = _report(tmp_path, ev)
    assert "FAIL  chat-midturn[answered]" in out, out
    assert _reddened(out) == {"answered"}, out


def test_a_conversation_left_open_reddens_answered(tmp_path: Path, evidence: dict[str, Any]) -> None:
    ev = copy.deepcopy(evidence)
    ev["rows"] = [r for r in ev["rows"] if r["kind"] != "turn_complete"]
    assert _reddened(_report(tmp_path, ev)) == {"answered"}


def test_a_model_that_called_no_tool_is_declared_not_judged(tmp_path: Path, evidence: dict[str, Any]) -> None:
    ev = copy.deepcopy(evidence)
    ev["second_sent_mid_turn"] = False
    out = _report(tmp_path, ev)
    assert _reddened(out) == set(), out
    assert "WARN AI Chat mid-turn leg not judged" in out, out
    assert "COUNTS pass=0 fail=0" in out, out
