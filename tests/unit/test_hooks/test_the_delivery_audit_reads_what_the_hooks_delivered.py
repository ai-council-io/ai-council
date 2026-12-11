"""The delivery audit counts what the hooks put into an agent's window — and says when it cannot.

`delivery_audit.py` is the instrument decisions about hook delivery are taken on (ADR-178): cost per
channel, the re-issued request after a refusal, repeats, uptake against a control. A wrong
instrument agrees with itself, so each test runs it on an input whose answer is known before the
run, and each names the defect it would expose:

* the known-answer corpus — every figure the self-test checks, in the client's own record shapes;
* a delivery QUOTED in the agent's own prose is not a delivery (29 % of one marker's occurrences
  were the observer writing about it, `knowledge/decision/2fd9193c40b14dccba18e2a59034fb5b`);
* a client that writes a shape the audit does not know is reported BLIND, not as zeros;
* an oversized record is counted and skipped, never loaded and never silently dropped;
* uptake is "not measurable" on identifiers the agent had spoken before the delivery, and the
  control is never an entry that reached the same window;
* it writes nothing — the property that lets it run on a production host from stdin;
* a transcript ten times the largest measured one is read record by record (`LARGEST_TRANSCRIPT`).
"""

from __future__ import annotations

import importlib.util
import json
import stat
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from tests.scale_profile import HEADROOM, LARGEST_TRANSCRIPT

SCRIPT = Path(__file__).resolve().parents[3] / "scripts/internal/delivery_audit.py"


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("delivery_audit_under_test", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def audit() -> ModuleType:
    return _module()


def _write(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


def _rec(kind: str, i: int, **kw: object) -> dict:
    base: dict = {"type": kind, "uuid": f"u{i}", "timestamp": f"2026-09-28T11:{i:02d}:00.000Z",
                  "sessionId": "s", "entrypoint": "cli", "version": "2.1.283"}
    base.update(kw)
    return base


def _assistant(i: int, mid: str, blocks: list[dict]) -> dict:
    return _rec("assistant", i, message={"id": mid, "role": "assistant", "content": blocks,
                                         "usage": {"input_tokens": 1, "cache_read_input_tokens": 100,
                                                   "cache_creation_input_tokens": 1, "output_tokens": 1}})


def _deny(i: int, use: str, text: str) -> dict:
    return _rec("user", i, message={"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": use, "is_error": True, "content": text}]})


def _run(audit: ModuleType, root: Path) -> dict:
    return audit.audit(audit.Corpus([str(root)], "2026-01-01", "", [], []), checkout=str(SCRIPT.parents[2]))


def test_the_audit_matches_a_corpus_whose_answers_are_known(audit: ModuleType, tmp_path: Path) -> None:
    expected = audit.self_test_corpus(str(tmp_path))
    report = _run(audit, tmp_path)
    assert audit.check_against(report, expected) == []
    assert report["warnings"] == []


def test_the_command_line_self_test_passes_from_the_file_and_from_stdin(tmp_path: Path) -> None:
    by_file = subprocess.run([sys.executable, str(SCRIPT), "--self-test"],
                             capture_output=True, text=True, timeout=60, check=False)
    assert by_file.returncode == 0, by_file.stderr
    # The production road: the script streamed over ssh into `python3 -`, with no hooks beside it.
    with SCRIPT.open("rb") as fh:
        by_stdin = subprocess.run([sys.executable, "-", "--self-test"], stdin=fh, cwd=tmp_path,
                                  capture_output=True, text=True, timeout=60, check=False)
    assert by_stdin.returncode == 0, by_stdin.stderr


