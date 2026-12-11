"""Unit tests for the local analysis runner."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import Language
from ai_council_plugins.runner import collect_files, create_plugin_manager, run_analysis


def _make_project(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    return tmp_path


class TestCollectFiles:
    def test_collects_python_files(self, tmp_path: Path) -> None:
        project_path = _make_project(tmp_path, {
            "src/app/__init__.py": "",
            "src/app/main.py": "x = 1",
            "README.md": "# Readme",
        })
        files = collect_files(project_path, Language.PYTHON)
        py_files = [f for f in files if f.suffix == ".py"]
        assert len(py_files) == 2

    def test_ignores_non_target_files(self, tmp_path: Path) -> None:
        project_path = _make_project(tmp_path, {
            "main.py": "x = 1",
            "main.ts": "const x = 1",
        })
        files = collect_files(project_path, Language.PYTHON)
        assert all(f.suffix == ".py" for f in files)

    def test_collects_tsx_files_for_typescript(self, tmp_path: Path) -> None:
        project_path = _make_project(tmp_path, {
            "src/App.tsx": "export default function App() {}",
            "src/utils.ts": "export const x = 1;",
        })
        files = collect_files(project_path, Language.TYPESCRIPT)
        suffixes = {f.suffix for f in files}
        assert ".ts" in suffixes
        assert ".tsx" in suffixes
        assert len(files) == 2

    def test_collects_jsx_files_for_javascript(self, tmp_path: Path) -> None:
        project_path = _make_project(tmp_path, {
            "src/App.jsx": "export default function App() {}",
            "src/utils.js": "export const x = 1;",
        })
        files = collect_files(project_path, Language.JAVASCRIPT)
        suffixes = {f.suffix for f in files}
        assert ".js" in suffixes
        assert ".jsx" in suffixes
        assert len(files) == 2


class TestCreatePluginManager:
    def test_creates_manager_with_plugins(self) -> None:
        pm = create_plugin_manager()
        assert pm is not None
        # Should have L1+L2+L3 (3 languages) + L4 + L8 = 11 plugins
        assert len(pm.get_plugins()) >= 11


class TestRunAnalysis:
    def test_runs_full_pipeline(self, tmp_path: Path) -> None:
        project_path = _make_project(tmp_path, {
            "pkg/__init__.py": "",
            "pkg/a.py": "x = 1",
            "pkg/b.py": "from pkg.a import x",
        })
        results = run_analysis(project_path, "test-proj", ["python"])

        assert "L1_structure" in results
        assert "L2_dependencies" in results
        assert "L4_architecture" in results
        assert "L8_smells" in results

        l1 = results["L1_structure"]
        assert l1.layer == "L1_structure"
        assert any(n.label == "PythonPackage" for n in l1.nodes)
        assert any(n.label == "PythonModule" for n in l1.nodes)

        l2 = results["L2_dependencies"]
        assert l2.layer == "L2_dependencies"
        assert any(e.edge_type == "IMPORTS" for e in l2.edges)

        l4 = results["L4_architecture"]
        assert l4.layer == "L4_architecture"

        l8 = results["L8_smells"]
        assert l8.layer == "L8_smells"

    def test_runs_only_l1(self, tmp_path: Path) -> None:
        project_path = _make_project(tmp_path, {
            "pkg/__init__.py": "",
            "pkg/mod.py": "x = 1",
        })
        results = run_analysis(project_path, "test-proj", ["python"], layers=["L1_structure"])

        assert "L1_structure" in results
        assert "L2_dependencies" not in results

    def test_accepts_string_language(self, tmp_path: Path) -> None:
        project_path = _make_project(tmp_path, {
            "mod.py": "x = 1",
        })
        results = run_analysis(project_path, "test-proj", ["python"])
        assert "L1_structure" in results

    def test_runs_only_l4(self, tmp_path: Path) -> None:
        project_path = _make_project(tmp_path, {
            "pkg/__init__.py": "",
            "pkg/a.py": "x = 1",
        })
        results = run_analysis(
            project_path, "test-proj", ["python"],
            layers=["L1_structure", "L2_dependencies", "L4_architecture"],
        )
        assert "L4_architecture" in results
        assert "L8_smells" not in results

    def test_accepts_display_names(self, tmp_path: Path) -> None:
        """Display names (L1, L2, L4) should work the same as internal keys."""
        project_path = _make_project(tmp_path, {
            "pkg/__init__.py": "",
            "pkg/a.py": "x = 1",
            "pkg/b.py": "from pkg.a import x",
        })
        results = run_analysis(
            project_path, "test-proj", ["python"],
            layers=["L1", "L2", "L4"],
        )
        assert "L1_structure" in results
        assert "L2_dependencies" in results
        assert "L4_architecture" in results
        assert "L8_smells" not in results

    def test_auto_detects_languages(self, tmp_path: Path) -> None:
        """When languages is None, auto-detect from file extensions."""
        project_path = _make_project(tmp_path, {
            "backend/__init__.py": "",
            "backend/main.py": "x = 1",
            "frontend/index.ts": "const x = 1",
        })
        results = run_analysis(project_path, "test-proj", layers=["L1"])
        assert "L1_structure" in results
        l1 = results["L1_structure"]
        # Should have nodes from both Python and TypeScript
        labels = {n.label for n in l1.nodes}
        assert "PythonPackage" in labels or "PythonModule" in labels
        assert "TSModule" in labels or "TSPackage" in labels

    def test_multilang_php_l2_l3_get_l1_metadata(self, tmp_path: Path) -> None:
        """L2/L3 must receive per-language L1 metadata in multi-language projects.

        Regression test: when multiple languages are present, merged L1
        metadata is namespaced by language. Downstream same-language layers
        must get the original flat metadata, not the namespaced one.
        """
        project_path = _make_project(tmp_path, {
            # PHP files with namespace and class
            "src/App/User.php": (
                "<?php\n"
                "namespace App;\n"
                "\n"
                "class User {\n"
                "    public function getName(): string {\n"
                "        return $this->name;\n"
                "    }\n"
                "}\n"
            ),
            # JS file to make it multi-language
            "frontend/app.js": "const x = 1;",
        })
        results = run_analysis(project_path, "test-proj")

        # L2 should have produced IMPORTS or at least no errors about missing L1
        l2 = results.get("L2_dependencies")
        assert l2 is not None
        if l2.errors:
            assert "L1_structure results not available" not in l2.errors

        # L3 should have extracted the User class
        l3 = results.get("L3_metrics")
        assert l3 is not None
        if l3.errors:
            assert "L1_structure results not available" not in l3.errors

        class_nodes = [n for n in l3.nodes if n.label == "Class"]
        assert len(class_nodes) >= 1, (
            f"Expected at least 1 Class node from PHP, got {len(class_nodes)}"
        )
        assert any(n.properties.get("name") == "User" for n in class_nodes)

        # Methods should be extracted too
        method_nodes = [n for n in l3.nodes if n.label == "Function"]
        assert any(n.properties.get("name") == "getName" for n in method_nodes)


class TestRunAnalysisFileInventory:
    """L0_filesystem must run for every project, even when no source-language
    files are detected.  Without this, repos containing only ``.txt`` /
    docs / config / binary content silently produce zero graph nodes and
    the Code Browser shows an empty tree.
    """

    def test_text_only_repo_still_produces_file_inventory(self, tmp_path: Path) -> None:
        """A repo with only ``.txt`` files yields :File + :Directory nodes."""
        project_path = _make_project(tmp_path, {
            "1.txt": "hello\nworld\n",
            "2.txt": "another\nfile\n",
            "docs/notes.md": "# Notes\n",
        })
        results = run_analysis(project_path, "text-only-proj")

        assert "L0_filesystem" in results, (
            "L0_filesystem must run unconditionally so repos without "
            "source-language files still get a file/directory inventory"
        )
        fs = results["L0_filesystem"]
        labels_to_files = {
            (n.label, n.properties.get("name"))
            for n in fs.nodes
        }
        assert ("File", "1.txt") in labels_to_files
        assert ("File", "2.txt") in labels_to_files
        assert ("File", "notes.md") in labels_to_files

        # No source-language layer should have run.
        assert "L1_structure" not in results

    def test_empty_repo_runs_l0_returns_empty_inventory(self, tmp_path: Path) -> None:
        """A completely empty directory still completes cleanly."""
        results = run_analysis(tmp_path, "empty-proj")

        assert "L0_filesystem" in results
        fs = results["L0_filesystem"]
        # No files = no File nodes, but the layer ran.
        assert all(n.label != "File" for n in fs.nodes)

    def test_source_repo_runs_both_l0_and_l1_l10(self, tmp_path: Path) -> None:
        """Regression: source-language repos still run the full pipeline."""
        project_path = _make_project(tmp_path, {
            "pkg/__init__.py": "",
            "pkg/a.py": "x = 1",
            "README.md": "# Readme",
        })
        results = run_analysis(project_path, "mixed-proj", layers=["L1"])

        # L0_filesystem populated for every file (.py + .md)
        assert "L0_filesystem" in results
        fs_files = {
            n.properties.get("name")
            for n in results["L0_filesystem"].nodes
            if n.label == "File"
        }
        assert "a.py" in fs_files
        assert "README.md" in fs_files

        # L1 still ran for the source language.
        assert "L1_structure" in results

    def test_unsupported_language_only_no_python_fallback(self, tmp_path: Path) -> None:
        """Removed silent ``default to Python`` fallback: a repo with only
        ``.go`` files (unsupported) must not silently invoke Python plugins
        — it should run L0 inventory only and stop.
        """
        project_path = _make_project(tmp_path, {
            "main.go": "package main\nfunc main() {}\n",
        })
        results = run_analysis(project_path, "go-only-proj")

        assert "L0_filesystem" in results
        # No language-specific layers should have been kicked off — the
        # previous fallback would have spuriously run Python plugins.
        assert "L1_structure" not in results
        assert "L2_dependencies" not in results


class TestAnUnknownLayerFilterIsRefusedNotWidened:
    """A filter naming nothing must not silently become "no filter".

    `_resolve_run_layers` returned every layer when NONE of the requested names
    resolved. `layers=[]` meaning "all" is deliberate and load-bearing — the
    orchestrator passes it (`servicer.py:337,345`) — but a NON-EMPTY list whose
    names are all unrecognised is a caller mistake, and widening it runs the
    whole pipeline instead of the one layer asked for. Measured 2026-09-01: a
    full pass is 225-236 s on a real project, so the silent outcome is the most
    expensive one available.

    Reachable with caller-supplied input: `mcp_server/tools/analysis.py:22`
    forwards an agent's `layers` argument unchanged.
    """

    def test_an_empty_filter_still_means_every_layer(self) -> None:
        # The control. `layers=[]` is how the orchestrator asks for a full run;
        # a fix that refused it would break the common path to close the rare one.
        from ai_council_plugins.runner import PIPELINE_STEPS, _resolve_run_layers

        assert _resolve_run_layers([]) == {step[0] for step in PIPELINE_STEPS}
        assert _resolve_run_layers(None) == {step[0] for step in PIPELINE_STEPS}

    def test_a_recognised_name_still_selects_just_that_layer(self) -> None:
        from ai_council_plugins.runner import _resolve_run_layers

        assert _resolve_run_layers(["L3_metrics"]) == {"L3_metrics"}

    def test_a_partly_recognised_filter_keeps_what_resolved(self) -> None:
        """Unchanged behaviour, pinned so the fix does not narrow it by accident."""
        from ai_council_plugins.runner import _resolve_run_layers

        assert _resolve_run_layers(["L3_metrics", "nonsense"]) == {"L3_metrics"}

    def test_a_filter_naming_nothing_raises_instead_of_running_everything(self) -> None:
        from ai_council_plugins.runner import PIPELINE_STEPS, _resolve_run_layers

        with pytest.raises(ValueError, match="nonsense"):
            _resolve_run_layers(["nonsense"])

        # And the discriminating half: it must not answer with the full set.
        try:
            result = _resolve_run_layers(["nonsense"])
        except ValueError:
            result = None
        assert result != {step[0] for step in PIPELINE_STEPS}
