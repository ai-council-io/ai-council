"""Backfill the ``content_hash`` stamp onto conventions and knowledge written
before the stamp existed.

Every import and seed decision now asks two questions — "is this slot taken?"
(the FQN) and "taken by the SAME entry, or by the same entry CHANGED?" (the body
hash).  A node with no ``content_hash`` can only answer the first, so it degrades
to the old name-only behaviour: identical entries fork duplicates, and a
re-worded default is skipped forever.  This pass gives the existing graph the
second key.

It is idempotent by construction — it only ever selects nodes ``WHERE
content_hash IS NULL``, so the second run finds nothing. It stamps heads only: a
revision (ADR-233) is written with its hash and never rewritten, because later
texts name that hash in ``based_on``.

``seeded_content_hash`` (what the seed last wrote here) is a harder case: for a
legacy node the value is simply gone, and "the operator reworded it" is
indistinguishable from "the YAML moved on since it was seeded".  We resolve it
the only safe way: stamp it ONLY when the node's body still hashes to the
CURRENT YAML text, which proves nobody has touched it.  Anything else is left
unstamped and the seed pass will treat it as user-edited and never overwrite it.
At the moment this ships the YAML *is* what was seeded, so virtually every
un-edited node gets stamped and future wording changes flow to it normally.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from ai_council_shared.content_hash import (
    convention_content_hash,
    knowledge_content_hash,
)
from ai_council_shared.default_conventions import load_default_conventions

from graph_service.domain.conventions import (
    _parse_binding_conditions,
    default_convention_body_hash,
)
from graph_service.domain.knowledge.rows import _parse_tags

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)

# Bounded page size: the pass runs at startup over the whole graph, and a
# project with thousands of knowledge entries should not build one giant write.
_BATCH = 500

_SELECT_CONVENTIONS_CYPHER = """
MATCH (c:Convention)
WHERE c.content_hash IS NULL
RETURN c.fqn AS fqn, c.name AS name, c.description AS description,
       c.severity AS severity, c.category AS category, c.scope AS scope,
       c.binding_conditions AS binding_conditions,
       c.seeded_default AS seeded_default,
       c.seeded_content_hash AS seeded_content_hash
LIMIT $limit
"""

_SELECT_KNOWLEDGE_CYPHER = """
MATCH (k:KnowledgeEntry)
WHERE k.content_hash IS NULL
RETURN k.fqn AS fqn, k.type AS type, k.title AS title,
       k.content AS content, k.format AS format,
       k.tags AS tags, k.affected_patterns AS affected_patterns
LIMIT $limit
"""

# ``seeded_content_hash`` is written only where we could prove the node is an
# un-edited seed (the row carries an empty string otherwise) — hence the
# FOREACH rather than an unconditional SET.
_WRITE_HASHES_CYPHER = """
UNWIND $rows AS row
MATCH (n:{label} {{fqn: row.fqn}})
SET n.content_hash = row.content_hash
FOREACH (_ IN CASE WHEN row.seeded_content_hash <> '' THEN [1] ELSE [] END |
  SET n.seeded_content_hash = row.seeded_content_hash)
"""


def _default_hashes_by_name() -> dict[str, str]:
    """Body hash of every convention in the CURRENT default set, keyed by name.

    Keyed by NAME rather than FQN because this pass sweeps every project at once
    and the selected rows are not project-scoped.  The hash itself comes from the
    shared helper, so this can never drift from what the seed stamps or from what
    the read path compares against.
    """
    return {
        dc.name: default_convention_body_hash(dc)
        for dc in load_default_conventions()
    }


def _convention_row(row: dict[str, Any], default_hashes: dict[str, str]) -> dict[str, str]:
    content_hash = convention_content_hash(
        name=row.get("name") or "",
        description=row.get("description") or "",
        severity=row.get("severity") or "should",
        category=row.get("category") or "architecture",
        scope=row.get("scope") or "entity",
        binding_conditions=_parse_binding_conditions(row.get("binding_conditions")),
    )
    seeded_content_hash = ""
    # Only a node that still matches the shipped text can be proven un-edited.
    # A drifted one is ambiguous (edited? or seeded from an older YAML?), and
    # the safe reading of an ambiguous node is "not ours to overwrite".
    if (
        row.get("seeded_default")
        and not row.get("seeded_content_hash")
        and default_hashes.get(row.get("name") or "") == content_hash
    ):
        seeded_content_hash = content_hash
    return {
        "fqn": row.get("fqn") or "",
        "content_hash": content_hash,
        "seeded_content_hash": seeded_content_hash,
    }


def _knowledge_row(row: dict[str, Any]) -> dict[str, str]:
    return {
        "fqn": row.get("fqn") or "",
        "content_hash": knowledge_content_hash(
            entry_type=row.get("type") or "",
            title=row.get("title") or "",
            content=row.get("content") or "",
            fmt=row.get("format") or "markdown",
            tags=_parse_tags(row.get("tags")),
            affected_patterns=_parse_tags(row.get("affected_patterns")),
        ),
        "seeded_content_hash": "",
    }


async def backfill_content_hashes(repo: Neo4jRepository) -> dict[str, int]:
    """Stamp ``content_hash`` on every Convention / KnowledgeEntry lacking one.

    Returns ``{"conventions", "knowledge", "seeded_proven"}`` — the last being
    the number of legacy default conventions the pass could prove un-edited, and
    which are therefore eligible for future text refreshes.
    """
    default_hashes = _default_hashes_by_name()
    conventions = 0
    seeded_proven = 0
    while True:
        rows = await repo.query(_SELECT_CONVENTIONS_CYPHER, limit=_BATCH)
        if not rows:
            break
        payload = [_convention_row(r, default_hashes) for r in rows]
        seeded_proven += sum(1 for p in payload if p["seeded_content_hash"])
        await repo.query(
            _WRITE_HASHES_CYPHER.format(label="Convention"), rows=payload,
        )
        conventions += len(payload)

    knowledge = 0
    while True:
        rows = await repo.query(_SELECT_KNOWLEDGE_CYPHER, limit=_BATCH)
        if not rows:
            break
        payload = [_knowledge_row(r) for r in rows]
        await repo.query(
            _WRITE_HASHES_CYPHER.format(label="KnowledgeEntry"), rows=payload,
        )
        knowledge += len(payload)

    if conventions or knowledge:
        logger.info(
            "content_hash backfill: conventions=%d knowledge=%d "
            "seeded_defaults_proven_unedited=%d",
            conventions, knowledge, seeded_proven,
        )
    return {
        "conventions": conventions,
        "knowledge": knowledge,
        "seeded_proven": seeded_proven,
    }


__all__ = ["backfill_content_hashes"]
