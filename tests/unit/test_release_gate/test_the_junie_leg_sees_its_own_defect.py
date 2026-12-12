"""Smoke leg 16zzh (Council in Junie CLI, on a fake LiteLLM proxy, HK-7.35) goes red on each promise it
makes.

The leg drives real Junie, which this gate cannot assume a machine has, so it is driven the way
``test_the_kimi_leg_sees_its_own_defect.py`` drives Kimi's: a real bash ``source``, the real
``junie_leg``, the real judge (``scripts/internal/junie_leg.py judge``) and the real PASS/FAIL lines —
and only ``_junie_leg_drive``, the part that runs Junie, is replaced by evidence.

## The evidence is a real run's, trimmed

``junie_leg_evidence/`` holds what the drive left on 2026-12-10 against the dev stand with Junie CLI
26.11.4 (4231.2 EAP, the public build in a sandbox, HK-D12) and the smoke fixture analysed as a project:
the installer's block about Junie, the self-update status, and a model request of the task after its end
was held once — the update notice the prompt hook printed, the context the PreToolUse hook put beside the
shell's read of ``reporting/service.py`` (both of the leg's entries, whole), the KB-first gate's refusal
of the search of ``ledger/src``, the hint recall put beside a later call, the skill and Council's rules
block Junie put in its capabilities and guidelines, Council's answer to ``list_projects``, and the
completion checkpoint the Stop hook held the end with. Trimmed for the repository and nothing else: the
tool declarations keep only their names, the system prompt and the task's description are cut, the
stand's project list is one project, the checkpoint's rulebook is cut after its opening, and machine
paths are ``<work>``.

## The mutations, each asserted to redden exactly its marker

    junie[installed]                    the installer did not name Junie with its levels
    junie[hook-text-reaches-the-model]  the planted notice is in no user message
    junie[call-reaches-council]         list_projects was not answered by Council
    junie[self-update-runs]             the session's start did not check the install
    junie[skill-reaches-the-model]      the skill is not listed
    junie[rules-reach-the-model]        the guidelines carry no Council block naming Junie
    junie[context-reaches-the-model]    a body of the leg's entries did not reach the model whole
    junie[gate-refusal-reaches-the-model] the KB-first gate did not refuse a search of an unopened place
    junie[recall-reaches-the-model]     no call's answer carried the hint naming the model's own term

## The working tree (HK-7.43)

Junie reaches Council through the hook program's MCP bridge, which it starts in its working folder.
``mcp-seen.jsonl`` is what the recording proxy between the bridge and the stand wrote on 2026-12-04 (Junie 26.11.4,
run with --trust-project; the stand's archive with Junie on the bridge), the tree id neutral; ``evidence.json``
says the proxy recorded (``mcp_recorded``).

    junie[call-names-the-tree]   no tool call through the bridge named a tree, or the entry stayed remote
"""
from __future__ import annotations

import json
import shutil
import subprocess
import textwrap
from collections.abc import Callable
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "junie-leg.sh"
EVIDENCE = Path(__file__).with_name("junie_leg_evidence")
REQUEST = Path("model") / "request-10.json"
_MARKERS = (
    "junie[installed]", "junie[hook-text-reaches-the-model]", "junie[call-reaches-council]",
    "junie[self-update-runs]", "junie[skill-reaches-the-model]", "junie[rules-reach-the-model]",
    "junie[context-reaches-the-model]",
    "junie[gate-refusal-reaches-the-model]", "junie[recall-reaches-the-model]",
    "junie[call-names-the-tree]", "junie[call-is-attributed]",
)
#: The drive asks the base before it reads and names a term in its own words, so the recorded run of
#: 2026-12-10 speaks about the gate and recall too.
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
        _junie_leg_drive() {{ cp -r "{recorded}/." "$2/"; return 0; }}
        junie_leg http://origin.invalid || true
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


def _evidence(recorded: Path) -> dict:
    return json.loads((recorded / "evidence.json").read_text(encoding="utf-8"))


def test_the_recorded_run_passes_every_marker(tmp_path: Path) -> None:
    """The run of 2026-12-10 passes every marker the leg promises, the gate's and recall's included."""
    out = _run(tmp_path)
    for marker in _MARKERS:
        assert f"PASS  {marker}" in out, out
    assert f"TOTALS pass={_ALL} fail=0 warn=0" in out, out


def test_an_installer_that_left_junie_s_hooks_out_reddens_only_the_install(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "install.log", "Council installed hooks, mcp, skill, rules",
                                            "Council installed mcp, skill"))
    _assert_only(out, "FAIL  junie[installed]")


def test_a_hook_that_did_not_run_reddens_only_the_hook_text(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, _evidence(d)["notice"], "nothing-planted"))
    _assert_only(out, "FAIL  junie[hook-text-reaches-the-model]")


def test_a_call_council_did_not_answer_reddens_only_the_call(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, "<projects count=", "Tool not found count="))
    _assert_only(out, "FAIL  junie[call-reaches-council]")


def test_a_session_start_that_checked_nothing_reddens_only_the_self_update(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "evidence.json", "verdict=up-to-date", "verdict=unchecked"))
    _assert_only(out, "FAIL  junie[self-update-runs]")


def test_a_skill_the_agent_does_not_list_reddens_only_the_skill(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, "AI Council MCP tools to explore",
                                            "a skill of the person's own"))
    _assert_only(out, "FAIL  junie[skill-reaches-the-model]")


