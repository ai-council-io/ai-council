"""Smoke leg 16zza (Council in DeepSeek Harness, on a fake Anthropic Messages model, HK-6.8) goes red on each
promise it makes.

The leg drives real DeepSeek Harness, which this gate cannot assume a machine has, so it is driven the way
``test_the_crush_leg_sees_its_own_defect.py`` drives Crush's: a real bash ``source``, the real ``dsh_leg``,
the real judge (``scripts/internal/dsh_leg.py judge``) and the real PASS/FAIL lines — and only
``_dsh_leg_drive``, the part that runs dsh, is replaced by evidence.

## The evidence is a real run's, trimmed

``dsh_leg_evidence/`` holds what the drive left on 2026-12-01 against the dev stand (hooks archive
``3511c9bc…``) with ``@deepseek-ai/dsh`` 0.2.2-rc.5 from npm on Node 24.23.0 (a sandbox, HK-D12): the
installer's lines about DeepSeek Harness, and the last model request of the turn — the person's prompt with
the workspace-instructions, session and skills reminders, the update notice Council's plugin added to the
first step, and the tool answers: Council's answer to ``mcp__ai-council__list_projects`` and the shell's.
Trimmed for the repository and nothing else: the tool declarations keep only their names, the system prompt
is left out (nothing judged stands in it), the stand's project list is one project renamed, and machine
paths are ``/work``.

## The mutations, each asserted to redden exactly its marker

    dsh[installed]                    the installer did not name DeepSeek Harness with its levels
    dsh[hook-text-reaches-the-model]  the planted notice is in no text the turn's steps carry
    dsh[call-reaches-council]         list_projects was refused instead of answered
    dsh[skill-reaches-the-model]      the skill is not listed
    dsh[rules-reach-the-model]        AGENTS.md's text carries no Council block naming DeepSeek Harness

## The bridge (HK-7.43)

dsh reaches Council through the hook program's MCP bridge, which it starts in its working folder.
``mcp-seen.jsonl`` is what the recording proxy between the bridge and the stand wrote on 2026-12-07 (the
stand's archive with ``session-marker`` registered for dsh), the tree id neutral; ``evidence.json`` says the
proxy recorded (``mcp_recorded``) and names dsh's own sessions (``sessions``: its session folders).

    dsh[call-names-the-tree]          no tool call through the bridge named a tree
    dsh[call-is-attributed]           no tool call carried dsh's own session from the hook's marker (no
                                      session, one the bridge could not check, or one dsh's record does not
                                      name)

## Council away (HK-7.44)

``away/`` is what the drive's second run left on 2026-12-08: dsh with Council's bridge behind a gate that
accepted and never answered, opened as the first step arrived — the model's requests that list tools, the
tool declarations kept to their names; ``evidence.json`` carries the run's ``away.first_step_s``.

    dsh[starts-without-council]       the first step came after the limit (the bridge before HK-7.44 took
                                      125 s), or its tools named no ``council_unreachable``
    dsh[council-s-tools-come-back]    no step after the first listed Council's ``list_projects``
"""
from __future__ import annotations

import json
import shutil
import subprocess
import textwrap
from collections.abc import Callable
from pathlib import Path

