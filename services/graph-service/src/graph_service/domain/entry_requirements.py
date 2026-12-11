"""The requirement numbers a knowledge entry's body names, stored with the entry — `requirements_named`, and the
identity of the rule that read them, `requirements_named_rule` (KR-51).

WHAT IT DOES NOT DO: check that the numbers stored are the body's. Every writer of a body in graph-service stores
them beside it from `requirement_props` (held by `test_every_body_write_states_its_length.py`); a body changed by
anything else — Cypher run outside graph-service, a bare driver — keeps the numbers of the body before, under today's
rule, and the coverage report answers with them. A list stored under another rule, or none at all, is UNREAD: the
report reads such an entry's body itself (`read_bodies`), and the start's pass (`complete_requirements_named`) reads it
once and stores its numbers — never over a body its writer changed while the pass read it, and never an entry without
a `content_hash`, which the start gives every entry before (`hash_backfill`). Numbers are stored on heads only: a
revision (ADR-233) stores none, and the coverage report reads a revised entry's numbers off the text the default line
reads (`requirement_coverage.REVISED_CYPHER`).

One reader of bodies serves both: batches bounded by the characters their writers stored (`content_chars`), so no
statement carries more than `BODY_BATCH_CHARS` of text unless one body alone is longer.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from ai_council_shared.requirements import REQUIREMENTS_NAMED_RULE, requirements_named

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)

#: Characters of bodies one statement reads at most: what one batch holds in graph-service's memory and in Neo4j's
#: answer. A body longer than this is read alone.
BODY_BATCH_CHARS: Final = 2_000_000

READ_BODIES_CYPHER = """
// entry-requirements:bodies
UNWIND $fqns AS fqn
MATCH (k:KnowledgeEntry {fqn: fqn})
RETURN k.fqn AS fqn, k.content AS content, k.content_hash AS content_hash
"""

#: Every entry whose numbers no writer stored under today's rule, with the length of its body. Through the label: an
#: absent property is in no index. Collected into one record — the answer is one row per entry of the installation on
#: the first start, and the driver pays for every record (`knowledge/note/c86fb0ca62ef43039efd65f9e0aa9fe2`).
UNREAD_CYPHER = """
// entry-requirements:unread
MATCH (k:KnowledgeEntry)
WHERE k.requirements_named_rule IS NULL OR k.requirements_named_rule <> $rule
RETURN collect({fqn: k.fqn, chars: k.content_chars}) AS unread
"""

#: The numbers read off a body, stored only where the body is still the one read: a writer that changed it meanwhile
#: stored its own numbers beside it.
WRITE_CYPHER = """
// entry-requirements:write
UNWIND $rows AS row
MATCH (k:KnowledgeEntry {fqn: row.fqn})
WHERE k.content_hash = row.content_hash
SET k.requirements_named = row.named, k.requirements_named_rule = $rule
RETURN count(k) AS written
"""


def requirement_props(content: str) -> dict[str, str]:
    """What a writer stores beside the body it writes: the numbers the body names, sorted, as JSON — `'[]'` for a body
    naming none, which is read, not unread — and the rule that read them."""
    return {
        "requirements_named": json.dumps(sorted(requirements_named(content))),
        "requirements_named_rule": REQUIREMENTS_NAMED_RULE,
    }


def stored_numbers(stored: object) -> frozenset[str] | None:
    """The numbers a writer stored, or None when there is no list to decode — the entry is then unread."""
    if not isinstance(stored, str):
        return None
    try:
        value = json.loads(stored)
    except ValueError:
        return None
    if not isinstance(value, list):
        return None
    return frozenset(str(number) for number in value)


@dataclass(frozen=True)
class Unread:
    """An entry whose numbers are read off its body, and the length its writer stored — None when none did."""

    fqn: str
    chars: int | None


def unread_entry(fqn: object, chars: object) -> Unread:
    return Unread(str(fqn or ""), chars if isinstance(chars, int) else None)


def body_batches(entries: Sequence[Unread], limit: int = BODY_BATCH_CHARS) -> list[list[str]]:
    """The entries' addresses in groups, in the order given, whose stored lengths add up to at most ``limit``; an entry
    longer than ``limit``, or with no stored length, is a group of its own."""
    groups: list[list[str]] = []
    current: list[str] = []
    held = 0
    for entry in entries:
        if entry.chars is None or entry.chars > limit:
            groups.append([entry.fqn])
            continue
        if current and held + entry.chars > limit:
            groups.append(current)
            current, held = [], 0
        current.append(entry.fqn)
        held += entry.chars
    if current:
        groups.append(current)
    return groups


async def read_bodies(
    repo: Neo4jRepository, entries: Sequence[Unread], *, limit: int = BODY_BATCH_CHARS,
) -> AsyncIterator[list[dict[str, Any]]]:
    """The bodies of ``entries`` — fqn, content and content_hash — a batch at a time (`body_batches`); an entry gone
    since it was listed is not among them."""
    for fqns in body_batches(entries, limit):
        yield await repo.query(READ_BODIES_CYPHER, fqns=fqns)


@dataclass(frozen=True)
class Completion:
    """What the start's pass did: bodies it read, numbers it stored, and entries it left because their writer changed
    the body while it was read — those carry their writer's numbers."""

    read: int
    written: int
    changed: int


async def complete_requirements_named(repo: Neo4jRepository, *, limit: int = BODY_BATCH_CHARS) -> Completion:
    """Give every entry whose numbers were stored by no writer, or under another rule, the numbers its body names."""
    started = time.monotonic()
    rows = await repo.query(UNREAD_CYPHER, rule=REQUIREMENTS_NAMED_RULE)
    unread = [unread_entry(e.get("fqn"), e.get("chars")) for e in (rows[0]["unread"] if rows else [])]
    read = written = 0
    async for bodies in read_bodies(repo, unread, limit=limit):
        stamped = [
            {
                "fqn": body["fqn"], "content_hash": body["content_hash"],
                "named": requirement_props(str(body.get("content") or ""))["requirements_named"],
            }
            for body in bodies
        ]
        read += len(stamped)
        if stamped:
            answer = await repo.query(WRITE_CYPHER, rows=stamped, rule=REQUIREMENTS_NAMED_RULE)
            written += int(answer[0]["written"]) if answer else 0
    outcome = Completion(read=read, written=written, changed=read - written)
    # Said at zero too: a start that found none and a start that never ran this read alike otherwise.
    logger.info(
        "Read the bodies of %d knowledge entries for the requirement numbers they name in %.1f s: %d stored, "
        "%d changed by their writer while read (KR-51)",
        outcome.read, time.monotonic() - started, outcome.written, outcome.changed,
    )
    return outcome
