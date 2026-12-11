"""Contract tests: Qdrant payload field consistency between writers and readers.

These tests verify that field names used by services writing to Qdrant
(analysis-worker) match field names read by consuming services (rag-service).

Without these tests, a rename on one side silently breaks the other — unit
tests pass because their fakes mirror the (incorrect) reader code, not the
actual stored data.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# Contracts: explicit field-name agreements between writer and reader
# ---------------------------------------------------------------------------

class TestQdrantFixedMetadataFields:
    """Contract 1: storage.py always adds `project_id` and `label` to every
    Qdrant point metadata — all readers may depend on these."""

    WRITER = ROOT / "services/analysis-worker/src/analysis_worker/storage.py"

    def test_writer_adds_project_id_and_label(self) -> None:
        source = self.WRITER.read_text()
        # _store_vectors() must set metadata["project_id"] and metadata["label"]
        assert 'metadata["project_id"]' in source or "metadata['project_id']" in source, (
            "storage._store_vectors() must set metadata['project_id'] on every Qdrant point"
        )
        assert 'metadata["label"]' in source or "metadata['label']" in source, (
            "storage._store_vectors() must set metadata['label'] on every Qdrant point"
        )


class TestQdrantCollectionRouting:
    """Contract 2: LABEL_TO_COLLECTION in storage.py must cover all
    VECTORIZABLE_LABELS."""

    def test_all_vectorizable_labels_have_collection(self) -> None:
        from analysis_worker.storage import LABEL_TO_COLLECTION, VECTORIZABLE_LABELS

        missing = VECTORIZABLE_LABELS - set(LABEL_TO_COLLECTION.keys())
        assert not missing, (
            f"VECTORIZABLE_LABELS without collection mapping: {missing}. "
            "Add them to LABEL_TO_COLLECTION in storage.py."
        )


class TestEnforcementReaderUsesCorrectFields:
    """Contract 3: rag-service enforcement handlers must read Qdrant metadata
    using the field names that storage.py actually writes.

    The bug this prevents: rag-service reads `node_type` but Qdrant stores
    `label` (the exact bug found 2026-04-11).
    """

    READER = ROOT / "services/rag-service/src/rag_service/enforcement.py"
    KNOWLEDGE_WRITER = (
        ROOT / "services/rag-service/src/rag_service/knowledge_index.py"
    )

    # Fields that storage.py guarantees in every point's metadata.
    GUARANTEED_FIELDS = {"project_id", "label"}
    # Aliases for the CODE-ENTITY type that must never appear in a reader's
    # ``.get()``. ``type`` is deliberately absent: it is not an alias for
    # ``label``, it is the knowledge collection's own field, and
    # ``test_the_knowledge_collections_type_field_is_real`` below holds it to
    # the writer that produces it. This list once contained it, and the ban
    # went stale the moment enforcement.py started reading a second KIND of
    # collection (AF-144): a correct read of the knowledge collection's
    # ``type`` turned the gate red, which is how a guard teaches people to
    # weaken it rather than to look.
    FORBIDDEN_ALIASES = {"node_type", "entity_type"}

    def test_reader_uses_label_not_node_type(self) -> None:
        """Readers must use metadata['label'], never metadata['node_type']."""
        source = self.READER.read_text()
        # Find all r.metadata.get("...") or metadata.get("...") patterns
        metadata_gets = re.findall(
            r'\.metadata\.get\(["\'](\w+)["\']',
            source,
        )
        for field in metadata_gets:
            assert field not in self.FORBIDDEN_ALIASES, (
                f"enforcement.py reads metadata['{field}'] but Qdrant stores "
                f"'label'. Use metadata.get('label') instead."
            )

    def test_the_knowledge_collections_type_field_is_real(self) -> None:
        """``type`` is allowed in the reader BECAUSE the writer writes it.

        Without this the allowance above is a comment, and a comment is not a
        contract: if the knowledge indexer ever renamed the field, nothing
        would notice that enforcement.py still asks for the old one.
        """
        writer = self.KNOWLEDGE_WRITER.read_text()
        assert '"type": entry_type' in writer, (
            "knowledge_index.py no longer writes metadata['type'] — "
            "enforcement.py reads it, and FORBIDDEN_ALIASES lets it through "
            "on that basis. Fix both together."
        )

    def test_filter_uses_label_not_node_type(self) -> None:
        """Qdrant filter dicts must use 'label', not 'node_type'."""
        source = self.READER.read_text()
        # Find filter dict assignments like f["node_type"] = ...
        filter_keys = re.findall(
            r'f\[["\'](\w+)["\']\]\s*=',
            source,
        )
        for key in filter_keys:
            assert key not in self.FORBIDDEN_ALIASES, (
                f"enforcement.py uses filter key '{key}' but Qdrant payload "
                f"field is 'label'. Fix _build_filter()."
            )


class TestAssemblerReaderFields:
    """Contract 4: rag-service assembler reads Qdrant payload using correct
    field names."""

    READER = ROOT / "services/rag-service/src/rag_service/assembler.py"

    def test_assembler_does_not_use_forbidden_aliases(self) -> None:
        source = self.READER.read_text()
        forbidden = {"node_type"}
        payload_gets = re.findall(
            r'payload\.get\(["\'](\w+)["\']',
            source,
        )
        for field in payload_gets:
            assert field not in forbidden, (
                f"assembler.py reads payload['{field}'] but Qdrant stores 'label'."
            )


class TestQdrantKnowledgeContract:
    """Contract 5: knowledge entries written to architecture_insights must
    have fqn accessible via result.fqn."""

    CURATE = ROOT / "services/rag-service/src/rag_service/curate.py"

    def test_curate_reads_fqn_from_result(self) -> None:
        if not self.CURATE.exists():
            pytest.skip("curate.py not found")
        source = self.CURATE.read_text()
        # Curate must access fqn from search results
        assert "fqn" in source, "curate.py must read fqn from knowledge search results"
