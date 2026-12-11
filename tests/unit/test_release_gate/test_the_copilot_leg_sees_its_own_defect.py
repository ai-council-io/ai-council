"""Smoke leg 16zzb (Council in GitHub Copilot CLI, on a fake OpenAI-compatible model, HK-7.35) goes red on
each promise it makes.

The leg drives real Copilot CLI, which this gate cannot assume a machine has, so it is driven the way
``test_the_crush_leg_sees_its_own_defect.py`` drives Crush's: a real bash ``source``, the real
``copilot_leg``, the real judge (``scripts/internal/copilot_leg.py judge``) and the real PASS/FAIL lines —
and only ``_copilot_leg_drive``, the part that runs Copilot, is replaced by evidence.

## The evidence is a real run's, trimmed

``copilot_leg_evidence/`` holds what the drive left on 2026-12-04 against the dev stand (hooks archive
``2eed315f…``) with Copilot CLI 1.0.118 (the npm release build in a sandbox, HK-D12), in a copy of the
smoke's analysed fixture: the installer's block about Copilot CLI, the self-update status, and the model
request that carried both tool answers — the skill list and Council's rules block from the system prompt,
the user's message with the update notice the prompt hook added, the hand-over's refusal of the shell's
search of ``ledger/src`` (``call_g``) carrying the project's rulebook, the KB gate's refusal of the same
search sent again (``call_gr``), the message Copilot added after ``view`` of
``reporting/service.py`` (``call_v``) carrying the context hook's text with the body of the leg's entry
on that file (two entries, 11 241 characters of render — past what Claude Code carries beside a call),
Council's answer to ``ai-council-list_projects``, the shell's ``echo`` (``call_e``) and the message Copilot
added after it carrying the recall hook's hint on the term the model named in its own words beside its
calls (``Ledger<letters>Window``, five times before that call), and the completion checkpoint. Trimmed for
the repository and nothing else: the tool declarations keep only their names, the system prompt keeps the
two blocks judged, the project's rulebook the prompt hooks added after the notice is cut, the stand's
project list is the run's one project, the rulebook in the hand-over's refusal keeps only its first and last
sentences, and machine paths are ``<work>``.

``mcp-seen.jsonl`` and the evidence's ``sessions`` and ``mcp_recorded`` come from the run of 2026-12-04 that
added the bridge's attribution (HK-7.37 part 2d, hooks archive ``2d57d5d3…``): what the leg's recording proxy
wrote down about each request Council's MCP bridge sent — its method, the session id and its source — and
Copilot's own session id. Kept whole: the bridge connects before the session's start hook writes the
marker, so the opening requests carry no session and only the tool call does.

## The mutations, each asserted to redden exactly its marker

    copilot[installed]                    the installer did not name Copilot CLI with its levels, or did
                                          not tell the person what ``copilot -p`` needs
    copilot[hook-text-reaches-the-model]  the planted notice is in no user message
    copilot[gate-refusal-reaches-the-model]  the search came back as its output, or the refusal stands in
                                          another call's answer; with no analysed project it is a WARN
    copilot[context-reaches-the-model]    the body's last line is in no user message, or stands in a tool's
                                          answer; with no entry written it is a WARN
    copilot[rulebook-reaches-the-model]   no call's answer carried the rulebook, or two did (a hand-over
                                          Copilot's record did not confirm); with no analysed project a WARN
    copilot[recall-reaches-the-model]     no hint names the term, the hint names another entry, or it stands
                                          in a tool's answer; with no term the base answered it is a WARN
    copilot[call-reaches-council]         list_projects was refused instead of answered
    copilot[call-is-attributed]           the bridge's tool call carried no session, another session, or a
                                          session the hook's marker did not give it; or the install
                                          registered no bridge address to record at
    copilot[self-update-runs]             the session's start did not check the install
    copilot[skill-reaches-the-model]      the skill is not listed
    copilot[rules-reach-the-model]        the instructions carry no Council block naming Copilot CLI
"""
from __future__ import annotations

