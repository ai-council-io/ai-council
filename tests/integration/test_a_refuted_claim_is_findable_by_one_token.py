"""A refuted claim in the review design is findable by ONE token — read from the knowledge base.

## Where this gate runs, and why it is not a unit test any more

The review mechanics design was `docs/review-implementation-design.md`, and this gate read that
file. On 2026-10-28 the document moved into the knowledge base as history, part by part, and the
file was deleted (owner decision `knowledge/decision/ceb708f348f744308b9dfbe42bdbeed7`: a test that
reads a moved file as a contract moves with it and reads the entries instead). The knowledge base
is a running service, not a file in the checkout, so the gate is an integration test: it reads a
live stand's Neo4j over HTTP, read-only, and SKIPS with the reason on a stand that does not carry
the review-design entries — which is every stand except the one holding the ai_council project's
knowledge.

    AI_COUNCIL_STAND_NEO4J        default http://localhost:7474
    AI_COUNCIL_STAND_NEO4J_AUTH   default neo4j:password
    uv run pytest tests/integration/test_a_refuted_claim_is_findable_by_one_token.py -q

## What the subject is, and where its list comes from

The index entry `knowledge/note/566f42d243b0403580ffc5fcd60e3218` names, in its TABLE, the entry
each part of the document moved into. That table is the population: it is read from the index on
every run, never restated here. An address the table names that the base does not hold is a
FAILURE, not a skip — the index then sends its reader nowhere.

## The three properties, as the file gate held them, in knowledge-base terms

1. **Every marker carries the token.** A refutation worded differently is invisible to the search.
2. **Something tells the reader which search finds the markers.** In the file that was
   `grep -n "<token>"`; entries are not grepped, they are found by TITLE, so the index names
   `list_knowledge(name_match="<token>")` — and an entry that carries a marker in a table row
   must carry the token in its title, or that search does not find it.
3. **At least one claim is actually marked** — the floor, counted in table rows.

## What this file does NOT check

**The floor proves that a marker EXISTS, never that the marking is COMPLETE.** It is a floor of
one. Add a second refuted claim tomorrow and leave it unmarked, and this file stays green — the
first marker is still there. "How many claims have been refuted" is knowledge that lives in the
measurements, not in the text, so a green run here must never be read as "the refutations are
marked".

**The prose guard is LEXICAL and tied to RUSSIAN morphology.** It separates a marker from prose by
the participle (`опровергнут…`) against the infinitive (`опровергнуть`), so it only works on text
written in Russian, which is what these entries are. A marker written in ENGLISH — or as a verbal
noun ("опровержение замером") — is invisible here: the gate stays green and says nothing. Whoever
adds a marker in another language widens `_MARKER_SHAPE` in the same change.

**The self-reference guard is POSITIONAL.** The floor counts markers in TABLE ROWS, and blockquote
lines are not judged at all: the moved §14 instruction and every entry's provenance header are
blockquotes and name the token without marking a claim. Mark a claim in PROSE and the floor stops
seeing it, which reads as "nothing to check" rather than "this gate no longer covers that marker".

**The population is the index's table, not every entry in the base.** A refutation marked in an
entry the index does not name is outside this gate, and so is a row the table loses: the list is
read from the table, so a table that drops a row drops it from the check too. The index itself is
read for the instruction only — its rows name the token while describing where it lives, and
counting them would feed the floor its own words.

It also cannot tell whether a marker's CONTENT is right, or whether the measurement behind it was
sound. What it holds is narrower: every marker that DOES exist is reachable by the one search the
index advertises.

## Why a search and not a list

§14 used to carry a list of the places marked in place. That list is a registry somebody must
remember to extend, and the second person to mark a cell is busy with their own cell. So the
document carried a search, and the markers were the index; that only works while every marker uses
the same words, and nothing about a markdown table enforces that — hence this gate. Raised by
`ai-council-f1`, who also caught the line-number address the first version carried: a line number
does not rot into a dead link, it rots into a pointer at a DIFFERENT row, and the reader believes
the row they land on.
"""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

import pytest

NEO4J = os.getenv("AI_COUNCIL_STAND_NEO4J", "http://localhost:7474")
NEO4J_AUTH = os.getenv("AI_COUNCIL_STAND_NEO4J_AUTH", "neo4j:password")

#: The index of the moved document. Its own address is the one fixed point: everything else is
#: read off its table.
INDEX = "knowledge/note/566f42d243b0403580ffc5fcd60e3218"

#: The one token a marker carries and the search looks for.
TOKEN = "ОПРОВЕРГНУТО ЗАМЕРОМ"

#: The search the index must advertise — the knowledge-base form of the file's `grep -n`.
SEARCH = f'list_knowledge(name_match="{TOKEN}")'

#: What a marker LOOKS like regardless of CASE: the refutation PARTICIPLE.
#:
#: Case cannot be the discriminator — that was the first version and it had a hole an independent
#: mutation from `ai-council-f1` walked straight through: lower-case a marker and it stopped
#: matching at all, so the test meant to police wording saw nothing.
#:
#: The lookahead on `ь` is load-bearing and was bought by getting it wrong: the infinitive CONTAINS
#: the participle stem as a prefix (`опровергнут` + `ь`), so a bare `опровергнут\w*` matched the
#: prose sites ("ни подтвердить, ни опровергнуть") and the first run of this gate failed on them.
_MARKER_SHAPE = re.compile(r"опровергнут(?!ь)\w*", re.IGNORECASE)

_ADDRESS = re.compile(r"knowledge/(?:note|decision|changelog|diagram)/[0-9a-f]{32}")


