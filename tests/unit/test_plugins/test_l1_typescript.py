"""Unit tests for L1 TypeScript Structure Plugin."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.l1_structure.typescript import TypeScriptStructurePlugin


@pytest.fixture
def plugin() -> TypeScriptStructurePlugin:
    return TypeScriptStructurePlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


def _run_l1(
    plugin: TypeScriptStructurePlugin,
    tmp_path: Path,
    files: dict[str, str],
    project_id: str = "proj1",
    language: Language = Language.TYPESCRIPT,
) -> AnalysisResult:
    project_path, file_list = _make_project(tmp_path, files)
    ctx = AnalysisContext(project_id, project_path, language, file_list)
    result = plugin.analyze_structure(context=ctx)
    assert result is not None
    return result


class TestTSPackageDetection:
    def test_creates_ts_package(self, plugin: TypeScriptStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "package.json": json.dumps({"name": "@myapp/core", "version": "1.0.0"}),
            "src/index.ts": "export const x = 1;",
        })
        pkgs = [n for n in result.nodes if n.label == "TSPackage"]
        assert len(pkgs) == 1
        assert pkgs[0].properties["name"] == "@myapp/core"
        assert pkgs[0].properties["qualified_name"] == "myapp.core"

    def test_no_package_json(self, plugin: TypeScriptStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/index.ts": "export const x = 1;",
        })
        pkgs = [n for n in result.nodes if n.label == "TSPackage"]
        assert len(pkgs) == 1  # Uses directory name


class TestTSModuleDetection:
    def test_creates_modules(self, plugin: TypeScriptStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "package.json": "{}",
            "src/utils.ts": "export function helper() {}",
            "src/model/user.ts": "export interface User {}",
        })
        modules = [n for n in result.nodes if n.label == "TSModule"]
        assert len(modules) == 2
        names = {m.properties["name"] for m in modules}
        assert names == {"utils", "model.user"}

    def test_barrel_detection(self, plugin: TypeScriptStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "package.json": "{}",
            "src/model/index.ts": "export { User } from './user';",
            "src/model/user.ts": "export interface User {}",
        })
        modules = {m.properties["name"]: m for m in result.nodes if m.label == "TSModule"}
        assert modules["model.index"].properties["is_barrel"] is True
        assert modules["model.user"].properties["is_barrel"] is False


class TestFQNFormat:
    def test_module_fqn(self, plugin: TypeScriptStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "package.json": "{}",
            "src/domain/user.ts": "export interface User {}",
        })
        modules = [n for n in result.nodes if n.label == "TSModule"]
        assert modules[0].fqn == "proj1::ts_module/domain.user"

    def test_package_fqn(self, plugin: TypeScriptStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "package.json": json.dumps({"name": "@bookshop/root"}),
            "src/index.ts": "",
        })
        pkgs = [n for n in result.nodes if n.label == "TSPackage"]
        assert pkgs[0].fqn == "proj1::ts_package/bookshop.root"


class TestEdges:
    def test_mapped_to(self, plugin: TypeScriptStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "package.json": "{}",
            "src/utils.ts": "export const x = 1;",
        })
        mapped = [e for e in result.edges if e.edge_type == "MAPPED_TO" and "ts_module" in e.source_fqn]
        assert len(mapped) == 1

    def test_contains_module(self, plugin: TypeScriptStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "package.json": "{}",
            "src/utils.ts": "export const x = 1;",
        })
        contains = [
            e for e in result.edges
            if e.edge_type == "CONTAINS"
            and "ts_package" in e.source_fqn
            and "ts_module" in e.target_fqn
        ]
        assert len(contains) == 1


class TestMetadata:
    def test_has_module_fqns(self, plugin: TypeScriptStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "package.json": "{}",
            "src/utils.ts": "",
        })
        assert "module_fqns" in result.metadata
        assert "package_fqn" in result.metadata


class TestDirectoryContainsDirectory:
    def test_parent_dir_contains_child_dir(self, plugin: TypeScriptStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "package.json": "{}",
            "src/domain/user.ts": "export interface User {}",
            "src/domain/model/entity.ts": "export interface Entity {}",
        })
        dir_contains = [
            e for e in result.edges
            if e.edge_type == "CONTAINS"
            and "::directory/" in e.source_fqn
            and "::directory/" in e.target_fqn
        ]
        pairs = {(e.source_fqn, e.target_fqn) for e in dir_contains}
        assert ("proj1::directory/src/domain", "proj1::directory/src/domain/model") in pairs


class TestSkipsNonTS:
    def test_skips_python(self, plugin: TypeScriptStructurePlugin, tmp_path: Path) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.PYTHON, [])
        result = plugin.analyze_structure(context=ctx)
        assert result is None


class TestJavaScriptSupport:
    """L1 structure plugin accepts Language.JAVASCRIPT and produces correct output."""

    def test_accepts_javascript(self, plugin: TypeScriptStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "package.json": "{}",
            "src/app.js": "const x = 1;",
        }, language=Language.JAVASCRIPT)
        assert result.language == Language.JAVASCRIPT
        modules = [n for n in result.nodes if n.label == "TSModule"]
        assert len(modules) == 1
        assert modules[0].properties["name"] == "app"

    def test_js_file_language_property(self, plugin: TypeScriptStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "package.json": "{}",
            "src/utils.js": "export function helper() {}",
        }, language=Language.JAVASCRIPT)
        files = [n for n in result.nodes if n.label == "File"]
        assert len(files) == 1
        assert files[0].properties["language"] == "javascript"

    def test_jsx_files_included(self, plugin: TypeScriptStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "package.json": "{}",
            "src/App.jsx": "export default function App() { return <div/>; }",
        }, language=Language.JAVASCRIPT)
        modules = [n for n in result.nodes if n.label == "TSModule"]
        assert len(modules) == 1

    def test_tsx_files_included_for_typescript(self, plugin: TypeScriptStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "package.json": "{}",
            "src/App.tsx": "export default function App() { return <div/>; }",
        }, language=Language.TYPESCRIPT)
        modules = [n for n in result.nodes if n.label == "TSModule"]
        assert len(modules) == 1

    def test_uses_ts_fqn_prefixes(self, plugin: TypeScriptStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "package.json": "{}",
            "src/utils.js": "export const x = 1;",
        }, language=Language.JAVASCRIPT)
        modules = [n for n in result.nodes if n.label == "TSModule"]
        assert modules[0].fqn == "proj1::ts_module/utils"
        pkgs = [n for n in result.nodes if n.label == "TSPackage"]
        assert "ts_package" in pkgs[0].fqn
