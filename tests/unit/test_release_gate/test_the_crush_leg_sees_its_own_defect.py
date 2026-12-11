"""Smoke leg 16zz (Council in Crush, on a fake OpenAI-compatible model, HK-7.17) goes red on each promise
it makes.

The leg drives real Crush, which this gate cannot assume a machine has, so it is driven the way
``test_the_gemini_cli_leg_sees_its_own_defect.py`` drives Gemini's: a real bash ``source``, the real
``crush_leg``, the real judge (``scripts/internal/crush_leg.py judge``) and the real PASS/FAIL lines — and
only ``_crush_leg_drive``, the part that runs Crush, is replaced by evidence.

## The evidence is a real run's, trimmed

``crush_leg_evidence/`` holds what the drive left on 2026-11-30 against the dev stand (hooks archive
``54e16fda…``) with Crush 0.104.0 (the release build in a sandbox, HK-D12): the installer's lines about
Crush, and the last model request of the turn — the skill list and Council's rules block from the system
prompt, and the tool answers: Council's answer to ``mcp_ai-council_list_projects`` with the update notice
the PostToolUse hook appended to it. Trimmed for the repository and nothing else: the tool declarations
keep only their names, the system prompt keeps the two blocks judged, the stand's project list is one
project, and machine paths are neutral.

## The mutations, each asserted to redden exactly its marker

    crush[installed]                    the installer did not name Crush with its levels
    crush[hook-text-reaches-the-model]  the planted notice is in no tool's answer
    crush[call-reaches-council]         list_projects was refused instead of answered
    crush[skill-reaches-the-model]      the skill is not listed, or not from ~/.config/crush/skills
    crush[rules-reach-the-model]        CRUSH.md's text carries no Council block naming Crush

## The working tree (HK-7.43)

Crush reaches Council through the hook program's MCP bridge, which it starts in its working folder.
``mcp-seen.jsonl`` is what the recording proxy between the bridge and the stand wrote on 2026-12-04 (Crush 0.104.0;
the stand's archive with Crush on the bridge), the tree id neutral; ``evidence.json`` says the proxy recorded
(``mcp_recorded``).

    crush[call-names-the-tree]   no tool call through the bridge named a tree, or the entry stayed remote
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
LEG = REPO / "scripts" / "internal" / "crush-leg.sh"
EVIDENCE = Path(__file__).with_name("crush_leg_evidence")
REQUEST = Path("model") / "request-4.json"
_MARKERS = (
    "crush[installed]", "crush[hook-text-reaches-the-model]", "crush[call-reaches-council]",
    "crush[skill-reaches-the-model]", "crush[rules-reach-the-model]", "crush[call-names-the-tree]",
    "crush[call-is-attributed]",
)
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
        _crush_leg_drive() {{ cp -r "{recorded}/." "$2/"; return 0; }}
        crush_leg http://origin.invalid || true
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """))
    proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["bash", str(driver)], cwd=str(REPO), capture_output=True, text=True, timeout=120, check=False,
        env={"PATH": "/usr/bin:/bin", "TMPDIR": str(tmp_path)},
    )
    return proc.stdout + proc.stderr


def _assert_only(out: str, *reds: str) -> None:
    """``reds`` are the lines the leg prints on failure, spelled out at each call site: the marker gate
    reads its coverage from these literals."""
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


def _notice(recorded: Path) -> str:
    return json.loads((recorded / "evidence.json").read_text(encoding="utf-8"))["notice"]


def test_the_recorded_run_passes_every_marker(tmp_path: Path) -> None:
    out = _run(tmp_path)
    for marker in _MARKERS:
        assert f"PASS  {marker}" in out, out
    assert f"TOTALS pass={_ALL} fail=0 warn=0" in out, out


def test_an_installer_that_left_crush_s_hooks_out_reddens_only_the_install(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "install.log", "Council installed hooks, mcp, skill, rules",
                                            "Council installed skill, rules"))
    _assert_only(out, "FAIL  crush[installed]")


def test_a_hook_that_did_not_run_reddens_only_the_hook_text(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, _notice(d), "nothing-planted"))
    _assert_only(out, "FAIL  crush[hook-text-reaches-the-model]")


