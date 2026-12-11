"""Which requirements no test covers, and where the tracing «test → requirement» breaks (KC-2.13).

What it does not do:

* **It reads the base line only.** A test added on a branch is seen once the default line is
  analysed: the marks live on the base layer's `:File` nodes, and overlays are not read.
* **A mark is text** (`ai_council_shared.requirements`). A skipped or never-collected test counts
  as the requirement's test; a test that checks a requirement without naming it does not.
* **Requirements are read from every branch of the project** — the spec is the project's. A
  branch's own edit of a requirement is what the branch review shows (R-KR-44), not this report.
  The request names no line, so an entry is read by its head; one with revisions (ADR-233) by the
  text the default line reads (`REVISED_CYPHER`) — a branch's edit arrives here when it is merged.
* **An item names the numbers its writer stored** (`entry_requirements`, KR-51): a body changed by
  anything but graph-service's writers keeps the numbers of the body before. The report reads a body
  only for an entry whose numbers were stored under another rule or by nobody — an entry written
  before the numbers were stored, until the start's pass gives them — so on a store whose pass has
  not run the report reads every such body, a batch at a time (2026-11-17 on the stand: 4 137
  entries of ai_council, 50 million characters).
* **"Untested" is not always decided.** A file of a kind a mark can live in that was stored before
  the inventory read marks carries no `requirement_refs` at all, and one it could not read carries
  `MARKS_UNREADABLE`; either may name any requirement. While one exists, `untested()` is None and
  `untested_unknown()` says why — every file on the stand was such a file on the day marks arrived
  (2026-10-06: 0 of 4 088 on ai_council). A test found in a file that was read is found regardless.

It reads three facts of one project and joins them by number:

* requirements — live, reviewed entries tagged `requirement` whose title starts with a number;
* items — every other live entry with a «Требования:» / «Requirements:» line (`requirements_named`),
  with its status (`item_status_of`): open, done, withdrawn, or unstated — the two found by the
  project's own entries, `(project_id, content_hash)`, not by every entry of the installation;
* tests — the base layer's `:File` nodes of a marked kind: the marks the file inventory read
  (`l1_structure/filesystem._build_file_properties`), and how many it never read — one statement,
  so the two come from one snapshot of an analysis that may be writing.

The breaks it names (`CoverageReport.breaks`): a test naming a number no requirement carries; a
requirement with no test whose status asks for one (anything but `not-implemented` and
`withdrawn`); a requirement no item closes; a requirement not built whole that items name but none of
them open — done and withdrawn items will close nothing more (KC-2.23); a number two entries carry. A
requirement marked `not-implemented` that has tests is listed apart, not as a break: its status
probably lags its code.

An item without a status tag is neither open nor closed. A requirement only such an item could still
close is not called a gap — the item is listed (`items_without_status`) so its status gets written.
A requirement whose own status is unstated is not judged for an open item at all: whether it is built
is what is unknown.
"""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ai_council_shared.requirements import (
    ITEM_CLOSED,
    ITEM_OPEN,
    MARKED_EXTENSIONS,
    REQUIREMENT_TAG,
    REQUIREMENTS_NAMED_RULE,
    STATUS_UNSTATED,
    item_status_of,
    requirement_id_of,
    requirements_named,
    status_of,
)

from graph_service.domain import visibility
from graph_service.domain.claim_line_text import project_has_revisions
from graph_service.domain.drafts import delivery_visibility_filter
from graph_service.domain.entry_requirements import read_bodies, stored_numbers, unread_entry
from graph_service.domain.knowledge.revision_select import (
    CHOSEN_TEXT_IS_NO_DRAFT,
    DRAFT_HEAD_HAS_A_REVISION,
    TEXT_BY_ADDRESS,
)
from graph_service.domain.knowledge.rows import _parse_tags, tag_needles

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

#: Statuses whose requirement owes no test yet: not built, or withdrawn with its reason.
_NO_TEST_OWED = frozenset({"not-implemented", "withdrawn"})
#: Statuses whose requirement is not built whole: an open item has to close it.
_OPEN_ITEM_OWED = frozenset({"not-implemented", "partially-implemented"})

#: The two reads of a project's entries seek them by the project's index: `content_hash IS NOT NULL` cuts nothing —
#: every writer and the start's backfill give an entry its hash — and is the word that lets the planner take the
#: `(project_id, content_hash)` index; with none on its second property it read every entry of the installation (KR-51).
REQUIREMENTS_CYPHER = f"""
// requirement-coverage:requirements
MATCH (k:KnowledgeEntry {{project_id: $pid}})
USING INDEX SEEK k:KnowledgeEntry(project_id, content_hash)
WHERE k.content_hash IS NOT NULL
  AND any(needle IN $requirement_tag WHERE k.tags CONTAINS needle)
  AND {delivery_visibility_filter("k")}
RETURN k.fqn AS fqn, k.title AS title, k.tags AS tags
"""

