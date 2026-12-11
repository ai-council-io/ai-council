"""Requirement coverage on a real Neo4j: the three reads, the writer's refusal of a taken number, and
ten times the largest spec (KC-2.13, R-KR-45, R-KR-42).

The files' marks are produced by the REAL inventory (`scan_filesystem`) and written in the form the
REAL serializer gives them (`stringify_properties`), and the entries by the REAL `create_knowledge`:
the reader is checked against what the writers store, not against a fixture typed to match it.
"""
from __future__ import annotations

import json
import time
from collections import Counter
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_plugins.l1_structure.filesystem import scan_filesystem
from ai_council_shared.requirements import (
    MARKED_EXTENSIONS,
    MARKS_UNREADABLE,
    REQUIREMENTS_NAMED_RULE,
    requirements_named,
)
from analysis_worker.serialization import stringify_properties
from graph_service.domain.drafts import delivery_visibility_filter
from graph_service.domain.entry_requirements import requirement_props
from graph_service.domain.knowledge.entries import create_knowledge, update_knowledge
from graph_service.domain.knowledge.lifecycle import delete_knowledge
from graph_service.domain.knowledge.rows import tag_needles
from graph_service.domain.requirement_coverage import REQUIREMENTS_CYPHER, TESTS_CYPHER, CoverageReport, coverage_for
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.neo4j_work import WorkCountingRepository, statement_name
from tests.scale_profile import (
    HEADROOM,
    KNOWLEDGE_BODIES_CHARS_LARGEST,
    KNOWLEDGE_ENTRIES_STORED_LARGEST,
    MARKABLE_FILES_LARGEST,
    MARKED_TEST_FILES_LARGEST,
    REQUIREMENT_ITEMS_LARGEST,
    REQUIREMENT_MARKS_LARGEST,
    REQUIREMENTS_LARGEST,
)

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "e1e1e1e1-1111-2222-3333-444444444444"
#: Another project of the installation, whose files a read of this project's tests must not pay for (KR-51).
OTHER_PID = "e2e2e2e2-1111-2222-3333-444444444444"
#: Seconds for one coverage read at ten times the largest spec. A deadline: slower is red.
DEADLINE_S = 10
#: An entry's body at the mean of the largest project's bodies, so that ten times its entries hold ten times its text.
BODY_CHARS = KNOWLEDGE_BODIES_CHARS_LARGEST // KNOWLEDGE_ENTRIES_STORED_LARGEST
#: Entries written per statement when the world is laid down — ten times a project's text is half a gigabyte.
ENTRIES_PAGE = 2_000
#: A project's files at ten times the profile: its marked tests and every other file a mark could live in.
TEN_TIMES_FILES = HEADROOM * (MARKED_TEST_FILES_LARGEST + MARKABLE_FILES_LARGEST)
#: The tests read as it stood before KR-51: every `:File` of the store read to find one project's. The known
#: answer the pinned form has to give on the same store.
SCANNED_TESTS_CYPHER = """
MATCH (f:File {project_id: $pid})
WHERE f.extension IN $marked
WITH f.path AS path, f.requirement_refs AS refs
RETURN collect(CASE WHEN refs IS NOT NULL AND refs <> '[]' THEN {path: path, refs: refs} END) AS files,
       count(CASE WHEN refs IS NULL THEN 1 END) AS unread
"""
#: The two reads of a project's entries as they stood before KR-51's second part: every entry of the store read to
#: find one project's, and every body of the project scanned for one of four words, the numbers read off the body. The
#: known answer the stored numbers have to give on the same store — but for the one line the words never saw.
SCANNED_REQUIREMENTS_CYPHER = f"""
MATCH (k:KnowledgeEntry {{project_id: $pid}})
WHERE any(needle IN $requirement_tag WHERE k.tags CONTAINS needle)
  AND {delivery_visibility_filter("k")}
RETURN k.fqn AS fqn, k.title AS title, k.tags AS tags
"""
SCANNED_ITEMS_CYPHER = f"""
MATCH (k:KnowledgeEntry {{project_id: $pid}})
WHERE NOT any(needle IN $requirement_tag WHERE k.tags CONTAINS needle)
  AND any(word IN $item_words WHERE k.content CONTAINS word)
  AND {delivery_visibility_filter("k")}
RETURN k.fqn AS fqn, k.title AS title, k.content AS content, k.tags AS tags
"""
SCANNED_ITEM_WORDS = ("Требования:", "требования:", "Requirements:", "requirements:")

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-45")]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _requirement(
    graph: Neo4jRepository, number: str, status: str = "implemented", *, title: str = "", owner: str = "",
) -> dict[str, Any]:
    return await create_knowledge(
        graph, PID, "decision", title or f"{number} · something must hold", "The requirement.",
        tags=["requirement", "spec", status], upsert_by_title=True,
        is_draft=bool(owner), draft_owner_id=owner,
    )


