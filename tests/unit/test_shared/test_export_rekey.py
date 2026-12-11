"""Tests for ai_council_shared.export.rekey (T12.2.b, AF-126).

Pins the FQN rekey transform spec §7 step 3:
  «Every `fqn` is rewritten: `<source_project_id>::suffix`
   → `<target_project_id>::suffix`.»

Two functions, both on the live import path: `rekey_fqn` computes the target FQN
the dispatch passes as `target_fqn`, and `rekey_carried_fqns` rewrites the FQNs a
record POINTS AT (registry-derived, today `superseded_by_fqn`).

Foreign FQNs (those that do NOT start with `<source_project_id>::`) pass through
unchanged — they reference entities in OTHER projects and must remain stable
across import.

A third function used to live here, `rekey_parsed_bundle`, transforming a whole
`ParsedBundle` in one pass. It was removed with AF-126 and its invariants moved
onto the two above, because the import cannot use a whole-bundle pre-transform:
the dispatch needs each record's SOURCE fqn as its identity (both the conflict
policy and the provenance stamp key on it). Bindings and documents, which that
function also rewrote, are not rekeyed at all on the live path — the Rebind pass
re-derives them against the target project's real graph.

Keeping it "for later" was not free: the first version of the rekey gate in
`test_export_field_registry.py` was written against it, so the gate was green
while the product shipped an un-rekeyed pointer into another project.
"""
from __future__ import annotations

from dataclasses import replace

import pytest
from ai_council_shared.export.fields import CONVENTION_FIELDS, KNOWLEDGE_FIELDS
from ai_council_shared.export.parser import (
    ImportedConvention,
    ImportedKnowledgeEntry,
)
from ai_council_shared.export.rekey import rekey_carried_fqns, rekey_fqn


def _conv(fqn: str) -> ImportedConvention:
    return ImportedConvention(
        fqn=fqn,
        name="x",
        description="",
        severity="must",
        category="arch",
        binding_conditions=None,
        scope="entity",
        enabled=True,
        author_emails=[],
        created_at="2026-04-01T10:00:00Z",
        updated_at="2026-04-01T10:00:00Z",
        is_draft=False,
        draft_owner_email="",
        binding_target_fqns=[],
    )


def _knowledge(fqn: str) -> ImportedKnowledgeEntry:
    return ImportedKnowledgeEntry(
        fqn=fqn,
        type="decision",
        title="x",
        content="",
        format="markdown",
        tags=[],
        affected_patterns=[],
        author_emails=[],
        created_at="2026-04-01T10:00:00Z",
        updated_at="2026-04-01T10:00:00Z",
        deleted_at="",
        is_draft=False,
        draft_owner_email="",
        document_target_fqns=[],
    )

# ---------------------------------------------------------------------------
# rekey_fqn — single-string transform
# ---------------------------------------------------------------------------


class TestRekeyFqn:
    def test_rewrites_matching_prefix(self) -> None:
        out = rekey_fqn("src-id", "tgt-id", "src-id::convention/x")
        assert out == "tgt-id::convention/x"

    def test_passes_through_foreign_project_fqn(self) -> None:
        """Cross-project binding (e.g. shared library entity).
        Spec §1.4: bindings restored if target FQN exists in target
        project's graph; otherwise skipped.  Rekey must NOT mutate
        FQNs that point at other projects."""
        out = rekey_fqn("src-id", "tgt-id", "other-project::class/X")
        assert out == "other-project::class/X"

    def test_passes_through_fqn_without_double_colon(self) -> None:
        """Defensive: malformed FQN with no `::` separator stays
        unchanged.  Parser already rejected obvious bad bundles."""
        out = rekey_fqn("src-id", "tgt-id", "bare-fqn-no-separator")
        assert out == "bare-fqn-no-separator"

    def test_rewrites_when_suffix_itself_has_double_colon(self) -> None:
        """Suffix may contain `::` (e.g. nested namespaced entities).
        Only the FIRST `::` is the project-id boundary."""
        out = rekey_fqn("src-id", "tgt-id", "src-id::convention/x::nested")
        assert out == "tgt-id::convention/x::nested"

    def test_empty_target_id_rejected(self) -> None:
        with pytest.raises(ValueError, match="target_project_id"):
            rekey_fqn("src-id", "", "src-id::convention/x")

    def test_empty_source_id_rejected(self) -> None:
        with pytest.raises(ValueError, match="source_project_id"):
            rekey_fqn("", "tgt-id", "src-id::convention/x")

    def test_identical_source_and_target_is_no_op(self) -> None:
        """Re-importing into the source project (re-hydration scenario)
        must be a no-op for FQNs — operator's intent is «restore me»,
        not «duplicate me»."""
        out = rekey_fqn("p1", "p1", "p1::convention/x")
        assert out == "p1::convention/x"


# ---------------------------------------------------------------------------
# rekey_carried_fqns — the per-record transform the import dispatch calls
# ---------------------------------------------------------------------------


class TestRekeyCarriedFqns:
    """The invariants the removed whole-bundle transform used to carry.

    They belong here now because this is the function the product actually
    calls, and an invariant proved on a function nobody calls is a claim about
    a museum piece (AF-126).
    """

    def test_a_pointer_into_the_source_project_is_rewritten(self) -> None:
        conv = _conv("src-id::convention/x")
        conv = replace(conv, superseded_by_fqn="src-id::convention/replacement")

        out = rekey_carried_fqns(conv, CONVENTION_FIELDS, "src-id", "tgt-id")

        assert out["superseded_by_fqn"] == "tgt-id::convention/replacement"

    def test_a_pointer_into_another_project_is_left_alone(self) -> None:
        """A shared-library FQN names a node that really is elsewhere.
        Rewriting it would retarget the pointer at a different entity."""
        conv = replace(
            _conv("src-id::convention/x"),
            superseded_by_fqn="other-proj::convention/shared",
        )

        out = rekey_carried_fqns(conv, CONVENTION_FIELDS, "src-id", "tgt-id")

        assert out["superseded_by_fqn"] == "other-proj::convention/shared"

    def test_re_import_into_the_source_project_changes_nothing(self) -> None:
        conv = replace(
            _conv("src-id::convention/x"),
            superseded_by_fqn="src-id::convention/replacement",
        )

        out = rekey_carried_fqns(conv, CONVENTION_FIELDS, "src-id", "src-id")

        assert out["superseded_by_fqn"] == "src-id::convention/replacement"

    def test_the_record_itself_is_not_mutated(self) -> None:
        """Pure: the dispatch keeps the pre-rekey record — its SOURCE fqn is the
        identity the conflict policy and the provenance stamp are keyed on."""
        conv = replace(
            _conv("src-id::convention/x"),
            superseded_by_fqn="src-id::convention/replacement",
        )

        rekey_carried_fqns(conv, CONVENTION_FIELDS, "src-id", "tgt-id")

        assert conv.fqn == "src-id::convention/x"
        assert conv.superseded_by_fqn == "src-id::convention/replacement"

    def test_a_record_with_no_carried_fqn_set_yields_empty_strings(self) -> None:
        """Absent is not an error: most entries supersede nothing, and the
        dispatch replaces the attribute with what comes back."""
        entry = _knowledge("src-id::knowledge/decision/y")

        out = rekey_carried_fqns(entry, KNOWLEDGE_FIELDS, "src-id", "tgt-id")

        assert all(v == "" for v in out.values())
