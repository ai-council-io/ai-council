"""Unit tests for L0 Technology Stack Detection."""

from __future__ import annotations

import json
from pathlib import Path

from ai_council_plugins.l0_stack.config_parsers import (
    parse_gemfile,
    parse_requirements_txt,
    read_json,
    read_toml,
    resolve_json_path,
)
from ai_council_plugins.l0_stack.detector import detect_technology_stack
from ai_council_plugins.l0_stack.guides.loader import (
    get_guide,
    list_available_guides,
    select_guide_for_stack,
)
from ai_council_plugins.l0_stack.registry import DETECTOR_BY_NAME, DETECTORS

from tests.scale_profile import HEADROOM, L0_MANIFESTS_PER_FORMAT_LARGEST

# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def _make_project(tmp_path: Path, files: dict[str, str]) -> Path:
    """Create a project structure and return project_path."""
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    return tmp_path


def test_cargo_package_version_takes_precedence_over_dependency_requirements(tmp_path: Path):
    project = _make_project(tmp_path, {
        "benches/Cargo.toml": '[dependencies]\ntokio = { version = "1.5.0", path = "../tokio" }\n',
        "tokio/Cargo.toml": '[package]\nname = "tokio"\nversion = "1.54.1"\n',
        "tokio-util/Cargo.toml": '[dependencies]\ntokio = "1.51.0"\n',
    })
    result = detect_technology_stack(project, "proj1")
    tokio = next(node.properties for node in result.nodes if node.properties["name"] == "tokio")
    assert tokio["version"] == "1.54.1"
    evidence = json.loads(tokio["evidence"])
    assert evidence["version_kind"] == "package_version"
    assert evidence["path"] == "tokio/Cargo.toml"


def test_conflicting_manifest_requirements_have_no_single_version(tmp_path: Path):
    project = _make_project(tmp_path, {
        "a/package.json": json.dumps({"dependencies": {"react": "^18.2.0"}}),
        "b/package.json": json.dumps({"devDependencies": {"react": "~18.2.0"}}),
        "a/composer.json": json.dumps({"require": {"laravel/framework": "^10.0"}}),
        "b/composer.json": json.dumps({"require": {"laravel/framework": "^12.0"}}),
    })
    result = detect_technology_stack(project, "proj1")
    items = {node.properties["name"]: node.properties for node in result.nodes}
    for name, manifest, first, second in (
        ("react", "package.json", "^18.2.0", "~18.2.0"),
        ("laravel", "composer.json", "^10.0", "^12.0"),
    ):
        assert items[name]["version"] == ""
        evidence = json.loads(items[name]["evidence"])
        assert evidence["version_kind"] == "different_requirements"
        assert (evidence["path"], evidence["declaration"]) == (f"a/{manifest}", first)
        assert (evidence["other_path"], evidence["other_declaration"]) == (f"b/{manifest}", second)


def test_last_workspace_member_can_show_a_different_requirement(tmp_path: Path):
    count = HEADROOM * L0_MANIFESTS_PER_FORMAT_LARGEST
    files = {
        f"member-{index:04}/package.json": json.dumps({"dependencies": {"react": "^18"}})
        for index in range(count - 1)
    }
    last_path = f"member-{count - 1:04}/package.json"
    files[last_path] = json.dumps({"dependencies": {"react": "^19"}})
    result = detect_technology_stack(_make_project(tmp_path, files), "proj1")
    react = next(node.properties for node in result.nodes if node.properties["name"] == "react")
    assert react["version"] == ""
    evidence = json.loads(react["evidence"])
    assert evidence["path"] == "member-0000/package.json"
    assert evidence["other_path"] == last_path


# ===========================================================================
# Config Parsers
# ===========================================================================


class TestReadJson:
    def test_valid(self, tmp_path: Path) -> None:
        f = tmp_path / "data.json"
        f.write_text('{"a": {"b": 1}}')
        assert read_json(f) == {"a": {"b": 1}}

    def test_invalid(self, tmp_path: Path) -> None:
        f = tmp_path / "bad.json"
        f.write_text("not json")
        assert read_json(f) == {}

    def test_missing(self, tmp_path: Path) -> None:
        assert read_json(tmp_path / "nope.json") == {}


