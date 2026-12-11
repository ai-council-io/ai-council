"""Tests for rag-service copy_project_selection (cross-project selective copy).

The orchestration is: selective export → classify each selected FQN against
the target graph (clean / own_copy / identical / foreign) → dry-run returns the
conflicts, execute builds a per-entry conflict policy (approved foreign →
overwrite, unapproved foreign → skip) and runs the shared import pipeline.

``identical`` is the bucket a same-name entry falls into when its BODY hashes
equal to the selected one: there is nothing to overwrite, so the user is never
asked, and the import adopts the node already there instead of forking a
duplicate.

These tests isolate the copy logic by stubbing ``export_project_knowledge``
(returns a real bundle so ``parse_bundle`` works) and ``import_project_knowledge``
(captures the policy and the bundle it receives), and by faking graph-service's
``ClassifyImportTargets`` and state-service's ``GetProject`` (the target's
repositories, which the selection is read in before anything is classified).
"""
from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.graph.v1 import CountPatternReachResponse, DomainJsonResponse
from ai_council_proto.ai_council.state.v1 import GetProjectResponse, Project, Repository
from ai_council_shared.content_hash import convention_content_hash
from ai_council_shared.export import (
    ExportRepository,
    ExportSource,
    ParsedBundle,
    RawConvention,
    RawKnowledgeEntry,
    build_export_envelope,
)
from rag_service.copy_project_selection import (
    CopyOutcome,
    CopyPreview,
    CopySelection,
    CopySelectionError,
    copy_selection,
    preview_selection_copy,
)
from rag_service.export_project_knowledge import ExportResult
from rag_service.import_project_knowledge import ImportResult, ImportServices

SRC = "src-pid"
TGT = "tgt-pid"

CONV_A = f"{SRC}::convention/a"
CONV_B = f"{SRC}::convention/b"
KN_X = f"{SRC}::knowledge/note/x"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _conv(fqn: str, name: str) -> RawConvention:
    return RawConvention(
        fqn=fqn, name=name, description="d", severity="must",
        category="architecture", binding_conditions="", scope="entity",
        enabled="true", author_ids="[]",
        created_at="2026-04-01T10:00:00Z", updated_at="2026-04-01T10:00:00Z",
        is_draft="", draft_owner_id="", bindings=[],
    )


def _kn(fqn: str, title: str) -> RawKnowledgeEntry:
    return RawKnowledgeEntry(
        fqn=fqn, type="note", title=title, content="c", format="markdown",
        tags="[]", affected_patterns="[]", author_ids="[]",
        created_at="2026-04-01T10:00:00Z", updated_at="2026-04-01T10:00:00Z",
        deleted_at="", is_draft="", draft_owner_id="", documents=[],
    )


def _bundle(
    conventions: list[RawConvention] | None = None,
    repositories: tuple[ExportRepository, ...] = (),
) -> bytes:
    return build_export_envelope(
        source=ExportSource(
            project_id=SRC, project_name="Src", canonical_url="local://src",
            repositories=repositories,
        ),
        exporter_mode="user_export", exporter_version="0.1.0",
        exported_at=datetime(2026, 4, 20, 12, 0, 0, tzinfo=UTC),
        conventions=[_conv(CONV_A, "A"), _conv(CONV_B, "B")] if conventions is None else conventions,
        knowledge_entries=[_kn(KN_X, "X")],
        author_resolver=lambda ids: dict.fromkeys(ids, ""),
    )


def _conv_body_hash() -> str:
    """Body hash of the conventions ``_conv`` builds — what the target node
    would carry if it held the very same rule."""
    return convention_content_hash(
        name="A", description="d", severity="must",
        category="architecture", scope="entity", binding_conditions=None,
    )