@dataclass(frozen=True)
class Entry:
    fqn: str
    title: str
    content: str


@dataclass(frozen=True)
class Moved:
    index: Entry
    entries: tuple[Entry, ...]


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


def _is_quote(line: str) -> bool:
    """Blockquotes name the token without marking a claim: provenance headers, §14's instruction."""
    return line.lstrip().startswith(">")


def _is_row(line: str) -> bool:
    return line.lstrip().startswith("|")


def population(index: Entry) -> list[str]:
    """The addresses the index's TABLE names, in order, without the index itself."""
    seen: list[str] = []
    for line in index.content.splitlines():
        if not _is_row(line):
            continue
        for address in _ADDRESS.findall(line):
            if address != INDEX and address not in seen:
                seen.append(address)
    return seen


def off_token(entries: tuple[Entry, ...]) -> list[tuple[str, str]]:
    """Lines that mark a claim refuted without the exact token."""
    return [
        (entry.fqn, line.strip()[:120])
        for entry in entries
        for line in entry.content.splitlines()
        if _MARKER_SHAPE.search(line) and not _is_quote(line) and TOKEN not in line
    ]


def marked(entries: tuple[Entry, ...]) -> list[Entry]:
    """Entries carrying the token in a table row — a marked claim, not a mention of the token."""
    return [
        entry
        for entry in entries
        if any(TOKEN in line and _is_row(line) for line in entry.content.splitlines())
    ]


def unfindable(entries: tuple[Entry, ...]) -> list[str]:
    """Marked entries whose TITLE lacks the token, so the title search the index advertises misses them."""
    return [entry.fqn for entry in marked(entries) if TOKEN not in entry.title]


def _read(project_id: str, addresses: list[str]) -> list[Entry]:
    rows = _cypher(
        "MATCH (k:KnowledgeEntry) WHERE k.project_id = $pid AND k.fqn IN $fqns "
        "AND k.deleted_at IS NULL RETURN k.fqn, coalesce(k.title, ''), coalesce(k.content, '')",
        {"pid": project_id, "fqns": [f"{project_id}::{a}" for a in addresses]},
    )
    return [Entry(fqn=str(r[0]), title=str(r[1]), content=str(r[2])) for r in rows]


@pytest.fixture(scope="module")
def moved() -> Moved:
    try:
        found = _cypher(
            "MATCH (k:KnowledgeEntry) WHERE k.fqn ENDS WITH $suffix AND k.deleted_at IS NULL "
            "RETURN k.project_id",
            {"suffix": INDEX},
        )
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        pytest.skip(f"no stand Neo4j at {NEO4J} ({exc}); this gate reads the knowledge base")
    if not found:
        pytest.skip(
            f"this stand does not carry {INDEX}, the index of the moved review design — the gate "
            "runs on the stand that holds the ai_council project's knowledge"
        )
    project_id = str(found[0][0])
    index = _read(project_id, [INDEX])[0]
    addresses = population(index)
    entries = _read(project_id, addresses)
    held = {entry.fqn.split("::", 1)[1] for entry in entries}
    missing = [a for a in addresses if a not in held]
    assert not missing, (
        f"the index's table names entries the knowledge base does not hold (live): {missing} — "
        "a reader following the index lands nowhere"
    )
    return Moved(index=index, entries=tuple(entries))


def test_the_index_names_a_population(moved: Moved) -> None:
    """The positive control: without it, every check below passes over an empty list."""
    assert len(moved.entries) >= 2, (
        f"the index's table yields {len(moved.entries)} entries — the population is read wrong, "
        "or the table lost its rows"
    )


def test_every_marker_carries_the_token_the_search_looks_for(moved: Moved) -> None:
    """The property. A marker worded differently is invisible to the search, and its row then
    reads as an unrefuted claim."""
    wrong = off_token(moved.entries)

    assert not wrong, (
        f"these lines mark a claim as refuted without the exact token {TOKEN!r}, so the search "
        f"finds fewer marks than exist: {wrong}"
    )


def test_the_index_tells_the_reader_which_search_finds_the_markers(moved: Moved) -> None:
    """The markers are an index only while something names the search — remove the instruction and
    the convention becomes folklore."""
    assert SEARCH in moved.index.content, (
        f"the index no longer prints {SEARCH}; without it a reader has no way to learn the token "
        "exists, and the moved §14 still names a `grep` over a file that is gone"
    )


def test_a_marked_entry_is_found_by_the_search(moved: Moved) -> None:
    """Entries are searched by title, so a marker in the body alone is a marker nobody finds."""
    hidden = unfindable(moved.entries)

    assert not hidden, (
        f"these entries mark a claim {TOKEN!r} in a table row but not in their title, so "
        f"{SEARCH} does not return them: {hidden}"
    )


def test_at_least_one_claim_is_actually_marked(moved: Moved) -> None:
    """The floor, and it is not decoration: with no marker at all the checks above pass over an
    empty list and keep passing if every marker were deleted.

    It counts markers in TABLE ROWS of the population only, and that distinction was bought by a
    mutation. The first file version counted the token anywhere; deleting the one real marker left
    it GREEN, because §14's own instruction names the token twice — the floor was fed by the very
    text it was written to index.

    The general form, named by `ai-council-f1`: **a mutation must DELETE the subject, not only
    corrupt it.** Corruption leaves a trace the check can latch onto; only deletion answers "is this
    check about my subject at all?".
    """
    assert marked(moved.entries), (
        "no table row in the moved entries carries the token — either every marked claim was "
        "unmarked, or the population is read wrong. The moved §14 instruction does not count: it "
        "names the token, it does not mark a claim"
    )
