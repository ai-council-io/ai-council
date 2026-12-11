"""An audit item's number is its identity, so two items may never share one — read from the knowledge base.

## Where this gate runs, and why it is not a unit test any more

The tracker was `docs/audit-agentmemory-adoption.md`, and this gate read that file. On 2026-11-17 the
document moved into the knowledge base, as articles of consecutive items and sections, and the file was
deleted (owner decision `knowledge/decision/ceb708f348f744308b9dfbe42bdbeed7`: a test that reads a
moved file as a contract moves with it and reads the entries instead). The knowledge base is a running
service, not a file in the checkout, so the gate is an integration test: it reads a live stand's Neo4j
over HTTP, read-only, and SKIPS with the reason on a stand that does not carry the tracker's index —
which is every stand except the one holding the ai_council project's knowledge.

    AI_COUNCIL_STAND_NEO4J        default http://localhost:7474
    AI_COUNCIL_STAND_NEO4J_AUTH   default neo4j:password
    uv run pytest tests/integration/test_audit_tracker_ids.py -q

The index `knowledge/note/9f3163cd866146dea6ae07602d9d3354` names, in its TABLE, the entry each piece
of the tracker moved into, in the file's order. That table is the population: it is read on every run,
never restated here, and the pieces are joined by a blank line into the text the checks below read, so
the parsing is the file gate's own. Line numbers in a failure are lines of that joined text. A piece the
table names that the base does not hold is a FAILURE, and so is a tracker entry the base holds that the
table does not name — otherwise a new item would be invisible to the gate that exists to number it.

## The original reasoning, unchanged

The tracker is written by several sessions at once, and
every one of them numbered its new block by continuing from the end of the file.
That is a hand-maintained registry with no owner: two sessions read the same last
number within the same hour and both took the next one. The document records the
first occurrence itself (AF-142…AF-147 split across three blocks) and answered it
with a rule in prose — "take a whole free ten and say which one at the top of the
block". The blocks written after that rule continued from the end anyway, and on
2026-08-19 AF-145…AF-148 ended up naming two different sets of four items.

The cost is not the ambiguity in the checklist. It is that a number leaks OUT:
`knowledge/note/1149a495468347efa78da9a106d06e8a`, ADR-056 and a comment in
`services/graph-service/src/graph_service/domain/ticket_links.py` all point at
AF-145 meaning the tracker source of `MENTIONS`, and the moment a second item
answers to that number those three references silently describe the wrong work.
Two references inside the document had already drifted that way and were pointing
at items that no longer existed under those numbers.

So the rule stops being prose. Both directions are checked, and both are derived
rather than listed: the identifiers come from the item lines themselves, and the
references come from whatever the repository actually writes down — a list of
"files allowed to mention an AF number" would be the same kind of registry that
caused the defect.

## Reservations, and why the rule needed them to be readable (AF-220)

The rule the paragraphs above install is "take a whole free ten and declare it at
the top of the block". Performing it was IMPOSSIBLE without turning this gate red:
a declared-but-unspent number is, to the reference check, a citation of an item
that does not exist. On 2026-08-20 three sessions declared three tens within an
hour and all three broke the gate that exists to protect their numbering. A rule
whose only mechanised consequence is a failing test is a rule that gets deleted.

So a reservation is now a first-class line rather than prose inside somebody's
claim, and it lives in ONE section — because "which tens are taken" is the
question the rule says must be counted rather than remembered, and a fact
scattered across three blocks is remembered, not counted. While the line stands,
its numbers exist for the reference check and no other block may claim them; when
the block closes and its findings have become items, the line goes.

The span cap is the rule's own word "ten" made checkable: a single line reserving
the whole number space would resolve every mistyped citation in the repository
and leave this gate green. (Written without an example number on purpose — this
gate scans its own source, so an illustrative identifier here would BE a dangling
reference. It was, once, for about a minute.)

The tracker is a finite work document. A stand that does not carry its index has nothing for this gate
to read and the gate skips with the reason, rather than failing a repository checkout that has no stand.
"""


from __future__ import annotations

import base64
import functools
import json
import os
import pathlib
import re
import subprocess
import typing
import urllib.error
import urllib.request
from typing import Any

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
NEO4J = os.getenv("AI_COUNCIL_STAND_NEO4J", "http://localhost:7474")
NEO4J_AUTH = os.getenv("AI_COUNCIL_STAND_NEO4J_AUTH", "neo4j:password")