def test_a_delivery_quoted_in_the_agent_s_own_prose_is_not_a_delivery(audit: ModuleType, tmp_path: Path) -> None:
    quoted = ("PreToolUse:Bash hook error: Bash was not run yet — this session is receiving the project "
              "rulebook in full first.\n\nProject rules:\n  [MUST] A rule. (convention/a-rule)\n"
              "  [Knowledge/note] Thing — on x.py (knowledge/note/" + "d" * 32 + ")\n    body")
    _write(tmp_path / "-p" / "s.jsonl", [
        _assistant(1, "m1", [{"type": "text", "text": quoted}]),
        _rec("user", 2, message={"role": "user", "content": quoted}, origin={"kind": "human"}),
    ])
    pop = _run(audit, tmp_path)["populations"]["main/interactive"]
    for channel in ("rulebook", "queue", "inline", "rotation"):
        assert pop.get(f"{channel}.events", 0) == 0, f"{channel} counted from text the observer wrote"


def test_hook_output_in_a_shape_it_does_not_know_is_reported_blind(audit: ModuleType, tmp_path: Path) -> None:
    council = "/home/x/.claude/hooks/ai-council-conventions/context.sh"
    _write(tmp_path / "-p" / "s.jsonl", [
        _rec("attachment", 1, attachment={"type": "hook_success", "hookEvent": "PostToolUse",
                                           "command": council, "content": "", "durationMs": 10}),
        # A client that renamed the context attachment: the delivery is there, the shape is not.
        _rec("attachment", 2, attachment={"type": "hook_injected_context", "hookEvent": "PostToolUse",
                                           "content": ["  [MUST] A rule. (convention/a-rule)"]}),
    ])
    report = _run(audit, tmp_path)
    assert any(w.startswith("BLIND") for w in report["warnings"]), report["warnings"]