async def _item(graph: Neo4jRepository, name: str, line: str, status: str | None = "open") -> None:
    await create_knowledge(
        graph, PID, "note", f"{name} · an item", f"**Item {name}.**\n\n- {line}\n- Что: …\n",
        tags=["tracker-item", *([f"status-{status}"] if status else [])],
    )


async def _files(graph: Neo4jRepository, tmp_path: Path, files: dict[str, str]) -> None:
    """The files as the analysis stores them: the real inventory, the real serializer."""
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    for node in scan_filesystem(PID, tmp_path).nodes:
        if node.label == "File":
            await graph.query(
                "MERGE (f:Entity:File {fqn: $fqn}) SET f.project_id = $pid, f += $props",
                fqn=node.fqn, pid=PID, props=stringify_properties(node.properties),
            )


def _marked_test(number: str, name: str) -> str:
    return f"@pytest.mark.requirement('{number}')\ndef {name}():\n    pass\n"


MARKED = (
    "import pytest\n\n"
    "pytestmark = pytest.mark.requirement('R-KR-01')\n\n"
    "@pytest.mark.requirement('R-KR-02')\n"
    "def test_the_queue_answers():\n    pass\n"
)


async def _whole(graph: Neo4jRepository, tmp_path: Path) -> None:
    await _requirement(graph, "R-KR-01")
    await _requirement(graph, "R-KR-02", "partially-implemented")
    await _requirement(graph, "R-KR-03", "not-implemented")
    await _item(graph, "KC-1", "Требования: R-KR-01…03.")
    await _files(graph, tmp_path, {"tests/test_queue.py": MARKED, "src/queue.py": "def queue():\n    pass\n"})


async def test_a_whole_spec_names_no_break(graph: Neo4jRepository, tmp_path: Path) -> None:
    await _whole(graph, tmp_path)

    report = await coverage_for(graph, PID)

    assert report.breaks() == {
        "unknown_reference": [], "untested": [], "unnamed": [], "no_open_item": [], "duplicate_number": [],
    }
    assert report.items_without_status == ()
    by_id = {r.id: r for r in report.requirements}
    assert [(t.path, t.test, t.line) for t in by_id["R-KR-02"].tests] == [
        ("tests/test_queue.py", "test_the_queue_answers", 5),
    ]
    assert [t.test for t in by_id["R-KR-01"].tests] == ["<module>"]
    assert by_id["R-KR-03"].status == "not-implemented" and [i.title for i in by_id["R-KR-03"].items] == [
        "KC-1 · an item",
    ]


@pytest.mark.parametrize(("plant", "kind", "number"), [
    ("a test names R-KR-09", "unknown_reference", "R-KR-09"),
    ("R-KR-04 has no test", "untested", "R-KR-04"),
    ("no item closes R-KR-04", "unnamed", "R-KR-04"),
])
async def test_each_break_is_named(graph: Neo4jRepository, tmp_path: Path, plant: str, kind: str, number: str) -> None:
    await _whole(graph, tmp_path)
    if plant == "a test names R-KR-09":
        await _files(graph, tmp_path, {"tests/test_other.py": _marked_test("R-KR-09", "test_x")})
    elif plant == "R-KR-04 has no test":
        await _requirement(graph, "R-KR-04")
        await _item(graph, "KC-2", "Требования: R-KR-04.")
    else:
        await _requirement(graph, "R-KR-04")
        await _files(graph, tmp_path, {"tests/test_four.py": _marked_test("R-KR-04", "test_four")})

    breaks = (await coverage_for(graph, PID)).breaks()

    assert breaks[kind] == [number]
    assert all(found == [] for name, found in breaks.items() if name != kind), breaks


