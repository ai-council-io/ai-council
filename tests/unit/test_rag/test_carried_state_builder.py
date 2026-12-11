"""Encoding a parsed entry's standing back into Neo4j's string forms (AF-28).

The mirror of the envelope's renderer. It is driven by the same field registry so
the two directions cannot disagree about what travels, and this file pins the
handful of encodings where a plausible-looking choice would be wrong:

* ``enabled`` has to SAY false, because the write path defaults it to true;
* ``is_draft`` must not say false, because absent means "not a draft" and writing
  it would add a property the normal write path leaves off;
* a user reference has to become a target-project UUID, which is the gap that
  used to leave imported drafts with no owner at all.
"""

from __future__ import annotations

import json

from ai_council_shared.export import (
    CONVENTION_FIELDS,
    KNOWLEDGE_FIELDS,
    ImportedConvention,
    ImportedKnowledgeEntry,
)
from rag_service.import_authors import AuthorResolution
from rag_service.import_project_knowledge import _carried_state


def _authors(**mapping: str) -> AuthorResolution:
    return AuthorResolution(email_to_uuid=dict(mapping))


def _conv(**overrides: object) -> ImportedConvention:
    base: dict[str, object] = {
        "fqn": "src::convention/x",
        "name": "x", "description": "", "severity": "must",
        "category": "architecture", "binding_conditions": None,
        "scope": "project", "enabled": True, "author_emails": [],
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z", "is_draft": False,
    }
    base.update(overrides)
    return ImportedConvention(**base)  # type: ignore[arg-type]


def _entry(**overrides: object) -> ImportedKnowledgeEntry:
    base: dict[str, object] = {
        "fqn": "src::knowledge/note/x",
        "type": "note", "title": "t", "content": "c", "format": "markdown",
        "tags": [], "affected_patterns": [], "author_emails": [],
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z", "deleted_at": "",
        "is_draft": False,
    }
    base.update(overrides)
    return ImportedKnowledgeEntry(**base)  # type: ignore[arg-type]


def test_a_disabled_convention_says_so_explicitly() -> None:
    """Omitting it would silently re-enable: the builder defaults to true."""
    state = _carried_state(_conv(enabled=False), CONVENTION_FIELDS, _authors())
    assert state["enabled"] == "false"


def test_an_enabled_convention_says_true() -> None:
    state = _carried_state(_conv(enabled=True), CONVENTION_FIELDS, _authors())
    assert state["enabled"] == "true"


def test_a_non_draft_omits_is_draft_rather_than_saying_false() -> None:
    """Control case for ``enabled`` above: not every boolean states its false.

    Writing ``is_draft="false"`` onto every imported entry would add a property
    the ordinary write path leaves off — the same economy the codebase applies to
    ``applies_when``, which stays absent on the 800 entries that are not
    procedures.
    """
    state = _carried_state(_entry(is_draft=False), KNOWLEDGE_FIELDS, _authors())
    assert "is_draft" not in state


def test_a_draft_owner_email_becomes_a_target_project_uuid() -> None:
    """The gap this closes: the owner used to be dropped with a "followup if
    needed" note, and a draft whose owner is nobody is a draft nobody can see."""
    state = _carried_state(
        _entry(is_draft=True, draft_owner_email="dev@example.test"),
        KNOWLEDGE_FIELDS,
        _authors(**{"dev@example.test": "uuid-target-1"}),
    )
    assert state["is_draft"] == "true"
    assert state["draft_owner_id"] == "uuid-target-1"


def test_an_unresolvable_user_loses_the_who_and_keeps_the_when() -> None:
    """Reported already through ``missing_authors``; the stamp is still worth
    keeping without it, because "deleted on 2026-02-01" beats no record."""
    state = _carried_state(
        _conv(
            enabled=False,
            deleted_at="2026-02-01T00:00:00Z",
            deleted_by_email="ghost@example.test",
        ),
        CONVENTION_FIELDS,
        _authors(),
    )
    assert state["deleted_at"] == "2026-02-01T00:00:00Z"
    assert "deleted_by" not in state


def test_deletion_and_retirement_stamps_travel() -> None:
    state = _carried_state(
        _conv(
            enabled=False,
            retired_by="default-policy",
            superseded_by_fqn="tgt::convention/replacement",
        ),
        CONVENTION_FIELDS,
        _authors(),
    )
    assert state["retired_by"] == "default-policy"
    assert state["superseded_by_fqn"] == "tgt::convention/replacement"


def test_provisional_and_archive_stamps_travel() -> None:
    state = _carried_state(
        _entry(
            provisional_until="2026-03-01T00:00:00Z",
            archived_at="2026-02-01T00:00:00Z",
            archive_reason="superseded",
        ),
        KNOWLEDGE_FIELDS,
        _authors(),
    )
    assert state["provisional_until"] == "2026-03-01T00:00:00Z"
    assert state["archived_at"] == "2026-02-01T00:00:00Z"
    assert state["archive_reason"] == "superseded"


def test_a_provenance_file_list_is_re_encoded_as_json() -> None:
    state = _carried_state(
        _entry(provenance_source="mr", provenance_files=["a.py", "b.py"]),
        KNOWLEDGE_FIELDS,
        _authors(),
    )
    assert state["provenance_source"] == "mr"
    assert json.loads(state["provenance_files"]) == ["a.py", "b.py"]


def test_an_empty_list_is_absent_rather_than_an_empty_json_array() -> None:
    """``provenance_source`` is what says "recorded"; an empty file list next to
    no source would claim a record nobody made."""
    state = _carried_state(_entry(provenance_files=[]), KNOWLEDGE_FIELDS, _authors())
    assert "provenance_files" not in state


def test_an_entry_with_no_standing_produces_an_empty_map() -> None:
    """Which is how the whole axis says "not set" — one rule, not a sentinel per
    property."""
    assert _carried_state(_entry(), KNOWLEDGE_FIELDS, _authors()) == {}
