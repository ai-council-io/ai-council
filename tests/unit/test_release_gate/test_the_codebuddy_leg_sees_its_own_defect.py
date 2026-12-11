"""Smoke leg 16zzd (Council in CodeBuddy Code, on a fake OpenAI-compatible model, HK-7.35, HK-7.39) goes red on each
promise it makes.

The leg drives real CodeBuddy, which this gate cannot assume a machine has, so it is driven the way
``test_the_factory_leg_sees_its_own_defect.py`` drives Droid's: a real bash ``source``, the real
``codebuddy_leg``, the real judge (``scripts/internal/codebuddy_leg.py judge``) and the real PASS/FAIL
lines — and only ``_codebuddy_leg_drive``, the part that runs CodeBuddy, is replaced by evidence.

## The evidence is a real run's, trimmed

``codebuddy_leg_evidence/`` holds what the drive left on 2026-12-09 against the dev stand (hooks archive
``15532017…``) with CodeBuddy 2.188.1 (the public npm build in a sandbox, HK-D12), in a git copy of the smoke's
analysed project (HK-7.39): the installer's block about CodeBuddy Code, the self-update status, the recording
proxy's rows, and the model's last request — the update notice the prompt hook printed, the skill list and
Council's rules block CodeBuddy put in its messages, the first search's answer (the project's rulebook handed
over; the KB gate's refusal of that call lost to it, as CodeBuddy hands over only the later-registered hook's
refusal), the same search sent again and refused by the gate, the read of ``reporting/service.py`` refused as
its knowledge was queued, sent again and refused with that knowledge handed over, sent again and run, the tool
search, Council's answer through ``DeferExecuteTool``, ``echo recall`` — its recollection queued, the call
refused by CodeBuddy's own approval after the hooks — and ``echo after``, refused with the recollection handed
over, sent again and refused by CodeBuddy's approval; the turn's end held by the checklist. The model names the
leg's term in its own text beside the search, the read, Council's tool and ``echo recall``. Trimmed for the
repository and nothing else: the tool declarations keep only their names, the system prompt its opening, the
user messages the parts judged, a gate's refusal its opening through its sentence, a hand-over its opening,
its rulebook's closing words, its recall line and the last line of each of the leg's entries, other answers
their opening, the stand's project list is one project, the installer's log its block about CodeBuddy Code,
and machine paths are ``<work>``.

## The mutations, each asserted to redden exactly its marker

    codebuddy[installed]                    the installer did not name CodeBuddy with its levels, or did
                                            not tell the person how codebuddy -p lets Council's tools run
    codebuddy[hook-text-reaches-the-model]  the planted notice is in no user message
    codebuddy[call-reaches-council]         list_projects was not answered by Council
    codebuddy[self-update-runs]             the session's start did not check the install
    codebuddy[skill-reaches-the-model]      the skill is not listed
    codebuddy[rules-reach-the-model]        the instructions carry no Council block naming CodeBuddy Code
    codebuddy[gate-refusal-reaches-the-model]  the search reached CodeBuddy's approval, the gate's words answered
                                          another call, or the refusal was of another command; no analysed
                                          project is a WARN
    codebuddy[context-reaches-the-model]    an entry's last line is missing, or the bodies came in another
                                          call's answer; no entries written is a WARN
    codebuddy[rulebook-reaches-the-model]   no answer carried the rulebook, or two did
    codebuddy[recall-reaches-the-model]     no refusal carried the hint, or the hint came in an answer that
                                          was not a hand-over; a term the base did not answer is a WARN

## The working tree (HK-7.43)

CodeBuddy reaches Council through the hook program's MCP bridge, which it starts in its working folder.
``mcp-seen.jsonl`` is what the recording proxy between the bridge and the stand wrote in the same run, the tree id
neutral; ``evidence.json`` says the proxy recorded
(``mcp_recorded``).

    codebuddy[call-names-the-tree]   no tool call through the bridge named a tree, or the entry stayed remote
"""
from __future__ import annotations

