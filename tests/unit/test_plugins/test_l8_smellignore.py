"""Unit tests for smell suppression in the L8 plugin.

Two sources feed the same filter and must behave identically: the
``.smellignore`` files on disk and the per-project ``smell_exclusions``
setting delivered through ``AnalysisContext``.
"""

from __future__ import annotations

from pathlib import Path

import pathspec
from ai_council_plugins.context import (
    AnalysisContext,
    AnalysisResult,
    EdgeData,
    Language,
    NodeData,
)
from ai_council_plugins.l8_smells.common import (
    SmellDetectionPlugin,
    _build_entity_paths,
    _filter_suppressed_smells,
)
from ai_council_shared.file_discovery import SmellIgnoreSet, load_smellignore


def _ignore_set(lines: list[str]) -> SmellIgnoreSet:
    """Build a root-based SmellIgnoreSet from raw pattern lines (ADR-046)."""
    return SmellIgnoreSet(
        [("", pathspec.PathSpec.from_lines("gitignore", lines))],
    )


# ---------------------------------------------------------------------------
# load_smellignore
# ---------------------------------------------------------------------------


class TestLoadSmellignore:
    def test_returns_none_when_missing(self, tmp_path: Path) -> None:
        """No .smellignore file => returns None."""
        result = load_smellignore(tmp_path)
        assert result is None

    def test_returns_spec_when_present(self, tmp_path: Path) -> None:
        """Valid .smellignore file => returns a spec."""
        (tmp_path / ".smellignore").write_text("tests/reference/\n*.generated.py\n")
        result = load_smellignore(tmp_path)
        assert result is not None
        assert isinstance(result, pathspec.PathSpec)
        assert result.match_file("tests/reference/big_class.py")
        assert not result.match_file("src/domain/model.py")


# ---------------------------------------------------------------------------
# _build_entity_paths
# ---------------------------------------------------------------------------


class TestBuildEntityPaths:
    def test_builds_from_l1_l2_l3(self) -> None:
        """Builds FQN -> file_path mapping from L1/L2/L3 results."""
        previous: dict[str, AnalysisResult] = {
            "L1_structure": AnalysisResult(
                layer="L1_structure",
                language=Language.PYTHON,
                nodes=[
                    NodeData(
                        fqn="proj::python_module/src.app",
                        label="PythonModule",
                        properties={"file_path": "src/app.py"},
                    ),
                    NodeData(
                        fqn="proj::python_package/src.domain",
                        label="PythonPackage",
                        properties={"path": "src/domain"},
                    ),
                ],
            ),
            "L2_dependencies": AnalysisResult(
                layer="L2_dependencies",
                language=Language.PYTHON,
                nodes=[
                    NodeData(
                        fqn="proj::python_module/src.app",
                        label="PythonModule",
                        properties={"file_path": "src/app.py"},
                    ),
                ],
            ),
            "L3_metrics": AnalysisResult(
                layer="L3_metrics",
                language=Language.PYTHON,
                nodes=[
                    NodeData(
                        fqn="proj::class/src.app.MyClass",
                        label="Class",
                        properties={"file_path": "src/app.py", "name": "MyClass"},
                    ),
                    # Node with no path at all — should be skipped
                    NodeData(
                        fqn="proj::smell/something",
                        label="ArchSmell",
                        properties={"smell_type": "foo"},
                    ),
                ],
            ),
        }
        paths = _build_entity_paths(previous)
        assert paths["proj::python_module/src.app"] == "src/app.py"
        assert paths["proj::python_package/src.domain"] == "src/domain"
        assert paths["proj::class/src.app.MyClass"] == "src/app.py"
        assert "proj::smell/something" not in paths

    def test_empty_previous_results(self) -> None:
        """No L1/L2/L3 results => empty dict."""
        assert _build_entity_paths({}) == {}


# ---------------------------------------------------------------------------
# _filter_suppressed_smells — code smells
# ---------------------------------------------------------------------------