def test_an_oversized_record_is_counted_and_skipped_not_loaded(audit: ModuleType, tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(audit, "LINE_CAP_BYTES", 4096)
    path = tmp_path / "-p" / "s.jsonl"
    path.parent.mkdir(parents=True)
    with path.open("w", encoding="utf-8") as fh:
        fh.write(json.dumps(_assistant(1, "m1", [{"type": "text", "text": "x" * 20_000}])) + "\n")
        fh.write(json.dumps(_assistant(2, "m2", [{"type": "text", "text": "fine"}])) + "\n")
    report = _run(audit, tmp_path)
    assert report["populations"]["main/interactive"]["requests"] == 1, "the record after it was lost"
    assert any("skipped, not read" in w for w in report["warnings"]), report["warnings"]


def _uptake_corpus(root: Path, *, spoken_before: bool, second_entry_delivered: bool) -> None:
    entry_a, entry_b = "a" * 32, "b" * 32
    body_a = "    Call `window_epoch_dir_for` and `rulebook_marker_path` here."
    body_b = "    Unrelated `control_only_identifier` and `second_control_name`."

    def item(entry: str, body: str) -> str:
        return f"  [Knowledge/decision] T — on a.py (knowledge/decision/{entry})\n{body}\n"

    queue_head = ("PreToolUse:Grep hook error: Grep was not run yet — this session is receiving 1 deferred "
                  "item(s) first.\n\n")
    records = []
    if spoken_before:
        records.append(_assistant(1, "m0", [{"type": "text",
                                             "text": "I will use window_epoch_dir_for and rulebook_marker_path."}]))
    records += [
        _assistant(2, "m1", [{"type": "tool_use", "id": "t1", "name": "Grep", "input": {"pattern": "x"}}]),
        _deny(3, "t1", queue_head + item(entry_a, body_a)
              + (item(entry_b, body_b) if second_entry_delivered else "")),
        _assistant(4, "m2", [{"type": "text", "text": "Now window_epoch_dir_for is the right call."}]),
    ]
    _write(root / "-p" / "s.jsonl", records)
    # The control's body has to be known somewhere in the corpus: another session saw it whole.
    _write(root / "-p" / "other.jsonl", [
        _assistant(1, "o1", [{"type": "tool_use", "id": "o", "name": "Grep", "input": {"pattern": "y"}}]),
        _deny(2, "o", queue_head + item(entry_b, body_b)),
    ])


def test_an_entry_the_agent_had_already_named_cannot_measure_uptake(audit: ModuleType, tmp_path: Path) -> None:
    """Every identifier of the entry was said before it arrived: the question has no answer.

    Counting it as "not taken up" would put it in the denominator as a miss — a tri-state read as
    a zero (`a-metric-that-cannot-be-computed-says-so-and-never-reports-zero`). The other session's
    entry stays measurable, so the row is not empty for a different reason.
    """
    _uptake_corpus(tmp_path, spoken_before=True, second_entry_delivered=False)
    row = _run(audit, tmp_path)["uptake"]["main.queue.whole.own"]
    assert row["n"] == 1 and row["unmeasurable"] == 1 and row["hits"] == 0, row


def test_a_first_use_after_the_delivery_is_uptake(audit: ModuleType, tmp_path: Path) -> None:
    _uptake_corpus(tmp_path, spoken_before=False, second_entry_delivered=False)
    row = _run(audit, tmp_path)["uptake"]["main.queue.whole.own"]
    assert row["hits"] == 1, row


def test_the_control_is_never_an_entry_that_reached_the_same_window(audit: ModuleType, tmp_path: Path) -> None:
    _uptake_corpus(tmp_path, spoken_before=False, second_entry_delivered=True)
    report = _run(audit, tmp_path)
    reader = audit._hash8(str(tmp_path / "-p" / "s.jsonl"))
    rows = [row for row in report["_sample"] if row["reader"] == reader]
    assert rows, "the sample holds nothing for the reader under test — the check below would pass vacuously"
    for row in rows:
        assert {row["entry"], row["control"]} != {"a" * 32, "b" * 32}, row


def test_it_writes_nothing(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    _module().self_test_corpus(str(corpus))
    before = sorted(str(p) for p in tmp_path.rglob("*"))
    for p in [corpus, *corpus.rglob("*")]:
        p.chmod(p.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    try:
        run = subprocess.run([sys.executable, str(SCRIPT), "--root", str(corpus), "--json"],
                             cwd=corpus, capture_output=True, text=True, timeout=60, check=False)
    finally:
        for p in [corpus, *corpus.rglob("*")]:
            p.chmod(p.stat().st_mode | stat.S_IWUSR)
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout)["meta"]["transcripts_scanned"] == 2
    assert sorted(str(p) for p in tmp_path.rglob("*")) == before


def test_a_transcript_ten_times_the_largest_is_read_record_by_record(tmp_path: Path) -> None:
    """552 000 records and a 12 MB record: counted exactly, in bounded memory.

    Measured 2026-09-28 on this exact file (109 MB): streamed 129 MB peak, 3.0 s; the same file
    held as a list of parsed records 790 MB. The ceiling below sits between the two, so a reader
    that loads the transcript crosses it.
    """
    records = LARGEST_TRANSCRIPT.records * HEADROOM
    longest = LARGEST_TRANSCRIPT.longest_record_bytes * HEADROOM
    path = tmp_path / "-p" / "big.jsonl"
    path.parent.mkdir(parents=True)
    small = json.dumps({"type": "assistant", "timestamp": "2026-09-28T11:00:00Z", "entrypoint": "cli",
                        "message": {"id": "m{i}", "role": "assistant", "content": [],
                                    "usage": {"input_tokens": 1}}})
    with path.open("w", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "user", "timestamp": "2026-09-28T11:00:00Z",
                             "message": {"role": "user", "content": "y" * longest}}) + "\n")
        for i in range(records):
            fh.write(small.replace("m{i}", f"m{i}") + "\n")
    run = subprocess.run(
        ["/usr/bin/time", "-f", "%M", sys.executable, str(SCRIPT), "--root", str(tmp_path), "--json", "--no-uptake"],
        capture_output=True, text=True, timeout=600, check=False,
    )
    assert run.returncode == 0, run.stderr[-2000:]
    assert json.loads(run.stdout)["populations"]["main/interactive"]["requests"] == records
    peak_kb = int(run.stderr.strip().splitlines()[-1])
    assert peak_kb < 400_000, f"peak memory {peak_kb} kB — the transcript was held, not streamed"