import json
import shutil
import subprocess
import textwrap
from collections.abc import Callable
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "copilot-leg.sh"
EVIDENCE = Path(__file__).with_name("copilot_leg_evidence")
REQUEST = Path("model") / "request-7.json"
GATE_REFUSAL = "Denied by preToolUse hook: [AI Council hook notice"
#: What the search came back as in two live runs of 2026-12-03 (Copilot CLI 1.0.118): with ``kb-gate`` taken out
#: of Copilot's hooks (``SMOKE_COPILOT_BREAK=no-gate``) Copilot ran it without asking; with the hook program
#: gone (``=registration``) Copilot refused it, in its own words.
SEARCH_RAN = ("ledger/src/entry.rs:1:pub struct Entry {\nledger/src/entry.rs:6:impl Entry {\nledger/src/lib.rs:5:use "
              "entry::Entry;\n<shellId: 0 completed with exit code 0>")
HOOK_ERRORED = 'Denied by preToolUse hook from "<work>/home/.copilot/hooks/ai-council.json" (hook errored)'
_MARKERS = (
    "copilot[installed]", "copilot[hook-text-reaches-the-model]", "copilot[gate-refusal-reaches-the-model]",
    "copilot[context-reaches-the-model]", "copilot[rulebook-reaches-the-model]",
    "copilot[recall-reaches-the-model]", "copilot[call-reaches-council]", "copilot[call-is-attributed]",
    "copilot[self-update-runs]", "copilot[skill-reaches-the-model]", "copilot[rules-reach-the-model]",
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
        _copilot_leg_drive() {{ cp -r "{recorded}/." "$2/"; return 0; }}
        copilot_leg http://origin.invalid || true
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


def test_an_installer_that_left_copilot_s_hooks_out_reddens_only_the_install(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "install.log", "Council installed hooks, mcp, skill, rules",
                                            "Council installed mcp, skill, rules"))
    _assert_only(out, "FAIL  copilot[installed]")


def test_an_installer_silent_about_a_run_no_one_approves_reddens_only_the_install(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "install.log", "add --allow-tool=ai-council", "approve it"))
    _assert_only(out, "FAIL  copilot[installed]")


def test_a_hook_that_did_not_run_reddens_only_the_hook_text(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, _evidence(d)["notice"], "nothing-planted"))
    _assert_only(out, "FAIL  copilot[hook-text-reaches-the-model]")


def test_a_notice_outside_every_user_message_reddens_only_the_hook_text(tmp_path: Path) -> None:
    """Copilot hands a prompt hook's text to the model in the user's message; the same words in a tool's
    answer are not the prompt hook's doing."""
    def moved(d: Path) -> None:
        notice = _evidence(d)["notice"]
        _replace(d / REQUEST, f"<system_reminder>\\n{notice}\\n</system_reminder>", "")
        _replace(d / REQUEST, '<projects count=\\"1\\">', f'<projects count=\\"1\\">{notice}')

    out = _run(tmp_path, moved)
    _assert_only(out, "FAIL  copilot[hook-text-reaches-the-model]")


def _answer_of(recorded: Path, call_id: str) -> str:
    """The text Copilot handed the model for ``call_id``, as it stands in the recorded request."""
    body = json.loads((recorded / REQUEST).read_text(encoding="utf-8"))
    return next(m["content"] for m in body["messages"] if m.get("tool_call_id") == call_id)


def _answer_with(recorded: Path, call_id: str, answer: str) -> None:
    body = json.loads((recorded / REQUEST).read_text(encoding="utf-8"))
    for message in body["messages"]:
        if message.get("tool_call_id") == call_id:
            message["content"] = answer
    (recorded / REQUEST).write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")


def _gate_answer(recorded: Path) -> str:
    """The search's answer once it was sent again after the hand-over: the gate's."""
    return _answer_of(recorded, "call_gr")


def _answer_the_search_with(recorded: Path, answer: str) -> None:
    _answer_with(recorded, "call_gr", answer)


def test_the_recorded_search_was_refused_by_the_gate_itself(tmp_path: Path) -> None:
    """Control on the evidence: the search's answer is Copilot's refusal carrying the gate's own words."""
    answer = _gate_answer(EVIDENCE)
    assert answer.startswith(GATE_REFUSAL) and "BLOCKED by the AI Council KB-first gate" in answer, answer[:200]


def test_a_search_the_gate_let_through_reddens_only_the_gate(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _answer_the_search_with(d, SEARCH_RAN))
    _assert_only(out, "FAIL  copilot[gate-refusal-reaches-the-model]")


