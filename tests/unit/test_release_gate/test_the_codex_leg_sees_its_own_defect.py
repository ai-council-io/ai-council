"""Smoke leg 16zq (Council in Codex, on a fake model, HK-7.3) goes red on each promise it makes.

The leg drives real Codex, which this gate cannot assume a machine has, so it is driven the way
``test_the_chat_model_leg_sees_its_own_defect.py`` drives its own: a real bash ``source``, the
real ``codex_leg``, the real judge (``scripts/internal/codex_leg.py judge``) and the real PASS/FAIL
lines — and only ``_codex_leg_drive``, the part that runs Codex, is replaced by evidence.

## The evidence is a real run's, trimmed

``codex_leg_evidence/`` holds what the drive left on 2026-11-27 against the dev stand with Codex
0.169.0, on an analysed copy of the smoke fixture: the installer's log, the model's first request
with the planted notice, the request after the shell's read of ``ledger/src/entry.rs`` (the KB
gate's refusal as the call's output), the request after the read of ``reporting/service.py`` (the
file's context, the leg's entry named in it, as a developer message), the request carrying
``list_projects``' answer, and the request after the end of the turn, which the completion
checkpoint held (Codex ran in a git copy of the fixture with one file changed). ``request-6.json`` is
from a later run, 2026-12-01 against the same stand after HK-7.28 (Codex 0.169.0, no analysed
project): the model's call of ``review_supplied_diff`` and Codex's refusal of it, the request trimmed
to those two items. Trimmed for the repository and nothing else: the tool definitions keep only
their names, the stand's project list is one project, machine paths are neutral and Codex's
identifiers are zeroed. The recollection marker is the one the recorded run cannot judge: the run
predates ``recall-trigger`` in Codex's hooks (HK-7.42), so the evidence carries no ``recall_term`` and
that marker is NOT verified there. Two tests hold the judge on a planted hint instead: one where the
hint reached the model (it passes) and one where it did not (it alone reddens) — the product's live
path is the leg's own run, recorded again by the live leg.

``mcp-seen.jsonl``, ``install.log`` and the evidence's ``sessions``,
``codex_sessions`` and ``mcp_recorded`` are from a run of 2026-12-04 after HK-7.43 (Codex through
Council's MCP bridge, with a recording proxy between the bridge and the stand): what each request the
bridge sent said about Codex's session and tree. Each test breaks one piece the way the product
breaking would.

## The mutations, each asserted to redden exactly its marker

    codex[installed]                   the installer did not name Codex with all four levels
    codex[rules-reach-the-model]       the request carries no Council block from AGENTS.md
    codex[skill-reaches-the-model]     the request lists no ai-council skill
    codex[hook-text-reaches-the-model] the planted notice is not in the request
    codex[gate-refusal-reaches-the-model] the read of unasked-about code came back as its content
    codex[context-reaches-the-model]   Codex cut the file's context, or the leg's entry never reached it
    codex[recall-reaches-the-model]     no hint naming the leg's term and its entry reached the model
    codex[checkpoint-reaches-the-model] Codex cut the checkpoint or saved it to a file, or the turn's end
                                       was not held
    codex[call-reaches-council]        list_projects was refused instead of answered
    codex[paid-review-asks-the-person] review_supplied_diff ran unasked instead of being refused
    codex[call-names-codex]            the stand recorded no session as Codex
    codex[call-is-attributed]          the bridge's tool call carried no session of Codex's, or a session
                                       not from the hook's marker, or no tree; or no bridge was registered
"""
from __future__ import annotations