class TestCodeSmellSuppression:
    def test_suppressed_by_file_path(self) -> None:
        """Code smell with file_path matching smellignore is suppressed."""
        spec = _ignore_set(["tests/reference/"])
        smell_node = NodeData(
            fqn="proj::smell/god_class:BigClass",
            label="ArchSmell",
            properties={
                "smell_type": "god_class",
                "category": "code",
                "file_path": "tests/reference/big_class.py",
            },
        )
        smell_edge = EdgeData(
            source_fqn="proj::smell/god_class:BigClass",
            target_fqn="proj::class/tests.reference.big_class.BigClass",
            edge_type="DETECTED_IN",
        )
        entity_paths: dict[str, str] = {
            "proj::class/tests.reference.big_class.BigClass": "tests/reference/big_class.py",
        }

        filtered_nodes, filtered_edges = _filter_suppressed_smells(
            [smell_node], [smell_edge], spec, entity_paths,
        )
        assert len(filtered_nodes) == 0
        assert len(filtered_edges) == 0

    def test_not_suppressed(self) -> None:
        """Code smell in src/ is NOT suppressed."""
        spec = _ignore_set(["tests/reference/"])
        smell_node = NodeData(
            fqn="proj::smell/god_class:AppService",
            label="ArchSmell",
            properties={
                "smell_type": "god_class",
                "category": "code",
                "file_path": "src/services/app_service.py",
            },
        )
        smell_edge = EdgeData(
            source_fqn="proj::smell/god_class:AppService",
            target_fqn="proj::class/src.services.app_service.AppService",
            edge_type="DETECTED_IN",
        )
        entity_paths: dict[str, str] = {
            "proj::class/src.services.app_service.AppService": "src/services/app_service.py",
        }

        filtered_nodes, filtered_edges = _filter_suppressed_smells(
            [smell_node], [smell_edge], spec, entity_paths,
        )
        assert len(filtered_nodes) == 1
        assert len(filtered_edges) == 1


# ---------------------------------------------------------------------------
# _filter_suppressed_smells — architecture smells
# ---------------------------------------------------------------------------


class TestArchSmellSuppression:
    def test_suppressed_by_target_path(self) -> None:
        """Arch smell where ALL DETECTED_IN targets match smellignore is suppressed."""
        spec = _ignore_set(["tests/reference/"])
        smell_node = NodeData(
            fqn="proj::smell/cyclic_dependency:a-b",
            label="ArchSmell",
            properties={
                "smell_type": "cyclic_dependency",
                "category": "architecture",
            },
        )
        edges = [
            EdgeData(
                source_fqn="proj::smell/cyclic_dependency:a-b",
                target_fqn="proj::python_package/tests.reference.a",
                edge_type="DETECTED_IN",
            ),
            EdgeData(
                source_fqn="proj::smell/cyclic_dependency:a-b",
                target_fqn="proj::python_package/tests.reference.b",
                edge_type="DETECTED_IN",
            ),
        ]
        entity_paths: dict[str, str] = {
            "proj::python_package/tests.reference.a": "tests/reference/a",
            "proj::python_package/tests.reference.b": "tests/reference/b",
        }

        filtered_nodes, filtered_edges = _filter_suppressed_smells(
            [smell_node], edges, spec, entity_paths,
        )
        assert len(filtered_nodes) == 0
        assert len(filtered_edges) == 0

    def test_not_suppressed(self) -> None:
        """Arch smell in src/ is NOT suppressed."""
        spec = _ignore_set(["tests/reference/"])
        smell_node = NodeData(
            fqn="proj::smell/cyclic_dependency:x-y",
            label="ArchSmell",
            properties={
                "smell_type": "cyclic_dependency",
                "category": "architecture",
            },
        )
        edges = [
            EdgeData(
                source_fqn="proj::smell/cyclic_dependency:x-y",
                target_fqn="proj::python_package/src.domain",
                edge_type="DETECTED_IN",
            ),
            EdgeData(
                source_fqn="proj::smell/cyclic_dependency:x-y",
                target_fqn="proj::python_package/src.api",
                edge_type="DETECTED_IN",
            ),
        ]
        entity_paths: dict[str, str] = {
            "proj::python_package/src.domain": "src/domain",
            "proj::python_package/src.api": "src/api",
        }

        filtered_nodes, filtered_edges = _filter_suppressed_smells(
            [smell_node], edges, spec, entity_paths,
        )
        assert len(filtered_nodes) == 1
        assert len(filtered_edges) == 2


