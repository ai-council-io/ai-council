"""Unit tests for L3 Java Metrics Plugin."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.l1_structure.java import JavaStructurePlugin
from ai_council_plugins.l3_metrics.java import JavaMetricsPlugin


@pytest.fixture
def l1_plugin() -> JavaStructurePlugin:
    return JavaStructurePlugin()


@pytest.fixture
def l3_plugin() -> JavaMetricsPlugin:
    return JavaMetricsPlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


def _run_l1_l3(
    l1_plugin: JavaStructurePlugin,
    l3_plugin: JavaMetricsPlugin,
    tmp_path: Path,
    files: dict[str, str],
    project_id: str = "proj1",
) -> AnalysisResult:
    project_path, file_list = _make_project(tmp_path, files)
    ctx_l1 = AnalysisContext(project_id, project_path, Language.JAVA, file_list)
    l1_result = l1_plugin.analyze_structure(context=ctx_l1)
    assert l1_result is not None
    ctx_l3 = AnalysisContext(
        project_id, project_path, Language.JAVA, file_list,
        previous_results={"L1_structure": l1_result},
    )
    l3_result = l3_plugin.compute_metrics(context=ctx_l3)
    assert l3_result is not None
    return l3_result


class TestTypeDeclarations:
    def test_class_interface_enum_record(
        self, l1_plugin: JavaStructurePlugin, l3_plugin: JavaMetricsPlugin, tmp_path: Path,
    ) -> None:
        l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/A.java": "package app;\npublic class A {}",
            "src/B.java": "package app;\npublic interface B {}",
            "src/C.java": "package app;\npublic enum C { X, Y }",
            "src/D.java": "package app;\npublic record D(int x) {}",
        })
        by_name = {n.properties["name"]: n for n in l3.nodes if n.label == "Class"}
        assert set(by_name) == {"A", "B", "C", "D"}
        assert by_name["B"].properties["is_interface"] is True
        assert by_name["C"].properties["is_enum"] is True
        assert by_name["D"].properties["is_record"] is True
        assert by_name["A"].properties["language"] == "java"

    def test_nested_class(
        self, l1_plugin: JavaStructurePlugin, l3_plugin: JavaMetricsPlugin, tmp_path: Path,
    ) -> None:
        l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Outer.java": "package app;\npublic class Outer { static class Inner {} }",
        })
        fqns = {n.fqn for n in l3.nodes if n.label == "Class"}
        assert "proj1::java_class/app.Outer" in fqns
        assert "proj1::java_class/app.Outer.Inner" in fqns


class TestInheritance:
    def test_extends_is_inherits(
        self, l1_plugin: JavaStructurePlugin, l3_plugin: JavaMetricsPlugin, tmp_path: Path,
    ) -> None:
        l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Base.java": "package app;\npublic class Base {}",
            "src/Derived.java": "package app;\npublic class Derived extends Base {}",
        })
        inherits = [e for e in l3.edges if e.edge_type == "INHERITS"]
        assert any(e.target_fqn.endswith("app.Base") for e in inherits)

    def test_implements_is_implements(
        self, l1_plugin: JavaStructurePlugin, l3_plugin: JavaMetricsPlugin, tmp_path: Path,
    ) -> None:
        l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Named.java": "package app;\npublic interface Named {}",
            "src/User.java": "package app;\npublic class User implements Named {}",
        })
        implements = [e for e in l3.edges if e.edge_type == "IMPLEMENTS"]
        assert any(e.target_fqn.endswith("app.Named") for e in implements)


class TestSupertypesAreFoundTheWayJavacFindsThem:
    """INHERITS / IMPLEMENTS name the type javac would, never "the only project class with that simple
    name". Measured on Keycloak, 2026-09-23: the simple-name rule drew 62 edges javac would not —
    `truststore.SSLSocketFactory` inheriting from itself, `KeycloakLogFilter` implementing
    `OrganizationInvitationModel.Filter` — and missed 504 it would, wherever a supertype's simple
    name is not unique in the project (`org.keycloak.provider.Provider`)."""

    @staticmethod
    def _supertypes(l3: AnalysisResult) -> set[tuple[str, str, str]]:
        return {
            (e.source_fqn.split("/", 1)[1], e.edge_type, e.target_fqn.split("/", 1)[1])
            for e in l3.edges if e.edge_type in ("INHERITS", "IMPLEMENTS")
        }

    def test_a_class_named_like_its_library_base_does_not_inherit_from_itself(
        self, l1_plugin: JavaStructurePlugin, l3_plugin: JavaMetricsPlugin, tmp_path: Path,
    ) -> None:
        l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/SSLSocketFactory.java": (
                "package app;\npublic class SSLSocketFactory extends javax.net.ssl.SSLSocketFactory {}\n"
            ),
            "src/Pinned.java": "package app;\npublic class Pinned extends javax.net.ssl.SSLSocketFactory {}\n",
        })
        assert self._supertypes(l3) == set(), (
            "a qualified name is the type it spells out, not the project class sharing its last segment"
        )

    def test_a_library_interface_imported_by_name_is_not_a_project_interface(
        self, l1_plugin: JavaStructurePlugin, l3_plugin: JavaMetricsPlugin, tmp_path: Path,
    ) -> None:
        l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Invitation.java": "package app.model;\npublic interface Invitation { interface Filter {} }\n",
            "src/LogFilter.java": (
                "package app.log;\nimport java.util.logging.Filter;\npublic class LogFilter implements Filter {}\n"
            ),
        })
        assert self._supertypes(l3) == set()

    def test_an_imported_supertype_resolves_when_its_simple_name_is_not_unique(
        self, l1_plugin: JavaStructurePlugin, l3_plugin: JavaMetricsPlugin, tmp_path: Path,
    ) -> None:
        l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/a/Base.java": "package app.a;\npublic class Base {}\n",
            "src/b/Base.java": "package app.b;\npublic class Base {}\n",
            "src/c/Derived.java": "package app.c;\nimport app.a.Base;\npublic class Derived extends Base {}\n",
        })
        assert self._supertypes(l3) == {("app.c.Derived", "INHERITS", "app.a.Base")}

    def test_an_inherited_member_type_in_an_extends_clause_resolves(
        self, l1_plugin: JavaStructurePlugin, l3_plugin: JavaMetricsPlugin, tmp_path: Path,
    ) -> None:
        l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Provider.java": "package app;\npublic abstract class Provider { public static class Extractor {} }\n",
            "src/impl/Elytron.java": (
                "package app.impl;\nimport app.Provider;\n"
                "public class Elytron extends Provider { public static class ElytronExtractor extends Extractor {} }\n"
            ),
        })
        assert self._supertypes(l3) == {
            ("app.impl.Elytron", "INHERITS", "app.Provider"),
            ("app.impl.Elytron.ElytronExtractor", "INHERITS", "app.Provider.Extractor"),
        }


class TestMethodsAndComplexity:
    def test_method_and_complexity(
        self, l1_plugin: JavaStructurePlugin, l3_plugin: JavaMetricsPlugin, tmp_path: Path,
    ) -> None:
        src = (
            "package app;\n"
            "public class Calc {\n"
            "  public int run(int a) {\n"
            "    for (int i = 0; i < a; i++) {\n"
            "      if (i > 2) { return i; }\n"
            "    }\n"
            "    return 0;\n"
            "  }\n"
            "}\n"
        )
        l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {"src/Calc.java": src})
        run = next(n for n in l3.nodes if n.label == "Function" and n.properties["name"] == "run")
        # base 1 + for + if => 3
        assert run.properties["cyclomatic_complexity"] == 3
        assert run.properties["params_count"] == 1
        assert run.properties["visibility"] == "public"

    def test_has_method_edge(
        self, l1_plugin: JavaStructurePlugin, l3_plugin: JavaMetricsPlugin, tmp_path: Path,
    ) -> None:
        l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/A.java": "package app;\npublic class A { void m() {} }",
        })
        has_method = [e for e in l3.edges if e.edge_type == "HAS_METHOD"]
        assert len(has_method) == 1

    def test_an_enums_members_follow_its_constants(
        self, l1_plugin: JavaStructurePlugin, l3_plugin: JavaMetricsPlugin, tmp_path: Path,
    ) -> None:
        """tree-sitter keeps an enum's methods, fields, constructors and nested types in
        `enum_body_declarations`, after the constants — not directly in `enum_body`."""
        l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {"src/Color.java": (
            "package app;\n"
            "public enum Color {\n"
            "  RED, GREEN;\n"
            "  public int shade;\n"
            "  Color() {}\n"
            "  public String label() { return name(); }\n"
            "  static class Palette { void mix() {} }\n"
            "}\n"
        )})
        functions = {n.fqn for n in l3.nodes if n.label == "Function"}
        color = next(n for n in l3.nodes if n.label == "Class" and n.properties["name"] == "Color")
        assert functions == {
            "proj1::java_function/app.Color.Color", "proj1::java_function/app.Color.label",
            "proj1::java_function/app.Color.Palette.mix",
        }
        assert color.properties["methods_count"] == 2
        assert color.properties["public_attributes_count"] == 1


class TestAnnotations:
    def test_annotations_captured(
        self, l1_plugin: JavaStructurePlugin, l3_plugin: JavaMetricsPlugin, tmp_path: Path,
    ) -> None:
        import json
        l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/User.java": (
                "package app;\n@Entity\n@Table(name=\"users\")\npublic class User {}"
            ),
        })
        user = next(n for n in l3.nodes if n.label == "Class" and n.properties["name"] == "User")
        decorators = json.loads(user.properties["decorators"])
        assert "Entity" in decorators
        assert "Table" in decorators


class TestSkipsNonJava:
    def test_skips_python(self, l3_plugin: JavaMetricsPlugin, tmp_path: Path) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.PYTHON, [])
        assert l3_plugin.compute_metrics(context=ctx) is None
