"""Smoke leg 16zzo (Council's MCP bridge in Cursor, Amp and Devin, agents that take no turn without an account,
HK-7.43 batch 3d) goes red on each promise it makes.

The leg drives real Cursor CLI, Amp and Devin CLI, which this gate cannot assume a machine has, so it is driven
the way ``test_the_kimi_leg_sees_its_own_defect.py`` drives Kimi's: a real bash ``source``, the real
``signin_agents_leg``, the real judge (``scripts/internal/signin_agents_leg.py judge``) and the real PASS/FAIL
lines — and only ``_signin_agents_leg_drive``, the part that runs the agents, is replaced by evidence.

## The evidence is a real run's, trimmed

``signin_agents_leg_evidence/`` holds what the drive left on 2026-12-04 against the dev stand (hooks archive
``41cd4eec…``) with Cursor CLI 2026.12.02-8b70b6c, Amp 0.0.1796227245 and Devin CLI 3000.16.11, public builds
in a sandbox (HK-D12), no sign-in: the installer's lines about the three agents' MCP entries, what each agent's
own command said once Council's server answered it (``cursor-agent mcp list-tools ai-council`` and ``amp mcp
doctor`` keep three of Council's 58 tools; ``devin acp`` keeps its one line saying the server connected), and
what the recording proxy between each agent's bridge and the stand wrote, the tree id neutral. Machine paths are
``<work>``, Devin's session name is neutral. Devin's session and Amp's marker were added from the run of
2026-12-07 (hooks archive ``7d521e3a…``, HK-7.43 batch 4d): ``devin acp`` ran the SessionStart hooks and every
request of the bridge carried the session; ``amp plugins exec … session.start`` left one marker, under the main
``amp`` process (``amp-plugin.json``, the pid neutral).

## The mutations, each asserted to redden exactly its marker

    <agent>[installed]              the installer did not name the agent with its MCP level
    <agent>[reaches-council]        the agent did not say Council's server answered it
    <agent>[bridge-names-the-tree]  the request the agent sends once connected named no tree, or the entry
                                    stayed remote (no proxy could stand between the bridge and the stand)
    devin[call-is-attributed]       Devin's prompts/list carried no session, one not from the hook's marker,
                                    or one Devin's new session was not given; a remote entry reddens it too
    amp[session-under-amp]          Amp's thread was marked under no process, or under another one than the
                                    main amp process (its plugin runtime)
"""
from __future__ import annotations

import json
import shutil
import subprocess
import textwrap
from collections.abc import Callable
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "signin-agents-leg.sh"
EVIDENCE = Path(__file__).with_name("signin_agents_leg_evidence")
AGENTS = ("cursor", "amp", "devin")
_MARKERS = tuple(f"{agent}[{promise}]" for agent in AGENTS
                 for promise in ("installed", "reaches-council", "bridge-names-the-tree")) + (
    "devin[call-is-attributed]", "amp[session-under-amp]")
_ALL = len(_MARKERS)
#: What each agent's own command says once Council's server answered it, as the evidence holds it.
CONNECTED = {"cursor": "- list_projects ()", "amp": "ai-council (user settings): connected",
             "devin": "MCP server 'ai-council' connected successfully"}
#: The request each agent sends once connected.
ASKS = {"cursor": "tools/list", "amp": "tools/list", "devin": "prompts/list"}
#: Each agent's name in the installer's report.
NAMES = {"cursor": "Cursor", "amp": "Amp", "devin": "Devin (Desktop, formerly Windsurf, and CLI)"}


