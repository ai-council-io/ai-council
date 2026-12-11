"""The coverage report names every way the tracing «test → requirement» breaks (KC-2.13, R-KR-45).

Four breaks, each planted on a world that is otherwise whole, so the report must name exactly the
planted one: a test naming a number no requirement carries, a requirement no test names, a
requirement no tracker item closes, a number two entries carry. And the whole world says nothing —
the control that the four are not the report's background noise.

"Untested" is a tri-state: decided only when every file that can carry a mark was read. A file stored
before the inventory read marks, or one it could not read, leaves it unknown — said, with the cause,
and never as an empty list that reads like "every requirement has its test".
"""
from __future__ import annotations

import json
from typing import Any

import pytest
from ai_council_shared.requirements import MARKED_EXTENSIONS, MARKS_UNREADABLE
from graph_service.domain import requirement_coverage
from graph_service.domain.claim_line_text import REVISIONS_IN_THE_PROJECT_CYPHER
from graph_service.domain.entry_requirements import READ_BODIES_CYPHER, requirement_props
from graph_service.domain.requirement_coverage import (
    ITEMS_CYPHER,
    REQUIREMENTS_CYPHER,
    TESTS_CYPHER,
    coverage_for,
)

pytestmark = pytest.mark.requirement("R-KR-45")

PID = "pid"


def _req(number: str, status: str = "implemented", *, title: str = "") -> dict[str, Any]:
    return {
        "fqn": f"{PID}::knowledge/decision/{number.lower()}",
        "title": title or f"{number} · something must hold",
        "tags": json.dumps(["requirement", "spec", status]),
    }


def _item(name: str, line: str, status: str | None = "open") -> dict[str, Any]:
    """An item as `ITEMS_CYPHER` returns one whose numbers its writer stored: the list the writer's own function
    gives for the body, no body and no length."""
    return {
        "fqn": f"{PID}::knowledge/note/{name}", "title": f"{name} · an item",
        "tags": json.dumps(["kc-item", *([f"status-{status}"] if status else [])]),
        "named": requirement_props(f"**Item.**\n\n- {line}\n")["requirements_named"], "chars": None,
    }


def _unread(fqn: str, title: str, body: str, tags: list[str] | None = None) -> dict[str, Any]:
    """An entry `ITEMS_CYPHER` returns unread — written before its numbers were stored, or read by another rule:
    no numbers, the length of its body, which the report then reads."""
    return {"fqn": fqn, "title": title, "tags": json.dumps(tags or []), "named": None, "chars": len(body)}


def _file(path: str, *refs: tuple[str, str, int]) -> dict[str, Any]:
    return {"path": path, "refs": json.dumps([{"id": i, "test": t, "line": n} for i, t, n in refs])}


class _Store:
    """Answers the three reads; the tests read answers in the shape `TESTS_CYPHER` returns — one row:
    the files holding marks, and how many markable files were never read."""

    def __init__(
        self, requirements: list[dict[str, Any]], items: list[dict[str, Any]], files: list[dict[str, Any]],
        unread: int, bodies: dict[str, str] | None = None,
    ) -> None:
        self.answers = {
            REQUIREMENTS_CYPHER: requirements, ITEMS_CYPHER: items,
            TESTS_CYPHER: [{"files": files, "unread": unread}],
        }
        self.bodies = bodies or {}
        self.params: dict[str, dict[str, object]] = {}

    async def query(self, cypher: str, **params: object) -> list[dict[str, Any]]:
        self.params[cypher] = params
        if cypher == REVISIONS_IN_THE_PROJECT_CYPHER:
            return []  # a project without revisions: the report reads its heads (BR-4.4e)
        if cypher == READ_BODIES_CYPHER:
            asked = list(params["fqns"])  # type: ignore[call-overload]
            return [{"fqn": f, "content": self.bodies[f], "content_hash": f"h-{f}"} for f in asked if f in self.bodies]
        assert params["pid"] == PID
        return self.answers[cypher]


def _whole() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    return (
        [_req("R-KR-01"), _req("R-KR-02", "partially-implemented"), _req("R-KR-03", "not-implemented")],
        [_item("kc-1", "Требования: R-KR-01…03.")],
        [_file("tests/test_a.py", ("R-KR-01", "test_a", 4), ("R-KR-02", "<module>", 2))],
    )


async def _report(
    requirements: list[dict[str, Any]], items: list[dict[str, Any]], files: list[dict[str, Any]], unread: int = 0,
    bodies: dict[str, str] | None = None,
) -> requirement_coverage.CoverageReport:
    return await coverage_for(_Store(requirements, items, files, unread, bodies), PID)  # type: ignore[arg-type]