def test_rules_without_council_s_block_for_the_agent_redden_only_the_rules(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, "AI Council is connected to Junie (JetBrains)",
                                            "AI Council is connected to Codex"))
    _assert_only(out, "FAIL  junie[rules-reach-the-model]")


def test_a_body_cut_short_reddens_only_the_context(tmp_path: Path) -> None:
    """The second body's last line gone, as a channel too narrow for the render would leave it."""
    def cut(d: Path) -> None:
        marker = _evidence(d)["context_marker"]
        _replace(d / REQUEST, f"{marker}-end-1", "…")

    out = _run(tmp_path, cut)
    _assert_only(out, "FAIL  junie[context-reaches-the-model]")


def test_a_request_without_the_gate_s_refusal_reddens_only_the_gate(tmp_path: Path) -> None:
    """The refusal replaced by a notice that is not the gate's: the search went through."""
    def cut(d: Path) -> None:
        _replace(d / REQUEST, "BLOCKED by the AI Council KB-first gate", "a notice that is not the gate")

    out = _run(tmp_path, cut)
    _assert_only(out, "FAIL  junie[gate-refusal-reaches-the-model]")


def test_a_request_without_the_recall_hint_reddens_only_the_recall(tmp_path: Path) -> None:
    """The hint replaced by text that names neither the term nor its entry: recall never arrived."""
    def cut(d: Path) -> None:
        _replace(d / REQUEST, '[Recall] You have used \\"', "[Recall removed ")

    out = _run(tmp_path, cut)
    _assert_only(out, "FAIL  junie[recall-reaches-the-model]")


def test_a_run_without_the_smoke_s_project_warns_that_the_context_is_not_verified(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "evidence.json", _evidence(d)["context_marker"], ""))
    assert "junie[context-reaches-the-model] is NOT verified" in out, out
    assert f"TOTALS pass={_ALL - 1} fail=0 warn=1" in out, out


def test_a_drive_that_failed_reddens_every_marker_with_its_cause(tmp_path: Path) -> None:
    def failed(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"error": "the drive failed: HTTP Error 401"}))

    out = _run(tmp_path, failed)
    for marker in _MARKERS:
        assert f"FAIL  {marker}" in out and "HTTP Error 401" in out, out
    assert f"TOTALS pass=0 fail={_ALL} warn=0" in out, out


def test_a_machine_without_junie_warns_and_verifies_nothing(tmp_path: Path) -> None:
    def skipped(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"skipped": "junie is not on this machine"}))

    out = _run(tmp_path, skipped)
    assert "junie leg not run" in out and "TOTALS pass=0 fail=0 warn=1" in out, out


def _treeless(d: Path) -> None:
    seen = d / "mcp-seen.jsonl"
    rows = [json.loads(line) for line in seen.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert any(row.get("method") == "tools/call" and row.get("tree") for row in rows), "control: a call named one"
    seen.write_text("".join(json.dumps({**row, "tree": ""}) + "\n" for row in rows), encoding="utf-8")


def test_a_tool_call_that_named_no_working_tree_reddens_only_the_tree(tmp_path: Path) -> None:
    """The bridge ran, but where it was started is not a tree it measured: Council's write lands on no branch."""
    _assert_only(_run(tmp_path, _treeless), "FAIL  junie[call-names-the-tree]")


def test_a_server_entry_left_in_the_remote_form_reddens_the_tree_and_the_session(tmp_path: Path) -> None:
    """An install before HK-7.43 wrote Council\'s server as a remote one: calls reach Council, naming
    neither the tree nor the session — no bridge stands between."""
    out = _run(tmp_path, lambda d: _replace(d / "evidence.json", '"mcp_recorded": true', '"mcp_recorded": false'))
    _assert_only(out, "FAIL  junie[call-names-the-tree]", "FAIL  junie[call-is-attributed]")


def _calls(d: Path, change: Callable[[dict], dict]) -> None:
    seen = d / "mcp-seen.jsonl"
    rows = [json.loads(line) for line in seen.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert any(row.get("method") == "tools/call" and row.get("session") for row in rows), "control: a call carried one"
    seen.write_text("".join(json.dumps(change(row) if row.get("method") == "tools/call" else row) + "\n"
                            for row in rows), encoding="utf-8")


def test_a_tool_call_that_carried_no_session_reddens_only_the_attribution(tmp_path: Path) -> None:
    """No marker for the agent's process (``session-marker`` not registered, or the client not named): the
    bridge sends its calls with the tree and no session (HK-7.43)."""
    out = _run(tmp_path, lambda d: _calls(d, lambda row: {**row, "session": "", "source": "none"}))
    _assert_only(out, "FAIL  junie[call-is-attributed]")


def test_a_session_not_from_the_hook_s_marker_reddens_only_the_attribution(tmp_path: Path) -> None:
    """A session the bridge could not check against the client's start (``hook-unverified``) is not the
    marker's word."""
    out = _run(tmp_path, lambda d: _calls(d, lambda row: {**row, "source": "hook-unverified"}))
    _assert_only(out, "FAIL  junie[call-is-attributed]")


def test_a_session_the_agent_s_record_does_not_name_reddens_only_the_attribution(tmp_path: Path) -> None:
    """The call carried a session, but not one the agent ran — another client's marker under a reused pid."""
    def other(d: Path) -> None:
        evidence = json.loads((d / "evidence.json").read_text(encoding="utf-8"))
        evidence["sessions"] = ["another-agent-s-session"]
        (d / "evidence.json").write_text(json.dumps(evidence), encoding="utf-8")
    _assert_only(_run(tmp_path, other), "FAIL  junie[call-is-attributed]")