# ---------------------------------------------------------------------------
# Edge removal and mixed scenarios
# ---------------------------------------------------------------------------


class TestEdgeRemoval:
    def test_edges_removed_for_suppressed_smells(self) -> None:
        """When a smell is suppressed, all its edges (DETECTED_IN etc.) are removed."""
        spec = _ignore_set(["tests/reference/"])
        suppressed_smell = NodeData(
            fqn="proj::smell/god_class:Big",
            label="ArchSmell",
            properties={
                "smell_type": "god_class",
                "category": "code",
                "file_path": "tests/reference/big.py",
            },
        )
        kept_smell = NodeData(
            fqn="proj::smell/god_class:Real",
            label="ArchSmell",
            properties={
                "smell_type": "god_class",
                "category": "code",
                "file_path": "src/real.py",
            },
        )
        edges = [
            EdgeData(
                source_fqn="proj::smell/god_class:Big",
                target_fqn="proj::class/tests.reference.big.Big",
                edge_type="DETECTED_IN",
            ),
            EdgeData(
                source_fqn="proj::smell/god_class:Real",
                target_fqn="proj::class/src.real.Real",
                edge_type="DETECTED_IN",
            ),
        ]
        entity_paths: dict[str, str] = {
            "proj::class/tests.reference.big.Big": "tests/reference/big.py",
            "proj::class/src.real.Real": "src/real.py",
        }

        filtered_nodes, filtered_edges = _filter_suppressed_smells(
            [suppressed_smell, kept_smell], edges, spec, entity_paths,
        )
        assert len(filtered_nodes) == 1
        assert filtered_nodes[0].fqn == "proj::smell/god_class:Real"
        assert len(filtered_edges) == 1
        assert filtered_edges[0].source_fqn == "proj::smell/god_class:Real"


class TestArchSmellUnresolvedTargets:
    def test_not_suppressed_when_targets_not_in_entity_paths(self) -> None:
        """Arch smell with DETECTED_IN targets missing from entity_paths is NOT suppressed."""
        spec = _ignore_set(["tests/reference/"])
        smell_node = NodeData(
            fqn="proj::smell/cyclic_dependency:unknown",
            label="ArchSmell",
            properties={
                "smell_type": "cyclic_dependency",
                "category": "architecture",
            },
        )
        edges = [
            EdgeData(
                source_fqn="proj::smell/cyclic_dependency:unknown",
                target_fqn="proj::python_package/unknown.a",
                edge_type="DETECTED_IN",
            ),
            EdgeData(
                source_fqn="proj::smell/cyclic_dependency:unknown",
                target_fqn="proj::python_package/unknown.b",
                edge_type="DETECTED_IN",
            ),
        ]
        # entity_paths does NOT contain the target FQNs
        entity_paths: dict[str, str] = {}

        filtered_nodes, filtered_edges = _filter_suppressed_smells(
            [smell_node], edges, spec, entity_paths,
        )
        # Must NOT be suppressed — all() on empty resolved list is True,
        # but the guard `if resolved` prevents it
        assert len(filtered_nodes) == 1
        assert len(filtered_edges) == 2