#: An item read under today's rule gives its stored numbers and nothing of its body; one that names none is not
#: returned. An entry unread — numbers stored by another rule or by nobody — gives the length its writer stored, and
#: its body is read after (`entry_requirements.read_bodies`).
ITEMS_CYPHER = f"""
// requirement-coverage:items
MATCH (k:KnowledgeEntry {{project_id: $pid}})
USING INDEX SEEK k:KnowledgeEntry(project_id, content_hash)
WHERE k.content_hash IS NOT NULL
  AND NOT any(needle IN $requirement_tag WHERE k.tags CONTAINS needle)
  AND {delivery_visibility_filter("k")}
WITH k, coalesce(k.requirements_named_rule = $rule, false) AS read
WHERE NOT read OR k.requirements_named <> '[]'
RETURN k.fqn AS fqn, k.title AS title, k.tags AS tags,
       CASE WHEN read THEN k.requirements_named END AS named,
       CASE WHEN read THEN null ELSE k.content_chars END AS chars
"""

#: The project's entries with revisions, each as the default line reads it (BR-4.4e): the text that line chooses, or
#: the head where it reads none — chosen by address, never filtered by it, as the two reads above take every branch's
#: entries. Found through the revisions' own index, so a project without one reads nothing here. ``counted`` is false
#: where the default line reads the entry deleted, or reads a machine draft's head. Needs ``ReadScope.params()``.
REVISED_CYPHER = f"""
// requirement-coverage:revised
MATCH (rev:KnowledgeRevision) WHERE rev.entry_fqn STARTS WITH $prefix
WITH DISTINCT rev.entry_fqn AS fqn
MATCH (k:KnowledgeEntry {{fqn: fqn}})
WHERE k.project_id = $pid AND k.content_hash IS NOT NULL
  AND {delivery_visibility_filter("k", draft_stamp=DRAFT_HEAD_HAS_A_REVISION)}
WITH k, {TEXT_BY_ADDRESS} AS text
RETURN k.fqn AS fqn, NOT coalesce(text.tombstone, false) AND {CHOSEN_TEXT_IS_NO_DRAFT} AS counted,
       text.title AS title, text.tags AS tags, text.content AS content
"""

#: `f.path IS NOT NULL` cuts nothing — every writer of a `:File` sets its path beside its extension — and is the word
#: that lets the planner take the `(project_id, path)` index: with none on its second property it read every `:File`
#: of the installation to find one project's (KR-51).
TESTS_CYPHER = """
// requirement-coverage:tests
MATCH (f:File {project_id: $pid})
USING INDEX SEEK f:File(project_id, path)
WHERE f.path IS NOT NULL AND f.extension IN $marked
WITH f.path AS path, f.requirement_refs AS refs
RETURN collect(CASE WHEN refs IS NOT NULL AND refs <> '[]' THEN {path: path, refs: refs} END) AS files,
       count(CASE WHEN refs IS NULL THEN 1 END) AS unread
"""


@dataclass(frozen=True)
class TestRef:
    """A test naming a requirement: its file, its name, the line of the mark."""

    path: str
    test: str
    line: int


@dataclass(frozen=True)
class EntryRef:
    """An entry by its address and title; an item also by its status (`item_status_of`)."""

    fqn: str
    title: str
    status: str = ""


@dataclass(frozen=True)
class RequirementCoverage:
    id: str
    fqn: str
    title: str
    status: str
    tests: tuple[TestRef, ...]
    items: tuple[EntryRef, ...]


@dataclass(frozen=True)
class UnknownReference:
    """A test naming a number no requirement carries."""

    id: str
    path: str
    test: str
    line: int


@dataclass(frozen=True)
class DuplicateNumber:
    id: str
    entries: tuple[EntryRef, ...]