#: The index of the moved tracker. Its table is the population.
INDEX = "knowledge/note/9f3163cd866146dea6ae07602d9d3354"
_ADDRESS = re.compile(r"knowledge/(?:note|decision|changelog|diagram)/[0-9a-f]{32}")

#: A tracker entry's title: every article of the audit starts with this prefix.
_ITEM_TITLE = "^Аудит agentmemory: .*"

#: Below this the index named almost nothing, which means a broken read, not a small tracker.
_MIN_PIECES = 30
_MIN_ITEMS = 250

#: A checklist line: `- [x] **AF-33 / AF-34 / AF-35** …` — one item may close several
#: numbers, so every identifier inside the leading bold run counts as defined.
_ITEM = re.compile(r"^[ \t]*[-*] \[[ xX~]\] \*\*(?P<ids>[^*]+)\*\*", re.MULTILINE)
_ID = re.compile(r"\bAF-[A-Z]*\d+\b")

#: A reservation line in the registry section: `- **AF-220…AF-229** — block, session, date`.
#: A bold RANGE, which no item line can be: an item's bold run is one identifier or a
#: slash-separated list, and the ranges that appear in headings and prose are not bold. So the
#: two forms cannot be confused, and a reservation stays visible to a human reader rather than
#: hiding in an HTML comment.
_RESERVATION = re.compile(
    r"^[ \t]*[-*] \*\*AF-(?P<lo>\d+)\s*(?:…|\.\.\.)\s*AF-(?P<hi>\d+)\*\*",
    re.MULTILINE,
)

#: The heading of the section that holds them. Used only to tell "no block is in flight" from
#: "the parser stopped working" — see `test_the_reserved_tens_do_not_overlap`.
_REGISTRY_HEADING = "### Занятые десятки"

#: The rule says a ten. Without a cap one line could reserve the whole number space and make
#: every mistyped citation in the repository resolve against it.
_MAX_RESERVATION_SPAN = 10

_SKIP_DIRS = {
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "build",
    "dist",
    "node_modules",
}
_TEXT_SUFFIXES = {
    ".json",
    ".md",
    ".proto",
    ".py",
    ".sh",
    ".sql",
    ".ts",
    ".tsx",
    ".yaml",
    ".yml",
}


def _cypher(statement: str, parameters: dict[str, Any]) -> list[list[Any]]:
    request = urllib.request.Request(
        f"{NEO4J}/db/neo4j/tx/commit",
        data=json.dumps({"statements": [{"statement": statement, "parameters": parameters}]}).encode(),
        headers={"Content-Type": "application/json"},
    )
    token = base64.b64encode(NEO4J_AUTH.encode()).decode()
    request.add_header("Authorization", f"Basic {token}")
    with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310 — the stand's own Neo4j
        body = json.loads(response.read())
    if body.get("errors"):
        raise RuntimeError(f"neo4j refused the read: {body['errors']}")
    return [row["row"] for row in body["results"][0]["data"]]


class _Tracker(typing.NamedTuple):
    project_id: str
    addresses: list[str]
    text: str


def _population(index_content: str) -> list[str]:
    """The addresses the index's TABLE names, in order, without the index itself."""
    seen: list[str] = []
    for line in index_content.splitlines():
        if not line.lstrip().startswith("|"):
            continue
        for address in _ADDRESS.findall(line):
            if address != INDEX and address not in seen:
                seen.append(address)
    return seen


@functools.lru_cache(maxsize=1)
def _tracker() -> _Tracker:
    try:
        found = _cypher(
            "MATCH (k:KnowledgeEntry) WHERE k.fqn ENDS WITH $suffix AND k.deleted_at IS NULL "
            "RETURN k.project_id, coalesce(k.content, '')",
            {"suffix": INDEX},
        )
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        pytest.skip(f"no stand Neo4j at {NEO4J} ({exc}); this gate reads the knowledge base")
    if not found:
        pytest.skip(
            f"this stand does not carry {INDEX}, the index of the moved audit tracker — the gate runs "
            "on the stand that holds the ai_council project's knowledge"
        )
    project_id, index_content = str(found[0][0]), str(found[0][1])
    addresses = _population(index_content)
    rows = _cypher(
        "MATCH (k:KnowledgeEntry) WHERE k.project_id = $pid AND k.fqn IN $fqns AND k.deleted_at IS NULL "
        "RETURN k.fqn, coalesce(k.content, '')",
        {"pid": project_id, "fqns": [f"{project_id}::{a}" for a in addresses]},
    )
    by_address = {str(r[0]).split("::", 1)[1]: str(r[1]) for r in rows}
    missing = [a for a in addresses if a not in by_address]
    assert not missing, (
        f"the index's table names entries the knowledge base does not hold (live): {missing[:10]} — "
        "a reader following the index lands nowhere"
    )
    text = "\n\n".join(by_address[a].rstrip() for a in addresses)
    return _Tracker(project_id, addresses, text)