async def test_a_requirement_only_closed_items_name_is_named_and_an_item_without_status_apart(
    graph: Neo4jRepository, tmp_path: Path,
) -> None:
    """KC-2.23, through the real writer: an item's status is the `status-*` tag it was stored with."""
    await _whole(graph, tmp_path)
    await _requirement(graph, "R-KR-04", "partially-implemented")
    await _requirement(graph, "R-KR-05", "not-implemented")
    await _item(graph, "KC-2", "Требования: R-KR-04, R-KR-05.", "done")
    await _item(graph, "KC-3", "Требования: R-KR-04.", "withdrawn")
    await _item(graph, "KC-4", "Требования: R-KR-05.", None)

    report = await coverage_for(graph, PID)

    assert report.breaks()["no_open_item"] == ["R-KR-04"], "R-KR-05 waits on an item whose status is not written"
    assert [e.title for e in report.items_without_status] == ["KC-4 · an item"]
    statuses = {i.title: i.status for i in {r.id: r for r in report.requirements}["R-KR-04"].items}
    assert statuses == {"KC-2 · an item": "done", "KC-3 · an item": "withdrawn"}


async def test_an_item_taken_or_put_off_still_closes_what_it_names(graph: Neo4jRepository, tmp_path: Path) -> None:
    """ADR-236, RM-2.4, through the real writer: `status-in-progress` and `status-deferred` say the item is still
    to be done. Read as no status, the item would be listed apart and a requirement only it names would not
    count as one an open item closes; read as closed, it would be named as nobody's."""
    await _whole(graph, tmp_path)
    await _requirement(graph, "R-KR-04", "partially-implemented")
    await _requirement(graph, "R-KR-05", "not-implemented")
    await _item(graph, "KC-2", "Требования: R-KR-04, R-KR-05.", "done")
    await _item(graph, "KC-3", "Требования: R-KR-04.", "in-progress")
    await _item(graph, "KC-4", "Требования: R-KR-05.", "deferred")

    report = await coverage_for(graph, PID)

    assert report.breaks()["no_open_item"] == []
    assert report.items_without_status == ()
    statuses = {r.id: {i.title: i.status for i in r.items} for r in report.requirements}
    assert statuses["R-KR-04"] == {"KC-2 · an item": "done", "KC-3 · an item": "open"}
    assert statuses["R-KR-05"] == {"KC-2 · an item": "done", "KC-4 · an item": "open"}


async def test_a_file_stored_before_marks_were_read_leaves_untested_unknown(
    graph: Neo4jRepository, tmp_path: Path,
) -> None:
    """A test file stored by an inventory that did not read marks — every file on the stand on the day
    marks arrived — may name R-KR-04, so "R-KR-04 has no test" is not something the report knows. A
    Markdown file stored the same way is not one a mark can live in, and changes nothing."""
    await _whole(graph, tmp_path)
    await _requirement(graph, "R-KR-04")
    await _item(graph, "KC-2", "Требования: R-KR-04.")
    for rel, ext in (("tests/test_old.py", ".py"), ("docs/old.md", ".md")):
        await graph.query(
            "CREATE (f:Entity:File {fqn: $fqn, project_id: $pid, path: $path, name: $path, extension: $ext})",
            fqn=f"{PID}::file/{rel}", pid=PID, path=rel, ext=ext,
        )

    report = await coverage_for(graph, PID)

    assert report.untested() is None and report.breaks()["untested"] == []
    assert report.untested_unknown().startswith("1 file "), report.untested_unknown()
    assert [t.test for t in {r.id: r for r in report.requirements}["R-KR-01"].tests] == ["<module>"]

    await _files(graph, tmp_path, {"tests/test_old.py": "def test_old():\n    pass\n"})  # the next analysis

    after = await coverage_for(graph, PID)
    assert after.untested_unknown() == "" and after.untested() == ["R-KR-04"]