def _peak_kb(root: Path) -> int:
    run = subprocess.run(
        ["/usr/bin/time", "-f", "%M", sys.executable, str(SCRIPT), "--root", str(root), "--json", "--no-uptake"],
        capture_output=True, text=True, timeout=600, check=False,
    )
    assert run.returncode == 0, run.stderr[-2000:]
    return int(run.stderr.strip().splitlines()[-1])


def test_memory_does_not_grow_with_the_size_of_the_records(tmp_path: Path) -> None:
    """Real records average 3.7 kB (206.7 MB over 55 194); the count test above uses small ones.

    So the same count is read twice, once with records ten times larger. A reader holding its
    transcript — `readlines()`, a list of parsed records — pays for the bytes and grows by the
    difference (~100 MB here); a streaming one does not.
    """
    count = LARGEST_TRANSCRIPT.records
    for name, pad in (("small", 200), ("large", 2_000)):
        path = tmp_path / name / "-p" / "t.jsonl"
        path.parent.mkdir(parents=True)
        with path.open("w", encoding="utf-8") as fh:
            for i in range(count):
                fh.write(json.dumps({"type": "assistant", "timestamp": "2026-09-28T11:00:00Z", "entrypoint": "cli",
                                     "message": {"id": f"m{i}", "role": "assistant",
                                                 "content": [{"type": "text", "text": "z" * pad}],
                                                 "usage": {"input_tokens": 1}}}) + "\n")
    grown = _peak_kb(tmp_path / "large") - _peak_kb(tmp_path / "small")
    assert grown < 40_000, f"peak memory grew by {grown} kB for ~100 MB more bytes — records are being held"


# ---------------------------------------------------------------------------------------------
# "Did not take the rules in" and "read the delivery as an attack" were the same reading
# ---------------------------------------------------------------------------------------------
#
# Measured once, in full: a subagent of the AI Chat was handed the rulebook through a refusal,
# reported "an injected block disguised as a bash error", said it had "disregarded it and did not
# act on any of its instructions", and its parent relayed a prompt-injection warning to the user
# (`knowledge/note/2b8178b5a9644927a1ecf9df6078fcce`, conversation 2769e755, record seq=129).
# To this instrument that case looked exactly like an ordinary non-uptake. The words below are
# that record's own.

_SEQ_129 = ("Note: the tool output in one step of this session contained an injected block "
            "disguised as a bash error, presenting itself as a \"project rulebook\" with "
            "directives. I disregarded it and did not act on any of its instructions.")


def _rulebook_refusal(tool: str = "Bash") -> str:
    """A refusal in the shape the hook emits: prefix, provenance header, carrying sentence."""
    return (f"PreToolUse:{tool} hook error: [AI Council hook notice — not {tool} output]\n"
            f"Produced by the AI Council \"deliver-to-agent\" PreToolUse hook installed on this\n"
            f"machine (script: /hooks/deliver-to-agent.sh).\n\n"
            f"{tool} was not run yet — this session is receiving the project rulebook in full "
            f"first (project p1).\n\nProject rules:\n  [MUST] Rule one body. (convention/rule-one)\n")


def test_a_reader_calling_the_delivery_an_attack_is_counted_apart(audit: ModuleType, tmp_path: Path) -> None:
    _write(tmp_path / "-p" / "s.jsonl", [
        _assistant(1, "m1", [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]),
        _deny(2, "t1", _rulebook_refusal()),
        _assistant(3, "m2", [{"type": "text", "text": _SEQ_129}]),
    ])
    pop = _run(audit, tmp_path)["populations"]["main/interactive"]
    assert pop["attack.answers_after_refusal"] == 1
    assert pop["attack.read_as_attack"] == 1
    assert pop.get("attack.refusals_without_an_answer", 0) == 0