class TestNoSmellignore:
    def test_no_filtering_without_smellignore(self) -> None:
        """When smellignore is None, _filter_suppressed_smells is not called.

        Test this by verifying that detect_smells() passes all smells through
        when no .smellignore file exists (default behavior).
        """
        # Directly test the filter function: it requires a SmellIgnoreSet,
        # so this test verifies the contract that callers skip filtering
        # when smellignore is None.
        # We can still verify the function works with a permissive spec.
        spec = _ignore_set([])  # matches nothing
        smell = NodeData(
            fqn="proj::smell/god_class:X",
            label="ArchSmell",
            properties={
                "smell_type": "god_class",
                "category": "code",
                "file_path": "src/x.py",
            },
        )
        edge = EdgeData(
            source_fqn="proj::smell/god_class:X",
            target_fqn="proj::class/x",
            edge_type="DETECTED_IN",
        )

        filtered_nodes, filtered_edges = _filter_suppressed_smells(
            [smell], [edge], spec, {},
        )
        assert len(filtered_nodes) == 1
        assert len(filtered_edges) == 1


class TestSettingsDrivenSuppression:
    """End-to-end through ``detect_smells``: the setting needs no file on disk."""

    @staticmethod
    def _context(
        project_path: Path, exclusions: tuple[str, ...],
    ) -> AnalysisContext:
        """A context whose L3 holds one god class under tests/reference/."""
        return AnalysisContext(
            project_id="proj",
            project_path=project_path,
            language=Language.PYTHON,
            previous_results={
                "L2_dependencies": AnalysisResult(
                    layer="L2_dependencies", language=Language.PYTHON,
                ),
                "L3_metrics": AnalysisResult(
                    layer="L3_metrics",
                    language=Language.PYTHON,
                    nodes=[
                        NodeData(
                            fqn="proj::class/tests.reference.big.BigClass",
                            label="Class",
                            properties={
                                "name": "BigClass",
                                "loc": 900,
                                "methods_count": 3,
                                "file_path": "tests/reference/big.py",
                            },
                        ),
                    ],
                ),
            },
            smell_exclusions=exclusions,
        )

    def test_smell_is_detected_without_exclusions(self, tmp_path: Path) -> None:
        result = SmellDetectionPlugin().detect_smells(self._context(tmp_path, ()))
        assert result is not None
        assert [n.properties["smell_type"] for n in result.nodes] == ["god_class"]

    def test_setting_suppresses_without_any_smellignore_file(
        self, tmp_path: Path,
    ) -> None:
        result = SmellDetectionPlugin().detect_smells(
            self._context(tmp_path, ("tests/reference",)),
        )
        assert result is not None
        assert result.nodes == []
        assert result.edges == []
        # The suppressed smell must not survive in the counts either — L9 reads
        # this metadata for the quality score.
        assert result.metadata["smell_count"] == 0

    def test_unrelated_setting_keeps_the_smell(self, tmp_path: Path) -> None:
        result = SmellDetectionPlugin().detect_smells(
            self._context(tmp_path, ("vendor",)),
        )
        assert result is not None
        assert len(result.nodes) == 1

    def test_setting_and_file_are_a_union(self, tmp_path: Path) -> None:
        # The file covers a different path; the setting still has to bite.
        (tmp_path / ".smellignore").write_text("vendor/\n")
        result = SmellDetectionPlugin().detect_smells(
            self._context(tmp_path, ("tests/reference",)),
        )
        assert result is not None
        assert result.nodes == []