async def test_a_number_two_entries_carry_is_named(graph: Neo4jRepository, tmp_path: Path) -> None:
    """The writer refuses a second holder; one written before that refusal existed is still named."""
    await _whole(graph, tmp_path)
    # Written before the refusal, and since ADR-053 with the hash every writer and the start's backfill give an entry.
    await graph.query(
        "CREATE (k:Entity:KnowledgeEntry {fqn: $fqn, project_id: $pid, type: 'decision', "
        "  title: 'R-KR-02 · a second wording', tags: '[\"requirement\", \"implemented\"]', content: 'x', "
        "  content_hash: 'h-legacy'})",
        fqn=f"{PID}::knowledge/decision/legacy", pid=PID,
    )

    assert (await coverage_for(graph, PID)).breaks()["duplicate_number"] == ["R-KR-02"]


async def test_a_draft_or_deleted_requirement_is_not_part_of_the_spec(graph: Neo4jRepository, tmp_path: Path) -> None:
    await _whole(graph, tmp_path)
    await _requirement(graph, "R-KR-05", owner="someone")
    gone = await _requirement(graph, "R-KR-06")
    await delete_knowledge(graph, PID, gone["fqn"])

    numbers = {r.id for r in (await coverage_for(graph, PID)).requirements}

    assert numbers == {"R-KR-01", "R-KR-02", "R-KR-03"}


class TestAWriterRefusesATakenNumber:
    async def test_a_second_entry_with_the_number_is_refused(self, graph: Neo4jRepository) -> None:
        held = await _requirement(graph, "R-KR-07")

        refused = await _requirement(graph, "R-KR-07", title="R-KR-07 · another wording")

        assert refused.get("already_exists") == "requirement_number", refused
        assert held["fqn"] in refused["error"] and "R-KR-07 · something must hold" in refused["error"]

    async def test_the_holder_rewrites_itself(self, graph: Neo4jRepository) -> None:
        held = await _requirement(graph, "R-KR-07")

        again = await _requirement(graph, "R-KR-07")
        renamed = await update_knowledge(graph, PID, held["fqn"], title="R-KR-07 · sharper wording")

        assert "error" not in again and "error" not in renamed, (again, renamed)

    async def test_an_entry_becoming_a_requirement_with_a_taken_number_is_refused(self, graph: Neo4jRepository) -> None:
        await _requirement(graph, "R-KR-07")
        note = await create_knowledge(graph, PID, "note", "R-KR-07 · a note that becomes one", "x", tags=["spec"])

        refused = await update_knowledge(graph, PID, note["fqn"], tags=["requirement", "implemented"])

        assert refused.get("already_exists") == "requirement_number", refused

    async def test_a_deleted_holder_keeps_its_number(self, graph: Neo4jRepository) -> None:
        held = await _requirement(graph, "R-KR-07")
        await delete_knowledge(graph, PID, held["fqn"])

        refused = await _requirement(graph, "R-KR-07", title="R-KR-07 · a new requirement")

        assert refused.get("already_exists") == "requirement_number" and "not reused" in refused["error"], refused

    async def test_a_number_that_begins_a_taken_one_is_free(self, graph: Neo4jRepository) -> None:
        """R-KR-1 is not R-KR-10: the holders are looked up by prefix, and judged by the whole number."""
        await _requirement(graph, "R-KR-10")

        written = await _requirement(graph, "R-KR-1", title="R-KR-1 · a number of its own")

        assert "error" not in written, written

    async def test_someone_else_s_draft_holds_the_number_without_being_shown(self, graph: Neo4jRepository) -> None:
        await _requirement(graph, "R-KR-07", title="R-KR-07 · a private draft", owner="someone")

        refused = await _requirement(graph, "R-KR-07", title="R-KR-07 · mine")

        assert refused.get("already_exists") == "requirement_number", refused
        assert "private draft" not in refused["error"], refused


def _tests_answer(rows: list[dict[str, Any]]) -> tuple[list[tuple[str, str]], int]:
    """A tests read's one row as files with their marks, sorted, and the count never read."""
    [row] = rows
    return sorted((str(f["path"]), str(f["refs"])) for f in row["files"]), int(row["unread"])


