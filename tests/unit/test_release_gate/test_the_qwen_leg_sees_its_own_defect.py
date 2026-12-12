"""Smoke leg 16zr (Council in Qwen Code, on a fake model, HK-7.5) goes red on each promise it makes.

The leg drives real Qwen Code, which this gate cannot assume a machine has, so it is driven the way
``test_the_codex_leg_sees_its_own_defect.py`` drives Codex's: a real bash ``source``, the real
``qwen_leg``, the real judge (``scripts/internal/qwen_leg.py judge``) and the real PASS/FAIL lines —
and only ``_qwen_leg_drive``, the part that runs Qwen, is replaced by evidence.

## The evidence is a real run's, trimmed

``qwen_leg_evidence/`` holds what the drive left on 2026-11-27 against the dev stand with Qwen Code
0.25.0 and the stand's archive of the hook program, in an analysed copy of the smoke fixture: the
installer's lines about Qwen, the model's first request of the run (with the planted notice, the
QWEN.md block and the skill list), the turn's last (carrying the KB gate's refusal of the shell's
search of ``ledger/src``, the read of ``reporting/service.py`` with the file's context appended — the
leg's two entries whole, 10 000 characters, past Claude Code's 8 000 — and the answers of
``tool_search`` and of ``tool_call`` → Council's ``list_projects``), and the request Qwen sends
after the turn — its memory subagent's, which carries the turn's history: the last request of a run
is not always the turn's. Trimmed for the repository and
nothing else: tool definitions keep only their names, the stand's project list is one project, the
key and machine paths are neutral. Each test breaks one piece the way the product breaking would.

## The mutations, each asserted to redden exactly its marker

    qwen[installed]                   the installer did not name Qwen Code with all four levels
    qwen[rules-reach-the-model]       the request carries no Council block from QWEN.md
    qwen[skill-reaches-the-model]     the request lists no ai-council skill
    qwen[hook-text-reaches-the-model] the planted notice is not in the request
    qwen[gate-refusal-reaches-the-model] the read of unasked-about code came back as its content
    qwen[context-reaches-the-model]   the read's answer lacks a body, or carries Qwen's cut notice
    qwen[call-reaches-council]        list_projects was refused instead of answered
    qwen[call-names-qwen]             the stand recorded no session under Qwen's MCP client
    qwen[call-names-the-tree]         no tool call through the bridge named a tree, or no bridge was
                                      registered (the remote entry an install before HK-7.43 wrote)

``mcp-seen.jsonl`` is what the recording proxy between Council's bridge and the stand wrote on
2026-12-04 (Qwen Code 0.25.0, the stand's archive with Qwen on the bridge), the tree id neutral.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import textwrap
from collections.abc import Callable
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "qwen-leg.sh"
EVIDENCE = Path(__file__).with_name("qwen_leg_evidence")
#: The recollection marker is the one the recorded run cannot judge: the run predates
#: ``recall-trigger`` in Qwen's hooks (HK-7.42), so its evidence carries no ``recall_term`` and that
#: marker is NOT verified there. Two tests hold the judge on a planted hint instead.
_MARKERS = (
    "qwen[installed]", "qwen[rules-reach-the-model]", "qwen[skill-reaches-the-model]",
    "qwen[hook-text-reaches-the-model]", "qwen[gate-refusal-reaches-the-model]", "qwen[context-reaches-the-model]",
    "qwen[recall-reaches-the-model]",
    "qwen[call-reaches-council]", "qwen[council-trusted]", "qwen[call-names-qwen]", "qwen[call-names-the-tree]",
    "qwen[call-is-attributed]",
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
        _qwen_leg_drive() {{ cp -r "{recorded}/." "$2/"; return 0; }}
        qwen_leg http://origin.invalid || true
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """))
    proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["bash", str(driver)], cwd=str(REPO), capture_output=True, text=True, timeout=120, check=False,
        env={"PATH": "/usr/bin:/bin", "TMPDIR": str(tmp_path)},
    )
    return proc.stdout + proc.stderr


