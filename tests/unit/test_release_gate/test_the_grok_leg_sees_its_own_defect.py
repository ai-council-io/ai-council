"""Smoke leg 16zs (Council in Grok Build, on a fake model, HK-6.3) goes red on each promise it makes.

The leg drives real Grok, which this gate cannot assume a machine has, so it is driven the way
``test_the_codex_leg_sees_its_own_defect.py`` drives Codex's: a real bash ``source``, the real
``grok_leg``, the real judge (``scripts/internal/grok_leg.py judge``) and the real PASS/FAIL lines —
and only ``_grok_leg_drive``, the part that runs Grok, is replaced by evidence.

## The evidence is a real run's, trimmed

``grok_leg_evidence/`` holds what the drive left on 2026-11-22 against the dev stand with Grok 1.0.92
(the public build in a sandbox, HK-D12): the installer's lines about Grok, the hook log's step-aside
line, and the model request that carries Council's answer and the planted notice. ``request-6.json``
is from the run of 2026-11-27 (HK-6.10), in a git copy of the smoke's analysed project: the request
after the held end of the turn, cut down to the message carrying the completion checkpoint, which is
kept whole (9 577 characters with Grok's "Stop hook feedback" wrapper). ``request-90.json`` is from the
run of 2026-11-30 (HK-7.13): the text of Grok's prompt that lists Council's skill, with the path Grok printed
for it, and holds Council's rules file as a ``<user_rule>``. Trimmed for the repository
and nothing else: the tool definitions keep only their names, the stand's project list is one
project, and machine paths are neutral. Each test breaks one piece the way the product breaking
would.

## The mutations, each asserted to redden exactly its marker

    grok[installed]                    the installer did not name Grok Build with hooks and mcp
    grok[hook-text-reaches-the-model]  the planted notice is not in a request after a tool
    grok[imported-hooks-step-aside]    the hook log holds no step-aside line for Grok
    grok[call-reaches-council]         list_projects was refused instead of answered
    grok[checkpoint-reaches-the-model] Grok cut the checkpoint (its "… [+N chars]"), or the end of the
                                       turn was not held; a smoke with no analysed project is a WARN
    grok[skill-reaches-the-model]      the skill is not listed, or listed only from Claude Code's
                                       ~/.claude/skills — what the program before HK-7.13 left Grok
    grok[rules-reach-the-model]        the rules the model got carry no Council block naming Grok Build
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
LEG = REPO / "scripts" / "internal" / "grok-leg.sh"
EVIDENCE = Path(__file__).with_name("grok_leg_evidence")
_MARKERS = (
    "grok[installed]", "grok[hook-text-reaches-the-model]", "grok[imported-hooks-step-aside]",
    "grok[call-reaches-council]", "grok[council-trusted]",
    "grok[checkpoint-reaches-the-model]", "grok[skill-reaches-the-model]",
    "grok[rules-reach-the-model]", "grok[call-names-the-tree]", "grok[call-is-attributed]",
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
        _grok_leg_drive() {{ cp -r "{recorded}/." "$2/"; return 0; }}
        grok_leg http://origin.invalid || true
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


def test_an_installer_that_left_grok_s_hooks_out_reddens_only_the_install(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "install.log", "Council installed hooks, mcp", "Council installed mcp"))
    _assert_only(out, "FAIL  grok[installed]")


def test_a_hook_that_did_not_run_after_a_tool_reddens_only_the_hook_text(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "model" / "request-4.json", "HK63-NOTICE-PROBE", "nothing-planted"))
    _assert_only(out, "FAIL  grok[hook-text-reaches-the-model]")


def test_an_imported_claude_hook_that_acted_for_grok_reddens_only_the_step_aside(tmp_path: Path) -> None:
    def acted(d: Path) -> None:
        (d / "hooks.log").write_text("[update-notice] OUTPUT: smoke\n")

    out = _run(tmp_path, acted)
    _assert_only(out, "FAIL  grok[imported-hooks-step-aside]")


def test_a_refused_call_reddens_only_the_call(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(
        d / "model" / "request-4.json", '<projects count=\\"1\\">', "MCP server ai-council is not connected"))
    _assert_only(out, "FAIL  grok[call-reaches-council]")


def test_a_checkpoint_grok_cut_reddens_only_the_checkpoint(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(
        d / "model" / "request-6.json", "then finish your reply.", "then finish… [+35363 chars]"))
    _assert_only(out, "FAIL  grok[checkpoint-reaches-the-model]")


def test_an_end_of_turn_that_was_not_held_reddens_only_the_checkpoint(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: (d / "model" / "request-6.json").unlink())
    _assert_only(out, "FAIL  grok[checkpoint-reaches-the-model]")


def test_a_skill_grok_lists_only_from_claude_code_s_folder_reddens_only_the_skill(tmp_path: Path) -> None:
    """The case HK-7.13 measured: Grok lists Claude Code's ``~/.claude/skills`` too, so before Council put
    its link in ``~/.grok/skills`` the model saw the skill from Claude Code's install alone."""
    out = _run(tmp_path, lambda d: _replace(d / "model" / "request-90.json", "/.grok/skills/ai-council/SKILL.md",
                                            "/.claude/skills/ai-council/SKILL.md"))
    _assert_only(out, "FAIL  grok[skill-reaches-the-model]")