async def test_the_tests_read_answers_as_the_scan_of_every_file_did(graph: Neo4jRepository, tmp_path: Path) -> None:
    """The read that seeks a project's files (KR-51) on the store the scan of every `:File` read before it: a
    project's files as the inventory leaves them, each with the answer the scan gave — a marked test inside and
    outside `tests/`, a file the inventory could not read, one stored before marks were read, a document — beside
    what the label holds that is not this project's base: a node with neither path nor extension, an overlay's
    copy of the marked test, and another project's."""
    await _whole(graph, tmp_path)
    await _files(graph, tmp_path, {"src/elsewhere.py": _marked_test("R-KR-09", "test_elsewhere"), "docs/notes.md": "x"})
    overlay = f"{PID}::overlay/branch/r/b"
    marks = '[{"id": "R-KR-02", "test": "test_the_queue_answers", "line": 5}]'
    for props in (
        {"fqn": f"{PID}::file/tests/test_old.py", "project_id": PID, "path": "tests/test_old.py", "extension": ".py"},
        {
            "fqn": f"{PID}::file/src/locked.sh", "project_id": PID, "path": "src/locked.sh", "extension": ".sh",
            "requirement_refs": MARKS_UNREADABLE,
        },
        {"fqn": f"{PID}::file/src/stub", "project_id": PID},
        {
            "fqn": f"{overlay}::file/tests/test_queue.py", "project_id": overlay, "path": "tests/test_queue.py",
            "extension": ".py", "requirement_refs": marks,
        },
        {
            "fqn": f"{OTHER_PID}::file/tests/test_queue.py", "project_id": OTHER_PID, "path": "tests/test_queue.py",
            "extension": ".py", "requirement_refs": marks,
        },
    ):
        await graph.query("CREATE (f:Entity:File) SET f = $props", props=props)
    params = {"pid": PID, "marked": sorted(MARKED_EXTENSIONS)}

    scanned = _tests_answer(await graph.query(SCANNED_TESTS_CYPHER, **params))
    sought = _tests_answer(await graph.query(TESTS_CYPHER, **params))

    assert sought == scanned
    assert [path for path, _ in scanned[0]] == ["src/elsewhere.py", "src/locked.sh", "tests/test_queue.py"], scanned
    assert scanned[1] == 1, scanned


async def ten_times_the_largest_files(graph: Neo4jRepository, pid: str, *, requirements: int) -> None:
    """A project's files at ten times the profile (`TEN_TIMES_FILES`), as the inventory leaves them: its marked
    tests, each naming its share of ``requirements``, and every other file a mark could live in, read and holding
    none."""
    files = HEADROOM * MARKED_TEST_FILES_LARGEST
    marks_per_file = max(1, REQUIREMENT_MARKS_LARGEST // MARKED_TEST_FILES_LARGEST)
    await graph.query(
        "UNWIND range(0, $n - 1) AS i "
        "CREATE (f:Entity:File {fqn: $pid + '::file/tests/test_' + toString(i) + '.py', project_id: $pid, "
        "  path: 'tests/test_' + toString(i) + '.py', extension: '.py', "
        "  requirement_refs: '[' + reduce(s = '', j IN range(0, $per - 1) | s + CASE WHEN j > 0 THEN ',' ELSE '' END "
        "    + '{\"id\": \"R-KR-' + toString((i * $per + j) % $reqs + 1) + '\", \"test\": \"test_' + toString(j) "
        "    + '\", \"line\": ' + toString(j + 1) + '}') + ']'})",
        n=files, pid=pid, per=marks_per_file, reqs=requirements,
    )
    await files_holding_no_mark(graph, pid, HEADROOM * MARKABLE_FILES_LARGEST)


async def files_holding_no_mark(graph: Neo4jRepository, pid: str, count: int) -> None:
    """``count`` files of ``pid`` of a kind a mark could live in, read by the inventory and holding none."""
    await graph.query(
        "UNWIND range(0, $n - 1) AS i "
        "CREATE (f:Entity:File {fqn: $pid + '::file/src/m_' + toString(i) + '.ts', project_id: $pid, "
        "  path: 'src/m_' + toString(i) + '.ts', extension: '.ts', requirement_refs: '[]'})",
        n=count, pid=pid,
    )


def _items_named(report: CoverageReport) -> dict[str, frozenset[str]]:
    """The report's items, each with the numbers it closes."""
    named: dict[str, set[str]] = {}
    for requirement in report.requirements:
        for item in requirement.items:
            named.setdefault(item.fqn, set()).add(requirement.id)
    return {fqn: frozenset(numbers) for fqn, numbers in named.items()}


async def _scanned_items(graph: Neo4jRepository) -> dict[str, frozenset[str]]:
    """The items as the scan of every body named them: the body found by a word, the numbers read off it."""
    rows = await graph.query(
        SCANNED_ITEMS_CYPHER, pid=PID, requirement_tag=tag_needles(["requirement"]),
        item_words=list(SCANNED_ITEM_WORDS), uid="",
    )
    return {str(row["fqn"]): named for row in rows if (named := requirements_named(str(row["content"] or "")))}


async def _without_its_numbers(graph: Neo4jRepository, fqn: str) -> None:
    """An entry as a writer before KR-51 left it — the body and its hash, no numbers and no rule."""
    await graph.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) REMOVE k.requirements_named, k.requirements_named_rule", fqn=fqn,
    )