def _assert_only(out: str, *reds: str, warn: int = 1) -> None:
    """``reds`` are the lines the leg prints on failure, spelled out at each call site: the marker gate
    reads its coverage from these literals."""
    reddened = set()
    for red in reds:
        assert red in out, out
        reddened.add(red.split("FAIL", 1)[1].strip())
    assert reddened <= set(_MARKERS), f"{reddened!r} are not all the leg's markers"
    for marker in _MARKERS:
        if marker not in reddened and not (warn and marker == RECALL):
            assert f"PASS  {marker}" in out, f"{marker} did not pass:\n{out}"
    assert f"TOTALS pass={len(_MARKERS) - len(reds) - warn} fail={len(reds)} warn={warn}" in out, out


def _edit_json(path: Path, change: Callable[[dict], None]) -> None:
    doc = json.loads(path.read_text(encoding="utf-8"))
    change(doc)
    path.write_text(json.dumps(doc), encoding="utf-8")


def _replace(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, f"control: {old!r} is in {path.name}"
    path.write_text(text.replace(old, new), encoding="utf-8")


RECALL = "qwen[recall-reaches-the-model]"
TERM = "LedgerQzWindow"
FQN = "knowledge/note/5e771e7e5e771e7e5e771e7e5e771e7e"
HINT = (f'[Recall] You have used "{TERM}" 5 times in your own reasoning. The knowledge base has: '
        f'"smoke ledger" — read it with get_knowledge("{FQN}")')


def _plant_hint(recorded: Path, text: str = HINT) -> None:
    """The evidence of a run whose recall entry the base answered, and what the tool answered with."""
    _edit_json(recorded / "evidence.json", lambda e: e.update(recall_term=TERM, recall_fqn=FQN))
    path = recorded / "model" / "request-2.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    tool = next(m for m in doc["messages"] if m.get("role") == "tool")
    tool["content"] = f"{tool.get('content')}\n{text}"
    path.write_text(json.dumps(doc), encoding="utf-8")


def test_the_recorded_run_passes_every_marker(tmp_path: Path) -> None:
    out = _run(tmp_path)
    for marker in _MARKERS:
        if marker == RECALL:
            assert f"{RECALL} is NOT verified" in out, out
        else:
            assert f"PASS  {marker}" in out, out
    assert "TOTALS pass=11 fail=0 warn=1" in out, out


def test_a_hint_that_reached_the_model_passes_the_recall(tmp_path: Path) -> None:
    out = _run(tmp_path, _plant_hint)
    assert f"PASS  {RECALL}" in out, out
    assert f"TOTALS pass={len(_MARKERS)} fail=0 warn=0" in out, out


def test_a_hint_that_never_reached_the_model_reddens_only_the_recall(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _plant_hint(d, "nothing about the term"))
    _assert_only(out, "FAIL  qwen[recall-reaches-the-model]", warn=0)


def test_an_installer_that_left_qwen_out_reddens_only_the_install(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(
        d / "install.log", "Council installed hooks, mcp, skill, rules", "Council does not install into it yet"))
    _assert_only(out, "FAIL  qwen[installed]")


def test_a_request_without_the_rules_block_reddens_only_the_rules(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(
        d / "model" / "request-1.json", "AI Council is connected to Qwen Code", "Some other text"))
    _assert_only(out, "FAIL  qwen[rules-reach-the-model]")


def test_a_request_without_the_skill_reddens_only_the_skill(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(
        d / "model" / "request-1.json", "<name>\\nai-council\\n</name>", "<name>\\nother-skill\\n</name>"))
    _assert_only(out, "FAIL  qwen[skill-reaches-the-model]")


def test_a_hook_that_did_not_run_reddens_only_the_hook_text(tmp_path: Path) -> None:
    notice = json.loads((EVIDENCE / "evidence.json").read_text(encoding="utf-8"))["notice"]
    out = _run(tmp_path, lambda d: _replace(d / "model" / "request-1.json", notice, "nothing-planted"))
    _assert_only(out, "FAIL  qwen[hook-text-reaches-the-model]")


def _tool_message(content: str, *, gate: bool) -> Callable[[Path], None]:
    """Every tool message of the gate's call (``gate``) or of the calls after the read (``call_1``,
    ``call_2``), its content replaced in every recorded request that carries it."""
    calls = {"call_g"} if gate else {"call_1", "call_2"}
    return _each_tool_message(calls, lambda _old: content)


def _each_tool_message(calls: set[str], change_content: Callable[[str], str]) -> Callable[[Path], None]:
    def change(recorded: Path) -> None:
        hits = 0
        for path in sorted((recorded / "model").glob("request-*.json")):
            if int(path.stem.split("-")[1]) >= TRUSTED_FROM:
                continue  # the run with no approval bypass is judged by its own marker
            doc = json.loads(path.read_text(encoding="utf-8"))
            for message in doc["messages"]:
                if message.get("role") == "tool" and message.get("tool_call_id") in calls:
                    message["content"] = change_content(json.dumps(message["content"], ensure_ascii=False))
                    hits += 1
            path.write_text(json.dumps(doc), encoding="utf-8")
        assert hits, "control: a recorded request carries such a tool message"
    return change


def test_a_read_the_gate_let_through_reddens_only_the_gate(tmp_path: Path) -> None:
    out = _run(tmp_path, _tool_message("ledger/src/entry.rs:1:pub struct Entry {", gate=True))
    _assert_only(out, "FAIL  qwen[gate-refusal-reaches-the-model]")


def test_a_refusal_of_another_call_does_not_stand_in_for_the_gate_s(tmp_path: Path) -> None:
    """The gate let the search through and refused Qwen's tool_search instead: the refusal is in the
    run, on the wrong call, and only the gate's marker may redden."""
    def moved(recorded: Path) -> None:
        refusal = ""
        for path in sorted((recorded / "model").glob("request-*.json")):
            doc = json.loads(path.read_text(encoding="utf-8"))
            for message in doc["messages"]:
                if message.get("role") == "tool" and message.get("tool_call_id") == "call_g":
                    refusal = refusal or json.dumps(message["content"])
                    message["content"] = "ledger/src/entry.rs:1:pub struct Entry {"
                elif message.get("role") == "tool" and message.get("tool_call_id") == "call_1" and refusal:
                    message["content"] = json.loads(refusal)
            path.write_text(json.dumps(doc), encoding="utf-8")
        assert "BLOCKED by the AI Council KB-first gate" in refusal, "control: the recorded gate refusal"

    out = _run(tmp_path, moved)
    _assert_only(out, "FAIL  qwen[gate-refusal-reaches-the-model]")


def test_a_smoke_without_an_analysed_project_warns_about_the_gate_and_the_context(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _edit_json(
        d / "evidence.json", lambda e: e.update(gate_project=False, context_marker="")))
    assert "TOTALS pass=9 fail=0 warn=3" in out, out
    assert "qwen[gate-refusal-reaches-the-model] is NOT verified" in out, out
    assert "qwen[context-reaches-the-model] is NOT verified" in out, out


def _marker() -> str:
    return json.loads((EVIDENCE / "evidence.json").read_text(encoding="utf-8"))["context_marker"]


def test_a_read_whose_answer_lost_a_body_reddens_only_the_context(tmp_path: Path) -> None:
    """The render named the second entry instead of handing its body over: what Claude Code's 8 000
    would have done to the same two entries."""
    end = f"{_marker()}-end-1"
    out = _run(tmp_path, _each_tool_message({"call_c"}, lambda text: json.loads(
        text.replace(end, "not shown here (4 KB); read it with get_knowledge"))))
    _assert_only(out, "FAIL  qwen[context-reaches-the-model]")


def test_a_context_qwen_cut_reddens_only_the_context(tmp_path: Path) -> None:
    out = _run(tmp_path, _each_tool_message({"call_c"}, lambda text: json.loads(
        text[:-3] + '\\n[hook additional context truncated]"}]')))
    _assert_only(out, "FAIL  qwen[context-reaches-the-model]")


def test_a_read_that_carried_no_context_reddens_only_the_context(tmp_path: Path) -> None:
    out = _run(tmp_path, _each_tool_message({"call_c"}, lambda _old: "Command: cat reporting/service.py\nExit Code: 0"))
    _assert_only(out, "FAIL  qwen[context-reaches-the-model]")


def test_a_refused_call_reddens_only_the_call(tmp_path: Path) -> None:
    out = _run(tmp_path, _tool_message("Tool execution was denied: approval is required", gate=False))
    _assert_only(out, "FAIL  qwen[call-reaches-council]")


def test_a_call_recorded_under_no_qwen_client_reddens_only_the_naming(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _edit_json(d / "evidence.json", lambda e: e.update(sessions=[])))
    _assert_only(out, "FAIL  qwen[call-names-qwen]")


def test_a_drive_that_failed_reddens_every_marker_with_its_cause(tmp_path: Path) -> None:
    def failed(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"error": "the drive failed: HTTP Error 401"}))

    out = _run(tmp_path, failed)
    assert f"TOTALS pass=0 fail={len(_MARKERS)} warn=0" in out, out
    assert out.count("HTTP Error 401") == len(_MARKERS), out