from tests.unit.test_release_gate import attribution_evidence

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "dsh-leg.sh"
EVIDENCE = Path(__file__).with_name("dsh_leg_evidence")
REQUEST = Path("model") / "request-4.json"
_MARKERS = (
    "dsh[installed]", "dsh[hook-text-reaches-the-model]", "dsh[call-reaches-council]",
    "dsh[skill-reaches-the-model]", "dsh[rules-reach-the-model]", "dsh[call-names-the-tree]",
    "dsh[call-is-attributed]", "dsh[starts-without-council]", "dsh[council-s-tools-come-back]",
)
AWAY = Path("away") / "model"
_ALL = len(_MARKERS)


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
        _dsh_leg_drive() {{ cp -r "{recorded}/." "$2/"; return 0; }}
        dsh_leg http://origin.invalid || true
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """))
    proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["bash", str(driver)], cwd=str(REPO), capture_output=True, text=True, timeout=120, check=False,
        env={"PATH": "/usr/bin:/bin", "TMPDIR": str(tmp_path)},
    )
    return proc.stdout + proc.stderr


def _assert_only(out: str, red: str) -> None:
    """``red`` is the line the leg prints on failure, spelled out at each call site: the marker gate
    reads its coverage from these literals."""
    assert red in out, out
    reddened = red.split("FAIL", 1)[1].strip()
    assert reddened in _MARKERS, f"{reddened!r} is not one of the leg's markers"
    for marker in _MARKERS:
        if marker != reddened:
            assert f"PASS  {marker}" in out, f"{marker} did not pass:\n{out}"
    assert f"TOTALS pass={_ALL - 1} fail=1 warn=0" in out, out


def _replace(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, f"control: {old!r} is in {path.name}"
    path.write_text(text.replace(old, new), encoding="utf-8")


def _notice(recorded: Path) -> str:
    return json.loads((recorded / "evidence.json").read_text(encoding="utf-8"))["notice"]


def test_the_recorded_run_passes_every_marker(tmp_path: Path) -> None:
    out = _run(tmp_path)
    for marker in _MARKERS:
        assert f"PASS  {marker}" in out, out
    assert f"TOTALS pass={_ALL} fail=0 warn=0" in out, out


def test_an_installer_that_left_dsh_s_hooks_out_reddens_only_the_install(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "install.log", "Council installed hooks, mcp, skill, rules",
                                            "Council installed mcp, skill, rules"))
    _assert_only(out, "FAIL  dsh[installed]")


def test_a_plugin_that_did_not_run_reddens_only_the_hook_text(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, _notice(d), "nothing-planted"))
    _assert_only(out, "FAIL  dsh[hook-text-reaches-the-model]")


def test_a_notice_only_inside_a_tool_s_answer_reddens_only_the_hook_text(tmp_path: Path) -> None:
    """Council's plugin hands the update notice to the model with a step of the turn; the same words in a
    tool's answer — a shell that printed it, say — are not the plugin's doing."""
    def moved(d: Path) -> None:
        notice = _notice(d)
        _replace(d / REQUEST, f'"text": "{notice}"', '"text": "a step of nothing"')
        _replace(d / REQUEST, "landlock-run", f"{notice} landlock-run")

    out = _run(tmp_path, moved)
    _assert_only(out, "FAIL  dsh[hook-text-reaches-the-model]")


def test_a_refused_call_reddens_only_the_call(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, '<projects count=\\"1\\">', "MCP server not connected"))
    _assert_only(out, "FAIL  dsh[call-reaches-council]")


def test_a_skill_the_agent_does_not_list_reddens_only_the_skill(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, "AI Council MCP tools to explore",
                                            "a skill of the person's own"))
    _assert_only(out, "FAIL  dsh[skill-reaches-the-model]")


def test_rules_without_council_s_block_for_the_agent_redden_only_the_rules(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, "AI Council is connected to DeepSeek Harness",
                                            "AI Council is connected to Codex"))
    _assert_only(out, "FAIL  dsh[rules-reach-the-model]")


def test_a_drive_that_failed_reddens_every_marker_with_its_cause(tmp_path: Path) -> None:
    def failed(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"error": "the drive failed: HTTP Error 401"}))

    out = _run(tmp_path, failed)
    assert f"TOTALS pass=0 fail={_ALL} warn=0" in out, out
    assert out.count("HTTP Error 401") == _ALL, out


def test_a_machine_without_dsh_is_told_and_judges_nothing(tmp_path: Path) -> None:
    def skipped(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"skipped": "dsh is not on this machine"}))

    out = _run(tmp_path, skipped)
    assert "TOTALS pass=0 fail=0 warn=1" in out, out
    assert "dsh is not on this machine" in out and "NOT verified" in out, out


def test_a_tool_call_that_named_no_working_tree_reddens_only_the_tree(tmp_path: Path) -> None:
    def treeless(d: Path) -> None:
        seen = d / "mcp-seen.jsonl"
        rows = [json.loads(line) for line in seen.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert any(row.get("method") == "tools/call" and row.get("tree") for row in rows), "control: one named it"
        seen.write_text("".join(json.dumps({**row, "tree": ""}) + "\n" for row in rows), encoding="utf-8")

    _assert_only(_run(tmp_path, treeless), "FAIL  dsh[call-names-the-tree]")


def test_a_patch_that_registers_no_bridge_reddens_the_tree_and_the_session(tmp_path: Path) -> None:
    def unrecorded(d: Path) -> None:
        _replace(d / "evidence.json", '"mcp_recorded": true', '"mcp_recorded": false')

    out = _run(tmp_path, unrecorded)
    for red in ("FAIL  dsh[call-names-the-tree]", "FAIL  dsh[call-is-attributed]"):
        assert red in out, out
    assert f"TOTALS pass={_ALL - 2} fail=2 warn=0" in out, out


def test_a_tool_call_without_a_session_reddens_only_the_session(tmp_path: Path) -> None:
    _assert_only(_run(tmp_path, attribution_evidence.no_session), "FAIL  dsh[call-is-attributed]")


def test_a_session_the_bridge_could_not_check_reddens_only_the_session(tmp_path: Path) -> None:
    _assert_only(_run(tmp_path, attribution_evidence.unverified), "FAIL  dsh[call-is-attributed]")


def test_a_session_dsh_s_record_does_not_name_reddens_only_the_session(tmp_path: Path) -> None:
    out = _run(tmp_path, attribution_evidence.another_agent_s("sessions"))
    _assert_only(out, "FAIL  dsh[call-is-attributed]")


def _away_requests(recorded: Path) -> list[Path]:
    return sorted((recorded / AWAY).glob("request-*.json"), key=lambda p: int(p.stem.split("-")[1]))


def test_a_start_that_waited_for_council_reddens_only_the_start(tmp_path: Path) -> None:
    def waited(d: Path) -> None:
        evidence = json.loads((d / "evidence.json").read_text(encoding="utf-8"))
        assert evidence["away"]["first_step_s"] <= 20, "control: the recorded start was prompt"
        evidence["away"]["first_step_s"] = 125.3  # the bridge before HK-7.44, 2026-12-08
        (d / "evidence.json").write_text(json.dumps(evidence), encoding="utf-8")

    _assert_only(_run(tmp_path, waited), "FAIL  dsh[starts-without-council]")


def test_a_start_that_did_not_say_why_reddens_only_the_start(tmp_path: Path) -> None:
    def silent(d: Path) -> None:
        _replace(_away_requests(d)[0], "council_unreachable", "something_else")

    _assert_only(_run(tmp_path, silent), "FAIL  dsh[starts-without-council]")


def test_tools_that_never_came_back_redden_only_their_return(tmp_path: Path) -> None:
    def never(d: Path) -> None:
        for request in _away_requests(d)[1:]:
            text = request.read_text(encoding="utf-8")
            if "list_projects" in text:
                request.write_text(text.replace("list_projects", "list_nothing"), encoding="utf-8")

    _assert_only(_run(tmp_path, never), "FAIL  dsh[council-s-tools-come-back]")


def test_a_drive_without_the_away_run_reddens_both_away_markers(tmp_path: Path) -> None:
    def none(d: Path) -> None:
        evidence = json.loads((d / "evidence.json").read_text(encoding="utf-8"))
        del evidence["away"]
        (d / "evidence.json").write_text(json.dumps(evidence), encoding="utf-8")

    out = _run(tmp_path, none)
    for red in ("FAIL  dsh[starts-without-council]", "FAIL  dsh[council-s-tools-come-back]"):
        assert red in out, out
    assert f"TOTALS pass={_ALL - 2} fail=2 warn=0" in out, out