def test_a_search_refused_by_a_failing_hook_rather_than_the_gate_reddens_only_the_gate(tmp_path: Path) -> None:
    """Copilot refuses a call whose PreToolUse hook fails: a refusal, and not the gate's."""
    out = _run(tmp_path, lambda d: _answer_the_search_with(d, HOOK_ERRORED))
    _assert_only(out, "FAIL  copilot[gate-refusal-reaches-the-model]")


def test_the_gate_s_words_in_another_call_s_answer_redden_only_the_gate(tmp_path: Path) -> None:
    def moved(d: Path) -> None:
        refusal = _gate_answer(d)
        _answer_the_search_with(d, SEARCH_RAN)
        _replace(d / REQUEST, '<projects count=\\"1\\">', json.dumps(refusal)[1:-1] + '<projects count=\\"1\\">')

    out = _run(tmp_path, moved)
    _assert_only(out, "FAIL  copilot[gate-refusal-reaches-the-model]")


def test_a_smoke_without_an_analysed_project_warns_for_the_gate_and_the_rulebook_instead_of_passing(
    tmp_path: Path,
) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "evidence.json", '"gate_project": true', '"gate_project": false'))
    for marker in ("copilot[gate-refusal-reaches-the-model]", "copilot[rulebook-reaches-the-model]"):
        assert f"PASS  {marker}" not in out, out
        assert f"{marker} is NOT verified" in out, out
    assert f"TOTALS pass={_ALL - 2} fail=0 warn=2" in out, out


#: What the hand-over's refusal opens with, after Copilot's words (``drain::reason``), and what closes it.
HANDOVER = "Bash was not run yet — this session is receiving the project rulebook in full first"
WHOLE_RULEBOOK = "That text is the project's own rulebook, delivered whole"


def test_the_recorded_search_was_first_refused_with_the_rulebook_and_sent_again(tmp_path: Path) -> None:
    """Control on the evidence: the search's first answer is the hand-over carrying the rulebook, and the
    stand-in sent the same search again (``call_gr``)."""
    answer = _answer_of(EVIDENCE, "call_g")
    assert answer.startswith(GATE_REFUSAL) and HANDOVER in answer and WHOLE_RULEBOOK in answer, answer[:400]
    assert _gate_answer(EVIDENCE).startswith(GATE_REFUSAL)


def test_a_search_the_hand_over_let_through_reddens_only_the_rulebook(tmp_path: Path) -> None:
    """No hand-over: the search's first answer was the gate's, as a run without ``deliver-to-agent`` has it."""
    out = _run(tmp_path, lambda d: _answer_with(d, "call_g", _gate_answer(d)))
    _assert_only(out, "FAIL  copilot[rulebook-reaches-the-model]")


def test_a_hand_over_without_the_whole_rulebook_reddens_only_the_rulebook(tmp_path: Path) -> None:
    """A hand-over carrying queued items alone, not the project's rulebook, is not the rulebook's."""
    def queued(d: Path) -> None:
        answer = _answer_of(d, "call_g")
        _answer_with(d, "call_g", answer.replace("the project rulebook in full", "1 deferred item(s)")
                     .split(WHOLE_RULEBOOK)[0] + "That text is what the project's rules and knowledge base hold")

    out = _run(tmp_path, queued)
    _assert_only(out, "FAIL  copilot[rulebook-reaches-the-model]")


def test_a_hand_over_made_again_on_a_later_call_reddens_only_the_rulebook(tmp_path: Path) -> None:
    """Copilot's record did not confirm the first hand-over, so the hook made it again on the next call: the
    view's answer is a second hand-over (what a broken reader of the record does — HK-7.37 part 2b)."""
    def again(d: Path) -> None:
        body = json.loads((d / REQUEST).read_text(encoding="utf-8"))
        handed = _answer_of(d, "call_g")
        body["messages"].append({"role": "tool", "tool_call_id": "call_v", "content": handed})
        (d / REQUEST).write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")

    out = _run(tmp_path, again)
    _assert_only(out, "FAIL  copilot[rulebook-reaches-the-model]")


#: How Copilot 1.0.118 opens the message it adds after a call for a PreToolUse hook's text (HK-7.35 measure).
BESIDE = "Additional context from preToolUse hook"


def _ends_of_bodies(recorded: Path) -> list[str]:
    """The last line of each of the leg's entries (``copilot_leg._materials``): two in the recorded run."""
    marker = _evidence(recorded)["context_marker"]
    return [f"{marker}-end-{n}" for n in range(2)]


