"""Smoke leg 16zzf (Council in Goose, on a fake OpenAI-compatible model, HK-7.35) goes red on each promise
it makes.

The leg drives real Goose, which this gate cannot assume a machine has, so it is driven the way
``test_the_codebuddy_leg_sees_its_own_defect.py`` drives CodeBuddy's: a real bash ``source``, the real
``goose_leg``, the real judge (``scripts/internal/goose_leg.py judge``) and the real PASS/FAIL lines — and
only ``_goose_leg_drive``, the part that runs Goose, is replaced by evidence.

## The evidence is a real run's, trimmed

``goose_leg_evidence/`` holds what the drive left on 2026-12-02 against the dev stand with Goose 1.61.1
(the public build in a sandbox, HK-D12): the installer's lines about Goose, what the drive saw of the
update notice (kept through ``goose run``, shown when ``goose session`` opened), the self-update status,
and the last model request of ``goose run`` — the skill list and Council's rules block Goose put in its
system message, the call of ``ai-council__list_projects`` and Council's answer. Trimmed for the repository
and nothing else: the tool declarations keep only their names, the system message keeps the lines judged,
the stand's project list is one project, and machine paths are ``<work>``.

## The working tree (HK-7.43)

Goose reaches Council through the hook program's MCP bridge, which it starts in its working folder.
``mcp-seen.jsonl`` is what the recording proxy between the bridge and the stand wrote on 2026-12-04 (Goose 1.61.1;
the stand's archive with Goose on the bridge), the tree id neutral; ``evidence.json`` says the proxy recorded
(``mcp_recorded``).

    goose[call-names-the-tree]   no tool call through the bridge named a tree, or the entry stayed remote

## The mutations, each asserted to redden exactly its marker

    goose[installed]                  the installer did not name Goose with its levels
    goose[banner-reaches-the-person]  the notice never showed in the window, or goose run took it first
    goose[call-reaches-council]       list_projects was not answered by Council
    goose[self-update-runs]           the session's start did not check the install
    goose[skill-reaches-the-model]    the skill is not listed
    goose[rules-reach-the-model]      the instructions carry no Council block naming Goose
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
LEG = REPO / "scripts" / "internal" / "goose-leg.sh"
EVIDENCE = Path(__file__).with_name("goose_leg_evidence")
REQUEST = Path("model") / "request-3.json"
_MARKERS = (
    "goose[installed]", "goose[banner-reaches-the-person]", "goose[call-reaches-council]",
    "goose[self-update-runs]", "goose[skill-reaches-the-model]", "goose[rules-reach-the-model]",
    "goose[call-names-the-tree]", "goose[call-is-attributed]",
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
        _goose_leg_drive() {{ cp -r "{recorded}/." "$2/"; return 0; }}
        goose_leg http://origin.invalid || true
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


def test_an_installer_that_left_goose_s_hooks_out_reddens_only_the_install(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "install.log", "Council installed hooks, mcp, skill, rules",
                                            "Council installed mcp, skill, rules"))
    _assert_only(out, "FAIL  goose[installed]")


def test_a_notice_the_window_never_showed_reddens_only_the_banner(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "evidence.json", '"notice_in_the_window": true',
                                            '"notice_in_the_window": false'))
    _assert_only(out, "FAIL  goose[banner-reaches-the-person]")


def test_a_notice_goose_run_took_reddens_only_the_banner(tmp_path: Path) -> None:
    """A hook handing the notice over where Goose reads nothing (goose run's session start) removes it
    before the window opens; that it showed afterwards would be luck, not the channel."""
    out = _run(tmp_path, lambda d: _replace(d / "evidence.json", '"kept_through_the_run": true',
                                            '"kept_through_the_run": false'))
    _assert_only(out, "FAIL  goose[banner-reaches-the-person]")


def test_a_call_council_did_not_answer_reddens_only_the_call(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, "<projects count=", "Error: no such extension count="))
    _assert_only(out, "FAIL  goose[call-reaches-council]")


def test_a_session_start_that_checked_nothing_reddens_only_the_self_update(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "evidence.json", "verdict=up-to-date", "verdict=unchecked"))
    _assert_only(out, "FAIL  goose[self-update-runs]")


def test_a_skill_the_agent_does_not_list_reddens_only_the_skill(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, "AI Council MCP tools to explore",
                                            "a skill of the person's own"))
    _assert_only(out, "FAIL  goose[skill-reaches-the-model]")


def test_rules_without_council_s_block_for_the_agent_redden_only_the_rules(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, "AI Council is connected to Goose",
                                            "AI Council is connected to Codex"))
    _assert_only(out, "FAIL  goose[rules-reach-the-model]")


def test_a_drive_that_failed_reddens_every_marker_with_its_cause(tmp_path: Path) -> None:
    def failed(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"error": "the drive failed: HTTP Error 401"}))

    out = _run(tmp_path, failed)
    for marker in _MARKERS:
        assert f"FAIL  {marker}" in out and "HTTP Error 401" in out, out


def _treeless(d: Path) -> None:
    seen = d / "mcp-seen.jsonl"
    rows = [json.loads(line) for line in seen.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert any(row.get("method") == "tools/call" and row.get("tree") for row in rows), "control: a call named one"
    seen.write_text("".join(json.dumps({**row, "tree": ""}) + "\n" for row in rows), encoding="utf-8")


def test_a_tool_call_that_named_no_working_tree_reddens_only_the_tree(tmp_path: Path) -> None:
    """The bridge ran, but where it was started is not a tree it measured: Council's write lands on no branch."""
    _assert_only(_run(tmp_path, _treeless), "FAIL  goose[call-names-the-tree]")


def test_a_server_entry_left_in_the_remote_form_reddens_the_tree_and_the_session(tmp_path: Path) -> None:
    """An install before HK-7.43 wrote Council's server as a remote one: calls reach Council, naming
    neither the tree nor the session — no bridge stands between."""
    out = _run(tmp_path, lambda d: _replace(d / "evidence.json", '"mcp_recorded": true', '"mcp_recorded": false'))
    _assert_only(out, "FAIL  goose[call-names-the-tree]", "FAIL  goose[call-is-attributed]")


def test_a_tool_call_that_carried_no_session_reddens_only_the_attribution(tmp_path: Path) -> None:
    """Goose's process has no marker (``session-marker`` not registered, or the client not named)."""
    _assert_only(_run(tmp_path, attribution_evidence.no_session), "FAIL  goose[call-is-attributed]")


def test_a_session_not_from_the_hook_s_marker_reddens_only_the_attribution(tmp_path: Path) -> None:
    _assert_only(_run(tmp_path, attribution_evidence.unverified), "FAIL  goose[call-is-attributed]")


def test_a_session_the_agent_s_record_does_not_name_reddens_only_the_attribution(tmp_path: Path) -> None:
    out = _run(tmp_path, attribution_evidence.another_agent_s("goose_sessions"))
    _assert_only(out, "FAIL  goose[call-is-attributed]")
