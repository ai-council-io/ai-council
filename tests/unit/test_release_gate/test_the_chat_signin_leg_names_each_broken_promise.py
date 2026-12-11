"""Section 16w must redden exactly the promise that broke, on evidence its own driver wrote.

The leg (``scripts/internal/chat-signin-leg.sh``) runs a real ``claude`` with a dead sign-in
through the bridge's own turn handling — which needs the binary, so no unit suite hosts it
whole. What CAN be pinned offline is everything around the binary:

* the evidence is written by the REAL driver (``chat-signin-driver.py``) driving the real
  bridge, with only ``claude`` replaced — by a stand-in that replays what claude 2.1.276
  actually printed with a dead sign-in (the recorded fixture) and then waits on stdin, as the
  real one does. So the fields the judge reads are the fields the driver writes; a hand-typed
  evidence file could not contradict the judge's author;
* each promise is then broken on its own in a copy of that evidence, and the report must
  redden that marker and leave its three neighbours green — red from an adjacent guard reads
  identically to red from the right one.

The pre-fix bridge reddened all four at once on a live stand; that run is recorded in the
leg's header. These tests are what keeps each marker honest after that run.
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
LEG = REPO / "scripts" / "internal" / "chat-signin-leg.sh"
DRIVER = REPO / "scripts" / "internal" / "chat-signin-driver.py"
RECORDED = REPO / "tests" / "unit" / "test_claude_bridge" / "fixtures" / "claude_2_1_276_dead_signin.jsonl"

MARKERS = ("fast", "once", "named", "saved")

#: What claude replays for the control: a streamed word and a clean result — the frames the
#: bridge's parser turns into text_delta and turn_complete.
_ANSWER_STREAM = [
    {"type": "system", "subtype": "init", "session_id": "s-control", "model": "claude-sonnet-5"},
    {"type": "stream_event", "event": {
        "type": "content_block_delta", "delta": {"type": "text_delta", "text": "ok"},
    }},
    {"type": "result", "subtype": "success", "is_error": False, "result": "ok",
     "session_id": "s-control", "total_cost_usd": 0.0, "duration_ms": 5},
]


def _fake_claude(tmp_path: Path, stream: Path) -> Path:
    """A ``claude`` that prints ``stream`` and then waits on stdin until it is closed."""
    fake = tmp_path / "claude"
    fake.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import sys
        with open({str(stream)!r}, encoding="utf-8") as handle:
            for line in handle:
                sys.stdout.write(line if line.endswith("\\n") else line + "\\n")
        sys.stdout.flush()
        for _ in sys.stdin:
            pass
    """))
    fake.chmod(0o755)
    return fake


def _drive(tmp_path: Path, stream: Path, *, creds: dict[str, Any]) -> dict[str, Any]:
    """Run the REAL driver against the stand-in and return the evidence it wrote."""
    creds_path = tmp_path / ".credentials.json"
    creds_path.write_text(json.dumps({"claudeAiOauth": creds}))
    evidence = tmp_path / "evidence.json"
    env = {
        **os.environ,
        "AI_COUNCIL_BRIDGE_CLAUDE_BINARY": str(_fake_claude(tmp_path, stream)),
        "AI_COUNCIL_BRIDGE_CLAUDE_CREDENTIALS_PATH": str(creds_path),
        "AI_COUNCIL_BRIDGE_MCP_CONFIG_ROOT": str(tmp_path / "mcp"),
        "AI_COUNCIL_BRIDGE_WAL_PATH": ":memory:",
        "AI_COUNCIL_BRIDGE_JWT_SECRET": "offline-chat-signin-leg-secret-xxxxxxxxxxxx",
    }
    proc = subprocess.run(  # noqa: S603
        [sys.executable, str(DRIVER), str(evidence), "20", "hi"],
        cwd=REPO, env=env, capture_output=True, text=True, timeout=120, check=False,
    )
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
    return json.loads(evidence.read_text())