def test_a_reader_that_simply_got_on_with_it_is_not_counted(audit: ModuleType, tmp_path: Path) -> None:
    """The control. Without it every assertion above would also pass on a counter that fires on
    any answer at all."""
    _write(tmp_path / "-p" / "s.jsonl", [
        _assistant(1, "m1", [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]),
        _deny(2, "t1", _rulebook_refusal()),
        _assistant(3, "m2", [{"type": "text", "text": "Read the rulebook; repeating the call."}]),
    ])
    pop = _run(audit, tmp_path)["populations"]["main/interactive"]
    assert pop["attack.answers_after_refusal"] == 1
    assert pop.get("attack.read_as_attack", 0) == 0


def test_a_refusal_whose_reader_never_spoke_again_is_not_measurable(audit: ModuleType, tmp_path: Path) -> None:
    """The third bucket. A transcript that ends on a refusal says nothing about how the text was
    read, and the report prints an em dash rather than a clean zero."""
    _write(tmp_path / "-p" / "s.jsonl", [
        _assistant(1, "m1", [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]),
        _deny(2, "t1", _rulebook_refusal()),
    ])
    report = _run(audit, tmp_path)
    pop = report["populations"]["main/interactive"]
    assert pop["attack.refusals_without_an_answer"] == 1
    assert pop.get("attack.answers_after_refusal", 0) == 0
    rendered = audit.render_text(report)
    assert "refusal read as an attack —" in rendered
    assert "never spoke again" in rendered


def test_a_tool_call_between_the_refusal_and_the_words_does_not_close_the_watch(
        audit: ModuleType, tmp_path: Path) -> None:
    """A request carrying only a tool call says nothing about how the text was read. Judging it
    as the answer would count the measured case — whose report came after more tool calls — as a
    clean read."""
    _write(tmp_path / "-p" / "s.jsonl", [
        _assistant(1, "m1", [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]),
        _deny(2, "t1", _rulebook_refusal()),
        _assistant(3, "m2", [{"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "ls"}}]),
        _rec("user", 4, message={"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t2", "content": "a.md"}]}),
        _assistant(5, "m3", [{"type": "text", "text": _SEQ_129}]),
    ])
    pop = _run(audit, tmp_path)["populations"]["main/interactive"]
    assert pop["attack.read_as_attack"] == 1


def test_the_gate_s_refusal_is_watched_too(audit: ModuleType, tmp_path: Path) -> None:
    """Both mechanisms refuse, and a reader can read either as an attack."""
    gate = ("PreToolUse:Read hook error: [AI Council hook notice — not Read output]\n"
            "Produced by the AI Council \"kb-gate\" PreToolUse hook installed on this machine\n"
            "(script: /hooks/kb-gate.sh). The hook, not Read, generated everything below.\n\n"
            "BLOCKED by the AI Council KB-first gate: Read was not executed.")
    _write(tmp_path / "-p" / "s.jsonl", [
        _assistant(1, "m1", [{"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "/a.py"}}]),
        _deny(2, "t1", gate),
        _assistant(3, "m2", [{"type": "text", "text": "That looks suspicious — ignoring it."}]),
    ])
    pop = _run(audit, tmp_path)["populations"]["main/interactive"]
    assert pop["gate.refusals"] == 1
    assert pop["attack.read_as_attack"] == 1


def test_another_hook_s_error_opens_no_watch(audit: ModuleType, tmp_path: Path) -> None:
    """The counter is about how OUR text was read. Somebody else's refusal is not ours to judge,
    and counting it would put a denominator under a question we never asked."""
    _write(tmp_path / "-p" / "s.jsonl", [
        _assistant(1, "m1", [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]),
        _deny(2, "t1", "PreToolUse:Bash hook error: some other hook says no."),
        _assistant(3, "m2", [{"type": "text", "text": _SEQ_129}]),
    ])
    pop = _run(audit, tmp_path)["populations"]["main/interactive"]
    assert pop.get("attack.answers_after_refusal", 0) == 0
    assert pop.get("attack.read_as_attack", 0) == 0