def _tracker_text() -> str:
    return _tracker().text


def _definitions(text: str) -> dict[str, list[int]]:
    """Identifier -> the 1-based lines that DEFINE it (a checklist item)."""
    found: dict[str, list[int]] = {}
    for match in _ITEM.finditer(text):
        line = text.count("\n", 0, match.start()) + 1
        for identifier in _ID.findall(match.group("ids")):
            found.setdefault(identifier, []).append(line)
    return found


class _Reservation(typing.NamedTuple):
    """One declared ten: the numbers it covers and the line that declares them."""

    lo: int
    hi: int
    line: int

    @property
    def identifiers(self) -> set[str]:
        return {f"AF-{n}" for n in range(self.lo, self.hi + 1)}

    def __str__(self) -> str:
        return f"AF-{self.lo}…AF-{self.hi} (line {self.line})"


def _reservations(text: str) -> list[_Reservation]:
    """Every declared-but-unspent range, in the order the registry lists them."""
    return [
        _Reservation(
            lo=int(match.group("lo")),
            hi=int(match.group("hi")),
            line=text.count("\n", 0, match.start()) + 1,
        )
        for match in _RESERVATION.finditer(text)
    ]


def _reserved(text: str) -> set[str]:
    """Identifiers that exist because a block has claimed them, not because it spent them."""
    return {identifier for r in _reservations(text) for identifier in r.identifiers}


