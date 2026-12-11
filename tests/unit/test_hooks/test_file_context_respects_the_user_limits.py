"""The per-file context honours a person's limits (ADR-149), and never cuts a rule to do it.

Three limits reach the file render (`mcp_server.hook_delivery.file_context`) as the request's
`PersonLimits`, which the route computes (`under_limits`) from Profile → Context delivery and the
session's count `context.sh` sends:

    conventions          the conventions section
    knowledge            the knowledge section — header, bodies, quotes, names and the tail line
                         together
    total_left           what is left of the session's total

Unset means no personal limit, the product default. ``0`` switches a section off.

The ledger matters as much as the text: a rule the limit left out was NOT delivered, and recording
it as delivered would hold it back from this reader for the redelivery window — a rule nobody saw,
suppressed as if it had been read.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest
from mcp_server.hook_delivery.file_context import FileContextRequest, PersonLimits, ReaderWindow, render_file_context


def _rule(i: int, severity: str, size: int) -> dict[str, str]:
    return {
        "name": f"rule-{i}",
        "fqn": f"convention/rule-{i}",
        "severity": severity,
        "description": f"C{i:02d} " + ("r" * max(0, size - 4)),
    }


def _entry(i: int, size: int) -> dict[str, object]:
    return {
        "fqn": f"knowledge/note/{i:032x}",
        "type": "note",
        "title": f"Entry number {i}",
        "content": f"K{i:02d} " + ("k " * (size // 2)),
        "matched_by": ["services/x.py"],
    }


def _ctx(rules: list[dict], entries: list[dict]) -> dict[str, object]:
    return {
        "conventions": rules,
        "knowledge": entries,
        "smells": [{"type": "long_method", "severity": "medium"}],
    }


def _render(tmp_path: Path, ctx: dict[str, object], **limits: str) -> tuple[str, list[str]]:
    """The server's render (HK-1.2) on the wide channel for a reader with an empty window, under the
    person's limits (``conventions``, ``knowledge``, ``total`` — what is left of the session's); return
    its text and the rule keys delivering it records."""
    caps = {k: int(v) if v.isdigit() else None for k, v in limits.items()}
    request = FileContextRequest(
        budget=180_000, total=180_000, window=ReaderWindow(),
        limits=PersonLimits(conventions=caps.get("conventions"), knowledge=caps.get("knowledge"),
                            total_left=caps.get("total")),
    )
    render = render_file_context(ctx, request)
    return render.text, list(render.convention_keys) if render.text else []


def _key(rule: dict[str, str]) -> str:
    """The ledger's identity of a rule — address and text, as the renderer keys it."""
    return hashlib.sha256(f"{rule['fqn']}\n{rule['description']}".encode()).hexdigest()[:32]


def _rules_in(out: str) -> list[str]:
    return re.findall(r"\bC(\d{2})\b", out)


def _knowledge_section(out: str) -> str:
    """Every line that belongs to the knowledge section, as the reader meets it."""
    return "\n".join(line for line in out.splitlines() if "Knowledge" in line or
                     line.startswith("    "))


RULES = [_rule(i, "must" if i < 6 else "should", 700) for i in range(10)]
ENTRIES = [_entry(i, 1500) for i in range(12)]


class TestConventionsLimit:
    def test_the_section_stays_within_the_limit_and_every_rule_is_whole(
        self, tmp_path: Path,
    ) -> None:
        out, _ = _render(tmp_path, _ctx(RULES, []), conventions="2000")
        section = [line for line in out.splitlines() if line.startswith("  [") or "!!" in line]
        assert sum(len(line) + 1 for line in section) <= 2000
        for number in _rules_in(out):
            assert RULES[int(number)]["description"] in out

    def test_must_goes_before_should(self, tmp_path: Path) -> None:
        out, _ = _render(tmp_path, _ctx(RULES, []), conventions="2500")
        delivered = [int(n) for n in _rules_in(out)]
        assert delivered and all(n < 6 for n in delivered)

    def test_the_ledger_carries_only_what_was_shown(self, tmp_path: Path) -> None:
        out, keys = _render(tmp_path, _ctx(RULES, []), conventions="2000")
        shown = {_key(RULES[int(n)]) for n in _rules_in(out)}
        assert shown
        assert set(keys) == shown

    def test_the_notice_names_the_limit_and_no_rule(self, tmp_path: Path) -> None:
        out, _ = _render(tmp_path, _ctx(RULES, []), conventions="2000")
        notice = [line for line in out.splitlines() if "Context delivery" in line]
        assert len(notice) == 1
        assert "[MUST]" not in notice[0] and "convention/" not in notice[0]

    def test_rules_all_left_out_are_still_accounted_for(self, tmp_path: Path) -> None:
        """A file whose only context is rules larger than the limit must not go silent:
        the reader would take "nothing printed" for "no rules apply here"."""
        big = [_rule(i, "must", 3000) for i in range(3)]
        out, keys = _render(tmp_path, {"conventions": big, "knowledge": []}, conventions="1000")
        assert _rules_in(out) == []
        assert "3 more rules for this file" in out
        assert keys == []

    def test_zero_shows_no_rule_and_records_none(self, tmp_path: Path) -> None:
        out, keys = _render(tmp_path, _ctx(RULES, []), conventions="0")
        assert _rules_in(out) == []
        assert keys == []

    def test_control_without_a_limit_every_rule_arrives(self, tmp_path: Path) -> None:
        out, keys = _render(tmp_path, _ctx(RULES, []))
        assert len(_rules_in(out)) == len(RULES)
        assert len(keys) == len(RULES)


class TestKnowledgeLimit:
    @pytest.mark.parametrize("limit", [1500, 4000, 9000])
    def test_the_whole_section_stays_within_the_limit(self, tmp_path: Path, limit: int) -> None:
        out, _ = _render(tmp_path, _ctx([], ENTRIES), knowledge=str(limit))
        section = _knowledge_section(out)
        assert section, "a positive limit still delivers the account of what applies"
        assert len(section) + 1 <= limit

    def test_zero_removes_the_section_entirely(self, tmp_path: Path) -> None:
        out, _ = _render(tmp_path, _ctx(RULES[:2], ENTRIES), knowledge="0")
        assert "Knowledge" not in out
        assert "K00" not in out
        assert _rules_in(out), "switching knowledge off must not take the rules with it"

    def test_control_without_a_limit_more_knowledge_arrives(self, tmp_path: Path) -> None:
        unlimited, _ = _render(tmp_path, _ctx([], ENTRIES))
        limited, _ = _render(tmp_path, _ctx([], ENTRIES), knowledge="1500")
        assert len(_knowledge_section(unlimited)) > len(_knowledge_section(limited))


class TestSessionRemainder:
    def test_the_whole_output_stays_within_what_is_left(self, tmp_path: Path) -> None:
        out, _ = _render(tmp_path, _ctx(RULES, ENTRIES), total="3000")
        assert out
        assert len(out) <= 3000

    def test_zero_left_prints_nothing(self, tmp_path: Path) -> None:
        out, keys = _render(tmp_path, _ctx(RULES, ENTRIES), total="0")
        assert out == ""
        assert keys == []