class TestReadToml:
    def test_valid(self, tmp_path: Path) -> None:
        f = tmp_path / "pyproject.toml"
        f.write_text('[project]\nname = "test"\n')
        result = read_toml(f)
        assert result["project"]["name"] == "test"


class TestResolveJsonPath:
    def test_nested(self) -> None:
        data = {"a": {"b": {"c": "val"}}}
        assert resolve_json_path(data, "a.b.c") == "val"

    def test_missing_key(self) -> None:
        data = {"a": {"b": 1}}
        assert resolve_json_path(data, "a.c") is None

    def test_top_level(self) -> None:
        data = {"key": "value"}
        assert resolve_json_path(data, "key") == "value"


class TestParseRequirementsTxt:
    def test_basic(self, tmp_path: Path) -> None:
        f = tmp_path / "requirements.txt"
        f.write_text("django>=4.0,<5.0\nflask==2.3.0\nsqlalchemy\n")
        deps = parse_requirements_txt(f)
        assert "django" in deps
        assert deps["django"] == ">=4.0,<5.0"
        assert "flask" in deps
        assert "sqlalchemy" in deps

    def test_comments_and_flags(self, tmp_path: Path) -> None:
        f = tmp_path / "requirements.txt"
        f.write_text("# comment\n-r other.txt\nfastapi>=0.100\n")
        deps = parse_requirements_txt(f)
        assert "fastapi" in deps
        assert len(deps) == 1

    def test_extras(self, tmp_path: Path) -> None:
        f = tmp_path / "requirements.txt"
        f.write_text("uvicorn[standard]>=0.20\n")
        deps = parse_requirements_txt(f)
        assert "uvicorn" in deps

    def test_hyphen_normalization(self, tmp_path: Path) -> None:
        f = tmp_path / "requirements.txt"
        f.write_text("tortoise-orm>=0.20\n")
        deps = parse_requirements_txt(f)
        assert "tortoise_orm" in deps


class TestParseGemfile:
    def test_basic(self, tmp_path: Path) -> None:
        f = tmp_path / "Gemfile"
        f.write_text("gem 'rails', '~> 7.0'\ngem \"pg\"\n")
        deps = parse_gemfile(f)
        assert "rails" in deps
        assert deps["rails"] == "~> 7.0"
        assert "pg" in deps


# ===========================================================================
# Registry
# ===========================================================================


class TestRegistry:
    def test_no_duplicate_names(self) -> None:
        names = [d.name for d in DETECTORS]
        assert len(names) == len(set(names)), f"Duplicate detector names: {[n for n in names if names.count(n) > 1]}"

    def test_all_have_detection_rules(self) -> None:
        for d in DETECTORS:
            assert d.config_rules or d.file_patterns, f"Detector {d.name!r} has no detection rules"

    def test_valid_categories(self) -> None:
        valid = {
            "backend_framework", "frontend_framework", "database", "orm",
            "build_tool", "testing", "ci_cd", "platform", "runtime", "library",
        }
        for d in DETECTORS:
            assert d.category in valid, f"Detector {d.name!r} has invalid category {d.category!r}"

    def test_lookup_by_name(self) -> None:
        assert "django" in DETECTOR_BY_NAME
        assert DETECTOR_BY_NAME["django"].display_name == "Django"


# ===========================================================================
# Detector
# ===========================================================================


class TestDetectPythonProject:
    def test_pyproject_toml(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "pyproject.toml": (
                "[project]\n"
                "name = 'myapp'\n"
                "dependencies = [\n"
                '    "django>=4.2",\n'
                '    "psycopg2>=2.9",\n'
                '    "celery>=5.3",\n'
                "]\n"
            ),
            "manage.py": "#!/usr/bin/env python\n",
            "conftest.py": "",
        })
        result = detect_technology_stack(project, "proj1")

        assert result.layer == "L0_stack"
        names = {n.properties["name"] for n in result.nodes}
        assert "django" in names
        assert "postgresql" in names
        assert "celery" in names

    def test_requirements_txt(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "requirements.txt": "fastapi>=0.100\nuvicorn\nsqlalchemy>=2.0\n",
        })
        result = detect_technology_stack(project, "proj1")

        names = {n.properties["name"] for n in result.nodes}
        assert "fastapi" in names
        assert "sqlalchemy" in names