async def test_the_entries_read_answers_as_the_scan_of_every_body_did(graph: Neo4jRepository, tmp_path: Path) -> None:
    """The reads that seek a project's entries and take an item's numbers off it (KR-51) on the store the scans read
    before them, in every state an entry stands in: stored by today's writer, written before the numbers were stored,
    read by another rule with numbers its body no longer names, deleted, somebody's draft, a requirement whose own body
    has the line, a note naming none, a diagram whose label quotes the line, a requirement older than its refusal. Each
    has the answer the scans gave, but one: a line spelled `**Требования**:` was never found by the four words — the
    one rule of the notation now names it."""
    await _whole(graph, tmp_path)
    for number in ("R-KR-04", "R-KR-05"):
        await _requirement(graph, number, "partially-implemented")
    await graph.query(
        "CREATE (k:Entity:KnowledgeEntry {fqn: $fqn, project_id: $pid, type: 'decision', "
        "  title: 'R-KR-06 · older than its refusal', tags: '[\"requirement\", \"implemented\"]', content: 'x', "
        "  content_hash: 'h-legacy'})",
        fqn=f"{PID}::knowledge/decision/legacy", pid=PID,
    )
    old = await create_knowledge(
        graph, PID, "note", "KC-old · an item", "- Требования: R-KR-02.\n", tags=["tracker-item"],
    )
    await _without_its_numbers(graph, old["fqn"])
    stale = await create_knowledge(graph, PID, "note", "KC-stale · an item", "- Требования: R-KR-03.\n", tags=["x"])
    await graph.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.requirements_named = '[\"R-KR-05\"]', "
        "k.requirements_named_rule = 'a-rule-of-before'", fqn=stale["fqn"],
    )
    bold = await create_knowledge(graph, PID, "note", "KC-bold · an item", "- **Требования**: R-KR-04.\n", tags=["x"])
    gone = await create_knowledge(graph, PID, "note", "KC-gone · an item", "- Требования: R-KR-05.\n", tags=["x"])
    await delete_knowledge(graph, PID, gone["fqn"])
    await create_knowledge(
        graph, PID, "note", "KC-draft · an item", "- Требования: R-KR-05.\n", tags=["x"], is_draft=True,
        draft_owner_id="someone",
    )
    await create_knowledge(
        graph, PID, "decision", "R-KR-07 · names one itself", "- Требования: R-KR-05.\n",
        tags=["requirement", "implemented"],
    )
    await create_knowledge(graph, PID, "note", "a note", "Nothing is closed here.\n", tags=["x"])
    diagram = await create_knowledge(
        graph, PID, "note", "a diagram", 'flowchart TD\n    I["пункты со строкой Требования:"]\n', tags=["x"],
    )
    await _without_its_numbers(graph, diagram["fqn"])
    needles = tag_needles(["requirement"])

    asked = {"pid": PID, "requirement_tag": needles, "uid": ""}
    scanned = {str(r["fqn"]) for r in await graph.query(SCANNED_REQUIREMENTS_CYPHER, **asked)}
    sought = {str(r["fqn"]) for r in await graph.query(REQUIREMENTS_CYPHER, **asked)}
    before = await _scanned_items(graph)
    report = await coverage_for(graph, PID)

    assert sought == scanned and len(sought) == 7, (sought, scanned)
    whole = next(fqn for fqn, named in before.items() if named == {"R-KR-01", "R-KR-02", "R-KR-03"})
    assert before == {
        whole: {"R-KR-01", "R-KR-02", "R-KR-03"}, old["fqn"]: {"R-KR-02"}, stale["fqn"]: {"R-KR-03"},
    }, before
    assert _items_named(report) == {**before, bold["fqn"]: frozenset({"R-KR-04"})}, _items_named(report)
    assert report.items_read == len(before) + 1
    assert report.breaks()["unnamed"] == ["R-KR-05", "R-KR-06", "R-KR-07"], report.breaks()