def _classify_record(
    source_fqn: str, target_fqn: str, kind: str,
    *, present: bool, existing_source_fqn: str = "", existing_label: str = "",
    existing_content_hash: str = "",
) -> dict[str, Any]:
    """One row as graph-service's ClassifyImportTargets answers (AF-124).

    Typed booleans, not the "true"/"false" strings the generic Query RPC used to
    JSON-encode into every value — the domain owns this projection now, so the
    caller reads what the graph said rather than a stringified copy of it.
    ``kind`` rides along for the fixture's own bookkeeping; the RPC does not
    return it, and the classifier looks it up from the candidate instead.
    """
    return {
        "source_fqn": source_fqn,
        "target_fqn": target_fqn,
        "occupied": present,
        "existing_source_fqn": existing_source_fqn,
        "existing_content_hash": existing_content_hash,
        "existing_label": existing_label,
    }


def _services(records: list[dict[str, Any]], repositories: tuple[str, ...] = ()) -> ImportServices:
    """Graph stub whose classify RPC returns the given rows; state stub naming the target's repositories."""
    graph = MagicMock()
    graph.classify_import_targets = AsyncMock(
        return_value=DomainJsonResponse(
            json_payload=json.dumps({"targets": records}),
        ),
    )
    # A target with no analysed code settles nothing the bundle cannot (`CountPatternReach`).
    graph.count_pattern_reach = AsyncMock(return_value=CountPatternReachResponse(holds_code=False))
    state = MagicMock()
    state.get_project = AsyncMock(return_value=GetProjectResponse(
        project=Project(id=TGT, repositories=[Repository(name=n) for n in repositories]),
    ))
    return ImportServices(graph=lambda: (graph, MagicMock()), state=lambda: (state, MagicMock()))


def _selection(
    conventions: list[str], knowledge: list[str] | None = None, overwrite: list[str] | None = None,
    *, source: str = SRC, target: str = TGT,
) -> CopySelection:
    return CopySelection(
        source_project_id=source, target_project_id=target,
        convention_fqns=conventions, knowledge_fqns=knowledge or [],
        overwrite_source_fqns=overwrite or [],
    )


async def _preview(selection: CopySelection, services: ImportServices) -> CopyPreview:
    return await preview_selection_copy(selection, services=services)


async def _copy(selection: CopySelection, services: ImportServices) -> CopyOutcome:
    return await copy_selection(selection, services=services)


def _patch_export(monkeypatch: pytest.MonkeyPatch, bundle: bytes | None = None) -> dict[str, Any]:
    """Stub export to return a real bundle; capture the filter args."""
    captured: dict[str, Any] = {}

    async def fake_export(project_id: str, **kwargs: Any) -> ExportResult:
        captured["project_id"] = project_id
        captured["convention_fqns"] = kwargs.get("convention_fqns")
        captured["knowledge_fqns"] = kwargs.get("knowledge_fqns")
        return ExportResult(
            bundle=bundle or _bundle(), convention_count=2, knowledge_entry_count=1,
        )

    monkeypatch.setattr(
        "rag_service.copy_project_selection.export_project_knowledge",
        fake_export,
    )
    return captured


