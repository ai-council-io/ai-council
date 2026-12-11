"""Unit tests for L2 TypeScript Dependency Plugin."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.l1_structure.typescript import TypeScriptStructurePlugin
from ai_council_plugins.l2_dependencies.typescript import TypeScriptDependencyPlugin


@pytest.fixture
def l1_plugin() -> TypeScriptStructurePlugin:
    return TypeScriptStructurePlugin()


@pytest.fixture
def l2_plugin() -> TypeScriptDependencyPlugin:
    return TypeScriptDependencyPlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


def _run_l1_l2(
    l1_plugin: TypeScriptStructurePlugin,
    l2_plugin: TypeScriptDependencyPlugin,
    tmp_path: Path,
    files: dict[str, str],
    project_id: str = "proj1",
    language: Language = Language.TYPESCRIPT,
) -> tuple[AnalysisResult, AnalysisResult]:
    project_path, file_list = _make_project(tmp_path, files)
    ctx_l1 = AnalysisContext(project_id, project_path, language, file_list)
    l1_result = l1_plugin.analyze_structure(context=ctx_l1)
    assert l1_result is not None

    ctx_l2 = AnalysisContext(
        project_id, project_path, language, file_list,
        previous_results={"L1_structure": l1_result},
    )
    l2_result = l2_plugin.analyze_dependencies(context=ctx_l2)
    assert l2_result is not None
    return l1_result, l2_result


class TestImportExtraction:
    def test_named_import(
        self, l1_plugin: TypeScriptStructurePlugin,
        l2_plugin: TypeScriptDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "package.json": "{}",
            "src/model/user.ts": "export interface User {}",
            "src/service.ts": "import { User } from './model/user';",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        assert len(imports) == 1
        assert imports[0].properties["is_external"] is False

    def test_relative_import_resolves(
        self, l1_plugin: TypeScriptStructurePlugin,
        l2_plugin: TypeScriptDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "package.json": "{}",
            "src/domain/model.ts": "export interface User {}",
            "src/domain/service.ts": "import { User } from './model';",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        assert len(imports) == 1
        assert "domain.model" in imports[0].target_fqn

    def test_parent_import(
        self, l1_plugin: TypeScriptStructurePlugin,
        l2_plugin: TypeScriptDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "package.json": "{}",
            "src/model/user.ts": "export interface User {}",
            "src/api/handler.ts": "import { User } from '../model/user';",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        assert len(imports) == 1
        assert imports[0].properties["is_external"] is False


class TestExternalImports:
    def test_npm_package(
        self, l1_plugin: TypeScriptStructurePlugin,
        l2_plugin: TypeScriptDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "package.json": "{}",
            "src/service.ts": "import express from 'express';",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        assert len(imports) == 1
        assert imports[0].properties["is_external"] is True


class TestDependsOn:
    def test_directory_depends_on(
        self, l1_plugin: TypeScriptStructurePlugin,
        l2_plugin: TypeScriptDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "package.json": "{}",
            "src/domain/user.ts": "export interface User {}",
            "src/api/handler.ts": "import { User } from '../domain/user';",
        })
        depends = [e for e in l2.edges if e.edge_type == "DEPENDS_ON"]
        assert len(depends) == 1
        assert "api" in depends[0].source_fqn
        assert "domain" in depends[0].target_fqn


class TestSkipsNonTS:
    def test_skips_python(self, l2_plugin: TypeScriptDependencyPlugin, tmp_path: Path) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.PYTHON, [])
        result = l2_plugin.analyze_dependencies(context=ctx)
        assert result is None

    def test_error_without_l1(
        self, l2_plugin: TypeScriptDependencyPlugin, tmp_path: Path,
    ) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.TYPESCRIPT, [])
        result = l2_plugin.analyze_dependencies(context=ctx)
        assert result is not None
        assert len(result.errors) > 0


class TestJavaScriptSupport:
    """L2 dependency plugin accepts Language.JAVASCRIPT."""

    def test_accepts_javascript(
        self, l1_plugin: TypeScriptStructurePlugin,
        l2_plugin: TypeScriptDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "package.json": "{}",
            "src/model.js": "export class User {}",
            "src/service.js": "import { User } from './model';",
        }, language=Language.JAVASCRIPT)
        assert l2.language == Language.JAVASCRIPT
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        assert len(imports) == 1
        assert imports[0].properties["is_external"] is False