@dataclass(frozen=True)
class CoverageReport:
    requirements: tuple[RequirementCoverage, ...] = ()
    unknown_references: tuple[UnknownReference, ...] = ()
    duplicates: tuple[DuplicateNumber, ...] = ()
    #: Marked `not-implemented` and tested — the status probably lags; not a break.
    tested_but_not_implemented: tuple[str, ...] = ()
    #: Files whose marks could not be read: said, never dropped as "no marks".
    unreadable_files: tuple[str, ...] = ()
    #: Files of a marked kind stored before the inventory read marks: their marks are unknown.
    unread_files: int = 0
    #: Why the report is empty, when it is: "no requirements".
    reason: str = ""
    items_read: int = field(default=0)
    #: Items naming a requirement whose status tag says neither open nor closed (KC-2.23).
    items_without_status: tuple[EntryRef, ...] = ()

    def untested_unknown(self) -> str:
        """Why "untested" cannot be decided, or "" when every file a mark can live in was read."""
        causes = []
        if self.unread_files:
            causes.append(
                f"{_files(self.unread_files)} on the analysed default line "
                f"{'was' if self.unread_files == 1 else 'were'} stored before test marks were read "
                "— a full analysis reads them",
            )
        if self.unreadable_files:
            causes.append(f"{_files(len(self.unreadable_files))} could not be read")
        return "; ".join(causes)

    def untested(self) -> list[str] | None:
        """The requirements with no test whose status asks for one — None when that is not known."""
        if self.untested_unknown():
            return None
        return [r.id for r in self.requirements if not r.tests and r.status not in _NO_TEST_OWED]

    def unnamed(self) -> list[str]:
        return [r.id for r in self.requirements if not r.items and r.status != "withdrawn"]

    def no_open_item(self) -> list[str]:
        """Requirements not built whole that items name, none of them open — nobody will close them.
        An item without a status could still be the one, so a requirement it names is not listed."""
        return [
            r.id for r in self.requirements
            if r.status in _OPEN_ITEM_OWED and r.items and all(i.status in ITEM_CLOSED for i in r.items)
        ]

    def breaks(self) -> dict[str, list[str]]:
        """Each break by kind, as the numbers it concerns, sorted. An undecided "untested" is empty
        here and named by `untested_unknown` — the reader shows the two together."""
        return {
            "unknown_reference": sorted({u.id for u in self.unknown_references}),
            "untested": sorted(self.untested() or ()),
            "unnamed": sorted(self.unnamed()),
            "no_open_item": sorted(self.no_open_item()),
            "duplicate_number": sorted(d.id for d in self.duplicates),
        }


async def coverage_for(repo: Neo4jRepository, project_id: str) -> CoverageReport:
    """The project's requirements, the tests and items naming each, and every break."""
    needles = tag_needles([REQUIREMENT_TAG])
    requirement_rows = await repo.query(REQUIREMENTS_CYPHER, pid=project_id, requirement_tag=needles, uid="")
    item_rows = await _named_items(repo, await repo.query(
        ITEMS_CYPHER, pid=project_id, requirement_tag=needles, rule=REQUIREMENTS_NAMED_RULE, uid="",
    ))
    revised = await _as_the_default_line_reads(repo, project_id)
    if revised:
        requirement_rows, item_rows = _with_the_default_line_s_texts(requirement_rows, item_rows, revised)
    tests = await repo.query(TESTS_CYPHER, pid=project_id, marked=sorted(MARKED_EXTENSIONS))
    files = tests[0] if tests else {}
    return assemble(
        requirement_rows, item_rows, list(files.get("files") or []), unread_files=int(files.get("unread") or 0),
    )