async def test_a_whole_world_names_no_break() -> None:
    report = await _report(*_whole())

    assert report.breaks() == {
        "unknown_reference": [], "untested": [], "unnamed": [], "no_open_item": [], "duplicate_number": [],
    }
    assert report.items_without_status == ()
    assert report.untested() == [] and report.untested_unknown() == ""
    by_id = {r.id: r for r in report.requirements}
    assert [t.test for t in by_id["R-KR-01"].tests] == ["test_a"]
    assert [i.title for i in by_id["R-KR-03"].items] == ["kc-1 · an item"]
    assert by_id["R-KR-03"].status == "not-implemented" and by_id["R-KR-03"].tests == ()


async def test_a_test_naming_no_requirement_is_named() -> None:
    requirements, items, files = _whole()
    files.append(_file("ui/src/a.test.tsx", ("R-KR-99", "saves it", 7)))

    report = await _report(requirements, items, files)

    unknown = [(u.id, u.path, u.test, u.line) for u in report.unknown_references]
    assert unknown == [("R-KR-99", "ui/src/a.test.tsx", "saves it", 7)]
    assert report.breaks()["unknown_reference"] == ["R-KR-99"]


async def test_a_requirement_no_test_names_is_named() -> None:
    requirements, items, files = _whole()
    requirements.append(_req("R-KR-04"))
    items[0] = _item("kc-1", "Требования: R-KR-01…04.")

    assert (await _report(requirements, items, files)).breaks()["untested"] == ["R-KR-04"]


@pytest.mark.parametrize("status", ["not-implemented", "withdrawn"])
async def test_a_requirement_that_needs_no_test_yet_is_not_untested(status: str) -> None:
    requirements, items, files = _whole()
    requirements.append(_req("R-KR-04", status))
    items[0] = _item("kc-1", "Требования: R-KR-01…04.")

    assert (await _report(requirements, items, files)).breaks()["untested"] == []


async def test_a_requirement_no_item_closes_is_named() -> None:
    requirements, items, files = _whole()
    items[0] = _item("kc-1", "Требования: R-KR-01, R-KR-03.\n- Нужен для: R-KR-02.")

    assert (await _report(requirements, items, files)).breaks()["unnamed"] == ["R-KR-02"]


@pytest.mark.parametrize("status", ["partially-implemented", "not-implemented"])
async def test_a_requirement_no_open_item_names_is_named(status: str) -> None:
    """KC-2.23: only a done or a withdrawn item names it, and it is not built whole — nobody will."""
    requirements, items, files = _whole()
    requirements.append(_req("R-KR-04", status))
    items.extend([
        _item("kc-2", "Требования: R-KR-04.", "done"),
        _item("kc-3", "Требования: R-KR-04.", "withdrawn"),
    ])

    report = await _report(requirements, items, files)

    assert report.breaks()["no_open_item"] == ["R-KR-04"]
    assert report.breaks()["unnamed"] == [], "it is named — only not by anyone who will close it"
    statuses = {i.title: i.status for i in {r.id: r for r in report.requirements}["R-KR-04"].items}
    assert statuses == {"kc-2 · an item": "done", "kc-3 · an item": "withdrawn"}


async def test_an_open_item_closes_the_gap_and_a_done_one_keeps_a_built_requirement() -> None:
    """Controls: an open item among closed ones names it; a requirement built whole needs no open
    item — the done one that built it is its history."""
    requirements, items, files = _whole()
    requirements += [_req("R-KR-04", "partially-implemented"), _req("R-KR-05", "implemented")]
    items.extend([
        _item("kc-2", "Требования: R-KR-04, R-KR-05.", "done"),
        _item("kc-3", "Требования: R-KR-04.", "open"),
    ])
    files.append(_file("tests/test_b.py", ("R-KR-05", "test_b", 3)))

    report = await _report(requirements, items, files)

    assert report.breaks()["no_open_item"] == []


async def test_an_item_without_a_status_is_named_apart_and_decides_nothing() -> None:
    """An item with no status tag is neither open nor closed: the requirement it alone could close is
    not called a gap, and the item is listed so its status gets written."""
    requirements, items, files = _whole()
    requirements.append(_req("R-KR-04", "not-implemented"))
    items.extend([
        _item("kc-2", "Требования: R-KR-04.", "done"),
        _item("kc-4", "Требования: R-KR-04.", None),
    ])

    report = await _report(requirements, items, files)

    assert report.breaks()["no_open_item"] == []
    assert [e.title for e in report.items_without_status] == ["kc-4 · an item"]


async def test_a_requirement_no_item_names_is_unnamed_and_not_also_without_an_open_item() -> None:
    requirements, items, files = _whole()
    requirements.append(_req("R-KR-04", "not-implemented"))

    breaks = (await _report(requirements, items, files)).breaks()

    assert (breaks["unnamed"], breaks["no_open_item"]) == (["R-KR-04"], [])