def test_the_recorded_context_arrived_whole_in_copilot_s_message_after_the_read(tmp_path: Path) -> None:
    """Control on the evidence: every body's last line stands in the message Copilot adds after the read."""
    body = json.loads((EVIDENCE / REQUEST).read_text(encoding="utf-8"))
    beside = "\n".join(m["content"] for m in body["messages"]
                       if m.get("role") == "user" and BESIDE in str(m["content"]))
    assert all(end in beside for end in _ends_of_bodies(EVIDENCE)), beside[:300]


def test_one_body_of_two_cut_short_reddens_only_the_context(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, _ends_of_bodies(d)[0], "cut-short"))
    _assert_only(out, "FAIL  copilot[context-reaches-the-model]")


def test_the_body_s_end_in_a_tool_s_answer_rather_than_beside_the_call_reddens_only_the_context(
    tmp_path: Path,
) -> None:
    """The context hook's text reaches Copilot's model only in the message Copilot adds after the call; the
    same words in a tool's answer are not its doing."""
    def moved(d: Path) -> None:
        ends = _ends_of_bodies(d)
        for end in ends:
            _replace(d / REQUEST, end, "moved")
        _replace(d / REQUEST, '<projects count=\\"1\\">', f'<projects count=\\"1\\">{" ".join(ends)}')

    out = _run(tmp_path, moved)
    _assert_only(out, "FAIL  copilot[context-reaches-the-model]")


def test_a_smoke_whose_entry_was_not_written_warns_for_the_context_instead_of_passing(tmp_path: Path) -> None:
    def unwritten(d: Path) -> None:
        evidence = _evidence(d)
        evidence["context_marker"] = ""
        (d / "evidence.json").write_text(json.dumps(evidence), encoding="utf-8")

    out = _run(tmp_path, unwritten)
    assert "PASS  copilot[context-reaches-the-model]" not in out, out
    assert "copilot[context-reaches-the-model] is NOT verified" in out, out
    assert f"TOTALS pass={_ALL - 1} fail=0 warn=1" in out, out


#: The hint the recall hook said in the recorded run (``council-hooks/src/hooks/recall_trigger_ask.rs``).
HINT = "[Recall] You have used "


def _hint(recorded: Path) -> str:
    """The message Copilot added after ``call_e`` with the recall hook's hint."""
    body = json.loads((recorded / REQUEST).read_text(encoding="utf-8"))
    return next(m["content"] for m in body["messages"] if m.get("role") == "user" and HINT in str(m["content"]))


def test_the_recorded_hint_names_the_leg_s_term_and_entry_beside_the_last_call(tmp_path: Path) -> None:
    """Control on the evidence: the hint is the message Copilot adds after a call, and names the run's term
    and the leg's entry."""
    hint, evidence = _hint(EVIDENCE), _evidence(EVIDENCE)
    assert hint.startswith(BESIDE), hint
    assert f'{HINT}"{evidence["recall_term"]}"' in hint and evidence["recall_fqn"] in hint, hint


def test_no_hint_reddens_only_the_recall(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, HINT, "[Nothing] "))
    _assert_only(out, "FAIL  copilot[recall-reaches-the-model]")


def test_a_hint_naming_another_entry_reddens_only_the_recall(tmp_path: Path) -> None:
    """The base answered the term with something else: the hint is not the leg's entry."""
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, f'get_knowledge(\\"{_evidence(d)["recall_fqn"]}',
                                            'get_knowledge(\\"knowledge/note/another'))
    _assert_only(out, "FAIL  copilot[recall-reaches-the-model]")


def test_the_hint_in_a_tool_s_answer_rather_than_beside_the_call_reddens_only_the_recall(tmp_path: Path) -> None:
    """The hook's text reaches Copilot's model only in the message Copilot adds after the call."""
    def moved(d: Path) -> None:
        hint = _hint(d)
        _replace(d / REQUEST, HINT, "[Moved] ")
        _replace(d / REQUEST, '<projects count=\\"1\\">', json.dumps(hint)[1:-1] + '<projects count=\\"1\\">')

    out = _run(tmp_path, moved)
    _assert_only(out, "FAIL  copilot[recall-reaches-the-model]")