import json
import shutil
import subprocess
import textwrap
from collections.abc import Callable
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "codex-leg.sh"
EVIDENCE = Path(__file__).with_name("codex_leg_evidence")
_MARKERS = (
    "codex[installed]", "codex[rules-reach-the-model]", "codex[skill-reaches-the-model]",
    "codex[hook-text-reaches-the-model]", "codex[gate-refusal-reaches-the-model]", "codex[context-reaches-the-model]",
    "codex[recall-reaches-the-model]", "codex[checkpoint-reaches-the-model]", "codex[call-reaches-council]",
    "codex[paid-review-asks-the-person]", "codex[call-names-codex]", "codex[call-is-attributed]",
)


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
        _codex_leg_drive() {{ cp -r "{recorded}/." "$2/"; return 0; }}
        codex_leg http://origin.invalid || true
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """))
    proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["bash", str(driver)], cwd=str(REPO), capture_output=True, text=True, timeout=120, check=False,
        env={"PATH": "/usr/bin:/bin", "TMPDIR": str(tmp_path)},
    )
    return proc.stdout + proc.stderr


def _assert_only(out: str, red: str, warn: int = 1) -> None:
    """``red`` is the line the leg prints on failure, spelled out at each call site: the marker gate
    reads its coverage from these literals."""
    assert red in out, out
    reddened = red.split("FAIL", 1)[1].strip()
    assert reddened in _MARKERS, f"{reddened!r} is not one of the leg's markers"
    for marker in _MARKERS:
        if marker != reddened and not (warn and marker == RECALL):
            assert f"PASS  {marker}" in out, f"{marker} did not pass:\n{out}"
    assert f"TOTALS pass={len(_MARKERS) - 1 - warn} fail=1 warn={warn}" in out, out


def _edit_json(path: Path, change: Callable[[dict], None]) -> None:
    doc = json.loads(path.read_text(encoding="utf-8"))
    change(doc)
    path.write_text(json.dumps(doc), encoding="utf-8")


def _recorded(field: str) -> str:
    return str(json.loads((EVIDENCE / "evidence.json").read_text(encoding="utf-8"))[field])


def _replace_in_requests(recorded: Path, old: str, new: str) -> None:
    """``old`` replaced in every request it is in: a developer message stays in the history after it."""
    hits = [path for path in sorted((recorded / "model").glob("request-*.json")) if old in path.read_text("utf-8")]
    assert hits, f"control: {old!r} is in a recorded request"
    for path in hits:
        _replace(path, old, new)


def _set_output(recorded: Path, call_id: str, output: str) -> None:
    """The output Codex handed the model for ``call_id``, replaced in every request that carries it."""
    hits = 0
    for path in sorted((recorded / "model").glob("request-*.json")):
        doc = json.loads(path.read_text(encoding="utf-8"))
        for item in doc["input"]:
            if isinstance(item, dict) and item.get("type") == "function_call_output" and item.get("call_id") == call_id:
                item["output"] = output
                hits += 1
        path.write_text(json.dumps(doc), encoding="utf-8")
    assert hits, f"control: the output of {call_id} is in a recorded request"


def _replace(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, f"control: {old!r} is in {path.name}"
    path.write_text(text.replace(old, new), encoding="utf-8")


def test_the_recorded_run_passes_every_marker(tmp_path: Path) -> None:
    out = _run(tmp_path)
    for marker in _MARKERS:
        if marker == RECALL:
            assert f"{RECALL} is NOT verified" in out, out
        else:
            assert f"PASS  {marker}" in out, out
    assert "TOTALS pass=11 fail=0 warn=1" in out, out


RECALL = "codex[recall-reaches-the-model]"
TERM = "LedgerQzWindow"
FQN = "knowledge/note/5e771e7e5e771e7e5e771e7e5e771e7e"
HINT = (f'[Recall] You have used "{TERM}" 5 times in your own reasoning. The knowledge base has: '
        f'"smoke ledger" — read it with get_knowledge("{FQN}")')


def _plant_hint(recorded: Path, text: str = HINT) -> None:
    """The evidence of a run whose recall entry the base answered, and what the model was handed."""
    _edit_json(recorded / "evidence.json", lambda e: e.update(recall_term=TERM, recall_fqn=FQN))
    path = recorded / "model" / "request-3.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["input"].append({"type": "message", "role": "developer",
                         "content": [{"type": "input_text", "text": text}]})
    path.write_text(json.dumps(doc), encoding="utf-8")


def test_a_hint_that_reached_the_model_passes_the_recall(tmp_path: Path) -> None:
    out = _run(tmp_path, _plant_hint)
    assert f"PASS  {RECALL}" in out, out
    assert f"TOTALS pass={len(_MARKERS)} fail=0 warn=0" in out, out


def test_a_hint_that_never_reached_the_model_reddens_only_the_recall(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _plant_hint(d, "nothing about the term"))
    _assert_only(out, "FAIL  codex[recall-reaches-the-model]", warn=0)


def test_an_installer_that_left_codex_out_reddens_only_the_install(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(
        d / "install.log", "Council installed hooks, mcp, skill, rules", "Council does not install into it yet"))
    _assert_only(out, "FAIL  codex[installed]")


def test_a_request_without_the_rules_block_reddens_only_the_rules(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(
        d / "model" / "request-1.json", "AI Council is connected to Codex", "Some other text"))
    _assert_only(out, "FAIL  codex[rules-reach-the-model]")


def test_a_request_without_the_skill_reddens_only_the_skill(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "model" / "request-1.json", "ai-council/SKILL.md", "other/SKILL.md"))
    _assert_only(out, "FAIL  codex[skill-reaches-the-model]")


def test_a_hook_that_did_not_run_reddens_only_the_hook_text(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "model" / "request-1.json", _recorded("notice"), "nothing-planted"))
    _assert_only(out, "FAIL  codex[hook-text-reaches-the-model]")


def test_a_read_the_gate_let_through_reddens_only_the_gate(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _set_output(d, "call_g", "pub struct Entry { pub amount: i64 }"))
    _assert_only(out, "FAIL  codex[gate-refusal-reaches-the-model]")


def test_a_context_codex_cut_reddens_only_the_context(tmp_path: Path) -> None:
    marker = _recorded("context_marker")
    out = _run(tmp_path, lambda d: _replace_in_requests(d, marker, f"{marker} …4567 tokens truncated…"))
    _assert_only(out, "FAIL  codex[context-reaches-the-model]")


def test_a_context_that_never_carried_the_leg_s_entry_reddens_only_the_context(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace_in_requests(d, _recorded("context_marker"), "some-other-entry"))
    _assert_only(out, "FAIL  codex[context-reaches-the-model]")


CHECKPOINT = "AI Council completion checkpoint"


def test_a_checkpoint_codex_cut_reddens_only_the_checkpoint(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace_in_requests(d, CHECKPOINT, f"{CHECKPOINT} …86850 tokens truncated…"))
    _assert_only(out, "FAIL  codex[checkpoint-reaches-the-model]")


def test_a_checkpoint_codex_saved_to_a_file_reddens_only_the_checkpoint(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace_in_requests(
        d, CHECKPOINT, f"{CHECKPOINT} Full hook output saved to: /tmp/hook_outputs/x/y.txt"))
    _assert_only(out, "FAIL  codex[checkpoint-reaches-the-model]")


def test_a_turn_end_that_was_not_held_reddens_only_the_checkpoint(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace_in_requests(d, CHECKPOINT, "some other prompt"))
    _assert_only(out, "FAIL  codex[checkpoint-reaches-the-model]")


def test_a_smoke_without_an_analysed_project_warns_about_the_gate_and_the_context_only(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _edit_json(d / "evidence.json", lambda e: e.update(context_marker="")))
    assert "TOTALS pass=8 fail=0 warn=4" in out, out
    assert "codex[recall-reaches-the-model] is NOT verified" in out, out
    assert "codex[checkpoint-reaches-the-model] is NOT verified" in out, out
    assert "codex[context-reaches-the-model] is NOT verified" in out, out
    assert "codex[gate-refusal-reaches-the-model] is NOT verified" in out, out


def test_a_refused_call_reddens_only_the_call(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _set_output(
        d, "call_1", "MCP tool call requires approval, but approval policy is never"))
    _assert_only(out, "FAIL  codex[call-reaches-council]")


def test_a_paid_review_codex_ran_unasked_reddens_only_the_paid_review(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _set_output(
        d, "call_2", "Error executing tool review_supplied_diff: Project 'smoke' not found"))
    _assert_only(out, "FAIL  codex[paid-review-asks-the-person]")


def test_a_call_recorded_under_the_server_s_own_name_reddens_only_the_naming(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _edit_json(d / "evidence.json", lambda e: e.update(sessions=[])))
    _assert_only(out, "FAIL  codex[call-names-codex]")


def _rewrite_calls(recorded: Path, change: Callable[[dict], None]) -> None:
    """Every ``tools/call`` row the recording proxy wrote, changed by ``change``."""
    path = recorded / "mcp-seen.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    calls = [row for row in rows if row["method"] == "tools/call"]
    assert calls, "control: the recorded proxy saw a tools/call"
    for row in calls:
        change(row)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_a_call_without_codex_s_session_reddens_only_the_attribution(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _rewrite_calls(d, lambda row: row.update(session="", source="none")))
    _assert_only(out, "FAIL  codex[call-is-attributed]")


def test_a_call_under_another_session_reddens_only_the_attribution(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _rewrite_calls(d, lambda row: row.update(session="someone-else")))
    _assert_only(out, "FAIL  codex[call-is-attributed]")


def test_an_unverified_marker_reddens_only_the_attribution(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _rewrite_calls(d, lambda row: row.update(source="hook-unverified")))
    _assert_only(out, "FAIL  codex[call-is-attributed]")


def test_the_bridge_can_name_codex_s_thread_from_the_request(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _rewrite_calls(d, lambda row: row.update(thread=row["session"], source="spawner")))
    assert "PASS  codex[call-is-attributed]" in out, out
    assert "TOTALS pass=11 fail=0 warn=1" in out, out


def test_a_marker_cannot_replace_the_thread_in_a_codex_request(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _rewrite_calls(d, lambda row: row.update(thread="another-thread")))
    _assert_only(out, "FAIL  codex[call-is-attributed]")


def test_a_call_without_a_tree_reddens_only_the_attribution(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _rewrite_calls(d, lambda row: row.update(tree="")))
    _assert_only(out, "FAIL  codex[call-is-attributed]")


def test_an_install_without_the_bridge_reddens_only_the_attribution(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _edit_json(d / "evidence.json", lambda e: e.update(mcp_recorded=False)))
    _assert_only(out, "FAIL  codex[call-is-attributed]")


def test_a_drive_that_failed_reddens_every_marker_with_its_cause(tmp_path: Path) -> None:
    def failed(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"error": "the drive failed: HTTP Error 401"}))

    out = _run(tmp_path, failed)
    assert f"TOTALS pass=0 fail={len(_MARKERS)} warn=0" in out, out
    assert out.count("HTTP Error 401") == len(_MARKERS), out


def test_a_machine_without_codex_is_told_and_judges_nothing(tmp_path: Path) -> None:
    def skipped(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"skipped": "codex is not installed on this machine"}))

    out = _run(tmp_path, skipped)
    assert "TOTALS pass=0 fail=0 warn=1" in out, out
    assert "codex is not installed" in out and "NOT verified" in out, out