def test_a_notice_outside_every_tool_answer_reddens_only_the_hook_text(tmp_path: Path) -> None:
    """Crush hands a tool hook's text to the model in the tool's answer; the same words anywhere else in
    the request — the person's prompt, say — are not the hook's doing."""
    def moved(d: Path) -> None:
        notice = _notice(d)
        _replace(d / REQUEST, f"\\n{notice}", "")
        _replace(d / REQUEST, "list the projects, then write a file", f"list the projects {notice}")

    out = _run(tmp_path, moved)
    _assert_only(out, "FAIL  crush[hook-text-reaches-the-model]")


def test_a_refused_call_reddens_only_the_call(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, '<projects count=\\"1\\">', "MCP server not connected"))
    _assert_only(out, "FAIL  crush[call-reaches-council]")


def test_a_skill_listed_from_another_agent_s_place_reddens_only_the_skill(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, "/.config/crush/skills/ai-council/SKILL.md",
                                            "/.claude/skills/ai-council/SKILL.md"))
    _assert_only(out, "FAIL  crush[skill-reaches-the-model]")


def test_a_skill_the_agent_does_not_list_reddens_only_the_skill(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, "AI Council MCP tools to explore",
                                            "a skill of the person's own"))
    _assert_only(out, "FAIL  crush[skill-reaches-the-model]")


def test_rules_without_council_s_block_for_the_agent_redden_only_the_rules(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, "AI Council is connected to Crush",
                                            "AI Council is connected to Codex"))
    _assert_only(out, "FAIL  crush[rules-reach-the-model]")


def test_a_drive_that_failed_reddens_every_marker_with_its_cause(tmp_path: Path) -> None:
    def failed(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"error": "the drive failed: HTTP Error 401"}))

    out = _run(tmp_path, failed)
    assert f"TOTALS pass=0 fail={_ALL} warn=0" in out, out
    assert out.count("HTTP Error 401") == _ALL, out


def test_a_machine_without_crush_is_told_and_judges_nothing(tmp_path: Path) -> None:
    def skipped(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"skipped": "crush is not on this machine"}))

    out = _run(tmp_path, skipped)
    assert "TOTALS pass=0 fail=0 warn=1" in out, out
    assert "crush is not on this machine" in out and "NOT verified" in out, out


def _treeless(d: Path) -> None:
    seen = d / "mcp-seen.jsonl"
    rows = [json.loads(line) for line in seen.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert any(row.get("method") == "tools/call" and row.get("tree") for row in rows), "control: a call named one"
    seen.write_text("".join(json.dumps({**row, "tree": ""}) + "\n" for row in rows), encoding="utf-8")


def test_a_tool_call_that_named_no_working_tree_reddens_only_the_tree(tmp_path: Path) -> None:
    """The bridge ran, but where it was started is not a tree it measured: Council's write lands on no branch."""
    _assert_only(_run(tmp_path, _treeless), "FAIL  crush[call-names-the-tree]")


def test_a_server_entry_left_in_the_remote_form_reddens_the_tree_and_the_session(tmp_path: Path) -> None:
    """An install before HK-7.43 wrote Council's server as a remote one: calls reach Council, naming
    neither the tree nor the session — no bridge stands between."""
    out = _run(tmp_path, lambda d: _replace(d / "evidence.json", '"mcp_recorded": true', '"mcp_recorded": false'))
    _assert_only(out, "FAIL  crush[call-names-the-tree]", "FAIL  crush[call-is-attributed]")


def test_a_tool_call_that_carried_no_session_reddens_only_the_attribution(tmp_path: Path) -> None:
    """Crush's process has no marker (``session-marker`` not registered, or the client not named)."""
    _assert_only(_run(tmp_path, attribution_evidence.no_session), "FAIL  crush[call-is-attributed]")


def test_a_session_not_from_the_hook_s_marker_reddens_only_the_attribution(tmp_path: Path) -> None:
    _assert_only(_run(tmp_path, attribution_evidence.unverified), "FAIL  crush[call-is-attributed]")


def test_a_session_the_agent_s_record_does_not_name_reddens_only_the_attribution(tmp_path: Path) -> None:
    out = _run(tmp_path, attribution_evidence.another_agent_s("crush_sessions"))
    _assert_only(out, "FAIL  crush[call-is-attributed]")