@pytest.fixture(scope="module")
def dead_evidence(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    tmp = tmp_path_factory.mktemp("dead")
    return _drive(
        tmp, RECORDED,
        creds={"accessToken": "", "refreshToken": "", "expiresAt": 0},
    )


def _report(tmp_path: Path, evidence: dict[str, Any] | None) -> str:
    """Source the real leg and run its report over ``evidence`` (``None`` = no file)."""
    path = tmp_path / "judged.json"
    if evidence is not None:
        path.write_text(json.dumps(evidence))
    driver = tmp_path / "report.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -euo pipefail
        PASS=0; FAIL=0; ERRORS=""
        c() {{ shift; echo "$*"; }}
        source {LEG}
        _chat_signin_report {path} "ok 1s"
        echo "COUNTS pass=$PASS fail=$FAIL"
    """))
    proc = subprocess.run(  # noqa: S603
        ["bash", str(driver)], capture_output=True, text=True, timeout=60, check=False,  # noqa: S607
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout


def _reddened(out: str) -> set[str]:
    return {m for m in MARKERS if f"FAIL  chat-signin[{m}]" in out}


def test_the_fixed_bridge_keeps_all_four_promises(
    tmp_path: Path, dead_evidence: dict[str, Any],
) -> None:
    out = _report(tmp_path, dead_evidence)
    assert _reddened(out) == set(), out
    assert "COUNTS pass=4 fail=0" in out, out


def test_a_turn_that_ran_into_the_budget_reddens_fast(
    tmp_path: Path, dead_evidence: dict[str, Any],
) -> None:
    ev = copy.deepcopy(dead_evidence)
    ev["timed_out"] = True
    out = _report(tmp_path, ev)
    assert "FAIL  chat-signin[fast]" in out, out
    assert _reddened(out) == {"fast"}, out


def test_a_second_error_frame_reddens_once(
    tmp_path: Path, dead_evidence: dict[str, Any],
) -> None:
    ev = copy.deepcopy(dead_evidence)
    errors = [f for f in ev["frames"] if f.get("type") == "error"]
    ev["frames"].append(copy.deepcopy(errors[-1]))
    out = _report(tmp_path, ev)
    assert "FAIL  chat-signin[once]" in out, out
    assert _reddened(out) == {"once"}, out


def test_an_error_without_cause_or_owner_reddens_named(
    tmp_path: Path, dead_evidence: dict[str, Any],
) -> None:
    ev = copy.deepcopy(dead_evidence)
    bare = "Failed to authenticate: OAuth session expired and could not be refreshed"
    for frame in ev["frames"]:
        if frame.get("type") == "error":
            frame["message"] = bare
    for row in ev["rows"]:
        if row.get("kind") == "error":
            row["content"] = bare
    out = _report(tmp_path, ev)
    assert "FAIL  chat-signin[named]" in out, out
    assert _reddened(out) == {"named"}, out


def test_history_closing_on_another_error_reddens_saved(
    tmp_path: Path, dead_evidence: dict[str, Any],
) -> None:
    ev = copy.deepcopy(dead_evidence)
    for row in ev["rows"]:
        if row.get("kind") == "error":
            row["content"] = "Claude CLI exited with no output."
    out = _report(tmp_path, ev)
    assert "FAIL  chat-signin[saved]" in out, out
    assert _reddened(out) == {"saved"}, out


def test_no_evidence_is_four_reds_not_a_crash(tmp_path: Path) -> None:
    out = _report(tmp_path, None)
    assert _reddened(out) == set(MARKERS), out


def test_the_control_verdict_reads_a_completed_turn(tmp_path: Path) -> None:
    stream = tmp_path / "answer.jsonl"
    stream.write_text("".join(json.dumps(frame) + "\n" for frame in _ANSWER_STREAM))
    ev = _drive(
        tmp_path, stream,
        creds={"accessToken": "a", "refreshToken": "r", "expiresAt": 4_102_444_800_000},
    )
    judged = tmp_path / "control.json"
    judged.write_text(json.dumps(ev))
    script = tmp_path / "control.sh"
    script.write_text(f"set -euo pipefail\nsource {LEG}\n_chat_signin_control_verdict {judged}\n")
    proc = subprocess.run(  # noqa: S603
        ["bash", str(script)], capture_output=True, text=True, timeout=60, check=False,  # noqa: S607
    )
    assert proc.stdout.startswith("ok "), proc.stdout + proc.stderr