def test_a_machine_without_qwen_is_told_and_judges_nothing(tmp_path: Path) -> None:
    def skipped(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"skipped": "Qwen Code is not installed on this machine"}))

    out = _run(tmp_path, skipped)
    assert "TOTALS pass=0 fail=0 warn=1" in out, out
    assert "Qwen Code is not installed" in out and "NOT verified" in out, out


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
    _assert_only(out, "FAIL  qwen[council-trusted]")


def test_a_drive_that_made_no_run_without_the_bypass_reddens_only_the_trust(tmp_path: Path) -> None:
    def no_second_run(d: Path) -> None:
        evidence = json.loads((d / "evidence.json").read_text(encoding="utf-8"))
        del evidence["trusted"]
        (d / "evidence.json").write_text(json.dumps(evidence), encoding="utf-8")
        (d / "model" / f"request-{TRUSTED_FROM}.json").unlink()

    out = _run(tmp_path, no_second_run)
    _assert_only(out, "FAIL  qwen[council-trusted]")


def test_a_tool_call_that_named_no_working_tree_reddens_only_the_tree(tmp_path: Path) -> None:
    """The bridge ran, but where it was started is not a tree it measured: Council's write lands on no branch."""
    def unnamed(d: Path) -> None:
        rows = [json.loads(line) for line in (d / "mcp-seen.jsonl").read_text(encoding="utf-8").splitlines()]
        (d / "mcp-seen.jsonl").write_text("".join(json.dumps({**row, "tree": ""}) + "\n" for row in rows),
                                          encoding="utf-8")
    out = _run(tmp_path, unnamed)
    _assert_only(out, "FAIL  qwen[call-names-the-tree]")