def test_a_smoke_whose_term_the_base_never_answered_warns_for_the_recall_instead_of_passing(tmp_path: Path) -> None:
    def unanswered(d: Path) -> None:
        evidence = _evidence(d)
        evidence["recall_term"] = ""
        (d / "evidence.json").write_text(json.dumps(evidence), encoding="utf-8")

    out = _run(tmp_path, unanswered)
    assert "PASS  copilot[recall-reaches-the-model]" not in out, out
    assert "copilot[recall-reaches-the-model] is NOT verified" in out, out
    assert f"TOTALS pass={_ALL - 1} fail=0 warn=1" in out, out


def test_a_refused_call_reddens_only_the_call(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, '<projects count=\\"1\\">',
                                            "Permission denied because no interactive user response"))
    _assert_only(out, "FAIL  copilot[call-reaches-council]")


SEEN = "mcp-seen.jsonl"
COPILOT_SESSION = "00000000-0000-4000-8000-000000000002"


def test_the_recorded_tool_call_named_copilot_s_session_and_the_opening_requests_none() -> None:
    rows = [json.loads(line) for line in (EVIDENCE / SEEN).read_text(encoding="utf-8").splitlines()]
    assert _evidence(EVIDENCE)["sessions"] == [COPILOT_SESSION]
    assert [row for row in rows if row["method"] == "tools/call"] == [
        {"method": "tools/call", "session": COPILOT_SESSION, "source": "hook"}]
    assert {row["source"] for row in rows if row["method"] != "tools/call"} == {"none"}


def test_a_tool_call_without_a_session_reddens_only_the_attribution(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / SEEN, f'"session": "{COPILOT_SESSION}", "source": "hook"',
                                            '"session": "", "source": "none"'))
    _assert_only(out, "FAIL  copilot[call-is-attributed]")


def test_a_tool_call_naming_another_session_reddens_only_the_attribution(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / SEEN, f'"session": "{COPILOT_SESSION}"',
                                            '"session": "00000000-0000-4000-8000-000000000009"'))
    _assert_only(out, "FAIL  copilot[call-is-attributed]")


def test_a_session_the_marker_did_not_vouch_for_reddens_only_the_attribution(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / SEEN, '"source": "hook"', '"source": "hook-unverified"'))
    _assert_only(out, "FAIL  copilot[call-is-attributed]")


def test_the_session_only_on_an_opening_request_reddens_only_the_attribution(tmp_path: Path) -> None:
    def moved(d: Path) -> None:
        _replace(d / SEEN, '{"method": "initialize", "session": "", "source": "none"}',
                 f'{{"method": "initialize", "session": "{COPILOT_SESSION}", "source": "hook"}}')
        _replace(d / SEEN, f'"session": "{COPILOT_SESSION}", "source": "hook"}}\n',
                 '"session": "", "source": "none"}\n')

    out = _run(tmp_path, moved)
    _assert_only(out, "FAIL  copilot[call-is-attributed]")


def test_an_install_with_no_bridge_address_reddens_only_the_attribution(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "evidence.json", '"mcp_recorded": true', '"mcp_recorded": false'))
    _assert_only(out, "FAIL  copilot[call-is-attributed]")


def test_a_session_start_that_checked_nothing_reddens_only_the_self_update(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "evidence.json", "verdict=up-to-date", "verdict=unchecked"))
    _assert_only(out, "FAIL  copilot[self-update-runs]")


def test_a_skill_the_agent_does_not_list_reddens_only_the_skill(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, "AI Council MCP tools to explore",
                                            "a skill of the person's own"))
    _assert_only(out, "FAIL  copilot[skill-reaches-the-model]")


def test_rules_without_council_s_block_for_the_agent_redden_only_the_rules(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / REQUEST, "AI Council is connected to GitHub Copilot CLI",
                                            "AI Council is connected to Codex"))
    _assert_only(out, "FAIL  copilot[rules-reach-the-model]")


def test_a_drive_that_failed_reddens_every_marker_with_its_cause(tmp_path: Path) -> None:
    def failed(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"error": "the drive failed: HTTP Error 401"}))

    out = _run(tmp_path, failed)
    for marker in _MARKERS:
        assert f"FAIL  {marker}" in out and "HTTP Error 401" in out, out
    assert f"TOTALS pass=0 fail={_ALL} warn=0" in out, out


def test_a_machine_without_copilot_warns_and_verifies_nothing(tmp_path: Path) -> None:
    def skipped(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"skipped": "copilot is not on this machine"}))

    out = _run(tmp_path, skipped)
    assert "copilot leg not run" in out and "TOTALS pass=0 fail=0 warn=1" in out, out