async def _named_items(repo: Neo4jRepository, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The items' rows, each with the numbers it names (`named`): those its writer stored under today's rule, or —
    for an entry unread — the ones its body names, the body read here a batch at a time."""
    named: list[dict[str, Any]] = []
    unread: dict[str, dict[str, Any]] = {}
    for row in rows:
        numbers = stored_numbers(row.get("named"))
        if numbers is None:
            unread[str(row.get("fqn") or "")] = row
        else:
            named.append({**row, "named": numbers})
    async for bodies in read_bodies(repo, [unread_entry(fqn, row.get("chars")) for fqn, row in unread.items()]):
        named.extend(
            {**unread[str(body["fqn"])], "named": requirements_named(str(body.get("content") or ""))} for body in bodies
        )
    return named


async def _as_the_default_line_reads(repo: Neo4jRepository, project_id: str) -> dict[str, dict[str, Any]]:
    """Every entry of the project with revisions, by address, as :data:`REVISED_CYPHER` reads it — none, at the cost
    of one index lookup, for a project without revisions."""
    if not await project_has_revisions(repo, project_id):
        return {}
    scope = await visibility.read_scope(repo, project_id=project_id, line=visibility.NO_LINE)
    rows = await repo.query(REVISED_CYPHER, prefix=f"{project_id}::", pid=project_id, uid="", **scope.params())
    return {str(row["fqn"]): row for row in rows}


def _with_the_default_line_s_texts(
    requirement_rows: list[dict[str, Any]],
    item_rows: list[dict[str, Any]],
    revised: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The two reads of heads with every revised entry's row replaced by the text the default line reads: a
    requirement or an item by that text's tags, naming the numbers of that text's body — or no row, when the line
    reads it deleted. The reads of heads filter by the head's tags and numbers, so a revised entry is placed here
    whatever they made of it."""
    requirements = [row for row in requirement_rows if str(row.get("fqn") or "") not in revised]
    items = [row for row in item_rows if str(row.get("fqn") or "") not in revised]
    for fqn, text in revised.items():
        if not text.get("counted"):
            continue
        row = {"fqn": fqn, "title": text.get("title"), "tags": text.get("tags")}
        if REQUIREMENT_TAG in _parse_tags(text.get("tags")):
            requirements.append(row)
        else:
            items.append({**row, "named": requirements_named(str(text.get("content") or ""))})
    return requirements, items


def assemble(
    requirement_rows: list[dict[str, Any]],
    item_rows: list[dict[str, Any]],
    file_rows: list[dict[str, Any]],
    *,
    unread_files: int = 0,
) -> CoverageReport:
    """The report from the three reads — pure, so a scratch check reads the same rule."""
    by_number: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in requirement_rows:
        number = requirement_id_of(str(row.get("title") or ""))
        if number:
            by_number[number].append(row)

    # An item is an entry whose line names a number (`named`); one naming none is not counted as read.
    named_by: dict[str, list[EntryRef]] = defaultdict(list)
    items_read = 0
    without_status: list[EntryRef] = []
    for row in item_rows:
        named = frozenset(row.get("named") or ())
        if not named:
            continue
        status = item_status_of(_parse_tags(row.get("tags"))) if row.get("tags") is not None else STATUS_UNSTATED
        entry = EntryRef(str(row.get("fqn") or ""), str(row.get("title") or ""), status)
        items_read += 1
        if status != ITEM_OPEN and status not in ITEM_CLOSED:
            without_status.append(entry)
        for number in named:
            named_by[number].append(entry)

    tests_of: dict[str, list[TestRef]] = defaultdict(list)
    unknown: list[UnknownReference] = []
    unreadable: list[str] = []
    for row in sorted(file_rows, key=lambda r: str(r.get("path") or "")):
        path = str(row.get("path") or "")
        refs = _refs(row.get("refs"))
        if refs is None:
            unreadable.append(path)
            continue
        for ref in refs:
            test = TestRef(path, str(ref.get("test") or ""), int(ref.get("line") or 0))
            number = str(ref.get("id") or "")
            if number in by_number:
                tests_of[number].append(test)
            else:
                unknown.append(UnknownReference(number, path, test.test, test.line))

    requirements: list[RequirementCoverage] = []
    duplicates: list[DuplicateNumber] = []
    for number in sorted(by_number, key=_number_order):
        rows = sorted(by_number[number], key=lambda r: str(r.get("fqn") or ""))
        if len(rows) > 1:
            duplicates.append(DuplicateNumber(number, tuple(EntryRef(str(r["fqn"]), str(r["title"])) for r in rows)))
        first = rows[0]
        requirements.append(RequirementCoverage(
            id=number,
            fqn=str(first.get("fqn") or ""),
            title=str(first.get("title") or ""),
            status=status_of(_parse_tags(first.get("tags"))) if first.get("tags") is not None else STATUS_UNSTATED,
            tests=tuple(tests_of.get(number, ())),
            items=tuple(sorted(set(named_by.get(number, ())), key=lambda e: e.title)),
        ))

    return CoverageReport(
        requirements=tuple(requirements),
        unknown_references=tuple(unknown),
        duplicates=tuple(duplicates),
        tested_but_not_implemented=tuple(r.id for r in requirements if r.tests and r.status == "not-implemented"),
        unreadable_files=tuple(unreadable),
        unread_files=unread_files,
        reason="" if requirements else "no requirements",
        items_read=items_read,
        items_without_status=tuple(sorted(without_status, key=lambda e: e.title)),
    )


def _refs(raw: object) -> list[dict[str, Any]] | None:
    """A file's marks, or None when the stored value is not the list the inventory writes —
    `MARKS_UNREADABLE` among them, which is not JSON."""
    if isinstance(raw, list):
        value: object = raw
    else:
        try:
            value = json.loads(str(raw))
        except (TypeError, ValueError):
            return None
    if not isinstance(value, list) or not all(isinstance(ref, dict) for ref in value):
        return None
    return value


def _files(count: int) -> str:
    return f"{count} file" if count == 1 else f"{count} files"


def _number_order(number: str) -> tuple[str, int]:
    prefix, _, digits = number.rpartition("-")
    return prefix, int(digits) if digits.isdigit() else 0
