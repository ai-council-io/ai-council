"""Canonical body hash for conventions, knowledge entries and external tickets.

Identity of an imported or seeded entry used to be its NAME alone (a
convention's FQN is a slug of its name; a default convention is merged on
that same FQN).  Name-only identity cannot tell "the same entry again"
from "the same entry, changed":

* a name collision was always treated as a distinct entry -> a byte-identical
  convention forked into an ``-imported-<hash>`` duplicate on every import;
* a name match was always treated as the same entry -> a default convention
  whose YAML text had changed was skipped forever, so existing projects never
  saw the new wording.

The body hash is the second identity key that closes both gaps: same name +
same hash means the same entry (nothing to write), same name + different hash
means the entry CHANGED (update it).

What the hash covers is deliberately narrow — only the fields that make up
the entry's body.  Excluded:

``fqn`` / ``project_id``
    Identity, not body; they are rewritten by the rekey step on import, so a
    copy of an entry in another project must still hash equal to its source.
``created_at`` / ``updated_at``
    Volatile.  Would make every re-export of unchanged data look changed.
``author_ids``
    Resolved to the TARGET Council's user UUIDs on import, so the same entry
    carries different ids in different Councils.
``is_draft`` / ``draft_owner_id`` / ``deleted_at``
    Lifecycle state, not body.
``enabled``
    An operator's on/off toggle.  Seeding must be able to refresh a default
    convention's TEXT without either resurrecting a rule the operator switched
    off or treating that switch-off as "the user edited the body".  The import
    path compares ``enabled`` separately, where it IS part of the payload.

Both sides of an import compute this hash — graph-service over a Neo4j node,
rag-service over a bundle entry — so the function must live in ``shared`` and
its canonicalisation must never drift.  Changing the canonical form changes
every stored ``content_hash`` and would make every existing entry look edited;
if it ever must change, re-stamp all nodes in the same release.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from typing import Any

__all__ = [
    "convention_content_hash",
    "knowledge_content_hash",
    "ticket_content_hash",
]


def _digest(kind: str, body: dict[str, Any]) -> str:
    """sha256 over a canonical JSON rendering of ``body``.

    ``sort_keys`` makes the digest independent of dict ordering; the ``kind``
    tag namespaces the two entry types so structurally similar bodies of
    different kinds can never collide; the explicit separators and
    ``ensure_ascii=False`` pin the encoding (Cyrillic titles are common, and
    a switch to ``\\uXXXX`` escapes would silently re-hash every entry).
    """
    payload = json.dumps(
        {"kind": kind, **body},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _canonical_list(values: list[str] | None) -> list[str]:
    """Sorted copy — tag/pattern order carries no meaning, so reordering
    them must not read as an edit.
    """
    return sorted(values or [])


def _canonical_conditions(conditions: dict[str, Any] | None) -> dict[str, Any] | None:
    """Absent and empty binding conditions are the same thing.

    Neo4j stores "no conditions" as ``""`` (decoded to ``None`` by the domain
    parser) while a caller may pass ``{}``.  Collapsing both to ``None`` keeps
    a project-scope convention's hash stable across a store/export round-trip.
    """
    return conditions or None


def convention_content_hash(
    *,
    name: str,
    description: str,
    severity: str,
    category: str,
    scope: str,
    binding_conditions: dict[str, Any] | None,
    path_globs: Sequence[str] | None = None,
) -> str:
    """Body hash of a convention.  See module docstring for what is excluded.

    ``path_globs`` enters the digest ONLY when non-empty, and that asymmetry is
    deliberate rather than tidy. A key added unconditionally moves the hash of
    every convention ever stored — including the seeded defaults, whose hash is
    how ``_add_default_slot_fields`` tells "the project still has our text" from
    "somebody edited it". Every default on every install would have read as
    user-modified on the first deploy carrying this field.

    Where it IS present it belongs in the body for the same reason
    ``binding_conditions`` does: the globs decide which files the rule governs, so
    a rule whose globs changed is a different rule to anything that signed against
    it.
    """
    body: dict[str, Any] = {
        "name": name,
        "description": description,
        "severity": severity,
        "category": category,
        "scope": scope,
        "binding_conditions": _canonical_conditions(binding_conditions),
    }
    if path_globs:
        body["path_globs"] = sorted(path_globs)
    return _digest("convention", body)


def knowledge_content_hash(
    *,
    entry_type: str,
    title: str,
    content: str,
    fmt: str,
    tags: list[str] | None,
    affected_patterns: list[str] | None,
) -> str:
    """Body hash of a knowledge entry.  See module docstring for what is excluded."""
    return _digest(
        "knowledge",
        {
            "type": entry_type,
            "title": title,
            "content": content,
            "format": fmt,
            "tags": _canonical_list(tags),
            "affected_patterns": _canonical_list(affected_patterns),
        },
    )


def ticket_content_hash(
    *,
    subject: str,
    description: str,
    status: str,
    journals: list[str] | None,
) -> str:
    """Body hash of an external ticket pulled from a ticketing system (ADR-055).

    The hash is the second identity key next to the ticket's stable external
    id (``{project_id}::ticket/{source_id}/{external_id}`` plays the FQN role):
    same id + same hash means "same ticket, unchanged" and a re-pull skips both
    the graph write and the (expensive) LLM distillation; same id + a different
    hash means the ticket CHANGED and must be re-distilled.

    ``journals`` is the ORDERED digest of the ticket's change history — one
    canonical string per journal entry (a comment's text, a ``field: old ->
    new`` change), in the order the source returns them (chronological).
    Unlike ``tags``/``affected_patterns`` the order is significant and is NOT
    sorted away: a ticket's history is a timeline, it is append-only, so a new
    comment appended at the end legitimately reads as "changed" (new
    information to distill), and reordering would only ever come from a source
    bug rather than a semantic no-op.

    Deliberately EXCLUDED from the hash (volatile / not part of the substantive
    body an analyst distils): ``created_on`` / ``updated_on`` timestamps,
    assignee, priority, done-ratio, and any last-viewed / sync bookkeeping —
    churn in those must not force an LLM re-distillation.  ``status`` IS
    included because a ticket moving e.g. open -> closed changes "what was
    done".
    """
    return _digest(
        "ticket",
        {
            "subject": subject,
            "description": description,
            "status": status,
            # Not _canonical_list: journal order is meaningful (see docstring).
            "journals": list(journals or []),
        },
    )
