"""Smoke leg 16zzk (Council in Cline CLI, on a fake OpenAI-compatible model, HK-7.35) goes red on each
promise it makes.

The leg drives real Cline, which this gate cannot assume a machine has, so it is driven the way
``test_the_kimi_leg_sees_its_own_defect.py`` drives Kimi's: a real bash ``source``, the real
``cline_leg``, the real judge (``scripts/internal/cline_leg.py judge``) and the real PASS/FAIL lines — and
only ``_cline_leg_drive``, the part that runs Cline, is replaced by evidence.

## The evidence is a real run's, trimmed

``cline_leg_evidence/`` holds what the drive left on 2026-12-03 against the dev stand with Cline CLI
3.0.76 (the public npm build in a sandbox, HK-D12): the installer's lines about Cline, the self-update
status, and the last model request of the turn — Council's answer to ``list_projects``, the update notice
the PostToolUse hook gave back as a ``<hook_context>`` message, Council's skill loaded through Cline's
``skills`` tool, and Council's rules block in Cline's system prompt. Trimmed for the repository and nothing
else: the tool declarations keep only their names (and the end of the ``skills`` description that lists
Council's skill), the system prompt keeps Council's block, the stand's project list is one project, the
skill's text its opening, and machine paths are ``<work>`` and ``<cline>``.

## The mutations, each asserted to redden exactly its marker

    cline[installed]                    the installer did not name Cline with its levels
    cline[hook-text-reaches-the-model]  the planted notice is in no PostToolUse hook context
    cline[call-reaches-council]         list_projects was not answered by Council
    cline[self-update-runs]             the task's start did not check the install
    cline[skill-reaches-the-model]      Council's skill did not load
    cline[rules-reach-the-model]        the system prompt carries no Council block naming Cline
"""
from __future__ import annotations

import json
import shutil
import subprocess
import textwrap
from collections.abc import Callable
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "cline-leg.sh"
EVIDENCE = Path(__file__).with_name("cline_leg_evidence")
REQUEST = Path("model") / "request-3.json"
_MARKERS = (
    "cline[installed]", "cline[hook-text-reaches-the-model]", "cline[call-reaches-council]",
    "cline[self-update-runs]", "cline[skill-reaches-the-model]", "cline[rules-reach-the-model]",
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
        _cline_leg_drive() {{ cp -r "{recorded}/." "$2/"; return 0; }}
        cline_leg http://origin.invalid || true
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


def _evidence(recorded: Path) -> dict:
    return json.loads((recorded / "evidence.json").read_text(encoding="utf-8"))


def test_the_recorded_run_passes_every_marker(tmp_path: Path) -> None:
    out = _run(tmp_path)
    for marker in _MARKERS:
        assert f"PASS  {marker}" in out, out
    assert f"TOTALS pass={_ALL} fail=0 warn=0" in out, out


def test_an_installer_that_left_cline_s_hooks_out_reddens_only_the_install(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "install.log", "Council installed hooks, mcp, skill, rules",
                                            "Council installed mcp, skill, rules"))
    _assert_only(out, "FAIL  cline[installed]")


def test_a_hook_that_did_not_run_reddens_only_the_hook_text(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, _evidence(d)["notice"], "nothing-planted"))
    _assert_only(out, "FAIL  cline[hook-text-reaches-the-model]")


def test_a_notice_outside_a_hook_context_reddens_only_the_hook_text(tmp_path: Path) -> None:
    """The notice must come through Cline's hook channel, not from anywhere in a user message."""
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, '<hook_context source=\\"PostToolUse\\"',
                                            '<note source=\\"PostToolUse\\"'))
    _assert_only(out, "FAIL  cline[hook-text-reaches-the-model]")


def test_a_call_council_did_not_answer_reddens_only_the_call(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, "<projects count=",
                                            "Tool ai-council__list_projects not found count="))
    _assert_only(out, "FAIL  cline[call-reaches-council]")


def test_a_task_start_that_checked_nothing_reddens_only_the_self_update(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "evidence.json", "verdict=up-to-date", "verdict=unchecked"))
    _assert_only(out, "FAIL  cline[self-update-runs]")


def test_a_skill_that_did_not_load_reddens_only_the_skill(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, "AI Council MCP tools to explore",
                                            "a skill of the person's own"))
    _assert_only(out, "FAIL  cline[skill-reaches-the-model]")


def test_rules_without_council_s_block_for_the_agent_redden_only_the_rules(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, "AI Council is connected to Cline",
                                            "AI Council is connected to Codex"))
    _assert_only(out, "FAIL  cline[rules-reach-the-model]")


def test_a_drive_that_failed_reddens_every_marker_with_its_cause(tmp_path: Path) -> None:
    def failed(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"error": "the drive failed: HTTP Error 401"}))

    out = _run(tmp_path, failed)
    for marker in _MARKERS:
        assert f"FAIL  {marker}" in out and "HTTP Error 401" in out, out
    assert f"TOTALS pass=0 fail={_ALL} warn=0" in out, out


def test_a_machine_without_cline_warns_and_verifies_nothing(tmp_path: Path) -> None:
    def skipped(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"skipped": "cline is not on this machine"}))

    out = _run(tmp_path, skipped)
    assert "cline leg not run" in out and "TOTALS pass=0 fail=0 warn=1" in out, out