def _run(tmp_path: Path, mutate: Callable[[Path], None] | None = None) -> str:
    """Source the real leg with the drive replaced by ``EVIDENCE`` (after ``mutate``); return its output."""
    recorded = tmp_path / "recorded"
    shutil.copytree(EVIDENCE, recorded)
    if mutate is not None:
        mutate(recorded)
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -uo pipefail
        PASS=0; FAIL=0; WARN=0; ERRORS=""; TOKEN=""
        SCRIPT_DIR={LEG.parent}
        c() {{ shift; echo "$*"; }}
        warn() {{ WARN=$((WARN + 1)); echo "WARN: $*"; }}
        source {LEG.parent / "agent-leg-lib.sh"}
        source {LEG}
        _signin_agents_leg_drive() {{ cp -r "{recorded}/." "$2/"; return 0; }}
        signin_agents_leg http://origin.invalid || true
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """))
    proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["bash", str(driver)], cwd=str(REPO), capture_output=True, text=True, timeout=120, check=False,
        env={"PATH": "/usr/bin:/bin", "TMPDIR": str(tmp_path)},
    )
    return proc.stdout + proc.stderr


def _assert_only(out: str, *reds: str) -> None:
    """``reds`` are the lines the leg prints on failure, spelled out at each call site."""
    reddened = set()
    for red in reds:
        assert red in out, out
        reddened.add(red.split("FAIL", 1)[1].strip())
    assert reddened <= set(_MARKERS), f"{reddened!r} are not all the leg's markers"
    for marker in _MARKERS:
        if marker not in reddened:
            assert f"PASS  {marker}" in out, f"{marker} did not pass:\n{out}"
    assert f"TOTALS pass={_ALL - len(reds)} fail={len(reds)} warn=0" in out, out


def _replace(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, f"control: {old!r} is in {path.name}"
    path.write_text(text.replace(old, new), encoding="utf-8")


def _rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_the_recorded_run_passes_every_marker(tmp_path: Path) -> None:
    out = _run(tmp_path)
    for marker in _MARKERS:
        assert f"PASS  {marker}" in out, out
    assert f"TOTALS pass={_ALL} fail=0 warn=0" in out, out


@pytest.mark.parametrize("agent", AGENTS)
def test_an_installer_that_left_the_agent_s_mcp_out_reddens_only_its_install(agent: str, tmp_path: Path) -> None:
    def no_mcp(d: Path) -> None:
        line = next(line for line in (d / "install.log").read_text(encoding="utf-8").splitlines()
                    if line.startswith(f"  - {NAMES[agent]} (directory"))
        _replace(d / "install.log", line, line.replace("hooks, mcp", "hooks"))

    _assert_only(_run(tmp_path, no_mcp), f"FAIL  {agent}[installed]")


@pytest.mark.parametrize("agent", AGENTS)
def test_an_agent_council_did_not_answer_reddens_only_its_reach(agent: str, tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / f"{agent}.out", CONNECTED[agent], "Connection failed"))
    _assert_only(out, f"FAIL  {agent}[reaches-council]")


@pytest.mark.parametrize("agent", AGENTS)
def test_a_bridge_that_named_no_working_tree_reddens_only_its_tree(agent: str, tmp_path: Path) -> None:
    """The bridge ran, but where the agent started it is not a tree it measured: a write lands on no branch."""
    def treeless(d: Path) -> None:
        seen = d / f"mcp-seen-{agent}.jsonl"
        rows = _rows(seen)
        assert any(row["method"] == ASKS[agent] and row["tree"] for row in rows), "control: it named one"
        seen.write_text("".join(json.dumps({**row, "tree": ""}) + "\n" for row in rows), encoding="utf-8")

    _assert_only(_run(tmp_path, treeless), f"FAIL  {agent}[bridge-names-the-tree]")


@pytest.mark.parametrize("agent", AGENTS)
def test_an_entry_left_in_the_remote_form_reddens_only_its_tree(agent: str, tmp_path: Path) -> None:
    """An install before HK-7.43 wrote Council's server as a remote one: it answers, naming no tree."""
    def remote(d: Path) -> None:
        evidence = json.loads((d / "evidence.json").read_text(encoding="utf-8"))
        evidence["agents"][agent]["mcp_recorded"] = False
        (d / "evidence.json").write_text(json.dumps(evidence), encoding="utf-8")
        (d / f"mcp-seen-{agent}.jsonl").unlink()

    reds = [f"FAIL  {agent}[bridge-names-the-tree]"]
    if agent == "devin":
        reds.append("FAIL  devin[call-is-attributed]")
    _assert_only(_run(tmp_path, remote), *reds)


