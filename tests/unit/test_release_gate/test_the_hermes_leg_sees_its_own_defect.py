"""Smoke leg 16zt (Council in Hermes Agent, on a fake model, HK-6.4) goes red on each promise it makes.

The leg drives real Hermes, which this gate cannot assume a machine has, so it is driven the way
``test_the_grok_leg_sees_its_own_defect.py`` drives Grok's: a real bash ``source``, the real
``hermes_leg``, the real judge (``scripts/internal/hermes_leg.py judge``) and the real PASS/FAIL lines —
and only ``_hermes_leg_drive``, the part that runs Hermes, is replaced by evidence.

## The evidence is a real run's, trimmed

``hermes_leg_evidence/`` holds what the drive left on 2026-11-22 against the dev stand with Hermes
0.23.3 (the tagged release installed by its own lock in a sandbox, HK-D12): the installer's lines about
Hermes, and the model request that carries the planted notice and Council's answer. Trimmed for the
repository and nothing else: the tool definitions keep only their names, the system prompt is gone, the
stand's project list is one project, and machine paths are neutral.

## The skill and the rules file (HK-7.13)

``model/request-90.json`` is from the run of 2026-11-30 against the dev stand: the text of the agent's
prompt that lists Council's skill (Hermes prints no path)
and holds Council's rules block — Hermes has no rules file Council writes, so none; machine paths are neutral.

## The mutations, each asserted to redden exactly its marker

    hermes[installed]                    the installer did not name Hermes with hooks, mcp, skill
    hermes[approval-is-said]             the installer did not say that Hermes asks for approval
    hermes[hook-text-reaches-the-model]  the planted notice is not in the request
    hermes[call-reaches-council]         list_projects was refused instead of answered
    hermes[skill-reaches-the-model]      the skill is not in Hermes's ``<available_skills>``
    hermes[self-update-runs]             the session's start left no ``up-to-date`` verdict

## The self-update (HK-7.34)

``evidence.json`` carries ``self_update``: the status line the session-start hook's detached check left in
the run's hooks root, from the run of 2026-12-01 against the dev stand; the approval line of
``install.log`` is that run's too, now that Hermes gets two hooks to approve.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import textwrap
from collections.abc import Callable
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "hermes-leg.sh"
EVIDENCE = Path(__file__).with_name("hermes_leg_evidence")
_MARKERS = (
    "hermes[installed]", "hermes[approval-is-said]", "hermes[hook-text-reaches-the-model]",
    "hermes[call-reaches-council]", "hermes[skill-reaches-the-model]", "hermes[self-update-runs]",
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
        _hermes_leg_drive() {{ cp -r "{recorded}/." "$2/"; return 0; }}
        hermes_leg http://origin.invalid || true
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


def test_the_recorded_run_passes_every_marker(tmp_path: Path) -> None:
    out = _run(tmp_path)
    for marker in _MARKERS:
        assert f"PASS  {marker}" in out, out
    assert f"TOTALS pass={_ALL} fail=0 warn=0" in out, out


def test_an_installer_that_left_hermes_s_hook_out_reddens_only_the_install(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "install.log", "Council installed hooks, mcp, skill",
                                            "Council installed mcp, skill"))
    _assert_only(out, "FAIL  hermes[installed]")


def test_an_install_that_kept_the_approval_quiet_reddens_only_that(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "install.log", "Hermes runs each of them only once you approve it",
                                            "Registered"))
    _assert_only(out, "FAIL  hermes[approval-is-said]")


def test_a_hook_that_did_not_run_reddens_only_the_hook_text(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "model" / "request-1.json", "HK64-NOTICE-PROBE", "nothing-planted"))
    _assert_only(out, "FAIL  hermes[hook-text-reaches-the-model]")


def test_a_refused_call_reddens_only_the_call(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(
        d / "model" / "request-1.json", '<projects count=\\"1\\">', "MCP server ai-council is not connected"))
    _assert_only(out, "FAIL  hermes[call-reaches-council]")


def test_a_skill_the_agent_does_not_list_reddens_only_the_skill(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "model" / "request-90.json", "AI Council MCP tools to explore",
                                            "a skill of the person's own"))
    _assert_only(out, "FAIL  hermes[skill-reaches-the-model]")


def test_a_session_start_that_checked_nothing_reddens_only_the_self_update(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "evidence.json", "verdict=up-to-date", "verdict=unreachable"))
    _assert_only(out, "FAIL  hermes[self-update-runs]")


def test_a_drive_that_failed_reddens_every_marker_with_its_cause(tmp_path: Path) -> None:
    def failed(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"error": "the drive failed: HTTP Error 401"}))

    out = _run(tmp_path, failed)
    assert f"TOTALS pass=0 fail={_ALL} warn=0" in out, out
    assert out.count("HTTP Error 401") == _ALL, out


def test_a_machine_without_hermes_is_told_and_judges_nothing(tmp_path: Path) -> None:
    def skipped(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"skipped": "hermes is not on this machine"}))

    out = _run(tmp_path, skipped)
    assert "TOTALS pass=0 fail=0 warn=1" in out, out
    assert "hermes is not on this machine" in out and "NOT verified" in out, out