def test_a_server_entry_left_in_the_remote_form_reddens_the_tree_and_the_session(tmp_path: Path) -> None:
    """An install before HK-7.43 wrote Council\'s server as a remote one: calls reach Council, naming
    neither the tree nor the session — no bridge stands between."""
    out = _run(tmp_path, lambda d: _edit_json(d / "evidence.json", lambda e: e.update(mcp_recorded=False)))
    _assert_only(out, "FAIL  qwen[call-names-the-tree]", "FAIL  qwen[call-is-attributed]")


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
    _assert_only(out, "FAIL  qwen[call-is-attributed]")


def test_a_session_not_from_the_hook_s_marker_reddens_only_the_attribution(tmp_path: Path) -> None:
    """A session the bridge could not check against the client's start (``hook-unverified``) is not the
    marker's word."""
    out = _run(tmp_path, lambda d: _calls(d, lambda row: {**row, "source": "hook-unverified"}))
    _assert_only(out, "FAIL  qwen[call-is-attributed]")


def test_a_session_the_agent_s_record_does_not_name_reddens_only_the_attribution(tmp_path: Path) -> None:
    """The call carried a session, but not one the agent ran — another client's marker under a reused pid."""
    def other(d: Path) -> None:
        evidence = json.loads((d / "evidence.json").read_text(encoding="utf-8"))
        evidence["qwen_sessions"] = ["another-agent-s-session"]
        (d / "evidence.json").write_text(json.dumps(evidence), encoding="utf-8")
    _assert_only(_run(tmp_path, other), "FAIL  qwen[call-is-attributed]")