async def ten_times_the_largest_base(graph: Neo4jRepository, pid: str, *, body: str, count: int) -> None:
    """``count`` entries of ``pid`` as their writer leaves them — the body, its hash and length, and the numbers it
    names read by today's rule: none, for a body without the line."""
    for start in range(0, count, ENTRIES_PAGE):
        await graph.query(
            "UNWIND range($start, $end - 1) AS i "
            "CREATE (k:Entity:KnowledgeEntry {fqn: $pid + '::knowledge/note/base-' + toString(i), project_id: $pid, "
            "  type: 'note', title: 'note ' + toString(i), tags: '[\"base\"]', content: $body + toString(i), "
            "  content_hash: 'h-' + toString(i), content_chars: size($body + toString(i)), "
            "  requirements_named: '[]', requirements_named_rule: $rule})",
            start=start, end=min(start + ENTRIES_PAGE, count), pid=pid, body=body, rule=REQUIREMENTS_NAMED_RULE,
        )


async def ten_times_the_largest_spec(graph: Neo4jRepository, pid: str, *, requirements: int, items: int) -> None:
    """The spec at ten times the profile, as the writers store it: the requirements, and the items each naming its
    share of them on its line, the numbers stored beside the body by the writer's own function."""
    await graph.query(
        "UNWIND range(1, $n) AS i "
        "CREATE (k:Entity:KnowledgeEntry {fqn: $pid + '::knowledge/decision/r' + toString(i), project_id: $pid, "
        "  type: 'decision', title: 'R-KR-' + toString(i) + ' · holds', "
        "  tags: '[\"requirement\", \"implemented\"]', content: 'x', content_hash: 'h-r' + toString(i), "
        "  content_chars: 1, requirements_named: '[]', requirements_named_rule: $rule})",
        n=requirements, pid=pid, rule=REQUIREMENTS_NAMED_RULE,
    )
    per = requirements // items
    bodies = [
        "x" * BODY_CHARS + f"\n- Требования: R-KR-{i * per + 1}…{i * per + per}." for i in range(items)
    ]
    await graph.query(
        "UNWIND $rows AS row "
        "CREATE (k:Entity:KnowledgeEntry {fqn: $pid + '::knowledge/note/item-' + toString(row.i), project_id: $pid, "
        "  type: 'note', title: 'item ' + toString(row.i), tags: '[\"tracker-item\"]', content: row.body, "
        "  content_hash: 'h-item-' + toString(row.i), content_chars: size(row.body), "
        "  requirements_named: row.named, requirements_named_rule: row.rule})",
        pid=pid, rows=[{"i": i, "body": body, **_named(body)} for i, body in enumerate(bodies)],
    )


def _named(body: str) -> dict[str, str]:
    props = requirement_props(body)
    return {"named": props["requirements_named"], "rule": props["requirements_named_rule"]}