import json
import shutil
import subprocess
import textwrap
from collections.abc import Callable
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "codebuddy-leg.sh"
EVIDENCE = Path(__file__).with_name("codebuddy_leg_evidence")
REQUEST = Path("model") / "request-12.json"
_MARKERS = (
    "codebuddy[installed]", "codebuddy[hook-text-reaches-the-model]", "codebuddy[call-reaches-council]",
    "codebuddy[self-update-runs]", "codebuddy[skill-reaches-the-model]", "codebuddy[rules-reach-the-model]",
    "codebuddy[call-names-the-tree]", "codebuddy[call-is-attributed]", "codebuddy[gate-refusal-reaches-the-model]",
    "codebuddy[context-reaches-the-model]", "codebuddy[rulebook-reaches-the-model]",
    "codebuddy[recall-reaches-the-model]",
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
        _codebuddy_leg_drive() {{ cp -r "{recorded}/." "$2/"; return 0; }}
        codebuddy_leg http://origin.invalid || true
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
    out = _run(tmp_path)
    for marker in _MARKERS:
        assert f"PASS  {marker}" in out, out
    assert f"TOTALS pass={_ALL} fail=0 warn=0" in out, out


def test_an_installer_that_left_codebuddy_s_hooks_out_reddens_only_the_install(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "install.log", "Council installed hooks, mcp, skill, rules",
                                            "Council installed skill"))
    _assert_only(out, "FAIL  codebuddy[installed]")


def test_an_installer_silent_on_the_allowance_reddens_only_the_install(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "install.log", "DeferExecuteTool(mcp__ai-council__*)",
                                            "nothing to allow"))
    _assert_only(out, "FAIL  codebuddy[installed]")


def test_a_hook_that_did_not_run_reddens_only_the_hook_text(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, _evidence(d)["notice"], "nothing-planted"))
    _assert_only(out, "FAIL  codebuddy[hook-text-reaches-the-model]")


def test_a_call_council_did_not_answer_reddens_only_the_call(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, "<projects count=",
                                            "Error: Permission to use DeferExecuteTool has been denied count="))
    _assert_only(out, "FAIL  codebuddy[call-reaches-council]")


def test_a_session_start_that_checked_nothing_reddens_only_the_self_update(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "evidence.json", "verdict=up-to-date", "verdict=unchecked"))
    _assert_only(out, "FAIL  codebuddy[self-update-runs]")


def test_a_skill_the_agent_does_not_list_reddens_only_the_skill(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, "AI Council MCP tools to explore",
                                            "a skill of the person's own"))
    _assert_only(out, "FAIL  codebuddy[skill-reaches-the-model]")


def test_rules_without_council_s_block_for_the_agent_redden_only_the_rules(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, "AI Council is connected to CodeBuddy Code",
                                            "AI Council is connected to Codex"))
    _assert_only(out, "FAIL  codebuddy[rules-reach-the-model]")


def test_a_drive_that_failed_reddens_every_marker_with_its_cause(tmp_path: Path) -> None:
    def failed(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"error": "the drive failed: HTTP Error 401"}))

    out = _run(tmp_path, failed)
    for marker in _MARKERS:
        assert f"FAIL  {marker}" in out and "HTTP Error 401" in out, out
    assert f"TOTALS pass=0 fail={_ALL} warn=0" in out, out


def test_a_machine_without_codebuddy_warns_and_verifies_nothing(tmp_path: Path) -> None:
    def skipped(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"skipped": "codebuddy is not on this machine"}))

    out = _run(tmp_path, skipped)
    assert "codebuddy leg not run" in out and "TOTALS pass=0 fail=0 warn=1" in out, out