def _patch_import(
    monkeypatch: pytest.MonkeyPatch,
    *,
    adopted_conventions: int = 0,
    unchanged_conventions: int = 0,
) -> dict[str, Any]:
    """Stub import; capture the on_conflict policy it receives.

    ``adopted_conventions`` / ``unchanged_conventions`` let a test say what the
    GRAPH decided (only it can see the target node's body), which is what the
    copy layer's counters are derived from.
    """
    captured: dict[str, Any] = {
        "adopted_conventions": adopted_conventions,
        "unchanged_conventions": unchanged_conventions,
    }

    async def fake_import(**kwargs: Any) -> ImportResult:
        captured["policy"] = kwargs.get("on_conflict_by_source_fqn")
        captured["bundle"] = kwargs.get("bundle")
        policy = kwargs.get("on_conflict_by_source_fqn") or {}
        overwrites = sum(1 for v in policy.values() if v == "overwrite")

        # Model the real pipeline: the bundle carries 2 conventions + 1
        # knowledge entry, and everything the policy does not SKIP is dispatched
        # to graph-service and counted in ``imported_*``.  The copy layer derives
        # ``copied`` from those counts, so a fake that under-reports them would
        # silently validate the wrong arithmetic.
        def _skips(prefix: str) -> int:
            return sum(
                1 for k, v in policy.items() if v == "skip" and prefix in k
            )

        skips_conv = _skips("::convention/")
        skips_kn = _skips("::knowledge/")
        return ImportResult(
            imported_conventions=2 - skips_conv,
            imported_knowledge=1 - skips_kn,
            renamed_conventions=0, renamed_knowledge=0,
            placeholder_users_created=0, missing_authors=0,
            relinked_conventions=2, convention_links=3, relinked_knowledge=1, knowledge_links=4,
            indexed_knowledge=1, index_failures=0,
            overwritten_conventions=overwrites, overwritten_knowledge=0,
            skipped_conventions=skips_conv, skipped_knowledge=skips_kn,
            adopted_conventions=captured.get("adopted_conventions", 0),
            unchanged_conventions=captured.get("unchanged_conventions", 0),
        )

    monkeypatch.setattr(
        "rag_service.copy_project_selection.import_project_knowledge",
        fake_import,
    )
    return captured


# A → foreign conflict, B → clean, X → own copy.
def _default_records() -> list[dict[str, Any]]:
    return [
        _classify_record(
            CONV_A, f"{TGT}::convention/a", "convention",
            present=True, existing_source_fqn="other::convention/a",
            existing_label="Existing A",
        ),
        _classify_record(
            CONV_B, f"{TGT}::convention/b", "convention", present=False,
        ),
        _classify_record(
            KN_X, f"{TGT}::knowledge/note/x", "knowledge",
            present=True, existing_source_fqn=KN_X, existing_label="X old",
        ),
    ]


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestValidation:
    async def test_self_copy_rejected(self) -> None:
        with pytest.raises(CopySelectionError, match="itself"):
            await _preview(_selection(["p::convention/a"], source="p", target="p"), _services([]))

    async def test_empty_selection_rejected(self) -> None:
        with pytest.raises(CopySelectionError, match="empty"):
            await _copy(_selection([]), _services([]))