async def test_a_number_two_entries_carry_is_named() -> None:
    requirements, items, files = _whole()
    second = {**_req("R-KR-02"), "fqn": f"{PID}::knowledge/decision/other", "title": "R-KR-02 · a second wording"}
    requirements.append(second)

    report = await _report(requirements, items, files)

    assert report.breaks()["duplicate_number"] == ["R-KR-02"]
    titles = {e.title for e in report.duplicates[0].entries}
    assert titles == {"R-KR-02 · something must hold", "R-KR-02 · a second wording"}


async def test_a_tested_requirement_marked_not_implemented_is_listed_apart() -> None:
    """Not a break: the status probably lags the code (R-KR-01…11 on 2026-10-06)."""
    requirements, items, files = _whole()
    files.append(_file("tests/test_b.py", ("R-KR-03", "test_b", 9)))

    report = await _report(requirements, items, files)

    assert report.tested_but_not_implemented == ("R-KR-03",)
    assert report.breaks()["untested"] == []


async def test_a_project_without_requirements_says_so() -> None:
    report = await _report([], [], [_file("tests/test_a.py", ("R-KR-01", "test_a", 4))])

    assert report.requirements == () and report.reason == "no requirements"
    assert report.breaks()["unknown_reference"] == ["R-KR-01"]


@pytest.mark.parametrize("stored", ["{not json", MARKS_UNREADABLE])
async def test_an_unreadable_file_is_said_and_leaves_untested_unknown(stored: str) -> None:
    requirements, items, files = _whole()
    requirements.append(_req("R-KR-04"))
    items[0] = _item("kc-1", "Требования: R-KR-01…04.")
    files.append({"path": "tests/test_b.py", "refs": stored})

    report = await _report(requirements, items, files)

    assert report.unreadable_files == ("tests/test_b.py",)
    assert report.untested() is None and report.breaks()["untested"] == []
    assert "1 file could not be read" in report.untested_unknown()


async def test_files_whose_marks_were_never_read_leave_untested_unknown() -> None:
    """R-KR-04 has no test among the files read — and 2 files were never read, so it may have one."""
    requirements, items, files = _whole()
    requirements.append(_req("R-KR-04"))
    items[0] = _item("kc-1", "Требования: R-KR-01…04.")

    report = await _report(requirements, items, files, unread=2)

    assert report.untested() is None and report.breaks()["untested"] == []
    assert "2 files" in report.untested_unknown() and "before" in report.untested_unknown()
    by_id = {r.id: r for r in report.requirements}
    assert [t.test for t in by_id["R-KR-01"].tests] == ["test_a"], "a test found is found, read or not"
    assert (await _report(requirements, items, files)).untested() == ["R-KR-04"], "the control: all read"


async def test_an_entry_that_only_mentions_the_line_is_not_an_item() -> None:
    """An entry whose numbers nobody stored has its body read; an item is one whose line names a number — a
    diagram labelled «пункты со строкой Требования:» closes nothing and is not counted as read."""
    requirements, items, files = _whole()
    fqn = f"{PID}::knowledge/diagram/d"
    body = 'flowchart TD\n    I["ITEMS_CYPHER: пункты со строкой Требования:"]\n'
    items.append(_unread(fqn, "a diagram", body))

    report = await _report(requirements, items, files, bodies={fqn: body})

    assert report.items_read == 1


async def test_an_entry_whose_numbers_nobody_stored_is_read_from_its_body() -> None:
    """Exact in any state of the store: an item written before the numbers were stored names what its body names,
    and its body is read only because they were not — the item whose writer stored them is not asked for."""
    requirements, items, files = _whole()
    requirements.append(_req("R-KR-04"))
    fqn = f"{PID}::knowledge/note/old"
    body = "**Old item.**\n\n- Требования: R-KR-04.\n"
    items.append(_unread(fqn, "old · an item", body, ["kc-item", "status-open"]))
    store = _Store(requirements, items, files, 0, {fqn: body})

    report = await coverage_for(store, PID)  # type: ignore[arg-type]

    assert report.breaks()["unnamed"] == [] and report.items_read == 2
    assert [i.title for i in {r.id: r for r in report.requirements}["R-KR-04"].items] == ["old · an item"]
    assert list(store.params[READ_BODIES_CYPHER]["fqns"]) == [fqn]  # type: ignore[call-overload]


async def test_a_store_whose_every_number_was_stored_reads_no_body() -> None:
    store = _Store(*_whole(), unread=0)

    await coverage_for(store, PID)  # type: ignore[arg-type]

    assert READ_BODIES_CYPHER not in store.params


async def test_the_tests_are_read_from_every_kind_of_file_a_mark_can_live_in() -> None:
    store = _Store(*_whole(), unread=0)

    await coverage_for(store, PID)  # type: ignore[arg-type]

    assert sorted(store.params[TESTS_CYPHER]["marked"]) == sorted(MARKED_EXTENSIONS)  # type: ignore[arg-type]
