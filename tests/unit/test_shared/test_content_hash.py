"""Canonical body hash for conventions and knowledge entries.

The hash is the SECOND identity key (next to the name/FQN) in every
import and seed decision, so its contract is load-bearing:

* Same body -> same hash, regardless of field ordering, tag ordering, or
  which Council computed it (graph-service hashes a Neo4j node; rag-service
  hashes a bundle entry — they must agree).
* Any change to a body field -> different hash, or a changed entry would
  be mistaken for a duplicate and never updated.
* Volatile / per-Council fields (timestamps, author ids, draft and enabled
  state) must NOT feed the hash — otherwise an entry's own prior copy
  always looks "changed" and gets rewritten (and re-indexed) on every
  re-import.
"""

from __future__ import annotations

import pytest
from ai_council_shared.content_hash import (
    convention_content_hash,
    knowledge_content_hash,
    ticket_content_hash,
)

# ---------------------------------------------------------------------------
# Fixtures — a canonical body of each kind
# ---------------------------------------------------------------------------

CONVENTION_BODY = {
    "name": "Gateway must stay a thin proxy",
    "description": "No business logic in api-gateway.",
    "severity": "must",
    "category": "architecture",
    "scope": "project",
    "binding_conditions": {
        "operator": "AND",
        "conditions": [{"type": "fqn_match", "pattern": ".*api_gateway.*"}],
    },
}

KNOWLEDGE_BODY = {
    "entry_type": "decision",
    "title": "ADR-044 cross-project copy",
    "content": "# Decision\n\nReuse the import pipeline.",
    "fmt": "markdown",
    "tags": ["adr-044", "import", "copy"],
    "affected_patterns": ["import_convention", "copy_selection"],
}


class TestDeterminism:
    def test_convention_hash_is_stable_across_calls(self) -> None:
        assert convention_content_hash(**CONVENTION_BODY) == convention_content_hash(
            **CONVENTION_BODY,
        )

    def test_knowledge_hash_is_stable_across_calls(self) -> None:
        assert knowledge_content_hash(**KNOWLEDGE_BODY) == knowledge_content_hash(
            **KNOWLEDGE_BODY,
        )

    def test_hashes_are_hex_sha256(self) -> None:
        digest = convention_content_hash(**CONVENTION_BODY)
        assert len(digest) == 64
        assert all(c in "0123456789abcdef" for c in digest)

    def test_convention_and_knowledge_namespaces_do_not_collide(self) -> None:
        # Distinct kinds must never produce the same digest even if a caller
        # feeds them structurally similar payloads.
        conv = convention_content_hash(
            name="x", description="y", severity="must",
            category="architecture", scope="project", binding_conditions=None,
        )
        kn = knowledge_content_hash(
            entry_type="note", title="x", content="y",
            fmt="markdown", tags=[], affected_patterns=[],
        )
        assert conv != kn


class TestOrderInsensitivity:
    def test_tag_order_does_not_change_the_hash(self) -> None:
        shuffled = {**KNOWLEDGE_BODY, "tags": ["copy", "adr-044", "import"]}
        assert knowledge_content_hash(**shuffled) == knowledge_content_hash(
            **KNOWLEDGE_BODY,
        )

    def test_affected_pattern_order_does_not_change_the_hash(self) -> None:
        shuffled = {
            **KNOWLEDGE_BODY,
            "affected_patterns": ["copy_selection", "import_convention"],
        }
        assert knowledge_content_hash(**shuffled) == knowledge_content_hash(
            **KNOWLEDGE_BODY,
        )

    def test_binding_condition_key_order_does_not_change_the_hash(self) -> None:
        reordered = {
            **CONVENTION_BODY,
            "binding_conditions": {
                "conditions": [{"pattern": ".*api_gateway.*", "type": "fqn_match"}],
                "operator": "AND",
            },
        }
        assert convention_content_hash(**reordered) == convention_content_hash(
            **CONVENTION_BODY,
        )


class TestEmptyNormalisation:
    """``None`` and the empty collection are the same absence of a body field.

    Neo4j stores an absent binding_conditions as ``""``; the bundle parser
    decodes it to ``None``.  Both sides must hash identically or every
    project-scope convention would look "changed" the moment it round-trips.
    """

    @pytest.mark.parametrize("empty", [None, {}])
    def test_empty_binding_conditions_hash_alike(self, empty: dict | None) -> None:
        base = {**CONVENTION_BODY, "binding_conditions": None}
        variant = {**CONVENTION_BODY, "binding_conditions": empty}
        assert convention_content_hash(**variant) == convention_content_hash(**base)

    @pytest.mark.parametrize("empty", [None, []])
    def test_empty_tags_hash_alike(self, empty: list | None) -> None:
        base = {**KNOWLEDGE_BODY, "tags": []}
        variant = {**KNOWLEDGE_BODY, "tags": empty}
        assert knowledge_content_hash(**variant) == knowledge_content_hash(**base)

    @pytest.mark.parametrize("empty", [None, []])
    def test_empty_affected_patterns_hash_alike(self, empty: list | None) -> None:
        base = {**KNOWLEDGE_BODY, "affected_patterns": []}
        variant = {**KNOWLEDGE_BODY, "affected_patterns": empty}
        assert knowledge_content_hash(**variant) == knowledge_content_hash(**base)


