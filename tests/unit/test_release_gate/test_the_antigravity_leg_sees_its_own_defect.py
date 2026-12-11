"""Smoke leg 16zx (Council in Antigravity CLI, on a fake Gemini API, HK-6.9) goes red on each promise it
makes.

The leg drives real agy, which this gate cannot assume a machine has, so it is driven the way
``test_the_hermes_leg_sees_its_own_defect.py`` drives Hermes's: a real bash ``source``, the real
``antigravity_leg``, the real judge (``scripts/internal/antigravity_leg.py judge``) and the real PASS/FAIL
lines — and only ``_antigravity_leg_drive``, the part that runs agy, is replaced by evidence.

## The evidence is a real run's, trimmed

``antigravity_leg_evidence/`` holds what the drive left on 2026-11-23 against the dev stand with
Antigravity CLI 1.5.14 (the release build in a sandbox, HK-D12): the installer's lines about Antigravity,
and the model request that carries the notice the PreInvocation hook injected and Council's answer, which
agy saved to a file and the stand-in read back. Trimmed for the repository and nothing else: the tool
declarations keep only their names, the system instruction is gone, long texts are cut, the stand's
project list is one project, and machine paths are neutral.

## The skill and the rules file (HK-7.13)

``model/request-90.json`` is from the run of 2026-11-30 against the dev stand: the text of the agent's
prompt that lists Council's skill (``- ai-council (<path>)``)
and holds Council's rules block from ``~/.gemini/GEMINI.md``; machine paths are neutral.

## The mutations, each asserted to redden exactly its marker

    antigravity[installed]                    the installer did not name Antigravity with its levels
    antigravity[hook-text-reaches-the-model]  the planted notice is not in the request
    antigravity[call-reaches-council]         list_projects was refused instead of answered
    antigravity[skill-reaches-the-model]      the skill is not listed, or not from a skills directory under ~/.gemini
    antigravity[rules-reach-the-model]        GEMINI.md's text carries no Council block naming Antigravity

## The working tree (HK-7.43)

Antigravity reaches Council through the hook program's MCP bridge, which it starts in its working folder.
``mcp-seen.jsonl`` is what the recording proxy between the bridge and the stand wrote on 2026-12-04 (agy 1.5.24;
the stand's archive with Antigravity on the bridge), the tree id neutral; ``evidence.json`` says the proxy recorded
(``mcp_recorded``).

    antigravity[call-names-the-tree]   no tool call through the bridge named a tree, or the entry stayed remote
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
LEG = REPO / "scripts" / "internal" / "antigravity-leg.sh"
EVIDENCE = Path(__file__).with_name("antigravity_leg_evidence")
_MARKERS = (
    "antigravity[installed]", "antigravity[hook-text-reaches-the-model]", "antigravity[call-reaches-council]",
    "antigravity[council-trusted]",
    "antigravity[skill-reaches-the-model]", "antigravity[rules-reach-the-model]",
    "antigravity[call-names-the-tree]", "antigravity[call-is-attributed]",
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
        _antigravity_leg_drive() {{ cp -r "{recorded}/." "$2/"; return 0; }}
        antigravity_leg http://origin.invalid || true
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


def test_the_recorded_run_passes_every_marker(tmp_path: Path) -> None:
    out = _run(tmp_path)
    for marker in _MARKERS:
        assert f"PASS  {marker}" in out, out
    assert f"TOTALS pass={_ALL} fail=0 warn=0" in out, out


def test_an_installer_that_left_antigravity_s_hooks_out_reddens_only_the_install(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "install.log", "Council installed hooks, mcp, skill, rules",
                                            "Council installed mcp, skill, rules"))
    _assert_only(out, "FAIL  antigravity[installed]")


def test_a_hook_that_did_not_run_reddens_only_the_hook_text(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "model" / "request-1.json", "HK66-NOTICE-PROBE", "nothing-planted"))
    _assert_only(out, "FAIL  antigravity[hook-text-reaches-the-model]")


def test_a_refused_call_reddens_only_the_call(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(
        d / "model" / "request-1.json", '<projects count=\\"1\\">', "MCP server ai-council is not connected"))
    _assert_only(out, "FAIL  antigravity[call-reaches-council]")


def test_a_skill_listed_from_another_agent_s_place_reddens_only_the_skill(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "model" / "request-90.json", "/.gemini/skills/ai-council/SKILL.md",
                                            "/.agents/skills/ai-council/SKILL.md"))
    _assert_only(out, "FAIL  antigravity[skill-reaches-the-model]")


def test_a_skill_the_agent_does_not_list_reddens_only_the_skill(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "model" / "request-90.json", "AI Council MCP tools to explore",
                                            "a skill of the person's own"))
    _assert_only(out, "FAIL  antigravity[skill-reaches-the-model]")


def test_rules_without_council_s_block_for_the_agent_redden_only_the_rules(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "model" / "request-90.json",
                                            "AI Council is connected to Gemini CLI and Antigravity",
                                            "AI Council is connected to Codex"))
    _assert_only(out, "FAIL  antigravity[rules-reach-the-model]")


def test_a_drive_that_failed_reddens_every_marker_with_its_cause(tmp_path: Path) -> None:
    def failed(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"error": "the drive failed: HTTP Error 401"}))

    out = _run(tmp_path, failed)
    assert f"TOTALS pass=0 fail={_ALL} warn=0" in out, out
    assert out.count("HTTP Error 401") == _ALL, out


def test_a_machine_without_agy_is_told_and_judges_nothing(tmp_path: Path) -> None:
    def skipped(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"skipped": "agy is not on this machine"}))

    out = _run(tmp_path, skipped)
    assert "TOTALS pass=0 fail=0 warn=1" in out, out
    assert "agy is not on this machine" in out and "NOT verified" in out, out


#: The run with no approval bypass (``scripts/internal/leg_trust.py``) starts at this request number in
#: the evidence; ``model/request-{TRUSTED_FROM}.json`` is that run's, from a live run.
TRUSTED_FROM = 200


def test_a_call_refused_without_the_bypass_reddens_only_the_trust(tmp_path: Path) -> None:
    def refused(d: Path) -> None:
        request = d / "model" / f"request-{TRUSTED_FROM}.json"
        text = request.read_text(encoding="utf-8")
        assert "<projects" in text, "control: Council answered in the recorded run with no bypass"
        request.write_text(text.replace("<projects", "<refused"), encoding="utf-8")

    out = _run(tmp_path, refused)
    _assert_only(out, "FAIL  antigravity[council-trusted]")


def test_a_drive_that_made_no_run_without_the_bypass_reddens_only_the_trust(tmp_path: Path) -> None:
    def no_second_run(d: Path) -> None:
        evidence = json.loads((d / "evidence.json").read_text(encoding="utf-8"))
        del evidence["trusted"]
        (d / "evidence.json").write_text(json.dumps(evidence), encoding="utf-8")
        (d / "model" / f"request-{TRUSTED_FROM}.json").unlink()

    out = _run(tmp_path, no_second_run)
    _assert_only(out, "FAIL  antigravity[council-trusted]")


def _treeless(d: Path) -> None:
    seen = d / "mcp-seen.jsonl"
    rows = [json.loads(line) for line in seen.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert any(row.get("method") == "tools/call" and row.get("tree") for row in rows), "control: a call named one"
    seen.write_text("".join(json.dumps({**row, "tree": ""}) + "\n" for row in rows), encoding="utf-8")


def test_a_tool_call_that_named_no_working_tree_reddens_only_the_tree(tmp_path: Path) -> None:
    """The bridge ran, but where it was started is not a tree it measured: Council's write lands on no branch."""
    _assert_only(_run(tmp_path, _treeless), "FAIL  antigravity[call-names-the-tree]")