def _ignored_paths() -> set[pathlib.Path]:
    """Everything git is told to ignore, resolved once.

    The reference side of this gate is deliberately DERIVED — a list of files allowed to cite a
    tracker id would be the same unmaintained registry that produced the duplicate numbering in
    the first place. But "every text file under the root" reaches beyond the repository: it also
    reaches runtime output that happens to be sitting in the tree.

    Measured 2026-08-23. A knowledge-base export written to `backups/knowledge/` broke this gate
    with two identifiers no checklist item defines — one retired, one the deliberately impossible
    sentinel this gate's own mutation check uses, which reached the dump because the check was
    described inside a knowledge entry. A dump of the base cites every identifier anyone ever
    wrote into any entry, retired numbers and invented examples alike. It is DATA, and none of it
    is a reference the repository makes.

    Do not spell either identifier here. This gate reads its own source, so an example written
    out in this docstring becomes a dangling reference and fails the very check it explains —
    which is how the first draft of this comment was caught, by the gate, within a minute.

    Asking git rather than naming the directory keeps the derivation: anything the project has
    already declared as not-source is excluded, and the next kind of dump needs no edit here.
    A tree without git falls back to scanning everything, which is the previous behaviour.
    """
    try:
        out = subprocess.run(  # noqa: S603
            ["git", "-C", str(REPO_ROOT), "ls-files",  # noqa: S607
             "--others", "--ignored", "--exclude-standard", "-z"],
            capture_output=True, text=True, check=True, timeout=60,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    return {REPO_ROOT / name for name in out.split("\0") if name}


def _files_that_may_cite() -> list[pathlib.Path]:
    ignored = _ignored_paths()
    return [
        path
        for path in REPO_ROOT.rglob("*")
        if path.suffix in _TEXT_SUFFIXES
        and path.is_file()
        and not _SKIP_DIRS.intersection(path.parts)
        and path not in ignored
    ]


def test_no_identifier_names_two_items() -> None:
    text = _tracker_text()
    definitions = _definitions(text)
    assert definitions, "no checklist items found — the item format changed"

    collisions = {
        identifier: lines for identifier, lines in definitions.items() if len(lines) > 1
    }
    assert not collisions, (
        "the same identifier defines several items: "
        + "; ".join(
            f"{identifier} on lines {lines}" for identifier, lines in sorted(collisions.items())
        )
        + ". Take a whole free ten for the new block and declare it at the top, "
        "per the rule in the checklist preamble."
    )


def test_every_reference_in_the_repository_resolves() -> None:
    """A number cited anywhere must name an item that exists.

    Catches the other half of a renumbering: the item moves and a citation in a
    docstring, an ADR or the schema keeps pointing at a number nobody defines.
    """
    text = _tracker_text()
    # A reserved number is not a dangling reference: the block that declared the ten is
    # writing the item that will spend it, and the claim naming the range is written before
    # the items are (AF-220). Spending is what removes the reservation, not what permits it.
    known = set(_definitions(text)) | _reserved(text)

    dangling: dict[str, list[str]] = {}
    for path in _files_that_may_cite():
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for identifier in sorted(set(_ID.findall(content)) - known):
            dangling.setdefault(identifier, []).append(str(path.relative_to(REPO_ROOT)))

    assert not dangling, "references to items that do not exist: " + "; ".join(
        f"{identifier} in {', '.join(sorted(files))}" for identifier, files in sorted(dangling.items())
    )


def test_the_reserved_tens_do_not_overlap() -> None:
    """Occupancy is counted, not remembered — which is the whole point of the rule.

    Three sessions on 2026-08-20 each declared a ten inside an hour. Nothing but reading the
    document stopped two of them from declaring the same one, and reading the document is
    exactly what failed when AF-142…AF-147 went to three different blocks.
    """
    text = _tracker_text()
    reservations = _reservations(text)

    if _REGISTRY_HEADING in text:
        assert reservations, (
            f"the section {_REGISTRY_HEADING!r} exists but no reservation line parsed — "
            f"either every block has closed and the section should go, or the line format "
            f"drifted from `- **AF-220…AF-229** — block, session, date`"
        )

    malformed = [r for r in reservations if r.hi < r.lo]
    assert not malformed, "a reservation counts downwards: " + "; ".join(map(str, malformed))

    oversized = [r for r in reservations if r.hi - r.lo + 1 > _MAX_RESERVATION_SPAN]
    assert not oversized, (
        f"a reservation may span at most {_MAX_RESERVATION_SPAN} numbers — the rule says a "
        f"ten, and a wider one makes mistyped citations resolve: " + "; ".join(map(str, oversized))
    )

    overlaps = [
        f"{first} overlaps {second}"
        for index, first in enumerate(reservations)
        for second in reservations[index + 1 :]
        if first.identifiers & second.identifiers
    ]
    assert not overlaps, (
        "two blocks have claimed the same numbers: " + "; ".join(overlaps)
        + ". Take a free ten instead — this is the collision the rule exists to prevent, "
        "caught before either block spends a number."
    )


def test_the_index_names_the_whole_tracker() -> None:
    """The positive control: without it every check above and below passes over an empty text."""
    tracker = _tracker()
    assert len(tracker.addresses) >= _MIN_PIECES, (
        f"the index names {len(tracker.addresses)} entries, below the floor of {_MIN_PIECES} — a broken "
        "read or a tracker that lost its pieces, not a clean one"
    )
    assert len(_definitions(tracker.text)) >= _MIN_ITEMS, (
        f"only {len(_definitions(tracker.text))} item identifiers were read from the joined text, "
        f"below the floor of {_MIN_ITEMS} — the item format changed or the join stopped working"
    )


def test_every_item_entry_in_the_base_is_in_the_index() -> None:
    """The population is derived from the base, not only from the table.

    A tracker entry stored without a row in the index would hold items no check reads: their numbers could
    be taken twice and cited nowhere. The titles are the derivation — every article is named with the
    prefix above — so a new entry that the table does not name fails here with its title.
    """
    tracker = _tracker()
    rows = _cypher(
        "MATCH (k:KnowledgeEntry) WHERE k.project_id = $pid AND k.deleted_at IS NULL "
        "AND k.title =~ $pattern RETURN k.fqn, k.title",
        {"pid": tracker.project_id, "pattern": _ITEM_TITLE},
    )
    unlisted = [
        f"{str(fqn).split('::', 1)[1]} {str(title)[:80]}"
        for fqn, title in rows
        if str(fqn).split("::", 1)[1] not in set(tracker.addresses)
    ]
    assert not unlisted, (
        "tracker entries the index's table does not name, so no gate reads them: " + "; ".join(unlisted[:10])
    )
