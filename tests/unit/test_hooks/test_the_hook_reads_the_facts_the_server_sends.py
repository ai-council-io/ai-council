"""The hooks read what mcp-server says about the person's limits, off the server's own answer (HK-1.2).

Beside a render, both hook routes answer whether the session's total is spent, whether the person
has any limit set — so the hook counts what it hands over — and, for the rules, the cap on that
channel (`person_limits.DeliveryFacts`, `LimitedRules.answer`, `LimitedFileContext.answer`). The hook
program reads them in `render::delivery_facts` (`council-hooks/src/render.rs`). A key renamed on
either side reads as "no limits", which is the product default and looks healthy — so every answer
here is produced by the server's code, never written by hand
(`a-field-the-producer-returns-must-be-declared-at-every-hop-to-the-reader`), and the keys the
program reads are read off its source: it has no command that prints them.

How the program reads each value (`true` only as JSON true, a cap only as a non-negative integer) is
pinned in the crate: `council-hooks/tests/render_parity.rs`.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from mcp_server.hook_delivery import file_context, project_rules
from mcp_server.hook_delivery.person_limits import DeliveryLimits


def _rules_answer(profile: dict[str, object], channel: str, spent: int) -> dict[str, object]:
    request = project_rules.RulesRequest(channel=channel)
    limited = project_rules.under_limits(request, DeliveryLimits.from_profile(profile), spent)
    return limited.answer([{"fqn": "p::convention/a", "severity": "must", "description": "A " + "a" * 900}])


def _file_answer(profile: dict[str, object], spent: int) -> dict[str, object]:
    limited = file_context.under_limits(file_context.FileContextRequest(), DeliveryLimits.from_profile(profile), spent)
    return limited.answer({"summary": "S."}, file_context.ReportAddress(session_id="s", project_id="p"))


CASES = {
    "no limits": (lambda: _rules_answer({}, "rules_per_prompt", 0), ("", "", "")),
    "a channel limit": (lambda: _rules_answer({"rules_per_prompt": 2000}, "rules_per_prompt", 0), ("", "1", "2000")),
    "a channel off": (lambda: _rules_answer({"rulebook_at_start": 0}, "rulebook_at_start", 0), ("", "1", "0")),
    "the total spent": (lambda: _rules_answer({"session_total": 1000}, "rules_per_prompt", 900), ("1", "1", "0")),
    "the total left": (lambda: _rules_answer({"session_total": 5000}, "rules_per_prompt", 900), ("", "1", "4100")),
    "a window only": (lambda: _rules_answer({"knowledge_redelivery_minutes": 0}, "rules_per_prompt", 0), ("", "1", "")),
    "file, no limits": (lambda: _file_answer({}, 0), ("", "", "")),
    "file, a limit": (lambda: _file_answer({"file_knowledge": 0}, 0), ("", "1", "")),
    "file, spent": (lambda: _file_answer({"session_total": 800}, 400), ("1", "1", "")),
}


RENDER = Path(__file__).resolve().parents[3] / "council-hooks" / "src" / "render.rs"

#: What the program reads each key as: a JSON true, or a non-negative integer.
_FLAGS = {"session_spent", "person_has_limits"}
_CAP = "person_limit_chars"


def _program_reads() -> set[str]:
    """The keys `render::delivery_facts` takes off an answer, read from its body."""
    source = RENDER.read_text(encoding="utf-8")
    body = re.search(r"pub fn delivery_facts\(answer: &Value\) -> DeliveryFacts \{(.*?)\n\}", source, re.S)
    assert body, "render.rs no longer reads the facts where this test looks for them"
    return set(re.findall(r'answer\.get\("([a-z_]+)"\)', body[1]))


def test_the_program_reads_the_keys_the_server_sends() -> None:
    read = _program_reads()
    assert read == _FLAGS | {_CAP}, f"the program reads {sorted(read)}; this test knows how to judge {_FLAGS | {_CAP}}"
    sent = set().union(*(produce() for produce, _ in CASES.values()))
    assert read <= sent, f"the program reads {sorted(read - sent)}, which no answer of the server carries"


@pytest.mark.parametrize("case", list(CASES))
def test_each_fact_arrives_in_the_shape_the_program_reads(case: str) -> None:
    """A flag the server means as yes must be a JSON true, a cap a non-negative integer: anything else
    the program reads as no limits. The expected facts are this case's known answer."""
    produce, (spent, counts, limit) = CASES[case]
    answer = produce()
    for key, expected in (("session_spent", spent), ("person_has_limits", counts)):
        assert (answer.get(key) is True) == (expected == "1"), f"{key} = {answer.get(key)!r}"
    cap = answer.get(_CAP)
    read = str(cap) if isinstance(cap, int) and not isinstance(cap, bool) and cap >= 0 else ""
    assert read == limit, f"{_CAP} = {cap!r}"
