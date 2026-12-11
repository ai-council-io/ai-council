"""The window's record names only the rules the window was handed — and a rule the rulebook left out
comes with a later prompt.

The rulebook arrives once per window, within its channel; a project whose rules outgrow the channel
gets a rulebook that ends "N more project rules exist and were NOT delivered". Until 2026-12-07 the
rulebook's render recorded the version of EVERY rule (`<marker>.versions`) all the same. The record
is what the prompt channel reads as "the window holds this" (CD-3), and what the end-of-turn
checklist reads as "delivered", so a rule left out was never brought by a prompt and the checklist
told the agent it had been delivered in full. Measured that day: 25 rules left out, 17 of them MUST,
among them `pgrep -f and pkill -f match command text`, which the agent then broke for 1 h 48 min
(`knowledge/note/018a7b813ddc43c5872338ab2140be2a`).

Now the record holds what the rulebook carried plus what a prompt of the window had already
brought; a prompt in a window holding the rulebook brings the rest, whole, a channel's worth at a
time, and no rule twice.

The input is one where the broken version answers differently: a rulebook far larger than the
channel, so the render leaves rules out.
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.unit.test_hooks.rules_route import deliver

RULE = re.compile(r"\(convention/rule-(\d\d)\)")
RULEBOOK_BUDGET = 9_000


def _book(n: int = 20, size: int = 900) -> list[dict]:
    return [
        {
            "name": f"rule-{i}", "severity": "must", "scope": "project",
            "fqn": f"convention/rule-{i:02d}",
            "description": f"R{i:02d} " + ("r" * (size - 4)),
            "content_hash": f"h{i:02d}-v1",
        }
        for i in range(n)
    ]


def _recorded(path: Path) -> set[str]:
    return {line.split("\t")[0] for line in path.read_text(encoding="utf-8").splitlines() if line}


def _carried(text: str) -> set[str]:
    return {f"convention/rule-{n}" for n in RULE.findall(text)}


def _commit(record: Path, turn: Path) -> None:
    """What the hook does with a prompt's versions once the text reached the reader: merge them."""
    rows = {line.split("\t")[0]: line for line in record.read_text(encoding="utf-8").splitlines() if line}
    rows.update({line.split("\t")[0]: line for line in turn.read_text(encoding="utf-8").splitlines() if line})
    record.write_text("".join(f"{row}\n" for row in rows.values()), encoding="utf-8")


def test_the_rulebook_records_only_the_rules_it_carried(tmp_path: Path) -> None:
    book = _book()
    record = tmp_path / "rulebook.versions"
    text = deliver(book, budget=RULEBOOK_BUDGET, versions_out=record)

    carried = _carried(text)
    assert 0 < len(carried) < len(book), f"control: the rulebook was not cut: {len(carried)} rules"
    assert "were NOT delivered" in text, "control: the rulebook did not count what it left out"
    assert _recorded(record) == carried, (
        f"the record names {len(_recorded(record) - carried)} rules the rulebook did not carry"
    )


def test_a_rule_a_person_s_limit_left_out_is_not_recorded_either(tmp_path: Path) -> None:
    book = _book()
    record = tmp_path / "rulebook.versions"
    text = deliver(book, budget=180_000, limit=3_000, versions_out=record)

    assert len(_carried(text)) < len(book), "control: the limit cut nothing"
    assert _recorded(record) == _carried(text)


def test_what_a_prompt_brought_before_the_rulebook_is_in_the_record(tmp_path: Path) -> None:
    """The rulebook leaves out what a prompt of the window brought; the window holds it all the same."""
    book = _book()
    by_prompt = tmp_path / "by-prompt"
    by_prompt.write_text("convention/rule-19\th19-v1\n", encoding="utf-8")
    record = tmp_path / "rulebook.versions"
    text = deliver(book, budget=RULEBOOK_BUDGET, held=by_prompt, versions_out=record)

    assert "convention/rule-19" not in _carried(text), "control: the rulebook repeated the prompt's rule"
    assert _recorded(record) == _carried(text) | {"convention/rule-19"}


def test_a_prompt_after_a_cut_rulebook_brings_what_it_left_out_once(tmp_path: Path) -> None:
    book = _book()
    record = tmp_path / "rulebook.versions"
    seen = [*_carried(deliver(book, budget=RULEBOOK_BUDGET, versions_out=record))]

    for turn in range(10):
        out = tmp_path / f"turn-{turn}"
        text = deliver(book, window=record, versions_out=out)
        if not text:
            break
        brought = _carried(text)
        assert brought, f"a prompt said something and brought no rule: {text[:300]}"
        assert text.startswith("Project rules your rulebook did not carry"), text[:200]
        seen += brought
        _commit(record, out)

    assert sorted(seen) == sorted(c["fqn"] for c in book), (
        "after the prompts every rule is in the window exactly once"
    )
    assert deliver(book, window=record) == "", "a window holding every rule is brought nothing more"
