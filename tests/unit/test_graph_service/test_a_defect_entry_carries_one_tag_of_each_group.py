"""The defect check's verdict on a tag list (ADR-234, decision 8): one status, one severity, one component.

The roads that ask it, and on which tags, are pinned on a real Neo4j
(`tests/integration/test_a_defect_entry_is_written_whole_or_refused_neo4j.py`); this file pins what the
one function says about a list, including the sentence the writer reads.
"""

from __future__ import annotations

import pytest
from ai_council_shared.program_status import STATUS_TAGS
from graph_service.domain.knowledge.defect_tags import (
    StoredEntry,
    defect_tag_problems,
    defect_tags_refusal,
    title_status,
)

WHOLE = ["defect", "defect-status-open", "defect-severity-minor", "defect-component-graph-service"]


def _defect(status: str = "open", severity: str = "minor", *component: str) -> list[str]:
    components = component or ("defect-component-ui",)
    return ["defect", f"defect-status-{status}", f"defect-severity-{severity}", *components]


def test_a_whole_defect_passes() -> None:
    assert defect_tags_refusal(WHOLE) is None


def test_an_entry_without_defect_is_not_judged() -> None:
    assert defect_tags_refusal(["incident", "defect-status-open", "graph-service"]) is None
    assert defect_tags_refusal([]) is None


@pytest.mark.parametrize("status", ["open", "in-progress", "fixed", "wontfix", "duplicate"])
def test_every_status_of_the_vocabulary_passes(status: str) -> None:
    assert defect_tags_refusal(_defect(status, "major")) is None


@pytest.mark.parametrize("severity", ["blocker", "major", "minor"])
def test_every_severity_of_the_vocabulary_passes(severity: str) -> None:
    assert defect_tags_refusal(_defect("open", severity)) is None


@pytest.mark.parametrize(
    ("tags", "said"),
    [
        (["defect", "defect-severity-minor", "defect-component-ui"], "no status tag"),
        (["defect", "defect-status-open", "defect-component-ui"], "no severity tag"),
        (["defect", "defect-status-open", "defect-severity-minor"], "no component tag"),
        (
            ["defect", "defect-status-open", "defect-status-fixed", "defect-severity-minor", "defect-component-ui"],
            "2 status tags (defect-status-open, defect-status-fixed) — keep exactly one",
        ),
        (
            ["defect", "defect-status-open", "defect-severity-minor", "defect-severity-major", "defect-component-ui"],
            "2 severity tags",
        ),
        (
            _defect("open", "minor", "defect-component-ui", "defect-component-mcp-server"),
            "2 component tags",
        ),
        (_defect("closed"), "defect-status-closed is not a status"),
        (_defect("open", "critical"), "defect-severity-critical is not a severity"),
        (_defect("open", "minor", "defect-component-Graph_Service"), "is not a component tag"),
        (_defect("open", "minor", "defect-component-"), "is not a component tag"),
    ],
)
def test_a_broken_defect_is_told_what_to_fix(tags: list[str], said: str) -> None:
    refusal = defect_tags_refusal(tags, fqn="p::knowledge/note/abc")
    assert refusal is not None
    assert said in refusal["error"]
    assert refusal["invalid"] == "defect_tags"
    assert refusal["fqn"] == "p::knowledge/note/abc"
    assert "for example: defect, defect-status-open" in refusal["error"]


def test_a_tag_listed_twice_is_one_tag() -> None:
    assert defect_tag_problems([*WHOLE, "defect-status-open"]) == []


def test_every_problem_is_named_at_once() -> None:
    assert len(defect_tag_problems(["defect"])) == 3


@pytest.mark.parametrize(
    "retired",
    [
        "fixed", "open", "open-defect", "not-fixed", "deferred", "status-fixed", "wontfix", "wont-fix",
        "fixed-in-code", "fixed-defect", "wont-fix-no-reader", "wont-fix-measured", "verified", "historical",
        "ПОЧИНЕНО", "Исправлено", "CLOSED",
    ],
)
def test_a_status_of_the_old_vocabulary_beside_the_register_s_is_refused(retired: str) -> None:
    """Measured 2026-12-04 (DF-7.1): an open defect carried ``wont-fix-no-reader`` — two statuses that disagree."""
    refusal = defect_tags_refusal([*WHOLE, retired], fqn="p::knowledge/note/abc")
    assert refusal is not None
    assert f"{retired} says a status outside the register's vocabulary" in refusal["error"]


def test_every_old_status_tag_is_named_at_once() -> None:
    problems = defect_tag_problems([*WHOLE, "fixed-defect", "verified"])
    assert len(problems) == 1
    assert "fixed-defect" in problems[0] and "verified" in problems[0]


@pytest.mark.parametrize(
    "kept",
    ["status-open", "status-done", "status-withdrawn", "status-deferred", "status-decided", "verified-live",
     "regression", "fail-closed", "open-tree"],
)
def test_a_program_status_or_a_tag_that_is_no_status_passes(kept: str) -> None:
    """A program's item may also be a defect (DF-5.3, KC-0.8): its ``status-*`` is the programs' vocabulary."""
    assert defect_tags_refusal([*WHOLE, kept]) is None