# ---------------------------------------------------------------------------
# Dry-run classification
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestDryRun:
    async def test_partitions_clean_own_conflict(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _patch_export(monkeypatch)
        services = _services(_default_records())

        result = await _preview(_selection([CONV_A, CONV_B], [KN_X]), services)

        assert [c.source_fqn for c in result.conflicts] == [CONV_A]
        assert result.conflicts[0].existing_label == "Existing A"
        assert result.clean_source_fqns == [CONV_B]
        assert result.own_copy_source_fqns == [KN_X]

    async def test_export_filtered_to_selection(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        captured = _patch_export(monkeypatch)
        services = _services(_default_records())

        await _preview(_selection([CONV_A, CONV_B], [KN_X]), services)
        # Explicit sets (not None) so export copies only the selection.
        assert captured["convention_fqns"] == {CONV_A, CONV_B}
        assert captured["knowledge_fqns"] == {KN_X}


# ---------------------------------------------------------------------------
# Execute — conflict policy
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestExecute:
    async def test_approved_conflict_overwrites_others_default(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _patch_export(monkeypatch)
        captured = _patch_import(monkeypatch)
        services = _services(_default_records())

        result = await _copy(_selection([CONV_A, CONV_B], [KN_X], overwrite=[CONV_A]), services)

        # Only the foreign conflict gets a policy entry; clean/own default
        # to "rename" (absent from the map).
        assert captured["policy"] == {CONV_A: "overwrite"}
        assert result.copied == 1  # B (clean)
        assert result.updated == 1  # X (own copy)
        assert result.overwritten == 1  # A (approved)
        assert result.skipped == 0
        # The import's own answer travels with the copy's: what was bound, what was indexed.
        assert result.imported.convention_links == 3
        assert result.imported.knowledge_links == 4
        assert result.imported.indexed_knowledge == 1

    async def test_unapproved_conflict_is_skipped(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _patch_export(monkeypatch)
        captured = _patch_import(monkeypatch)
        services = _services(_default_records())

        result = await _copy(_selection([CONV_A, CONV_B], [KN_X]), services)  # A not approved

        assert captured["policy"] == {CONV_A: "skip"}
        assert result.overwritten == 0
        assert result.skipped == 1


# ---------------------------------------------------------------------------
# Selective export filter (pure)
# ---------------------------------------------------------------------------


class TestFilterSubgraph:
    def test_keeps_only_requested_fqns(self) -> None:
        from ai_council_shared.export import SubgraphExportResult
        from rag_service.export_project_knowledge import _filter_subgraph

        sg = SubgraphExportResult(
            conventions=[_conv(CONV_A, "A"), _conv(CONV_B, "B")],
            knowledge_entries=[_kn(KN_X, "X"), _kn(f"{SRC}::knowledge/note/y", "Y")],
        )
        out = _filter_subgraph(sg, {CONV_A}, {f"{SRC}::knowledge/note/y"})
        assert [c.fqn for c in out.conventions] == [CONV_A]
        assert [k.fqn for k in out.knowledge_entries] == [f"{SRC}::knowledge/note/y"]

    def test_none_means_all_empty_means_none(self) -> None:
        from ai_council_shared.export import SubgraphExportResult
        from rag_service.export_project_knowledge import _filter_subgraph

        sg = SubgraphExportResult(
            conventions=[_conv(CONV_A, "A"), _conv(CONV_B, "B")],
            knowledge_entries=[_kn(KN_X, "X")],
        )
        # None → all conventions kept; empty set → no knowledge kept.
        out = _filter_subgraph(sg, None, set())
        assert len(out.conventions) == 2
        assert out.knowledge_entries == []


# ---------------------------------------------------------------------------
# Body-hash identity: same name + same body is not a conflict
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestIdenticalEntries:
    async def test_same_name_same_body_is_not_a_conflict(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The target holds a rule with the same name AND the same text — a
        locally authored copy of the very thing being copied.  Asking the user
        to resolve it would be asking them to choose between two identical
        entries; forking it (the old name-only behaviour) would leave the target
        with two copies of one rule.
        """
        _patch_export(monkeypatch)
        _patch_import(monkeypatch)
        records = [
            _classify_record(
                CONV_A, f"{TGT}::convention/a", "convention",
                present=True, existing_source_fqn="",  # locally authored
                existing_content_hash=_conv_body_hash(),
                existing_label="A",
            ),
        ]
        result = await _preview(_selection([CONV_A]), _services(records))

        assert result.conflicts == []
        assert result.identical_source_fqns == [CONV_A]
        assert result.clean_source_fqns == []
        assert result.own_copy_source_fqns == []

    async def test_same_name_different_body_is_still_a_conflict(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Adoption must not swallow a real conflict: a same-name rule whose
        text differs is somebody's work and still needs the user's decision.
        """
        _patch_export(monkeypatch)
        _patch_import(monkeypatch)
        records = [
            _classify_record(
                CONV_A, f"{TGT}::convention/a", "convention",
                present=True, existing_source_fqn="",
                existing_content_hash="hash-of-a-different-rule",
                existing_label="A (theirs)",
            ),
        ]
        result = await _preview(_selection([CONV_A]), _services(records))

        assert result.identical_source_fqns == []
        assert [c.source_fqn for c in result.conflicts] == [CONV_A]

    async def test_execute_counts_adopted_and_unchanged_from_the_graph(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """``copied`` is derived, not guessed: a "clean" candidate can still be
        ADOPTED when the target holds a knowledge twin under a different UUID —
        something the preview cannot see, so counting the preview's clean list
        as "copied" would double-count it.
        """
        _patch_export(monkeypatch)
        _patch_import(monkeypatch, adopted_conventions=1, unchanged_conventions=1)
        # A → identical (adopted), B → clean, X → own copy (reported unchanged).
        records = [
            _classify_record(
                CONV_A, f"{TGT}::convention/a", "convention",
                present=True, existing_source_fqn="",
                existing_content_hash=_conv_body_hash(), existing_label="A",
            ),
            _classify_record(
                CONV_B, f"{TGT}::convention/b", "convention", present=False,
            ),
            _classify_record(
                KN_X, f"{TGT}::knowledge/note/x", "knowledge",
                present=True, existing_source_fqn=KN_X, existing_label="X",
            ),
        ]
        result = await _copy(_selection([CONV_A, CONV_B], [KN_X]), _services(records))

        assert result.adopted == 1
        assert result.unchanged == 1
        # Own copy X had nothing to write, so it is unchanged — NOT "updated".
        assert result.updated == 0
        # 3 dispatched − 1 own − 1 adopted = 1 genuinely new entry (B).
        assert result.copied == 1
        assert result.overwritten == 0
        assert result.skipped == 0


# ---------------------------------------------------------------------------
# Repository names: the selection is read in the target's names before it is compared
# ---------------------------------------------------------------------------

_KEYCLOAK = (ExportRepository(name="keycloak", canonical_url="https://github.com/keycloak/keycloak.git"),)
_PATTERN = {"operator": "AND", "conditions": [{"type": "fqn_match", "pattern": "file/keycloak/services/"}]}
_RENAMED = {"operator": "AND", "conditions": [{"type": "fqn_match", "pattern": "file/keycloak-bench/services/"}]}


def _rule_naming_keycloak() -> RawConvention:
    return dataclasses.replace(
        _conv(CONV_A, "A"),
        binding_conditions=json.dumps(_PATTERN),
        bindings=[f"{SRC}::file/keycloak/services/Auth.java"],
    )


def _hash(conditions: dict[str, Any]) -> str:
    return convention_content_hash(
        name="A", description="d", severity="must",
        category="architecture", scope="entity", binding_conditions=conditions,
    )


@pytest.mark.asyncio
class TestTheSelectionIsReadInTheTargetsNames:
    async def test_a_rule_already_in_the_target_under_its_repository_s_name_is_identical(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The target holds this rule as an earlier import wrote it — in `keycloak-bench`'s names.

        Compared in the source's names, the bodies differ and the person is asked to resolve a
        conflict with the rule's own copy.
        """
        _patch_export(monkeypatch, _bundle([_rule_naming_keycloak()], _KEYCLOAK))
        records = [_classify_record(
            CONV_A, f"{TGT}::convention/a", "convention", present=True,
            existing_content_hash=_hash(_RENAMED), existing_label="A",
        )]
        preview = await _preview(_selection([CONV_A]), _services(records, ("keycloak-bench",)))
        assert preview.conflicts == []
        assert preview.identical_source_fqns == [CONV_A]
        assert preview.repository_renames == {"keycloak": "keycloak-bench"}
        assert preview.unmapped_repositories == ()

    async def test_the_copy_hands_the_import_the_translated_bundle(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _patch_export(monkeypatch, _bundle([_rule_naming_keycloak()], _KEYCLOAK))
        captured = _patch_import(monkeypatch)
        records = [_classify_record(CONV_A, f"{TGT}::convention/a", "convention", present=False)]
        await _copy(_selection([CONV_A]), _services(records, ("keycloak-bench",)))
        bundle: ParsedBundle = captured["bundle"]
        assert bundle.conventions[0].binding_conditions == _RENAMED

    async def test_a_repository_the_target_cannot_be_matched_to_is_named_in_the_preview(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _patch_export(monkeypatch, _bundle([_rule_naming_keycloak()], _KEYCLOAK))
        records = [_classify_record(CONV_A, f"{TGT}::convention/a", "convention", present=False)]
        preview = await _preview(_selection([CONV_A]), _services(records, ("alpha", "beta")))
        assert preview.unmapped_repositories == ("keycloak",)
        assert preview.repository_renames == {}