def _treeless(d: Path) -> None:
    seen = d / "mcp-seen.jsonl"
    rows = [json.loads(line) for line in seen.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert any(row.get("method") == "tools/call" and row.get("tree") for row in rows), "control: a call named one"
    seen.write_text("".join(json.dumps({**row, "tree": ""}) + "\n" for row in rows), encoding="utf-8")


def test_a_tool_call_that_named_no_working_tree_reddens_only_the_tree(tmp_path: Path) -> None:
    """The bridge ran, but where it was started is not a tree it measured: Council's write lands on no branch."""
    _assert_only(_run(tmp_path, _treeless), "FAIL  codebuddy[call-names-the-tree]")


def test_a_server_entry_left_in_the_remote_form_reddens_the_tree_and_the_session(tmp_path: Path) -> None:
    """An install before HK-7.43 wrote Council\'s server as a remote one: calls reach Council, naming
    neither the tree nor the session — no bridge stands between."""
    out = _run(tmp_path, lambda d: _replace(d / "evidence.json", '"mcp_recorded": true', '"mcp_recorded": false'))
    _assert_only(out, "FAIL  codebuddy[call-names-the-tree]", "FAIL  codebuddy[call-is-attributed]")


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
    _assert_only(out, "FAIL  codebuddy[call-is-attributed]")


def test_a_session_not_from_the_hook_s_marker_reddens_only_the_attribution(tmp_path: Path) -> None:
    """A session the bridge could not check against the client's start (``hook-unverified``) is not the
    marker's word."""
    out = _run(tmp_path, lambda d: _calls(d, lambda row: {**row, "source": "hook-unverified"}))
    _assert_only(out, "FAIL  codebuddy[call-is-attributed]")


def test_a_session_the_agent_s_record_does_not_name_reddens_only_the_attribution(tmp_path: Path) -> None:
    """The call carried a session, but not one the agent ran — another client's marker under a reused pid."""
    def other(d: Path) -> None:
        evidence = json.loads((d / "evidence.json").read_text(encoding="utf-8"))
        evidence["sessions"] = ["another-agent-s-session"]
        (d / "evidence.json").write_text(json.dumps(evidence), encoding="utf-8")
    _assert_only(_run(tmp_path, other), "FAIL  codebuddy[call-is-attributed]")


#: The KB gate's refusal opens with this sentence (``council-hooks/src/hooks/kb_gate.rs::PHRASE``).
_GATE_PHRASE = "BLOCKED by the AI Council KB-first gate"
#: What CodeBuddy hands the model for a Bash call Council's hooks let through in ``codebuddy -p`` with only
#: Council's tools allowed: its own refusal, after the hooks (measured on 2.188.1, HK-7.39).
_SEARCH_LET_THROUGH = ("Error: Permission to use Bash has been denied because this tool requires approval but "
                       "permission prompts are not available in non-interactive mode")


def _searched(d: Path) -> list[str]:
    """The answers to the ``Bash`` calls with the search, as the request carries them: the rulebook handed
    over first (the gate's refusal of that call lost to it), then the same search sent again and refused
    by the gate."""
    request = json.loads((d / REQUEST).read_text(encoding="utf-8"))
    calls = {call["id"] for message in request["messages"] for call in message.get("tool_calls") or []
             if "grep -rn Entry ledger/src" in call["function"]["arguments"]}
    answers = [message["content"] for message in request["messages"]
               if message.get("role") == "tool" and message.get("tool_call_id") in calls]
    assert any(_GATE_PHRASE in answer for answer in answers), f"control: the gate refused the search, {answers!r}"
    return answers


def test_a_search_the_gate_let_through_reddens_only_the_gate(tmp_path: Path) -> None:
    """No gate is registered for CodeBuddy, or it let the place through: the search reached CodeBuddy's own
    approval, which refused it."""
    def ran(d: Path) -> None:
        refused = next(answer for answer in _searched(d) if _GATE_PHRASE in answer)
        _replace(d / REQUEST, json.dumps(refused)[1:-1], _SEARCH_LET_THROUGH)
        _replace(d / REQUEST, _GATE_PHRASE, "the search ran")

    _assert_only(_run(tmp_path, ran), "FAIL  codebuddy[gate-refusal-reaches-the-model]")


def test_the_gate_s_words_in_another_call_s_answer_redden_only_the_gate(tmp_path: Path) -> None:
    """The refusal must be the answer to the search, not text that reached the model with another call."""
    def moved(d: Path) -> None:
        _searched(d)
        _replace(d / REQUEST, _GATE_PHRASE, "the search ran")
        _replace(d / REQUEST, '<projects count=\\"1\\">', f'<projects count=\\"1\\">{_GATE_PHRASE}')

    _assert_only(_run(tmp_path, moved), "FAIL  codebuddy[gate-refusal-reaches-the-model]")


def test_a_refusal_of_another_command_reddens_only_the_gate(tmp_path: Path) -> None:
    """The gate refused a call, but not the search of the folder nothing opened: the judge finds the call by
    the command it ran."""
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, "grep -rn Entry ledger/src", "grep -rn Entry inventory"))
    _assert_only(out, "FAIL  codebuddy[gate-refusal-reaches-the-model]")


def test_a_smoke_without_an_analysed_project_warns_on_the_gate_and_the_rulebook(tmp_path: Path) -> None:
    """With no analysed project to run in, nothing guards a place and no project's rulebook is there to hand
    over: both are named as not verified, not passed."""
    out = _run(tmp_path, lambda d: _replace(d / "evidence.json", '"gate_project": true', '"gate_project": false'))
    assert "codebuddy[gate-refusal-reaches-the-model] has no analysed project to read" in out, out
    assert "codebuddy[rulebook-reaches-the-model] has no analysed project to read" in out, out
    assert f"TOTALS pass={_ALL - 2} fail=0 warn=2" in out, out