class TestDetectJvmProject:
    def test_maven_spring_boot(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "pom.xml": (
                "<project>\n"
                "  <dependencies>\n"
                "    <dependency>\n"
                "      <groupId>org.springframework.boot</groupId>\n"
                "      <artifactId>spring-boot-starter-data-jpa</artifactId>\n"
                "    </dependency>\n"
                "    <dependency>\n"
                "      <groupId>org.springframework.boot</groupId>\n"
                "      <artifactId>spring-boot-starter-web</artifactId>\n"
                "    </dependency>\n"
                "  </dependencies>\n"
                "</project>\n"
            ),
        })
        result = detect_technology_stack(project, "proj1")
        names = {n.properties["name"] for n in result.nodes}
        assert "spring_boot" in names
        assert "spring_data_jpa" in names
        assert "spring_web" in names
        assert "maven" in names

    def test_gradle_kotlin_ktor(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "build.gradle.kts": (
                'dependencies {\n'
                '    implementation("io.ktor:ktor-server-core:2.3.0")\n'
                '    implementation("org.hibernate:hibernate-core:6.4.0")\n'
                '}\n'
            ),
        })
        result = detect_technology_stack(project, "proj1")
        names = {n.properties["name"] for n in result.nodes}
        assert "ktor" in names
        assert "hibernate" in names
        assert "gradle" in names

    def test_fqn_format(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "requirements.txt": "django>=4.0\n",
        })
        result = detect_technology_stack(project, "proj-123")

        django_nodes = [n for n in result.nodes if n.properties["name"] == "django"]
        assert len(django_nodes) == 1
        assert django_nodes[0].fqn == "proj-123::technology/backend_framework/django"
        assert django_nodes[0].label == "Technology"


class TestDetectDotNetProject:
    def test_csproj_with_efcore(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "App.csproj": (
                '<Project Sdk="Microsoft.NET.Sdk.Web">\n'
                '  <ItemGroup>\n'
                '    <PackageReference Include="Microsoft.EntityFrameworkCore" Version="8.0.0" />\n'
                '    <PackageReference Include="Microsoft.AspNetCore.OpenApi" Version="8.0.0" />\n'
                '  </ItemGroup>\n'
                '</Project>\n'
            ),
            "Program.cs": "var app = WebApplication.Create();\n",
        })
        result = detect_technology_stack(project, "proj1")
        names = {n.properties["name"] for n in result.nodes}
        assert "dotnet" in names
        assert "aspnet_core" in names
        assert "entity_framework_core" in names

    def test_sln_detected_as_dotnet(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "Solution.sln": "Microsoft Visual Studio Solution File\n",
        })
        result = detect_technology_stack(project, "proj1")
        names = {n.properties["name"] for n in result.nodes}
        assert "dotnet" in names


class TestDetectCppProject:
    def test_cmake_and_conan(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "CMakeLists.txt": "cmake_minimum_required(VERSION 3.20)\nfind_package(Boost REQUIRED)\n",
            "conanfile.txt": "[requires]\nboost/1.83.0\n",
        })
        result = detect_technology_stack(project, "proj1")
        names = {n.properties["name"] for n in result.nodes}
        assert "cmake" in names
        assert "conan" in names
        assert "boost" in names

    def test_makefile(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {"Makefile": "all:\n\tgcc -o app main.c\n"})
        result = detect_technology_stack(project, "proj1")
        names = {n.properties["name"] for n in result.nodes}
        assert "make" in names


class TestDetectRustProject:
    def test_a_workspace_member_s_crates(self, tmp_path: Path) -> None:
        """A member names its dependencies in its own `[dependencies]`, `{ workspace = true }` included."""
        project = _make_project(tmp_path, {
            "Cargo.toml": '[workspace]\nmembers = ["api"]\n\n[workspace.dependencies]\ntokio = "1"\n',
            "api/Cargo.toml": (
                '[package]\nname = "api"\n\n[dependencies]\ntokio = { workspace = true }\naxum = "0.7"\n'
                'tonic = "0.12"\ndiesel = { version = "2", features = ["postgres"] }\nsqlx = "0.8"\n'
                'sea-orm = "1"\nrocket = "0.5"\nwarp = "0.3"\n'
            ),
        })
        result = detect_technology_stack(project, "proj1")
        names = {n.properties["name"] for n in result.nodes}
        assert {"cargo", "tokio", "axum", "tonic", "diesel", "sqlx", "sea_orm", "rocket", "warp"} <= names

    def test_a_dev_dependency_is_not_the_stack(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "Cargo.toml": '[package]\nname = "app"\n\n[dev-dependencies]\ntokio = "1"\n',
        })
        names = {n.properties["name"] for n in detect_technology_stack(project, "proj1").nodes}
        assert "tokio" not in names
        assert "cargo" in names


