"""The Defects page and `update_defect` move a defect's status by ONE set of rules (DF-6.1).

The page writes the same knowledge road the tool writes — the entry's tags swapped in place and a dated
`## Status` section appended, under the hash it read — so a person and an agent must be refused the same
changes, in the same words, and leave the same body behind. The rules live in `defects_tool`; the page
carries a TypeScript copy (`ui/src/features/defects/lib/defect-register.ts`). Both are held to one case
file: this test reads it against the Python, `defect-register.test.ts` reads it against the TypeScript.
A rule changed on one side only turns one of the two red. The file is derived by `tests/defect_register_cases.py`
(`uv run --frozen python -m tests.defect_register_cases` rewrites it); a file that no longer equals that derivation
is red here before any case is read.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

import pytest
from mcp_server.tools import defects_tool as dt

from tests.defect_register_cases import CASES_FILE, build_cases, render

CASES: dict[str, Any] = json.loads(CASES_FILE.read_text(encoding="utf-8"))


def test_the_case_file_is_what_the_tool_answers_today() -> None:
    assert CASES_FILE.read_text(encoding="utf-8") == render(build_cases()), (
        "the case file no longer matches defects_tool: run `uv run --frozen python -m tests.defect_register_cases`, "
        "then make ui/src/features/defects/lib/defect-register.ts pass its test again"
    )


def test_the_case_file_names_every_transition_the_tool_allows() -> None:
    assert CASES["transitions"] == {k: sorted(v) for k, v in dt.NEXT_STATUS.items()}


def test_the_case_file_covers_every_pair_of_statuses() -> None:
    names = {c["name"] for c in CASES["changes"]}
    for current in ("none", *dt.STATUSES, "several"):
        for target in dt.STATUSES:
            assert f"{current} -> {target}" in names


@pytest.mark.parametrize("case", CASES["changes"], ids=lambda c: c["name"])
def test_the_tool_answers_each_case_as_the_file_says(case: dict[str, Any]) -> None:
    raw = case["change"]
    change = dt.StatusChange(raw["status"], raw["note"], raw["evidence"], raw["severity"], raw["component"])
    tags = case["tags"]
    new_tags = dt.changed_tags(tags, change)
    unchanged = set(new_tags) == set(tags)
    assert unchanged == case["unchanged"]
    if unchanged:
        return
    refusal = dt.change_refusal(dt.DefectTags.of(tags), change)
    assert refusal == case["refusal"]
    if refusal:
        return
    assert new_tags == case["tags_after"]
    before = dt.DefectTags.of(tags).status_label
    assert dt.status_section(before, change, CASES["today"]) == case["section"]


@pytest.mark.parametrize("case", CASES["appends"], ids=lambda c: repr(c["body"]))
def test_the_section_joins_the_body_as_the_file_says(case: dict[str, str]) -> None:
    assert dt.appended(case["body"], case["section"]) == case["joined"]


def test_the_register_counts_as_the_file_says() -> None:
    register = CASES["register"]
    tagged = [dt.DefectTags.of(row["tags"]) for row in register["rows"]]
    for row, tags in zip(register["rows"], tagged, strict=True):
        assert (tags.status_label, tags.severity, tags.component) == (row["status"], row["severity"], row["component"])
    by_status = Counter(t.status_label for t in tagged)
    assert {s: by_status.get(s, 0) for s in register["by_status"]} == register["by_status"]
    open_by_severity = Counter(t.severity for t in tagged if t.status in dt.ACTIVE)
    assert {s: open_by_severity.get(s, 0) for s in register["open_by_severity"]} == register["open_by_severity"]


@pytest.mark.parametrize("case", CASES["short_ids"], ids=lambda c: c["id"])
def test_a_short_id_is_the_tool_s(case: dict[str, str]) -> None:
    assert dt.short_id(case["fqn"]) == case["id"]