def test_an_old_status_tag_on_an_entry_that_is_no_defect_is_not_judged() -> None:
    assert defect_tags_refusal(["incident", "fixed", "wont-fix-no-reader"]) is None


# ADR-234, decision 4: the title names the symptom, never the status. Every refused title below stood on the
# stand's register on 2026-12-04 (or is the bracket `cbe42226` was first written with); every passing one is a
# real symptom title holding a word or a shape the check must not take for a status.
STATUS_TITLES = [
    ("Дефект: X [найден и исправлен 2026-12-04] — graph-service", "[найден и исправлен 2026-12-04]"),
    ("KC-0.8 · Дефект: Y [снято 2026-10-06 — код сделан]", "[снято 2026-10-06 — код сделан]"),
    ("[РЕШЕНО ADR-185] Knowledge rebind budget is eaten", "[РЕШЕНО ADR-185]"),
    ("Дефект: Z [2026-11-07]", "[2026-11-07]"),
    ("Corefy STAGE enrichment двигал watermark на каждом синке (исправлено 2026-08-05)", "(исправлено 2026-08-05)"),
    ("Defect (FIXED 2026-11-12): zapret no longer bypassed SNI blocking", "(FIXED 2026-11-12)"),
    ("Дефект (ЗАКРЫТО): W", "(ЗАКРЫТО)"),
    ("ИСПРАВЛЕНО 2026-09-22 (ADR-125): search_code молча снимал фильтр", "ИСПРАВЛЕНО"),
    ("ПОЧИНЕНО AM-4.5.b: resolve_fqn подставлял другую сущность", "ПОЧИНЕНО"),
    ("Defect: the export drops a field — FIXED", "FIXED"),
]
SYMPTOM_TITLES = [
    "Дефект: retry_idempotent_grpc — enforcement.py вне её ПО ПОСТРОЕНИЮ — rag-service",
    "Defect: a fixed-width column is cut at 80 characters — ui",
    "Defect: the fixed point of the review loop is never reached (fixed in name only) — review-service",
    "Дефект: ссылки [[Ticket #…]] не становятся ссылками — ui",
    "Дефект (written_paths.sh, unset 'kept[-1]', bash 3.2): путь не сокращался — council-hooks",
    "Дефект: отметка waiting_for остаётся (стенд 2026-10-28: 527 заявок) — graph-service",
    "Дефект: «[WORK NOT ON LINE YET]» на записи, написанной из чужого окна — mcp-server",
    "Defect: the panel reads DONE for a task still running — ui",
    "Defect: REPLACED is shown where the review said replaces — mcp-server",
]


@pytest.mark.parametrize(("title", "said"), STATUS_TITLES)
def test_a_status_in_a_new_defect_s_title_is_refused(title: str, said: str) -> None:
    refusal = defect_tags_refusal(WHOLE, title=title)
    assert refusal is not None
    assert f"the title says a status ({said})" in refusal["error"]
    assert refusal["invalid"] == "defect_tags"


@pytest.mark.parametrize("title", SYMPTOM_TITLES)
def test_a_symptom_title_passes(title: str) -> None:
    assert title_status(title) == ""
    assert defect_tags_refusal(WHOLE, title=title) is None


def test_a_status_title_on_an_entry_that_is_no_defect_is_not_judged() -> None:
    assert defect_tags_refusal(["note", "graph-service"], title=STATUS_TITLES[0][0]) is None


@pytest.mark.parametrize("program_status_tag", sorted(STATUS_TAGS))
def test_a_program_item_keeps_its_status_in_its_title(program_status_tag: str) -> None:
    """Every word of the programs' vocabulary, read off it (ADR-236, RM-2.4): an item in progress is a program
    item as much as an open one."""
    assert defect_tags_refusal([*WHOLE, program_status_tag], title=STATUS_TITLES[1][0]) is None


def test_a_write_that_keeps_an_old_defect_s_title_does_not_trip_over_it() -> None:
    old = STATUS_TITLES[5][0]
    assert defect_tags_refusal(WHOLE, title=old, stored=StoredEntry(old, tuple(WHOLE))) is None


def test_a_write_that_changes_a_defect_s_title_is_judged() -> None:
    stored = StoredEntry("Defect: zapret no longer bypassed SNI blocking", tuple(WHOLE))
    assert defect_tags_refusal(WHOLE, title=STATUS_TITLES[5][0], stored=stored) is not None


def test_an_entry_becoming_a_defect_is_judged_on_the_title_it_keeps() -> None:
    old = STATUS_TITLES[5][0]
    assert defect_tags_refusal(WHOLE, title=old, stored=StoredEntry(old, ("note",))) is not None


def test_a_title_the_call_does_not_judge_is_not_read() -> None:
    assert defect_tags_refusal(WHOLE) is None