class TestDetectNodeProject:
    def test_package_json(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "package.json": json.dumps({
                "dependencies": {
                    "react": "^18.2.0",
                    "next": "^14.0.0",
                },
                "devDependencies": {
                    "vitest": "^1.0.0",
                    "tailwindcss": "^3.4.0",
                },
            }),
            "next.config.js": "",
            "vitest.config.ts": "",
        })
        result = detect_technology_stack(project, "proj1")

        names = {n.properties["name"] for n in result.nodes}
        assert "react" in names
        assert "nextjs" in names
        assert "vitest" in names
        assert "tailwindcss" in names

    def test_version_extraction(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "package.json": json.dumps({
                "dependencies": {"react": "^18.2.0"},
            }),
        })
        result = detect_technology_stack(project, "proj1")

        react_nodes = [n for n in result.nodes if n.properties["name"] == "react"]
        assert len(react_nodes) == 1
        assert react_nodes[0].properties["version"] == "18.2.0"
        evidence = json.loads(react_nodes[0].properties["evidence"])
        assert evidence["version_kind"] == "dependency_requirement"
        assert evidence["declaration"] == "^18.2.0"


class TestDetectPhpProject:
    def test_composer_json(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "composer.json": json.dumps({
                "require": {
                    "laravel/framework": "^10.0",
                    "doctrine/orm": "^2.15",
                },
                "require-dev": {
                    "phpunit/phpunit": "^10.0",
                },
            }),
            "artisan": "#!/usr/bin/env php\n",
        })
        result = detect_technology_stack(project, "proj1")

        names = {n.properties["name"] for n in result.nodes}
        assert "laravel" in names
        assert "doctrine" in names
        assert "phpunit" in names


class TestDetectPlatform:
    def test_suitecrm(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "suitecrm.php": "<?php\n",
            "modules/Accounts/Account.php": "<?php\n",
        })
        result = detect_technology_stack(project, "proj1")

        names = {n.properties["name"] for n in result.nodes}
        assert "suitecrm" in names

    def test_suitecrm_in_src_subdir(self, tmp_path: Path) -> None:
        """SuiteCRM detected when code lives under src/."""
        project = _make_project(tmp_path, {
            "src/custom/Extension/modules/Accounts/Ext/Vardefs/extend.php": "<?php\n",
            "src/modules/Accounts/Account.php": "<?php\n",
        })
        result = detect_technology_stack(project, "proj1")

        names = {n.properties["name"] for n in result.nodes}
        assert "suitecrm" in names

    def test_config_in_src_subdir(self, tmp_path: Path) -> None:
        """Config files found in src/ subdirectory."""
        project = _make_project(tmp_path, {
            "src/composer.json": json.dumps({
                "require": {"laravel/framework": "^10.0"},
            }),
        })
        result = detect_technology_stack(project, "proj1")

        names = {n.properties["name"] for n in result.nodes}
        assert "laravel" in names

    def test_wordpress(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "wp-config.php": "<?php\n",
        })
        result = detect_technology_stack(project, "proj1")

        names = {n.properties["name"] for n in result.nodes}
        assert "wordpress" in names

    def test_odoo(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "__manifest__.py": "{'name': 'My Module'}",
        })
        result = detect_technology_stack(project, "proj1")

        names = {n.properties["name"] for n in result.nodes}
        assert "odoo" in names


class TestDetectInfrastructure:
    def test_docker(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "Dockerfile": "FROM python:3.11\n",
            "docker-compose.yml": "version: '3'\n",
        })
        result = detect_technology_stack(project, "proj1")

        names = {n.properties["name"] for n in result.nodes}
        assert "docker" in names

    def test_github_actions(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            ".github/workflows/ci.yml": "name: CI\n",
        })
        result = detect_technology_stack(project, "proj1")

        names = {n.properties["name"] for n in result.nodes}
        assert "github_actions" in names