class _Returning(WorkCountingRepository):
    """The repository the product runs, counting its work and what each statement returns, in characters: a property
    read is one store access whatever its length, so the count cannot say whether a read returns bodies."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401 — WorkCountingRepository's own
        super().__init__(*args, **kwargs)
        self.returned: Counter[str] = Counter()

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401 — Cypher params
        rows = await super().query(cypher, **params)
        self.returned[statement_name(cypher)] += len(json.dumps(rows, ensure_ascii=False, default=str))
        return rows


async def _counted(counting: _Returning) -> tuple[Any, Counter[str], CoverageReport]:
    counting.returned = Counter()
    async with counting.counting(PID) as work:
        report = await coverage_for(counting, PID)
    return work, counting.returned, report


async def test_ten_times_the_largest_spec_reads_in_three_statements_whatever_the_store_holds_beside_it(
    graph: Neo4jRepository, neo4j_container: Neo4jContainer,
) -> None:
    """Every collection the read joins at ten times the profile, around ten times the largest project's entries and
    their text (`KNOWLEDGE_BODIES_CHARS_LARGEST`) — every entry as its writers stored it, so with its numbers too.
    2026-10-06: three statements, 0.23 s. Seen red on two copies of graph-service: an item read without its body
    filter (22 470 entries read as items, 1.59 s — inside the deadline, so the structural assertion is the one that
    catches it), and items asked once per requirement (452 statements, 43.9 s).

    Then the read is counted again by the database (`tests/neo4j_work.py`), statement by statement, twice. Beside the
    world lie another project's files and entries, as many as this one's: the reads must cost the same store
    accesses — the tests read scanned every `:File` of the store for one project's (on the stand 602 383 files for
    5 393, 1 220 078 store accesses and 10.5 s of the report's 13–14), and the requirements and items reads every entry
    of the store (2026-11-17, KR-51). Then the bodies of the project's items and requirements grow ten times: the
    reads must cost the same and return the same characters — the items read scanned every body of the project to find
    the four words of a line, 2–4 s of the report whenever the bodies were not in Neo4j's page cache."""
    requirements = HEADROOM * REQUIREMENTS_LARGEST
    items = HEADROOM * REQUIREMENT_ITEMS_LARGEST
    files = HEADROOM * MARKED_TEST_FILES_LARGEST
    markable = HEADROOM * MARKABLE_FILES_LARGEST
    entries = HEADROOM * KNOWLEDGE_ENTRIES_STORED_LARGEST
    await graph._ensure_label_index("KnowledgeEntry")  # noqa: SLF001 — what the write path creates
    await graph._ensure_label_index("File")  # noqa: SLF001
    await ten_times_the_largest_base(graph, PID, body="x" * BODY_CHARS, count=entries)
    await ten_times_the_largest_spec(graph, PID, requirements=requirements, items=items)
    await ten_times_the_largest_files(graph, PID, requirements=requirements)
    counting = _Returning(AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password")))
    try:
        await coverage_for(counting, PID)  # the plans, compiled once — production reads warm
        started = time.monotonic()
        alone, returned, report = await _counted(counting)
        spent = time.monotonic() - started
        await files_holding_no_mark(graph, OTHER_PID, TEN_TIMES_FILES)
        await ten_times_the_largest_base(graph, OTHER_PID, body="y", count=entries)
        beside, _, again = await _counted(counting)
        await graph.query(
            "MATCH (k:KnowledgeEntry {project_id: $pid}) WHERE k.fqn CONTAINS '/item-' OR k.fqn CONTAINS '/decision/r' "
            "SET k.content = k.content + $grown, k.content_chars = size(k.content + $grown), "
            "k.content_hash = k.content_hash + '-grown'",
            pid=PID, grown="x" * (9 * BODY_CHARS),
        )
        grown, returned_grown, after = await _counted(counting)
    finally:
        await counting.close()

    print(  # noqa: T201
        f"\n{requirements} requirements, {items} items, {entries} entries, {files} marked of {files + markable} "
        f"markable files: {alone}, {spent:.2f} s; beside as many of another project: {beside}; bodies grown ten "
        f"times: {grown}; returned {dict(returned)} -> {dict(returned_grown)}",
    )
    # The three reads, and the one lookup in the revisions' index that finds this project has none (BR-4.4e).
    assert alone.statements == 4, alone.by_statement
    assert alone.by_statement["claims:revisions-in-the-project"] == 1, alone.by_statement
    assert len(report.requirements) == requirements and report.items_read == items
    assert report.untested_unknown() == "" and report.untested() is not None
    assert report.breaks()["unknown_reference"] == [] and report.breaks()["duplicate_number"] == []
    assert spent < DEADLINE_S, f"{spent:.2f} s against {DEADLINE_S} s"
    assert again == report == after
    assert beside.hits_by_statement == alone.hits_by_statement, (
        f"another project's files and entries cost this project's read {beside.hits_beyond(alone)} more store "
        f"accesses — it reads the store, not the project ({beside} against {alone})"
    )
    assert grown.hits_by_statement == alone.hits_by_statement, (
        f"the project's bodies grown ten times cost {grown.hits_beyond(alone)} more store accesses ({grown})"
    )
    assert returned_grown == returned, (
        f"the reads return the bodies they read: {dict(returned)} characters, {dict(returned_grown)} with the bodies "
        "grown ten times"
    )