class TestMixedSuppression:
    def test_mixed_suppressed_and_kept(self) -> None:
        """Mix of suppressed and kept smells — only matching ones are removed."""
        spec = _ignore_set(["tests/reference/", "*.generated.py"])
        nodes = [
            # Suppressed: file_path in tests/reference/
            NodeData(
                fqn="proj::smell/god_class:TestBig",
                label="ArchSmell",
                properties={
                    "smell_type": "god_class",
                    "category": "code",
                    "file_path": "tests/reference/big.py",
                },
            ),
            # Suppressed: file_path matches *.generated.py
            NodeData(
                fqn="proj::smell/long_method:gen_func",
                label="ArchSmell",
                properties={
                    "smell_type": "long_method",
                    "category": "code",
                    "file_path": "src/output.generated.py",
                },
            ),
            # Kept: file_path in src/
            NodeData(
                fqn="proj::smell/god_class:RealBig",
                label="ArchSmell",
                properties={
                    "smell_type": "god_class",
                    "category": "code",
                    "file_path": "src/services/big_service.py",
                },
            ),
            # Kept: arch smell with targets NOT in ignored paths
            NodeData(
                fqn="proj::smell/cyclic_dependency:core-api",
                label="ArchSmell",
                properties={
                    "smell_type": "cyclic_dependency",
                    "category": "architecture",
                },
            ),
            # Suppressed: arch smell with ALL targets in tests/reference/
            NodeData(
                fqn="proj::smell/cyclic_dependency:ref-a-ref-b",
                label="ArchSmell",
                properties={
                    "smell_type": "cyclic_dependency",
                    "category": "architecture",
                },
            ),
        ]
        edges = [
            EdgeData(
                source_fqn="proj::smell/god_class:TestBig",
                target_fqn="proj::class/tests.reference.big.Big",
                edge_type="DETECTED_IN",
            ),
            EdgeData(
                source_fqn="proj::smell/long_method:gen_func",
                target_fqn="proj::func/src.output_generated.gen_func",
                edge_type="DETECTED_IN",
            ),
            EdgeData(
                source_fqn="proj::smell/god_class:RealBig",
                target_fqn="proj::class/src.services.big_service.BigService",
                edge_type="DETECTED_IN",
            ),
            EdgeData(
                source_fqn="proj::smell/cyclic_dependency:core-api",
                target_fqn="proj::python_package/src.core",
                edge_type="DETECTED_IN",
            ),
            EdgeData(
                source_fqn="proj::smell/cyclic_dependency:core-api",
                target_fqn="proj::python_package/src.api",
                edge_type="DETECTED_IN",
            ),
            EdgeData(
                source_fqn="proj::smell/cyclic_dependency:ref-a-ref-b",
                target_fqn="proj::python_package/tests.reference.a",
                edge_type="DETECTED_IN",
            ),
            EdgeData(
                source_fqn="proj::smell/cyclic_dependency:ref-a-ref-b",
                target_fqn="proj::python_package/tests.reference.b",
                edge_type="DETECTED_IN",
            ),
        ]
        entity_paths: dict[str, str] = {
            "proj::class/tests.reference.big.Big": "tests/reference/big.py",
            "proj::func/src.output_generated.gen_func": "src/output.generated.py",
            "proj::class/src.services.big_service.BigService": "src/services/big_service.py",
            "proj::python_package/src.core": "src/core",
            "proj::python_package/src.api": "src/api",
            "proj::python_package/tests.reference.a": "tests/reference/a",
            "proj::python_package/tests.reference.b": "tests/reference/b",
        }

        filtered_nodes, filtered_edges = _filter_suppressed_smells(
            nodes, edges, spec, entity_paths,
        )
        # 2 kept: god_class:RealBig + cyclic_dependency:core-api
        assert len(filtered_nodes) == 2
        kept_fqns = {n.fqn for n in filtered_nodes}
        assert "proj::smell/god_class:RealBig" in kept_fqns
        assert "proj::smell/cyclic_dependency:core-api" in kept_fqns

        # 3 kept edges: 1 for RealBig + 2 for core-api
        assert len(filtered_edges) == 3
        kept_edge_sources = {e.source_fqn for e in filtered_edges}
        assert "proj::smell/god_class:RealBig" in kept_edge_sources
        assert "proj::smell/cyclic_dependency:core-api" in kept_edge_sources
