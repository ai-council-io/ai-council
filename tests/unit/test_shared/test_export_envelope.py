"""Contract tests for the canonical v1.0 export envelope builder.

The module under test serialises a convention/knowledge subgraph snapshot
to the byte-level canonical JSON bundle described in
``knowledge/note/b1f9404e39d64bfab20365ec3b29e08a`` v1.0. Two independent consumers rely on the same
output:

* Near-realtime backup (APOC on-mutation workflow, P0.3)
* User-facing export/import (P12.1–P12.2)

Every invariant in §2 of the spec is tested here so that future edits to
the serializer cannot break the contract silently. The full spec is the
source of truth — keep these tests in sync with ``knowledge/note/b1f9404e39d64bfab20365ec3b29e08a``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest
from ai_council_shared.export import (
    VALID_EXPORTER_MODES,
    ExportSource,
    RawConvention,
    RawKnowledgeEntry,
    build_export_envelope,
    collect_author_ids,
)
from ai_council_shared.export.parser import parse_bundle

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

EMPTY_SOURCE = ExportSource(
    project_id="00000000-0000-0000-0000-000000000001",
    project_name="empty-project",
    canonical_url="https://gitlab.com/example/empty",
    repositories=(),
)

DEFAULT_EXPORTED_AT = datetime(2026, 4, 20, 13, 45, 12, tzinfo=UTC)


def _decode(bundle: bytes) -> dict[str, Any]:
    return json.loads(bundle.decode("utf-8"))


def _build(
    *,
    source: ExportSource = EMPTY_SOURCE,
    exporter_mode: str = "user_export",
    exporter_version: str = "0.1.0",
    exported_at: datetime = DEFAULT_EXPORTED_AT,
    conventions: list[RawConvention] | None = None,
    knowledge_entries: list[RawKnowledgeEntry] | None = None,
    author_resolver: Any = None,
) -> bytes:
    return build_export_envelope(
        source=source,
        exporter_mode=exporter_mode,
        exporter_version=exporter_version,
        exported_at=exported_at,
        conventions=conventions or [],
        knowledge_entries=knowledge_entries or [],
        author_resolver=author_resolver or (lambda _ids: {}),
    )


def _minimal_convention(
    fqn: str = "p1::convention/test",
    **overrides: Any,
) -> RawConvention:
    defaults: dict[str, Any] = dict(
        fqn=fqn,
        name="Test",
        description="",
        severity="should",
        category="architecture",
        binding_conditions="",
        scope="entity",
        enabled="true",
        author_ids="",
        created_at="2026-04-20T00:00:00+00:00",
        updated_at="2026-04-20T00:00:00+00:00",
    )
    defaults.update(overrides)
    return RawConvention(**defaults)


def _minimal_knowledge(
    fqn: str = "p1::knowledge/note/test",
    **overrides: Any,
) -> RawKnowledgeEntry:
    defaults: dict[str, Any] = dict(
        fqn=fqn,
        type="note",
        title="test",
        content="body",
        format="markdown",
        tags="",
        affected_patterns="",
        author_ids="",
        created_at="2026-04-20T00:00:00+00:00",
        updated_at="2026-04-20T00:00:00+00:00",
    )
    defaults.update(overrides)
    return RawKnowledgeEntry(**defaults)


# ---------------------------------------------------------------------------
# §9 — Minimal bundle exact shape
# ---------------------------------------------------------------------------


def test_empty_bundle_matches_spec_example():
    """knowledge/note/b1f9404e39d64bfab20365ec3b29e08a §9 minimal example round-trips byte-equivalently."""
    data = _decode(_build())
    assert data == {
        "format_version": "1.4",
        "exported_at": "2026-04-20T13:45:12Z",
        "exporter": {
            "name": "ai-council",
            "version": "0.1.0",
            "mode": "user_export",
        },
        "source": {
            "project_id": "00000000-0000-0000-0000-000000000001",
            "project_name": "empty-project",
            "canonical_url": "https://gitlab.com/example/empty",
            "repositories": [],
            "exported_count": {
                "conventions": 0,
                "knowledge_entries": 0,
                "convention_bindings": 0,
                "knowledge_documents": 0,
                "knowledge_branch_anchors": 0,
                "knowledge_revisions": 0,
            },
        },
        "authors": [],
        "conventions": [],
        "knowledge_entries": [],
    }


# ---------------------------------------------------------------------------
# §2.5 — UTF-8 without BOM, LF line endings, trailing newline
# ---------------------------------------------------------------------------


def test_output_is_utf8_with_lf_and_trailing_newline():
    bundle = _build()
    bundle.decode("utf-8")  # must not raise
    assert not bundle.startswith(b"\xef\xbb\xbf"), "unexpected BOM"
    assert b"\r\n" not in bundle, "CRLF line endings forbidden"
    assert bundle.endswith(b"\n"), "trailing newline required"


# ---------------------------------------------------------------------------
# §2.4 — deterministic byte output
# ---------------------------------------------------------------------------


def test_deterministic_byte_output_for_identical_input():
    assert _build() == _build()


def test_top_level_keys_alphabetical():
    text = _build().decode("utf-8")
    expected_order = [
        '"authors"',
        '"conventions"',
        '"exported_at"',
        '"exporter"',
        '"format_version"',
        '"knowledge_entries"',
        '"source"',
    ]
    positions = [text.index(key) for key in expected_order]
    assert positions == sorted(positions)


def test_conventions_sorted_by_fqn():
    bundle = _decode(_build(
        conventions=[
            _minimal_convention("p1::convention/z"),
            _minimal_convention("p1::convention/a"),
            _minimal_convention("p1::convention/m"),
        ],
    ))
    fqns = [c["fqn"] for c in bundle["conventions"]]
    assert fqns == ["p1::convention/a", "p1::convention/m", "p1::convention/z"]


def test_knowledge_entries_sorted_by_fqn():
    bundle = _decode(_build(
        knowledge_entries=[
            _minimal_knowledge("p1::knowledge/note/z"),
            _minimal_knowledge("p1::knowledge/note/a"),
            _minimal_knowledge("p1::knowledge/note/m"),
        ],
    ))
    fqns = [k["fqn"] for k in bundle["knowledge_entries"]]
    assert fqns == [
        "p1::knowledge/note/a",
        "p1::knowledge/note/m",
        "p1::knowledge/note/z",
    ]


def test_authors_sorted_by_id():
    conv = _minimal_convention(author_ids='["uuid-zz","uuid-aa","uuid-mm"]')
    bundle = _decode(_build(
        conventions=[conv],
        author_resolver=lambda ids: {i: f"{i}@ex.com" for i in ids},
    ))
    ids = [a["id"] for a in bundle["authors"]]
    assert ids == ["uuid-aa", "uuid-mm", "uuid-zz"]


def test_bindings_sorted_by_target_fqn():
    conv = _minimal_convention(bindings=["p1::b", "p1::a", "p1::c"])
    bundle = _decode(_build(conventions=[conv]))
    assert [b["target_fqn"] for b in bundle["conventions"][0]["bindings"]] == [
        "p1::a", "p1::b", "p1::c",
    ]


def test_documents_sorted_by_target_fqn():
    ke = _minimal_knowledge(documents=["p1::y", "p1::x", "p1::z"])
    bundle = _decode(_build(knowledge_entries=[ke]))
    assert [d["target_fqn"] for d in bundle["knowledge_entries"][0]["documents"]] == [
        "p1::x", "p1::y", "p1::z",
    ]


# ---------------------------------------------------------------------------
# §2.6 — timestamp normalisation
# ---------------------------------------------------------------------------


def test_timestamp_with_microseconds_normalised():
    conv = _minimal_convention(
        created_at="2026-03-23T10:15:00.123456+00:00",
        updated_at="2026-04-10T08:30:12.000000+00:00",
    )
    bundle = _decode(_build(conventions=[conv]))
    assert bundle["conventions"][0]["created_at"] == "2026-03-23T10:15:00Z"
    assert bundle["conventions"][0]["updated_at"] == "2026-04-10T08:30:12Z"


def test_timestamp_without_microseconds_normalised():
    conv = _minimal_convention(
        created_at="2026-04-20T12:00:00+00:00",
        updated_at="2026-04-20T12:00:00+00:00",
    )
    bundle = _decode(_build(conventions=[conv]))
    assert bundle["conventions"][0]["created_at"] == "2026-04-20T12:00:00Z"


def test_timestamp_already_z_suffix_idempotent():
    conv = _minimal_convention(
        created_at="2026-04-20T12:00:00Z",
        updated_at="2026-04-20T12:00:00Z",
    )
    bundle = _decode(_build(conventions=[conv]))
    assert bundle["conventions"][0]["created_at"] == "2026-04-20T12:00:00Z"


def test_exported_at_naive_datetime_rejected():
    with pytest.raises(ValueError, match="timezone"):
        _build(exported_at=datetime(2026, 4, 20, 13, 45, 12))  # noqa: DTZ001


def test_exported_at_non_utc_tz_coerced_to_utc():
    """Non-UTC tz must be converted, not just suffixed with ``Z``.

    Regression: prior implementation used ``dt.astimezone(dt.tzinfo)`` which
    is a no-op — a ``America/New_York`` datetime would serialise with the
    local hour and a misleading ``Z`` suffix.
    """
    from zoneinfo import ZoneInfo

    ny = datetime(2026, 4, 20, 13, 45, 12, tzinfo=ZoneInfo("America/New_York"))
    data = _decode(_build(exported_at=ny))
    # 13:45 NY in April (EDT, UTC-4) == 17:45 UTC
    assert data["exported_at"] == "2026-04-20T17:45:12Z"


# ---------------------------------------------------------------------------
# §2.7 — format_version present and valid
# ---------------------------------------------------------------------------


def test_format_version_always_present_and_v1():
    # 1.1 added the properties that say how an entry stands, plus its branch
    # anchors; 1.2 carries a path rule's globs as an array (ADR-148); 1.3 names
    # the source project's repositories (ADR-215); 1.4 carries an entry's
    # revisions (ADR-233). All additive: same major, so
    # every 1.x reader still parses it.
    assert _decode(_build())["format_version"] == "1.4"


# ---------------------------------------------------------------------------
# §3 — envelope field validation
# ---------------------------------------------------------------------------


def test_unsupported_exporter_mode_rejected():
    with pytest.raises(ValueError, match="exporter_mode"):
        _build(exporter_mode="nonsense")


# Read off the constant, never restated. A mode added or retired there must not need
# this line edited — the list of live writers is exactly what the build path enforces,
# and a test carrying its own copy is the hand-maintained registry the project forbids.
@pytest.mark.parametrize("mode", sorted(VALID_EXPORTER_MODES))
def test_supported_exporter_modes_accepted(mode: str):
    data = _decode(_build(exporter_mode=mode))
    assert data["exporter"]["mode"] == mode


def test_the_vocabulary_names_every_live_writer_and_nothing_else():
    """Control for the parametrize above: an empty or drifted set makes it vacuous.

    The two values are the two production writers — `apoc_on_mutation` (the
    orchestrator's on-mutation backup) and `user_export` (the user-facing export).
    `dr_restore` was declared by the founding decision and never got a producer;
    removed 2026-08-26 (AF-157).
    """
    assert {"apoc_on_mutation", "user_export"} == VALID_EXPORTER_MODES


def test_a_retired_mode_is_refused_on_write_and_still_parses_on_read():
    """The property that made retiring `dr_restore` safe, and nothing else tested it.

    Narrowing the vocabulary narrows the WRITE path only: `parse_bundle` never checks
    membership, so a bundle stamped with a retired mode — one sitting in an S3 bucket
    since before the removal — still imports. Were that untrue, retiring a value would
    silently make old backups unreadable, which is the opposite of what a durability
    format may do.
    """
    retired = "dr_restore"
    assert retired not in VALID_EXPORTER_MODES

    with pytest.raises(ValueError, match="exporter_mode"):
        _build(exporter_mode=retired)

    # Build with a live mode, then stamp the retired one into the bytes, which is
    # exactly the shape of a bundle written before the removal.
    data = _decode(_build(exporter_mode="user_export"))
    data["exporter"]["mode"] = retired
    parsed = parse_bundle(json.dumps(data).encode("utf-8"))
    assert parsed.exporter_mode == retired


# ---------------------------------------------------------------------------
# §4 — Convention object shape
# ---------------------------------------------------------------------------


def test_convention_basic_shape_matches_spec():
    conv = RawConvention(
        fqn="p1::convention/no-smart-api-gateway",
        name="No smart API gateway",
        description="Gateway must be a thin proxy",
        severity="must",
        category="architecture",
        binding_conditions='{"fqn_match": ".*api.*", "node_type_match": ["Class"]}',
        scope="entity",
        enabled="true",
        author_ids='["uuid-alice"]',
        created_at="2026-03-23T10:15:00.000000+00:00",
        updated_at="2026-04-10T08:30:12.000000+00:00",
        bindings=["p1::class/ApiGateway", "p1::python_package/services.api_gateway"],
    )
    bundle = _decode(_build(
        exporter_mode="apoc_on_mutation",
        conventions=[conv],
        author_resolver=lambda _: {"uuid-alice": "alice@example.com"},
    ))
    assert bundle["source"]["exported_count"] == {
        "conventions": 1,
        "knowledge_entries": 0,
        "convention_bindings": 2,
        "knowledge_documents": 0,
        "knowledge_branch_anchors": 0,
        "knowledge_revisions": 0,
    }
    c = bundle["conventions"][0]
    assert c["fqn"] == "p1::convention/no-smart-api-gateway"
    assert c["name"] == "No smart API gateway"
    assert c["severity"] == "must"
    assert c["category"] == "architecture"
    assert c["scope"] == "entity"
    assert c["enabled"] is True
    assert c["is_draft"] is False
    assert c["binding_conditions"] == {
        "fqn_match": ".*api.*",
        "node_type_match": ["Class"],
    }
    assert c["created_at"] == "2026-03-23T10:15:00Z"
    assert c["updated_at"] == "2026-04-10T08:30:12Z"
    assert c["authors"] == ["alice@example.com"]
    assert c["bindings"] == [
        {"target_fqn": "p1::class/ApiGateway"},
        {"target_fqn": "p1::python_package/services.api_gateway"},
    ]
    assert bundle["authors"] == [{"id": "uuid-alice", "email": "alice@example.com"}]


def test_binding_conditions_empty_string_becomes_null():
    conv = _minimal_convention(binding_conditions="")
    bundle = _decode(_build(conventions=[conv]))
    assert bundle["conventions"][0]["binding_conditions"] is None


def test_convention_enabled_string_false_normalised_to_bool():
    conv = _minimal_convention(enabled="false")
    bundle = _decode(_build(conventions=[conv]))
    assert bundle["conventions"][0]["enabled"] is False


def test_convention_enabled_missing_defaults_to_false():
    conv = _minimal_convention(enabled="")
    bundle = _decode(_build(conventions=[conv]))
    assert bundle["conventions"][0]["enabled"] is False


def test_draft_convention_includes_owner_email():
    conv = _minimal_convention(
        author_ids='["uuid-alice"]',
        is_draft="true",
        draft_owner_id="uuid-alice",
        enabled="false",
    )
    bundle = _decode(_build(
        conventions=[conv],
        author_resolver=lambda _: {"uuid-alice": "alice@example.com"},
    ))
    c = bundle["conventions"][0]
    assert c["is_draft"] is True
    assert c["draft_owner_email"] == "alice@example.com"


def test_non_draft_convention_omits_draft_owner_email():
    conv = _minimal_convention(is_draft="false", draft_owner_id="")
    bundle = _decode(_build(conventions=[conv]))
    assert "draft_owner_email" not in bundle["conventions"][0]


# ---------------------------------------------------------------------------
# §5 — KnowledgeEntry object shape
# ---------------------------------------------------------------------------


def test_knowledge_entry_basic_shape_matches_spec():
    ke = RawKnowledgeEntry(
        fqn="p1::knowledge/decision/use-temporal",
        type="decision",
        title="Use Temporal",
        content="## Context\nWe switched from Dramatiq to Temporal...",
        format="markdown",
        tags='["architecture", "orchestration"]',
        affected_patterns='["services/orchestrator/**", ".*Workflow"]',
        author_ids='["uuid-bob"]',
        created_at="2026-03-23T10:20:00.000000+00:00",
        updated_at="2026-04-10T12:00:00.000000+00:00",
        deleted_at="",
        documents=["p1::python_package/services.orchestrator"],
    )
    bundle = _decode(_build(
        knowledge_entries=[ke],
        author_resolver=lambda _: {"uuid-bob": "bob@example.com"},
    ))
    k = bundle["knowledge_entries"][0]
    assert k["type"] == "decision"
    assert k["format"] == "markdown"
    assert k["tags"] == ["architecture", "orchestration"]
    assert k["affected_patterns"] == ["services/orchestrator/**", ".*Workflow"]
    assert k["authors"] == ["bob@example.com"]
    assert k["is_draft"] is False
    assert k["deleted_at"] is None
    assert k["documents"] == [{"target_fqn": "p1::python_package/services.orchestrator"}]
    assert bundle["source"]["exported_count"]["knowledge_documents"] == 1


def test_soft_deleted_knowledge_included_with_timestamp():
    ke = _minimal_knowledge(
        deleted_at="2026-03-01T10:00:00.123456+00:00",
    )
    bundle = _decode(_build(knowledge_entries=[ke]))
    assert bundle["knowledge_entries"][0]["deleted_at"] == "2026-03-01T10:00:00Z"


def test_knowledge_empty_tags_becomes_empty_array():
    ke = _minimal_knowledge(tags="", affected_patterns="")
    bundle = _decode(_build(knowledge_entries=[ke]))
    k = bundle["knowledge_entries"][0]
    assert k["tags"] == []
    assert k["affected_patterns"] == []


def test_draft_knowledge_includes_owner_email():
    ke = _minimal_knowledge(
        author_ids='["uuid-alice"]',
        is_draft="true",
        draft_owner_id="uuid-alice",
    )
    bundle = _decode(_build(
        knowledge_entries=[ke],
        author_resolver=lambda _: {"uuid-alice": "alice@example.com"},
    ))
    k = bundle["knowledge_entries"][0]
    assert k["is_draft"] is True
    assert k["draft_owner_email"] == "alice@example.com"


# ---------------------------------------------------------------------------
# §2.2 — Authorship resolution
# ---------------------------------------------------------------------------


def test_unresolved_author_uuid_gets_empty_email():
    """Export-side spec (§4.authors): UUID with no email → id kept, email empty."""
    conv = _minimal_convention(author_ids='["uuid-missing"]')
    bundle = _decode(_build(
        conventions=[conv],
        author_resolver=lambda _: {},  # resolver returns no mappings
    ))
    assert bundle["authors"] == [{"id": "uuid-missing", "email": ""}]
    assert bundle["conventions"][0]["authors"] == [""]


def test_all_referenced_authors_included_even_if_only_in_knowledge():
    """Envelope ``authors`` must deduplicate UUIDs referenced from any object."""
    conv = _minimal_convention(author_ids='["uuid-alice", "uuid-shared"]')
    ke = _minimal_knowledge(author_ids='["uuid-bob", "uuid-shared"]')
    bundle = _decode(_build(
        conventions=[conv],
        knowledge_entries=[ke],
        author_resolver=lambda ids: {i: f"{i}@ex.com" for i in ids},
    ))
    ids = [a["id"] for a in bundle["authors"]]
    assert ids == ["uuid-alice", "uuid-bob", "uuid-shared"]


def test_draft_owner_included_in_authors_envelope():
    conv = _minimal_convention(
        author_ids="",
        is_draft="true",
        draft_owner_id="uuid-solo",
    )
    bundle = _decode(_build(
        conventions=[conv],
        author_resolver=lambda ids: {i: f"{i}@ex.com" for i in ids},
    ))
    assert {"id": "uuid-solo", "email": "uuid-solo@ex.com"} in bundle["authors"]


# ---------------------------------------------------------------------------
# §2.1 — no Neo4j internal IDs (defensive test: passing dict-based input
# never includes an `id` or `elementId` key because the schema is typed)
# ---------------------------------------------------------------------------


def test_output_has_no_neo4j_internal_ids():
    conv = _minimal_convention()
    ke = _minimal_knowledge()
    text = _build(conventions=[conv], knowledge_entries=[ke]).decode("utf-8")
    # Neo4j internal id accessors must not leak into the bundle
    assert '"elementId"' not in text
    # Top-level keys only — ``authors[].id`` is the external UUID, allowed
    assert not any(
        line.strip().startswith('"_id"') for line in text.split("\n")
    )


# ---------------------------------------------------------------------------
# Other defensive tests
# ---------------------------------------------------------------------------


def test_unicode_preserved_without_escape():
    conv = _minimal_convention(
        name="конвенция",
        description="описание",
    )
    text = _build(conventions=[conv]).decode("utf-8")
    assert "конвенция" in text
    assert "\\u" not in text


def test_author_resolver_called_with_sorted_unique_ids():
    captured: list[list[str]] = []

    def resolver(ids: list[str]) -> dict[str, str]:
        captured.append(list(ids))
        return {i: f"{i}@ex.com" for i in ids}

    conv = _minimal_convention(author_ids='["uuid-b", "uuid-a", "uuid-b"]')
    _build(conventions=[conv], author_resolver=resolver)
    assert captured == [["uuid-a", "uuid-b"]]


def test_invalid_binding_conditions_falls_back_to_null():
    conv = _minimal_convention(binding_conditions="not-json-at-all{")
    bundle = _decode(_build(conventions=[conv]))
    assert bundle["conventions"][0]["binding_conditions"] is None


def test_exported_count_matches_array_lengths():
    conv1 = _minimal_convention("p1::convention/c1", bindings=["a", "b"])
    conv2 = _minimal_convention("p1::convention/c2", bindings=["c"])
    ke1 = _minimal_knowledge("p1::knowledge/note/k1", documents=["x", "y"])
    bundle = _decode(_build(
        conventions=[conv1, conv2],
        knowledge_entries=[ke1],
    ))
    assert bundle["source"]["exported_count"] == {
        "conventions": 2,
        "knowledge_entries": 1,
        "convention_bindings": 3,
        "knowledge_documents": 2,
        "knowledge_branch_anchors": 0,
        "knowledge_revisions": 0,
    }


# ---------------------------------------------------------------------------
# collect_author_ids helper (P0.3.e debouncer uses this to feed
# resolve_authors_to_emails before invoking the envelope builder).
# ---------------------------------------------------------------------------


class TestCollectAuthorIds:
    def test_deduplicates_across_conventions_and_knowledge(self) -> None:
        conv = _minimal_convention(author_ids='["u1", "u2"]')
        conv2 = _minimal_convention(
            "p1::convention/c2", author_ids='["u2", "u3"]',
        )
        ke = _minimal_knowledge(author_ids='["u3", "u4"]')
        assert collect_author_ids([conv, conv2], [ke]) == [
            "u1", "u2", "u3", "u4",
        ]

    def test_includes_draft_owner_when_draft(self) -> None:
        conv = _minimal_convention(
            author_ids='["u1"]',
            is_draft="true",
            draft_owner_id="owner-9",
        )
        ke = _minimal_knowledge(
            author_ids="",
            is_draft="true",
            draft_owner_id="owner-7",
        )
        assert collect_author_ids([conv], [ke]) == [
            "owner-7", "owner-9", "u1",
        ]

    def test_ignores_draft_owner_when_not_draft(self) -> None:
        """``draft_owner_id`` is meaningful only while ``is_draft == "true"``."""
        conv = _minimal_convention(
            author_ids='["u1"]',
            is_draft="",
            draft_owner_id="stale-owner",
        )
        assert collect_author_ids([conv], []) == ["u1"]

    def test_empty_inputs_return_empty_list(self) -> None:
        assert collect_author_ids([], []) == []