class TestSensitivity:
    """Every body field must move the hash — a field that doesn't is a field
    whose change would be silently swallowed as "duplicate, nothing to do".
    """

    @pytest.mark.parametrize(
        ("field", "changed"),
        [
            ("name", "Gateway must stay a thin proxy (v2)"),
            ("description", "No business logic in api-gateway. Ever."),
            ("severity", "should"),
            ("category", "code"),
            ("scope", "entity"),
            ("binding_conditions", {"operator": "OR", "conditions": []}),
        ],
    )
    def test_convention_field_change_moves_the_hash(
        self, field: str, changed: object,
    ) -> None:
        variant = {**CONVENTION_BODY, field: changed}
        assert convention_content_hash(**variant) != convention_content_hash(
            **CONVENTION_BODY,
        )

    @pytest.mark.parametrize(
        ("field", "changed"),
        [
            ("entry_type", "note"),
            ("title", "ADR-044 cross-project copy (revised)"),
            ("content", "# Decision\n\nBuild a separate copy path."),
            ("fmt", "mermaid"),
            ("tags", ["adr-044", "import", "copy", "qdrant"]),
            ("affected_patterns", ["import_convention"]),
        ],
    )
    def test_knowledge_field_change_moves_the_hash(
        self, field: str, changed: object,
    ) -> None:
        variant = {**KNOWLEDGE_BODY, field: changed}
        assert knowledge_content_hash(**variant) != knowledge_content_hash(
            **KNOWLEDGE_BODY,
        )

    def test_whitespace_in_content_is_significant(self) -> None:
        variant = {**KNOWLEDGE_BODY, "content": KNOWLEDGE_BODY["content"] + "\n"}
        assert knowledge_content_hash(**variant) != knowledge_content_hash(
            **KNOWLEDGE_BODY,
        )

    def test_field_values_cannot_be_shifted_between_fields(self) -> None:
        """A naive "join the values" canonicalisation would hash these alike."""
        left = knowledge_content_hash(
            entry_type="note", title="ab", content="c",
            fmt="markdown", tags=[], affected_patterns=[],
        )
        right = knowledge_content_hash(
            entry_type="note", title="a", content="bc",
            fmt="markdown", tags=[], affected_patterns=[],
        )
        assert left != right


# ---------------------------------------------------------------------------
# Ticket body hash — change detection for pulled external tickets (ADR-055)
# ---------------------------------------------------------------------------

TICKET_BODY = {
    "subject": "Оплата зависает на шаге 3",
    "description": "При переходе к оплате корзина пустеет.",
    "status": "In Progress",
    "journals": [
        "note: воспроизвёл на стенде",
        "status: New -> In Progress",
    ],
}


class TestTicketHash:
    """A ticket's hash is the second identity key next to its external id:
    same id + same hash means "same ticket, unchanged" (skip re-distill),
    same id + different hash means the ticket CHANGED since last pull.
    """

    def test_hash_is_stable_across_calls(self) -> None:
        assert ticket_content_hash(**TICKET_BODY) == ticket_content_hash(**TICKET_BODY)

    def test_hash_is_hex_sha256(self) -> None:
        digest = ticket_content_hash(**TICKET_BODY)
        assert len(digest) == 64
        assert all(c in "0123456789abcdef" for c in digest)

    def test_ticket_namespace_does_not_collide_with_others(self) -> None:
        tk = ticket_content_hash(subject="x", description="y", status="z", journals=[])
        kn = knowledge_content_hash(
            entry_type="note", title="x", content="y",
            fmt="markdown", tags=[], affected_patterns=[],
        )
        conv = convention_content_hash(
            name="x", description="y", severity="must",
            category="architecture", scope="project", binding_conditions=None,
        )
        assert tk != kn
        assert tk != conv


class TestTicketEmptyNormalisation:
    @pytest.mark.parametrize("empty", [None, []])
    def test_empty_journals_hash_alike(self, empty: list | None) -> None:
        base = {**TICKET_BODY, "journals": []}
        variant = {**TICKET_BODY, "journals": empty}
        assert ticket_content_hash(**variant) == ticket_content_hash(**base)


class TestTicketJournalOrdering:
    """Unlike tags/affected_patterns, a journal list is a TIMELINE — order is
    significant and must NOT be sorted away.
    """

    def test_journal_order_is_significant(self) -> None:
        reordered = {
            **TICKET_BODY,
            "journals": [
                "status: New -> In Progress",
                "note: воспроизвёл на стенде",
            ],
        }
        assert ticket_content_hash(**reordered) != ticket_content_hash(**TICKET_BODY)

    def test_new_journal_entry_moves_the_hash(self) -> None:
        # A fresh comment is new information to distill -> must read as changed.
        variant = {
            **TICKET_BODY,
            "journals": [*TICKET_BODY["journals"], "note: пофиксил в MR !42"],
        }
        assert ticket_content_hash(**variant) != ticket_content_hash(**TICKET_BODY)


class TestTicketSensitivity:
    @pytest.mark.parametrize(
        ("field", "changed"),
        [
            ("subject", "Оплата зависает на шаге 4"),
            ("description", "Совсем другое описание."),
            ("status", "Closed"),
        ],
    )
    def test_ticket_field_change_moves_the_hash(
        self, field: str, changed: object,
    ) -> None:
        variant = {**TICKET_BODY, field: changed}
        assert ticket_content_hash(**variant) != ticket_content_hash(**TICKET_BODY)

    def test_field_values_cannot_be_shifted_between_fields(self) -> None:
        left = ticket_content_hash(
            subject="ab", description="c", status="new", journals=[],
        )
        right = ticket_content_hash(
            subject="a", description="bc", status="new", journals=[],
        )
        assert left != right
