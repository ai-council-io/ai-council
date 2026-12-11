"""The delivery audit counts a KB-gate refusal given to a reader that HAD asked the base apart.

`gate.complied_after_refusal` counts any call to the base after a refusal as compliance. It never
asked whether the reader had already called the base in the same window BEFORE the refusal — and for
such a reader the next call is not compliance with a rule it broke: it had asked, about another
place. The KC-0.2 closing read 129 of 130 re-armed refusals as compliance on that counter
(`knowledge/note/846753800f5d48c58bf34444f0ff477f`). Measured 2026-10-27 over this machine's
transcripts since 2026-08-24: 1 441 of 1 747 refusals went to a reader that had asked in the window,
and 1 431 of them told it that it had not (`knowledge/note/3fb42d91139f4f6186486b1faf4d31d7`).

Three counters, each an observation:

    gate.refusals_after_asking_in_window          the reader had called a KB tool in this window first
    gate.refusals_saying_not_asked_after_asking    ...and the refusal's text said it had not asked
    gate.complied_after_refusal_after_asking       the part of `complied_after_refusal` they make up

The window is the reader's own: a compaction starts a new one, as it does for the gate (KC-0.2).
One case drives the REAL `kb-gate.sh`, so the sentences the instrument reads are the gate's own.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

from tests.unit.test_hooks.gate_stand import GateStand, read_of, refused

SCRIPT = Path(__file__).resolve().parents[3] / "scripts/internal/delivery_audit.py"
COMPACTION = {"type": "system", "subtype": "compact_boundary", "content": "Conversation compacted"}

#: The sentence the gate printed for every refusal until 2026-10-27, whatever the reader had done.
OLD_REFUSAL = (
    "PreToolUse:Read hook error: BLOCKED by the AI Council KB-first gate: Read was not executed.\n\n"
    "This project's MUST convention requires consulting the knowledge base before any of this "
    "project's code is read or edited, and this session has not done so yet.\n\n"
    "The gate opens for services/api once you have asked, and re-arms when you move."
)
#: The sentence it prints since then for a reader that asked about another place.
ASKED_ELSEWHERE = (
    "PreToolUse:Read hook error: BLOCKED by the AI Council KB-first gate: Read was not executed.\n"
    "You have asked the knowledge base 1 times in your current context window, but none of those "
    "questions named services/api, the part of the project services/api/x.py is in.\n\n"
    "The gate opens for services/api once you have asked, and re-arms when you move."
)


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("delivery_audit_after_asking", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def audit() -> ModuleType:
    return _module()


def _rec(kind: str, i: int, **kw: object) -> dict:
    base: dict = {"type": kind, "uuid": f"u{i}", "timestamp": f"2026-10-27T11:{i:02d}:00.000Z",
                  "sessionId": "s", "entrypoint": "cli", "version": "2.1.283"}
    base.update(kw)
    return base


def _call(i: int, use: str, name: str, tool_input: dict) -> dict:
    return _rec("assistant", i, message={"id": f"m{i}", "role": "assistant", "content": [
        {"type": "tool_use", "id": use, "name": name, "input": tool_input}],
        "usage": {"input_tokens": 1, "cache_read_input_tokens": 100,
                  "cache_creation_input_tokens": 1, "output_tokens": 1}})


def _asked(i: int) -> dict:
    """A question that names no place: the keycloak shape, a class asked about by name."""
    return _call(i, f"k{i}", "mcp__ai-council__brief_me_on", {"target": "DefaultBruteForceProtector"})


def _read(i: int) -> dict:
    return _call(i, f"r{i}", "Read", {"file_path": "/p/services/api/x.py"})


def _deny(i: int, text: str) -> dict:
    return _rec("user", i, message={"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": f"r{i - 1}", "is_error": True, "content": text}]})


def _gate(audit: ModuleType, root: Path, *records: dict) -> dict:
    (root / "-p").mkdir(parents=True, exist_ok=True)
    (root / "-p" / "s.jsonl").write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    report = audit.audit(audit.Corpus([str(root)], "2026-01-01", "", [], []), checkout=str(SCRIPT.parents[2]))
    return {k: v for k, v in report["populations"]["main/interactive"].items() if k.startswith("gate.")}


def test_a_refusal_to_a_reader_that_never_asked_is_not_counted_apart(audit: ModuleType, tmp_path: Path) -> None:
    """The control: the refusal the gate exists for, and the compliance it is meant to produce."""
    gate = _gate(audit, tmp_path, _read(1), _deny(2, OLD_REFUSAL), _asked(3))

    assert gate["gate.refusals"] == 1
    assert gate["gate.complied_after_refusal"] == 1
    assert gate.get("gate.refusals_after_asking_in_window", 0) == 0
    assert gate.get("gate.complied_after_refusal_after_asking", 0) == 0


def test_a_refusal_after_asking_in_the_window_is_counted_apart(audit: ModuleType, tmp_path: Path) -> None:
    """The keycloak case: asked by name, refused, told it had not asked, asked again."""
    gate = _gate(audit, tmp_path, _asked(1), _read(2), _deny(3, OLD_REFUSAL), _asked(4))

    assert gate["gate.refusals_after_asking_in_window"] == 1
    assert gate["gate.refusals_saying_not_asked_after_asking"] == 1
    assert gate["gate.complied_after_refusal_after_asking"] == 1
    assert gate["gate.complied_after_refusal"] == 1, "the old counter keeps its meaning"


def test_a_compaction_between_the_question_and_the_refusal_starts_a_new_window(
    audit: ModuleType, tmp_path: Path,
) -> None:
    """KC-0.2: after a compaction the gate asks again, and a question from before it is not "before"."""
    gate = _gate(audit, tmp_path, _asked(1), _rec("system", 2, **COMPACTION), _read(3),
                 _deny(4, OLD_REFUSAL))

    assert gate["gate.refusals"] == 1
    assert gate.get("gate.refusals_after_asking_in_window", 0) == 0


def test_a_refusal_that_counts_the_questions_is_not_one_saying_none(audit: ModuleType, tmp_path: Path) -> None:
    gate = _gate(audit, tmp_path, _asked(1), _read(2), _deny(3, ASKED_ELSEWHERE))

    assert gate["gate.refusals_after_asking_in_window"] == 1
    assert gate.get("gate.refusals_saying_not_asked_after_asking", 0) == 0


def test_the_report_says_how_many_refusals_came_after_asking(audit: ModuleType, tmp_path: Path) -> None:
    _gate(audit, tmp_path, _asked(1), _read(2), _deny(3, OLD_REFUSAL), _asked(4))
    report = audit.audit(audit.Corpus([str(tmp_path)], "2026-01-01", "", [], []), checkout=str(SCRIPT.parents[2]))

    rendered = " ".join(audit.render_text(report).split())

    assert "after asking in this window 1 (complied after 1, told they had not asked 1)" in rendered, rendered


def _real_refusal(tmp_path: Path, *transcript: dict) -> str:
    """What the REAL gate prints for a reader whose transcript holds these records, as the client
    writes it into the next tool result."""
    stand = GateStand(tmp_path)
    if transcript:
        stand.write(stand.parent, *transcript)
    out = stand.run("Read", read_of(stand.proj / "services/api/x.py"))
    assert refused(out), "the gate let the call through"
    return f"PreToolUse:Read hook error: {out['permissionDecisionReason']}"


def test_the_gate_s_own_sentences_are_read_the_way_they_were_written(audit: ModuleType, tmp_path: Path) -> None:
    """The instrument's phrases come from the producer: the gate's refusal to a reader that asked
    elsewhere is not read as "you have not asked", and its refusal to one that never asked is."""
    question = {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "toolu_1", "name": "mcp__ai-council__brief_me_on",
         "input": {"target": "DefaultBruteForceProtector"}}]}}
    elsewhere = _real_refusal(tmp_path / "elsewhere", question)
    never = _real_refusal(tmp_path / "never")

    after_elsewhere = _gate(audit, tmp_path / "a", _asked(1), _read(2), _deny(3, elsewhere))
    # The never-asked sentence placed after a question: the combination the old gate printed every
    # time, built from the new gate's own words, so the phrase the instrument looks for is the one
    # the gate actually writes.
    after_never = _gate(audit, tmp_path / "b", _asked(1), _read(2), _deny(3, never))

    assert after_elsewhere["gate.refusals_after_asking_in_window"] == 1
    assert after_elsewhere.get("gate.refusals_saying_not_asked_after_asking", 0) == 0
    assert after_never["gate.refusals_saying_not_asked_after_asking"] == 1


def test_each_phrase_the_instrument_reads_as_never_asked_is_named_with_its_source(
    audit: ModuleType, tmp_path: Path,
) -> None:
    """One phrase is history (transcripts before 2026-10-27); every other is what the gate PRINTS
    to a reader that never asked — judged on its output, since its source quotes the old sentence
    in a comment."""
    question = {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "toolu_1", "name": "mcp__ai-council__list_knowledge",
         "input": {"name_match": "brute"}}]}}
    never = _real_refusal(tmp_path / "never")
    elsewhere = _real_refusal(tmp_path / "elsewhere", question)

    present = [p for p in audit.GATE_SAYS_NOT_ASKED if p in never]
    historical = [p for p in audit.GATE_SAYS_NOT_ASKED if p not in never and p not in elsewhere]

    assert present, "no phrase the instrument looks for is printed by the gate any more"
    assert historical == ["has not done so yet"], historical
    assert not any(p in elsewhere for p in audit.GATE_SAYS_NOT_ASKED), elsewhere