def _devin_rows(d: Path, change: Callable[[dict], dict]) -> None:
    seen = d / "mcp-seen-devin.jsonl"
    rows = _rows(seen)
    assert any(row["method"] == "prompts/list" and row["session"] for row in rows), "control: it carried one"
    seen.write_text("".join(json.dumps(change(row)) + "\n" for row in rows), encoding="utf-8")


@pytest.mark.parametrize("change", [
    pytest.param(lambda row: {**row, "session": "", "source": "none"}, id="no-marker"),
    pytest.param(lambda row: {**row, "source": "hook-unverified"}, id="unverified"),
    pytest.param(lambda row: {**row, "session": "another-agent-s-session"}, id="another-session"),
])
def test_a_devin_bridge_without_its_session_reddens_only_its_attribution(change: Callable[[dict], dict],
                                                                        tmp_path: Path) -> None:
    """No marker under Devin's process, a session the bridge could not check against Devin's start, or a
    session Devin's new session was not given (another client's under a reused pid)."""
    _assert_only(_run(tmp_path, lambda d: _devin_rows(d, change)), "FAIL  devin[call-is-attributed]")


def _amp_markers(markers: dict[str, str]) -> Callable[[Path], None]:
    def change(d: Path) -> None:
        ran = json.loads((d / "amp-plugin.json").read_text(encoding="utf-8"))
        assert ran["markers"] == {str(ran["pid"]): ran["thread"]}, "control: one marker, under the main process"
        (d / "amp-plugin.json").write_text(json.dumps({**ran, "markers": markers}), encoding="utf-8")
    return change


@pytest.mark.parametrize("markers", [
    pytest.param({}, id="no-marker"),
    pytest.param({"4243": "T-smoke-signin-0001"}, id="under-the-plugin-runtime"),
    pytest.param({"4242": "T-smoke-signin-0001", "4243": "T-smoke-signin-0001"}, id="under-both"),
    pytest.param({"4242": "T-another-thread"}, id="another-thread"),
])
def test_an_amp_session_not_under_the_main_process_reddens_only_its_marker(markers: dict[str, str],
                                                                          tmp_path: Path) -> None:
    """The bridge reads the main amp process's marker: one under the plugin runtime is read by nobody."""
    _assert_only(_run(tmp_path, _amp_markers(markers)), "FAIL  amp[session-under-amp]")


def test_amp_never_handed_session_start_reddens_only_its_marker(tmp_path: Path) -> None:
    _assert_only(_run(tmp_path, lambda d: (d / "amp-plugin.json").unlink()), "FAIL  amp[session-under-amp]")


def test_a_drive_that_failed_reddens_every_marker_with_its_cause(tmp_path: Path) -> None:
    def failed(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"error": "the drive failed: HTTP Error 401"}))

    out = _run(tmp_path, failed)
    for marker in _MARKERS:
        assert f"FAIL  {marker}" in out and "HTTP Error 401" in out, out
    assert f"TOTALS pass=0 fail={_ALL} warn=0" in out, out


def test_a_machine_without_any_of_them_warns_and_verifies_nothing(tmp_path: Path) -> None:
    def skipped(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"skipped": "none of cursor-agent, amp, devin is on this machine"}))

    out = _run(tmp_path, skipped)
    assert "signin-agents leg: none of" in out and "TOTALS pass=0 fail=0 warn=1" in out, out


def test_an_agent_missing_from_the_machine_is_warned_and_the_others_are_judged(tmp_path: Path) -> None:
    def without_amp(d: Path) -> None:
        evidence = json.loads((d / "evidence.json").read_text(encoding="utf-8"))
        del evidence["agents"]["amp"]
        evidence["skipped"] = ["amp is not on this machine (SMOKE_AMP_BIN)"]
        (d / "evidence.json").write_text(json.dumps(evidence), encoding="utf-8")

    out = _run(tmp_path, without_amp)
    assert "amp is not on this machine" in out, out
    assert not any(f"{marker}" in out for marker in _MARKERS if marker.startswith("amp[")), out
    assert f"TOTALS pass={_ALL - 4} fail=0 warn=1" in out, out
