"""Contract tests: Neo4j property consistency between analysis layers.

These tests verify that properties written by one layer's plugins are present
when another layer reads them.  Without these tests, a property rename in L3
silently breaks L9 quality scoring — unit tests pass because fakes mirror the
reader expectations, not the actual writer output.

Approach: import writer and reader code, extract property names by inspecting
the source or module constants, and assert reader fields ⊆ writer fields.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PLUGINS = ROOT / "packages/analysis-plugins/src/ai_council_plugins"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _extract_properties_from_source(path: Path, pattern: str) -> set[str]:
    """Extract property key names matching a regex pattern from source."""
    if not path.exists():
        return set()
    source = path.read_text()
    return set(re.findall(pattern, source))


def _extract_properties_access(path: Path) -> set[str]:
    """Extract n.properties["key"] and n.properties.get("key") accesses."""
    source = path.read_text()
    bracket = set(re.findall(r'\.properties\["(\w+)"\]', source))
    get_calls = set(re.findall(r'\.properties\.get\(["\'](\w+)["\']', source))
    return bracket | get_calls


def _extract_metadata_access(path: Path) -> set[str]:
    """Extract l*.metadata.get("key") accesses."""
    source = path.read_text()
    return set(re.findall(r'\.metadata\.get\(["\'](\w+)["\']', source))


# ---------------------------------------------------------------------------
# Contract 6: L1 Structure → consumers (L2, L3, L4, L8, rag-service)
# ---------------------------------------------------------------------------

class TestL1StructureContract:
    """L1 plugins write node properties; downstream layers and rag-service
    read them.  Key fields: name, file_path, signature, start_line, end_line."""

    L3_PYTHON = PLUGINS / "l3_metrics/python.py"

    # Fields that L3 writes on Function nodes (superset of L1)
    L3_FUNCTION_REQUIRED = {"name", "file_path", "start_line", "end_line", "signature"}

    def test_l3_writes_required_function_fields(self) -> None:
        """L3 must write fields that downstream layers depend on."""
        if not self.L3_PYTHON.exists():
            pytest.skip("L3 python plugin not found")
        source = self.L3_PYTHON.read_text()
        for field in self.L3_FUNCTION_REQUIRED:
            assert f'"{field}"' in source, (
                f"L3 python.py does not write '{field}' to Function nodes. "
                "Downstream layers (L8, L9, rag-service) depend on it."
            )


# ---------------------------------------------------------------------------
# Contract 7: L2 Dependencies → L9 Quality
# ---------------------------------------------------------------------------

class TestL2ToL9CouplingContract:
    """L9 quality reads coupling metrics from L2 PythonPackage nodes.

    L9 accesses: properties["afferent_coupling"], properties["efferent_coupling"],
    properties["instability"], properties.get("abstractness").
    L2 must write all of these.
    """

    L2_PYTHON = PLUGINS / "l2_dependencies/python.py"
    L9_COMMON = PLUGINS / "l9_quality/common.py"

    # Properties that L9 reads from L2 nodes (bracket access = hard dependency)
    L9_READS_FROM_L2 = {"afferent_coupling", "efferent_coupling", "instability"}

    def test_l9_required_fields_exist_in_l2_writer(self) -> None:
        if not self.L2_PYTHON.exists() or not self.L9_COMMON.exists():
            pytest.skip("L2 or L9 plugin not found")
        l2_source = self.L2_PYTHON.read_text()
        for field in self.L9_READS_FROM_L2:
            assert f'"{field}"' in l2_source, (
                f"L9 reads properties['{field}'] from L2 nodes, but L2 "
                f"python.py does not write it. This will cause KeyError at runtime."
            )

    def test_l9_actually_reads_coupling_fields(self) -> None:
        """Guard: verify L9 still reads these fields (detect if L9 changed)."""
        if not self.L9_COMMON.exists():
            pytest.skip("L9 not found")
        accessed = _extract_properties_access(self.L9_COMMON)
        for field in self.L9_READS_FROM_L2:
            assert field in accessed, (
                f"L9 no longer reads properties['{field}']. "
                "Update this contract if the dependency was intentionally removed."
            )


# ---------------------------------------------------------------------------
# Contract 8: L3 Metrics → L9 Quality
# ---------------------------------------------------------------------------

class TestL3ToL9MetricsContract:
    """L9 reads cyclomatic_complexity from L3 Function nodes."""

    L3_PYTHON = PLUGINS / "l3_metrics/python.py"
    L9_COMMON = PLUGINS / "l9_quality/common.py"

    L9_READS_FROM_L3 = {"cyclomatic_complexity"}

    def test_l3_writes_complexity_fields(self) -> None:
        if not self.L3_PYTHON.exists():
            pytest.skip("L3 not found")
        source = self.L3_PYTHON.read_text()
        for field in self.L9_READS_FROM_L3:
            assert f'"{field}"' in source, (
                f"L9 reads properties['{field}'] from Function nodes written "
                f"by L3, but L3 python.py does not write it."
            )

    def test_l9_actually_reads_complexity(self) -> None:
        if not self.L9_COMMON.exists():
            pytest.skip("L9 not found")
        accessed = _extract_properties_access(self.L9_COMMON)
        assert "cyclomatic_complexity" in accessed


# ---------------------------------------------------------------------------
# Contract 9: L4 Architecture → rag-service / mcp-server
# ---------------------------------------------------------------------------

class TestL4ArchitectureContract:
    """L4 writes ArchGroup nodes read by rag-service and mcp-server."""

    L4_COMMON = PLUGINS / "l4_architecture/common.py"

    EXPECTED_FIELDS = {"name"}

    def test_l4_writes_expected_fields(self) -> None:
        if not self.L4_COMMON.exists():
            pytest.skip("L4 not found")
        source = self.L4_COMMON.read_text()
        for field in self.EXPECTED_FIELDS:
            assert f'"{field}"' in source, (
                f"L4 must write '{field}' on ArchGroup nodes."
            )


# ---------------------------------------------------------------------------
# Contract 10: L8 Smells → L9 Quality
# ---------------------------------------------------------------------------

class TestL8ToL9SmellsContract:
    """L9 reads smell_type from L8 ArchSmell/CodeSmell nodes."""

    L8_COMMON = PLUGINS / "l8_smells/common.py"
    L9_COMMON = PLUGINS / "l9_quality/common.py"

    # smell_type values that L9 checks for explicitly
    L9_EXPECTED_SMELL_TYPES = {
        "cyclic_dependency",
        "layer_violation",
        "god_class",
        "long_method",
    }

    def test_l8_writes_smell_type(self) -> None:
        if not self.L8_COMMON.exists():
            pytest.skip("L8 not found")
        source = self.L8_COMMON.read_text()
        assert '"smell_type"' in source, "L8 must write 'smell_type' on smell nodes"
        assert '"category"' in source, "L8 must write 'category' on smell nodes"
        assert '"severity"' in source, "L8 must write 'severity' on smell nodes"

    def test_l9_reads_smell_type(self) -> None:
        if not self.L9_COMMON.exists():
            pytest.skip("L9 not found")
        accessed = _extract_properties_access(self.L9_COMMON)
        assert "smell_type" in accessed, "L9 must read smell_type from L8 nodes"

    def test_l9_expected_smell_types_exist_in_l8(self) -> None:
        """L9 compares smell_type against specific string values.
        L8 must produce those exact values."""
        if not self.L8_COMMON.exists():
            pytest.skip("L8 not found")
        source = self.L8_COMMON.read_text()
        for smell_type in self.L9_EXPECTED_SMELL_TYPES:
            assert f'"{smell_type}"' in source, (
                f"L9 checks for smell_type='{smell_type}' but L8 "
                f"common.py does not define it."
            )


# ---------------------------------------------------------------------------
# Contract 11: L9 Quality nodes → mcp-server / rag-service
# ---------------------------------------------------------------------------

class TestL9QualityOutputContract:
    """L9 writes QualityAssessment nodes with specific properties."""

    L9_COMMON = PLUGINS / "l9_quality/common.py"

    EXPECTED_FIELDS = {"attribute", "score"}

    def test_l9_writes_quality_fields(self) -> None:
        if not self.L9_COMMON.exists():
            pytest.skip("L9 not found")
        source = self.L9_COMMON.read_text()
        for field in self.EXPECTED_FIELDS:
            assert f'"{field}"' in source, (
                f"L9 must write '{field}' on QualityAssessment nodes."
            )


# ---------------------------------------------------------------------------
# Contract 12: LayerMetadata → storage.py incremental analysis
# ---------------------------------------------------------------------------

class TestLayerMetadataContract:
    """LayerMetadata nodes use content_hash for incremental skip logic.
    Both writer and reader must agree on field names."""

    STORAGE = ROOT / "services/analysis-worker/src/analysis_worker/storage.py"

    REQUIRED_FIELDS = {"content_hash", "layer"}

    def test_storage_reads_and_writes_layer_metadata_fields(self) -> None:
        source = self.STORAGE.read_text()
        for field in self.REQUIRED_FIELDS:
            assert f'"{field}"' in source, (
                f"storage.py must use '{field}' for LayerMetadata nodes."
            )