def test_a_server_entry_left_in_the_remote_form_reddens_the_tree_and_the_session(tmp_path: Path) -> None:
    """An install before HK-7.43 wrote Council's server as a remote one: calls reach Council, naming
    neither the tree nor the session — no bridge stands between."""
    out = _run(tmp_path, lambda d: _replace(d / "evidence.json", '"mcp_recorded": true', '"mcp_recorded": false'))
    _assert_only(out, "FAIL  antigravity[call-names-the-tree]", "FAIL  antigravity[call-is-attributed]")


def test_a_tool_call_that_carried_no_session_reddens_only_the_attribution(tmp_path: Path) -> None:
    """Antigravity's process has no marker (``session-marker`` not registered, or the client not named)."""
    _assert_only(_run(tmp_path, attribution_evidence.no_session), "FAIL  antigravity[call-is-attributed]")


def test_a_session_not_from_the_hook_s_marker_reddens_only_the_attribution(tmp_path: Path) -> None:
    _assert_only(_run(tmp_path, attribution_evidence.unverified), "FAIL  antigravity[call-is-attributed]")


def test_a_session_the_agent_s_record_does_not_name_reddens_only_the_attribution(tmp_path: Path) -> None:
    out = _run(tmp_path, attribution_evidence.another_agent_s("agy_sessions"))
    _assert_only(out, "FAIL  antigravity[call-is-attributed]")