class TestEdges:
    def test_uses_technology_edges(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "requirements.txt": "django>=4.0\n",
        })
        result = detect_technology_stack(project, "proj1")

        assert {edge.target_fqn for edge in result.edges} == {
            node.fqn for node in result.nodes if node.label == "Technology"
        }
        for edge in result.edges:
            assert edge.edge_type == "USES_TECHNOLOGY"
            assert edge.source_fqn == "proj1::project/proj1"


class TestEmptyProject:
    def test_no_config_files(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "src/main.py": "print('hello')",
        })
        result = detect_technology_stack(project, "proj1")

        assert result.layer == "L0_stack"
        assert [(node.label, node.fqn) for node in result.nodes] == [("Project", "proj1::project/proj1")]
        assert len(result.edges) == 0


class TestMultiLanguageProject:
    def test_python_and_typescript(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "pyproject.toml": (
                "[project]\n"
                "dependencies = [\n"
                '    "fastapi>=0.100",\n'
                "]\n"
            ),
            "package.json": json.dumps({
                "dependencies": {"react": "^18.0.0"},
                "devDependencies": {"vite": "^5.0.0"},
            }),
            "Dockerfile": "FROM python:3.11\n",
        })
        result = detect_technology_stack(project, "proj1")

        names = {n.properties["name"] for n in result.nodes}
        assert "fastapi" in names
        assert "react" in names
        assert "vite" in names
        assert "docker" in names

        categories = {n.properties["category"] for n in result.nodes if n.label == "Technology"}
        assert "backend_framework" in categories
        assert "frontend_framework" in categories
        assert "build_tool" in categories
        assert "runtime" in categories


class TestConfidence:
    def test_config_file_higher_than_pattern(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "package.json": json.dumps({"dependencies": {"react": "^18.0"}}),
        })
        result = detect_technology_stack(project, "proj1")

        react_nodes = [n for n in result.nodes if n.properties["name"] == "react"]
        assert react_nodes[0].properties["confidence"] == 0.9

    def test_file_pattern_lower_confidence(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "wp-config.php": "<?php\n",
        })
        result = detect_technology_stack(project, "proj1")

        wp_nodes = [n for n in result.nodes if n.properties["name"] == "wordpress"]
        assert wp_nodes[0].properties["confidence"] == 0.7


class TestMetadata:
    def test_detected_technologies_in_metadata(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "requirements.txt": "django>=4.0\nredis\n",
        })
        result = detect_technology_stack(project, "proj1")

        assert "detected_technologies" in result.metadata
        techs = result.metadata["detected_technologies"]
        assert "django" in techs
        assert "redis" in techs
        assert techs == sorted(techs)  # sorted


# ===========================================================================
# Guide Loader
# ===========================================================================


class TestGuideLoader:
    def test_get_suitecrm_guide(self) -> None:
        guide = get_guide("suitecrm")
        assert guide is not None
        assert "SuiteCRM" in guide
        assert "BeanFactory" in guide
        assert "Logic Hooks" in guide

    def test_get_nonexistent_guide(self) -> None:
        assert get_guide("nonexistent_framework") is None

    def test_list_available(self) -> None:
        guides = list_available_guides()
        assert "suitecrm" in guides

    def test_select_guide_platform_priority(self) -> None:
        techs = [
            {"name": "laravel", "category": "backend_framework"},
            {"name": "suitecrm", "category": "platform"},
            {"name": "redis", "category": "database"},
        ]
        result = select_guide_for_stack(techs)
        assert result is not None
        tech_name, content = result
        assert tech_name == "suitecrm"
        assert "SuiteCRM" in content

    def test_select_guide_no_match(self) -> None:
        techs = [
            {"name": "unknown_thing", "category": "platform"},
            {"name": "another_unknown", "category": "backend_framework"},
        ]
        result = select_guide_for_stack(techs)
        assert result is None

    def test_select_guide_empty_stack(self) -> None:
        assert select_guide_for_stack([]) is None


# ===========================================================================
# Monorepo manifest discovery (M4)
# ===========================================================================