def test_a_skill_grok_does_not_list_reddens_only_the_skill(tmp_path: Path) -> None:
    """``request-4.json`` (2026-11-22) lists the skill too — from ``~/.claude/skills``, the state the
    marker exists to tell apart — so the skill leaves both requests."""
    def unlisted(d: Path) -> None:
        for name in ("request-4.json", "request-90.json"):
            _replace(d / "model" / name, "AI Council MCP tools to explore", "a skill of the person's own")

    out = _run(tmp_path, unlisted)
    _assert_only(out, "FAIL  grok[skill-reaches-the-model]")


def test_rules_without_council_s_block_for_grok_redden_only_the_rules(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "model" / "request-90.json", "AI Council is connected to Grok Build",
                                            "AI Council is connected to Codex"))
    _assert_only(out, "FAIL  grok[rules-reach-the-model]")


def test_a_smoke_without_an_analysed_project_warns_about_the_checkpoint(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "evidence.json", '"checkpoint_expected": true',
                                            '"checkpoint_expected": false'))
    assert f"TOTALS pass={_ALL - 1} fail=0 warn=1" in out, out
    assert "grok[checkpoint-reaches-the-model] is NOT verified" in out, out


def test_a_drive_that_failed_reddens_every_marker_with_its_cause(tmp_path: Path) -> None:
    def failed(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"error": "the drive failed: HTTP Error 401"}))

    out = _run(tmp_path, failed)
    assert f"TOTALS pass=0 fail={_ALL} warn=0" in out, out
    assert out.count("HTTP Error 401") == _ALL, out


def test_a_machine_without_grok_is_told_and_judges_nothing(tmp_path: Path) -> None:
    def skipped(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"skipped": "grok is not on this machine"}))

    out = _run(tmp_path, skipped)
    assert "TOTALS pass=0 fail=0 warn=1" in out, out
    assert "grok is not on this machine" in out and "NOT verified" in out, out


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
    _assert_only(out, "FAIL  grok[council-trusted]")


def test_a_drive_that_made_no_run_without_the_bypass_reddens_only_the_trust(tmp_path: Path) -> None:
    def no_second_run(d: Path) -> None:
        evidence = json.loads((d / "evidence.json").read_text(encoding="utf-8"))
        del evidence["trusted"]
        (d / "evidence.json").write_text(json.dumps(evidence), encoding="utf-8")
        (d / "model" / f"request-{TRUSTED_FROM}.json").unlink()

    out = _run(tmp_path, no_second_run)
    _assert_only(out, "FAIL  grok[council-trusted]")


def test_a_tool_call_that_named_no_working_tree_reddens_only_the_tree(tmp_path: Path) -> None:
    """The bridge ran, but where it was started is not a tree it measured: Council's write lands on no branch."""
    def unnamed(d: Path) -> None:
        rows = [json.loads(line) for line in (d / "mcp-seen.jsonl").read_text(encoding="utf-8").splitlines()]
        (d / "mcp-seen.jsonl").write_text("".join(json.dumps({**row, "tree": ""}) + "\n" for row in rows),
                                          encoding="utf-8")
    out = _run(tmp_path, unnamed)
    _assert_only(out, "FAIL  grok[call-names-the-tree]")


def test_a_server_entry_left_in_the_remote_form_reddens_the_tree_and_the_session(tmp_path: Path) -> None:
    """An install before HK-7.43 wrote Council's server as a remote one: calls reach Council, naming
    neither the tree nor the session — no bridge stands between."""
    out = _run(tmp_path, lambda d: _replace(d / "evidence.json", '"mcp_recorded": true', '"mcp_recorded": false'))
    _assert_only(out, "FAIL  grok[call-names-the-tree]", "FAIL  grok[call-is-attributed]")


def test_a_tool_call_that_carried_no_session_reddens_only_the_attribution(tmp_path: Path) -> None:
    """Grok's process has no marker (``session-marker`` not registered, or the client not named)."""
    _assert_only(_run(tmp_path, attribution_evidence.no_session), "FAIL  grok[call-is-attributed]")


def test_a_session_not_from_the_hook_s_marker_reddens_only_the_attribution(tmp_path: Path) -> None:
    _assert_only(_run(tmp_path, attribution_evidence.unverified), "FAIL  grok[call-is-attributed]")


def test_a_session_the_agent_s_record_does_not_name_reddens_only_the_attribution(tmp_path: Path) -> None:
    out = _run(tmp_path, attribution_evidence.another_agent_s("grok_sessions"))
    _assert_only(out, "FAIL  grok[call-is-attributed]")