#: The words a hand-over's refusal carries when it hands over the project's rulebook (``drain::what_it_is``).
_WHOLE_RULEBOOK = "That text is the project's own rulebook, delivered whole"


def _ends(d: Path) -> list[str]:
    """The last line of each of the leg's entries, which only a body handed over whole carries."""
    marker = _evidence(d)["context_marker"]
    assert marker, "control: the run wrote its entries"
    return [f"{marker}-end-{n}" for n in range(2)]


def test_an_entry_cut_short_reddens_only_the_file_s_knowledge(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, _ends(d)[1], "cut"))
    _assert_only(out, "FAIL  codebuddy[context-reaches-the-model]")


def test_bodies_in_another_call_s_answer_redden_only_the_file_s_knowledge(tmp_path: Path) -> None:
    """CodeBuddy's model reads nothing beside a call: the bodies must be the hand-over that refused the read,
    not words another hand-over carried — here the search's, which handed the rulebook over."""
    def moved(d: Path) -> None:
        ends = _ends(d)
        for end in ends:
            _replace(d / REQUEST, end, "elsewhere")
        _replace(d / REQUEST, _WHOLE_RULEBOOK, f"{_WHOLE_RULEBOOK} {' '.join(ends)}")

    _assert_only(_run(tmp_path, moved), "FAIL  codebuddy[context-reaches-the-model]")


def test_a_run_whose_entries_were_not_written_warns_on_the_file_s_knowledge(tmp_path: Path) -> None:
    def unwritten(d: Path) -> None:
        _replace(d / "evidence.json", f'"context_marker": "{_evidence(d)["context_marker"]}"', '"context_marker": ""')

    out = _run(tmp_path, unwritten)
    assert "codebuddy[context-reaches-the-model] has no analysed project to read" in out, out
    assert f"TOTALS pass={_ALL - 1} fail=0 warn=1" in out, out


def test_a_rulebook_no_answer_carried_reddens_only_the_rulebook(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, _WHOLE_RULEBOOK, "a summary of the rules"))
    _assert_only(out, "FAIL  codebuddy[rulebook-reaches-the-model]")


def test_a_rulebook_handed_over_twice_reddens_only_the_rulebook(tmp_path: Path) -> None:
    """CodeBuddy's record did not confirm the first hand-over, so the hook handed the rulebook over again."""
    again = f"was not run yet — this session is receiving the project rulebook. {_WHOLE_RULEBOOK}"
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, '<projects count=\\"1\\">', f"{again} <projects"))
    _assert_only(out, "FAIL  codebuddy[rulebook-reaches-the-model]")
    assert "the rulebook was handed over 2 times" in out, out


_RECALL = "[Recall] You have used"


def test_a_hint_no_refusal_carried_reddens_only_recall(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, _RECALL, "[Recall] gone"))
    _assert_only(out, "FAIL  codebuddy[recall-reaches-the-model]")


def test_a_hint_in_an_answer_that_was_no_hand_over_reddens_only_recall(tmp_path: Path) -> None:
    """CodeBuddy's model reads nothing beside a call: a hint is good only as the refusal that handed it over —
    here it stands in an answer of ``echo after`` that was no hand-over, and the hand-over's sentence is gone."""
    def ran(d: Path) -> None:
        body = json.loads((d / REQUEST).read_text(encoding="utf-8"))
        refusal = next(m for m in body["messages"] if m.get("role") == "tool" and _RECALL in m["content"])
        hint = refusal["content"][refusal["content"].index(_RECALL):]
        refusal["content"] = _SEARCH_LET_THROUGH + "\n" + hint
        (d / REQUEST).write_text(json.dumps(body), encoding="utf-8")

    _assert_only(_run(tmp_path, ran), "FAIL  codebuddy[recall-reaches-the-model]")


def test_a_term_the_base_did_not_answer_warns_on_recall(tmp_path: Path) -> None:
    def unanswered(d: Path) -> None:
        _replace(d / "evidence.json", f'"recall_term": "{_evidence(d)["recall_term"]}"', '"recall_term": ""')

    out = _run(tmp_path, unanswered)
    assert "codebuddy[recall-reaches-the-model] has no analysed project to read" in out, out
    assert f"TOTALS pass={_ALL - 1} fail=0 warn=1" in out, out
