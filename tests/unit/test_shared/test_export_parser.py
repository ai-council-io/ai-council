"""Tests for ai_council_shared.export.parser (T12.2.a).

Pin the contract for parsing + validating canonical v1.0 bundles per
``knowledge/note/b1f9404e39d64bfab20365ec3b29e08a`` §1 (invariants), §6 (versioning), §7 step 1
(envelope validation).

Roundtrip with ``build_export_envelope`` is the headline guarantee:
serialise → parse → get equivalent data. Combined with the existing
envelope tests this pins the bundle format end-to-end.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from ai_council_shared.export import (
    FORMAT_VERSION,
    ExportSource,
    RawConvention,
    RawKnowledgeEntry,
    build_export_envelope,
)
from ai_council_shared.export.parser import (
    SUPPORTED_MAJOR_VERSION,
    ImportedConvention,
    ImportedKnowledgeEntry,
    InvalidBundleError,
    ParsedBundle,
    parse_bundle,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_bundle(
    *,
    conventions: list[RawConvention] | None = None,
    knowledge_entries: list[RawKnowledgeEntry] | None = None,
    authors_map: dict[str, str] | None = None,
    project_id: str = "src-project-uuid",
    project_name: str = "src-project",
    canonical_url: str = "https://gitlab.example/team/src",
    exporter_mode: str = "user_export",
    exporter_version: str = "0.1.0",
) -> bytes:
    """Build a real bundle via the production envelope builder."""
    return build_export_envelope(
        source=ExportSource(
            project_id=project_id,
            project_name=project_name,
            canonical_url=canonical_url,
            repositories=(),
        ),
        exporter_mode=exporter_mode,
        exporter_version=exporter_version,
        exported_at=datetime(2026, 5, 26, 12, 0, 0, tzinfo=UTC),
        conventions=conventions or [],
        knowledge_entries=knowledge_entries or [],
        author_resolver=lambda ids: {i: (authors_map or {}).get(i, "") for i in ids},
    )


def _conv(
    *,
    fqn: str = "src-project-uuid::convention/no-smart-gateway",
    name: str = "No smart gateway",
    severity: str = "must",
    binding_conditions: str = "",
    authors: list[str] | None = None,
    bindings: list[str] | None = None,
    is_draft: bool = False,
    draft_owner_id: str = "",
) -> RawConvention:
    return RawConvention(
        fqn=fqn,
        name=name,
        description="Gateway must be a thin proxy",
        severity=severity,
        category="architecture",
        binding_conditions=binding_conditions,
        scope="entity",
        enabled="true",
        author_ids=json.dumps(authors or []),
        created_at="2026-04-01T10:00:00.000000+00:00",
        updated_at="2026-04-01T10:00:00.000000+00:00",
        is_draft="true" if is_draft else "",
        draft_owner_id=draft_owner_id,
        bindings=bindings or [],
    )


def _knowledge(
    *,
    fqn: str = "src-project-uuid::knowledge/decision/temporal-usage",
    knowledge_type: str = "decision",
    title: str = "Use Temporal",
    authors: list[str] | None = None,
    documents: list[str] | None = None,
    deleted: bool = False,
) -> RawKnowledgeEntry:
    return RawKnowledgeEntry(
        fqn=fqn,
        type=knowledge_type,
        title=title,
        content="Use Temporal for workflow orchestration.",
        format="markdown",
        tags=json.dumps(["arch"]),
        affected_patterns=json.dumps(["*Workflow*"]),
        author_ids=json.dumps(authors or []),
        created_at="2026-04-02T10:00:00.000000+00:00",
        updated_at="2026-04-02T10:00:00.000000+00:00",
        deleted_at="2026-04-03T10:00:00.000000+00:00" if deleted else "",
        is_draft="",
        draft_owner_id="",
        documents=documents or [],
    )


def _mutate_bundle(raw: bytes, mutator) -> bytes:  # type: ignore[no-untyped-def]
    """Decode → apply mutation → re-encode. Used to craft adversarial bundles."""
    obj = json.loads(raw.decode("utf-8"))
    mutator(obj)
    return (json.dumps(obj) + "\n").encode("utf-8")


# ---------------------------------------------------------------------------
# Happy path + roundtrip
# ---------------------------------------------------------------------------


class TestRoundtrip:
    def test_empty_bundle_parses_to_zero_counts(self) -> None:
        raw = _build_bundle()
        result = parse_bundle(raw)
        assert isinstance(result, ParsedBundle)
        assert result.format_version == FORMAT_VERSION
        assert result.exporter_mode == "user_export"
        assert result.exporter_version == "0.1.0"
        assert result.source_project_id == "src-project-uuid"
        assert result.source_project_name == "src-project"
        assert result.source_canonical_url == "https://gitlab.example/team/src"
        assert result.exported_count == {
            "conventions": 0,
            "knowledge_entries": 0,
            "convention_bindings": 0,
            "knowledge_documents": 0,
            "knowledge_branch_anchors": 0,
            "knowledge_revisions": 0,
        }
        assert result.authors == []
        assert result.conventions == []
        assert result.knowledge_entries == []
        assert result.unknown_top_level_fields == []

    def test_populated_bundle_roundtrips_convention_fields(self) -> None:
        raw = _build_bundle(
            conventions=[
                _conv(
                    binding_conditions=json.dumps(
                        {"operator": "AND", "conditions": []},
                    ),
                    authors=["uid-1"],
                    bindings=["src-project-uuid::class/Foo"],
                ),
            ],
            authors_map={"uid-1": "alice@example.com"},
        )
        result = parse_bundle(raw)
        assert len(result.conventions) == 1
        conv = result.conventions[0]
        assert isinstance(conv, ImportedConvention)
        assert conv.fqn == "src-project-uuid::convention/no-smart-gateway"
        assert conv.name == "No smart gateway"
        assert conv.severity == "must"
        assert conv.enabled is True
        assert conv.is_draft is False
        assert conv.draft_owner_email == ""
        assert conv.binding_conditions == {"operator": "AND", "conditions": []}
        assert conv.author_emails == ["alice@example.com"]
        assert conv.binding_target_fqns == ["src-project-uuid::class/Foo"]
        assert conv.created_at == "2026-04-01T10:00:00Z"

    def test_populated_bundle_roundtrips_knowledge_fields(self) -> None:
        raw = _build_bundle(
            knowledge_entries=[
                _knowledge(
                    authors=["uid-1"],
                    documents=["src-project-uuid::class/Worker"],
                ),
            ],
            authors_map={"uid-1": "alice@example.com"},
        )
        result = parse_bundle(raw)
        assert len(result.knowledge_entries) == 1
        ke = result.knowledge_entries[0]
        assert isinstance(ke, ImportedKnowledgeEntry)
        assert ke.fqn == "src-project-uuid::knowledge/decision/temporal-usage"
        assert ke.type == "decision"
        assert ke.title == "Use Temporal"
        assert ke.tags == ["arch"]
        assert ke.affected_patterns == ["*Workflow*"]
        assert ke.author_emails == ["alice@example.com"]
        # "" and not None: absent state is one thing, and the parser now says it
        # with one value across every carried field rather than a per-field mix.
        assert ke.deleted_at == ""
        assert ke.is_draft is False
        assert ke.document_target_fqns == ["src-project-uuid::class/Worker"]

    def test_soft_deleted_knowledge_preserves_deleted_at(self) -> None:
        raw = _build_bundle(knowledge_entries=[_knowledge(deleted=True)])
        result = parse_bundle(raw)
        assert result.knowledge_entries[0].deleted_at == "2026-04-03T10:00:00Z"

    def test_draft_convention_preserves_owner_email(self) -> None:
        raw = _build_bundle(
            conventions=[
                _conv(
                    is_draft=True,
                    draft_owner_id="owner-uid",
                    authors=["owner-uid"],
                ),
            ],
            authors_map={"owner-uid": "owner@example.com"},
        )
        result = parse_bundle(raw)
        conv = result.conventions[0]
        assert conv.is_draft is True
        assert conv.draft_owner_email == "owner@example.com"

    def test_authors_list_parsed(self) -> None:
        raw = _build_bundle(
            conventions=[_conv(authors=["uid-1", "uid-2"])],
            authors_map={"uid-1": "a@example.com", "uid-2": "b@example.com"},
        )
        result = parse_bundle(raw)
        # Sorted by id per envelope contract.
        emails = sorted(a.email for a in result.authors)
        assert emails == ["a@example.com", "b@example.com"]


# ---------------------------------------------------------------------------
# Versioning (spec §6)
# ---------------------------------------------------------------------------


class TestVersioning:
    def test_supports_current_format_version(self) -> None:
        raw = _build_bundle()
        # No exception.
        parse_bundle(raw)

    def test_accepts_minor_bump_for_forward_compat(self) -> None:
        """spec §6: minor bump (1.x where x > current) must NOT reject —
        unknown fields are logged at INFO and ignored, but the bundle
        is otherwise valid."""
        raw = _mutate_bundle(
            _build_bundle(),
            lambda obj: obj.__setitem__("format_version", f"{SUPPORTED_MAJOR_VERSION}.99"),
        )
        result = parse_bundle(raw)
        assert result.format_version == "1.99"

    def test_rejects_major_bump(self) -> None:
        raw = _mutate_bundle(
            _build_bundle(),
            lambda obj: obj.__setitem__("format_version", "2.0"),
        )
        with pytest.raises(InvalidBundleError) as exc:
            parse_bundle(raw)
        assert exc.value.code == "UnsupportedFormatVersion"
        assert "2.0" in exc.value.detail

    def test_rejects_missing_format_version(self) -> None:
        raw = _mutate_bundle(_build_bundle(), lambda obj: obj.pop("format_version"))
        with pytest.raises(InvalidBundleError) as exc:
            parse_bundle(raw)
        assert exc.value.code == "MissingRequiredField"
        assert "format_version" in exc.value.detail

    def test_rejects_non_string_format_version(self) -> None:
        raw = _mutate_bundle(
            _build_bundle(),
            lambda obj: obj.__setitem__("format_version", 1.0),
        )
        with pytest.raises(InvalidBundleError) as exc:
            parse_bundle(raw)
        assert exc.value.code == "WrongType"

    def test_rejects_malformed_format_version_string(self) -> None:
        raw = _mutate_bundle(
            _build_bundle(),
            lambda obj: obj.__setitem__("format_version", "garbage"),
        )
        with pytest.raises(InvalidBundleError) as exc:
            parse_bundle(raw)
        assert exc.value.code == "UnsupportedFormatVersion"

    def test_forward_compat_unknown_top_level_field(self) -> None:
        """Unknown top-level field (minor-bump scenario): accepted and
        surfaced to caller via ``unknown_top_level_fields`` for INFO log."""
        raw = _mutate_bundle(
            _build_bundle(),
            lambda obj: obj.__setitem__("tasks", []),  # hypothetical future array
        )
        result = parse_bundle(raw)
        assert "tasks" in result.unknown_top_level_fields


# ---------------------------------------------------------------------------
# Count consistency (spec §7 step 1)
# ---------------------------------------------------------------------------


class TestExportedCountConsistency:
    def test_count_mismatch_on_conventions_rejected(self) -> None:
        """ExportedCountMismatch is a DURABILITY-CRITICAL invariant —
        silent acceptance would let a truncated backup go undetected
        until DR scenario C, when the missing convention would be
        lost forever."""
        raw = _mutate_bundle(
            _build_bundle(conventions=[_conv()]),
            lambda obj: obj["source"]["exported_count"].__setitem__("conventions", 99),
        )
        with pytest.raises(InvalidBundleError) as exc:
            parse_bundle(raw)
        assert exc.value.code == "ExportedCountMismatch"
        assert "conventions" in exc.value.detail
        assert "99" in exc.value.detail
        assert "1" in exc.value.detail

    def test_count_mismatch_on_knowledge_rejected(self) -> None:
        raw = _mutate_bundle(
            _build_bundle(knowledge_entries=[_knowledge()]),
            lambda obj: obj["source"]["exported_count"].__setitem__("knowledge_entries", 99),
        )
        with pytest.raises(InvalidBundleError) as exc:
            parse_bundle(raw)
        assert exc.value.code == "ExportedCountMismatch"
        assert "knowledge_entries" in exc.value.detail

    def test_count_mismatch_on_bindings_rejected(self) -> None:
        raw = _mutate_bundle(
            _build_bundle(
                conventions=[_conv(bindings=["src-project-uuid::class/Foo"])],
            ),
            lambda obj: obj["source"]["exported_count"].__setitem__(
                "convention_bindings", 99,
            ),
        )
        with pytest.raises(InvalidBundleError) as exc:
            parse_bundle(raw)
        assert exc.value.code == "ExportedCountMismatch"
        assert "convention_bindings" in exc.value.detail

    def test_count_mismatch_on_documents_rejected(self) -> None:
        raw = _mutate_bundle(
            _build_bundle(
                knowledge_entries=[
                    _knowledge(documents=["src-project-uuid::class/X"]),
                ],
            ),
            lambda obj: obj["source"]["exported_count"].__setitem__(
                "knowledge_documents", 99,
            ),
        )
        with pytest.raises(InvalidBundleError) as exc:
            parse_bundle(raw)
        assert exc.value.code == "ExportedCountMismatch"
        assert "knowledge_documents" in exc.value.detail


# ---------------------------------------------------------------------------
# Structural / JSON errors
# ---------------------------------------------------------------------------


class TestStructuralErrors:
    def test_invalid_json_rejected(self) -> None:
        with pytest.raises(InvalidBundleError) as exc:
            parse_bundle(b"{not json")
        assert exc.value.code == "InvalidJSON"

    def test_non_object_top_level_rejected(self) -> None:
        with pytest.raises(InvalidBundleError) as exc:
            parse_bundle(b"[]")
        assert exc.value.code == "NotAnObject"

    def test_empty_input_rejected(self) -> None:
        with pytest.raises(InvalidBundleError) as exc:
            parse_bundle(b"")
        assert exc.value.code == "InvalidJSON"

    def test_missing_source_block_rejected(self) -> None:
        raw = _mutate_bundle(_build_bundle(), lambda obj: obj.pop("source"))
        with pytest.raises(InvalidBundleError) as exc:
            parse_bundle(raw)
        assert exc.value.code == "MissingRequiredField"
        assert "source" in exc.value.detail

    def test_missing_source_project_id_rejected(self) -> None:
        raw = _mutate_bundle(_build_bundle(), lambda obj: obj["source"].pop("project_id"))
        with pytest.raises(InvalidBundleError) as exc:
            parse_bundle(raw)
        assert exc.value.code == "MissingRequiredField"
        assert "source.project_id" in exc.value.detail

    def test_conventions_not_a_list_rejected(self) -> None:
        raw = _mutate_bundle(
            _build_bundle(), lambda obj: obj.__setitem__("conventions", "oops"),
        )
        with pytest.raises(InvalidBundleError) as exc:
            parse_bundle(raw)
        assert exc.value.code == "WrongType"
        assert "conventions" in exc.value.detail

    def test_convention_missing_fqn_rejected(self) -> None:
        """Per-entry validation — single broken entry fails the whole
        bundle (durability invariant: a partial import is worse than
        a clean failure that operator can investigate)."""
        raw = _mutate_bundle(
            _build_bundle(conventions=[_conv()]),
            lambda obj: obj["conventions"][0].pop("fqn"),
        )
        with pytest.raises(InvalidBundleError) as exc:
            parse_bundle(raw)
        assert exc.value.code == "MissingRequiredField"
        assert "conventions[0].fqn" in exc.value.detail

    def test_knowledge_entry_missing_type_rejected(self) -> None:
        raw = _mutate_bundle(
            _build_bundle(knowledge_entries=[_knowledge()]),
            lambda obj: obj["knowledge_entries"][0].pop("type"),
        )
        with pytest.raises(InvalidBundleError) as exc:
            parse_bundle(raw)
        assert exc.value.code == "MissingRequiredField"
        assert "knowledge_entries[0].type" in exc.value.detail


# ---------------------------------------------------------------------------
# Permissive cases (spec §6 forward-compat)
# ---------------------------------------------------------------------------


class TestForwardCompat:
    def test_unknown_convention_field_is_ignored(self) -> None:
        """Per §6: minor-bump conventions can carry new optional fields.
        The parser ignores them silently — they may surface later in
        another tool."""
        raw = _mutate_bundle(
            _build_bundle(conventions=[_conv()]),
            lambda obj: obj["conventions"][0].__setitem__("future_field", 42),
        )
        # No exception.
        result = parse_bundle(raw)
        assert len(result.conventions) == 1

    def test_unknown_enum_value_for_severity_accepted(self) -> None:
        """Per §6: new enum values must be accepted (validator can't
        know what severities a future version adds)."""
        raw = _mutate_bundle(
            _build_bundle(conventions=[_conv(severity="must")]),
            lambda obj: obj["conventions"][0].__setitem__(
                "severity", "future-severity",
            ),
        )
        result = parse_bundle(raw)
        assert result.conventions[0].severity == "future-severity"

    def test_canonical_url_format_not_validated(self) -> None:
        """Per §7 step 1: canonical_url accepts any non-empty string."""
        raw = _mutate_bundle(
            _build_bundle(),
            lambda obj: obj["source"].__setitem__(
                "canonical_url", "weird://format::weird",
            ),
        )
        result = parse_bundle(raw)
        assert result.source_canonical_url == "weird://format::weird"

    def test_canonical_url_empty_is_rejected(self) -> None:
        """Spec §3: canonical_url required, non-empty. Empty signals
        a malformed bundle, not a legacy artefact."""
        raw = _mutate_bundle(
            _build_bundle(),
            lambda obj: obj["source"].__setitem__("canonical_url", ""),
        )
        with pytest.raises(InvalidBundleError) as exc:
            parse_bundle(raw)
        assert exc.value.code == "MissingRequiredField"
        assert "canonical_url" in exc.value.detail


# ---------------------------------------------------------------------------
# Self-review pins (T12.2.a closing)
# ---------------------------------------------------------------------------


class TestSelfReviewPins:
    def test_duplicate_convention_fqn_rejected(self) -> None:
        """Spec §2 makes FQN the cross-storage identifier; envelope
        builder does not de-dup.  Two entries with the same FQN would
        silently overwrite during downstream upsert — that's silent
        data loss.  Parser converts it to a loud error."""
        raw = _build_bundle(
            conventions=[
                _conv(fqn="p1::convention/x"),
                _conv(fqn="p1::convention/x"),
            ],
        )
        with pytest.raises(InvalidBundleError) as exc:
            parse_bundle(raw)
        assert exc.value.code == "DuplicateFqn"
        assert "p1::convention/x" in exc.value.detail
        assert "conventions" in exc.value.detail

    def test_duplicate_knowledge_fqn_rejected(self) -> None:
        raw = _build_bundle(
            knowledge_entries=[
                _knowledge(fqn="p1::knowledge/decision/x"),
                _knowledge(fqn="p1::knowledge/decision/x"),
            ],
        )
        with pytest.raises(InvalidBundleError) as exc:
            parse_bundle(raw)
        assert exc.value.code == "DuplicateFqn"
        assert "knowledge_entries" in exc.value.detail

    def test_utf8_bom_is_silently_stripped(self) -> None:
        """Bundles written by some Windows tools / editors prepend a
        UTF-8 BOM.  Without `utf-8-sig` decode, json.loads errors
        with «Unexpected UTF-8 BOM».  Parser accepts both forms —
        defensive «be liberal in what you accept»."""
        bundle = _build_bundle()
        bom_bundle = b"\xef\xbb\xbf" + bundle
        result = parse_bundle(bom_bundle)
        # Roundtrip works through the BOM prefix.
        assert result.format_version == FORMAT_VERSION
        assert result.source_project_id == "src-project-uuid"