class TestMonorepoManifestDiscovery:
    """Manifests of nested workspace members must be discovered.

    Regression tests for the M4 defect: detection previously looked only at
    the project root (plus src/, app/, lib/), so uv/pnpm workspace monorepos
    (manifests under packages/*/, services/*/, ui/, infrastructure/) yielded
    zero technologies.
    """

    def test_nested_pyproject_detected(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "pyproject.toml": '[project]\nname = "root"\n',
            "services/api/pyproject.toml": (
                '[project]\nname = "api"\ndependencies = ["fastapi>=0.100"]\n'
            ),
        })
        result = detect_technology_stack(project, "p1")
        names = {n.properties["name"] for n in result.nodes}
        assert "fastapi" in names

    def test_nested_package_json_detected(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "ui/package.json": json.dumps({"dependencies": {"react": "^19.0.0"}}),
        })
        result = detect_technology_stack(project, "p1")
        names = {n.properties["name"] for n in result.nodes}
        assert "react" in names

    def test_nested_docker_compose_detected(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "infrastructure/docker-compose.yml": "services: {}\n",
        })
        result = detect_technology_stack(project, "p1")
        names = {n.properties["name"] for n in result.nodes}
        assert "docker" in names

    def test_uv_dev_dependencies_detected(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "pyproject.toml": (
                '[project]\nname = "root"\n\n'
                '[tool.uv]\ndev-dependencies = ["pytest>=8.3"]\n'
            ),
        })
        result = detect_technology_stack(project, "p1")
        names = {n.properties["name"] for n in result.nodes}
        assert "pytest" in names

    def test_pep735_dependency_groups_detected(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "pyproject.toml": (
                '[project]\nname = "root"\n\n'
                '[dependency-groups]\ndev = ["pytest>=8.3"]\n'
            ),
        })
        result = detect_technology_stack(project, "p1")
        names = {n.properties["name"] for n in result.nodes}
        assert "pytest" in names

    def test_gitignored_dirs_excluded(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            ".gitignore": "node_modules/\n",
            "node_modules/leftpad/package.json": json.dumps(
                {"dependencies": {"react": "^19.0.0"}}
            ),
        })
        result = detect_technology_stack(project, "p1")
        names = {n.properties["name"] for n in result.nodes}
        assert "react" not in names

    def test_version_extracted_from_nested_manifest(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "services/api/pyproject.toml": (
                '[project]\nname = "api"\ndependencies = ["fastapi>=0.100"]\n'
            ),
        })
        result = detect_technology_stack(project, "p1")
        fastapi = [n for n in result.nodes if n.properties["name"] == "fastapi"]
        assert fastapi and fastapi[0].properties["version"] == "0.100"

    def test_evidence_contains_relative_path(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "services/api/pyproject.toml": (
                '[project]\nname = "api"\ndependencies = ["fastapi>=0.100"]\n'
            ),
        })
        result = detect_technology_stack(project, "p1")
        fastapi = [n for n in result.nodes if n.properties["name"] == "fastapi"]
        evidence = json.loads(fastapi[0].properties["evidence"])
        assert evidence.get("path") == "services/api/pyproject.toml"

    def test_root_layout_still_works(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "package.json": json.dumps({"dependencies": {"react": "^19.0.0"}}),
            "requirements.txt": "django>=4.0\n",
        })
        result = detect_technology_stack(project, "p1")
        names = {n.properties["name"] for n in result.nodes}
        assert {"react", "django"} <= names

    def test_nested_file_pattern_marker_detected(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "backend/manage.py": "#!/usr/bin/env python\n",
        })
        result = detect_technology_stack(project, "p1")
        names = {n.properties["name"] for n in result.nodes}
        assert "django" in names

    def test_manifests_in_test_fixtures_excluded(self, tmp_path: Path) -> None:
        """Manifests under test directories must not contribute to the
        project stack (M6): tests/reference fixtures brought in aspnet_core,
        gin and cmake for ai_council."""
        project = _make_project(tmp_path, {
            "pyproject.toml": '[project]\nname = "root"\ndependencies = ["fastapi>=0.100"]\n',
            "tests/reference/projects/shop/Shop.csproj": '<PackageReference Include="Microsoft.AspNetCore.App" />',
            "tests/reference/projects/geo/CMakeLists.txt": "project(geo)\n",
            "tests/reference/projects/api/go.mod": "require github.com/gin-gonic/gin v1.9.0\n",
        })
        result = detect_technology_stack(project, "p1")
        names = {n.properties["name"] for n in result.nodes}
        assert "fastapi" in names
        assert "aspnet_core" not in names
        assert "cmake" not in names
        assert "gin" not in names
