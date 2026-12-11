"""Tests for shared test-source detection (M6)."""
from __future__ import annotations

from ai_council_shared.testness import is_test_fqn, is_test_node, is_test_path


class TestIsTestPath:
    def test_reference_fixture_paths(self) -> None:
        assert is_test_path("tests/reference/projects/csharp_shop/Program.cs")
        assert is_test_path("tests/reference/projects/cpp_geo/src/shape.cpp")
        assert is_test_path("tests/unit/test_shared/test_resilience.py")

    def test_prod_paths(self) -> None:
        assert not is_test_path("services/api-gateway/src/api_gateway/routes/projects.py")
        assert not is_test_path("ui/src/features/analysis/StartAnalysisDialog.tsx")
        assert not is_test_path("packages/shared/src/ai_council_shared/testness.py")

    def test_test_file_name_conventions(self) -> None:
        assert is_test_path("src/app/conftest.py")
        assert is_test_path("src/app/test_utils.py")
        assert is_test_path("ui/src/App.test.tsx")
        assert is_test_path("ui/src/App.spec.ts")
        assert is_test_path("pkg/server_test.go")

    def test_contest_is_not_a_test_dir(self) -> None:
        # "protest"/"contests" must not match by substring
        assert not is_test_path("src/protest/handler.py")
        assert not is_test_path("src/contests/api.py")

    def test_empty(self) -> None:
        assert not is_test_path("")


class TestIsTestFqn:
    def test_path_style_fixture_fqns(self) -> None:
        assert is_test_fqn(
            "p::python_class/tests.reference.projects.python_clean_arch.src.bookshop.api.BookApi"
        )
        assert is_test_fqn("p::python_function/tests.unit.test_rag.test_curate._stub_pair")
        assert is_test_fqn("ts_module/ui.src.__tests__.app")

    def test_prod_fqns(self) -> None:
        assert not is_test_fqn("p::python_class/services.mcp.src.mcp_server.client.Client")
        assert not is_test_fqn("p::python_package/packages.shared.src.ai_council_shared")

    def test_namespace_fqns_are_not_detectable_here(self) -> None:
        # C#/C++/PHP namespaces carry no path info — is_test_fqn must not
        # false-positive; callers use is_test_path(file_path) instead.
        assert not is_test_fqn("p::csharp_namespace/Shop.Models")
        assert not is_test_fqn("p::cpp_namespace/geometry")


class TestTestOnlyNamespaces:
    def test_fixture_namespaces_marked(self) -> None:
        from ai_council_shared.testness import test_only_namespaces

        decls = [
            ("tests/reference/projects/csharp_shop/Book.cs", "Shop.Models"),
            ("tests/reference/projects/csharp_shop/Db.cs", "Shop.Data"),
            ("services/api/src/Api/Program.cs", "Api.Web"),
        ]
        result = test_only_namespaces(decls)
        assert result == {"Shop", "Shop.Models", "Shop.Data"}

    def test_mixed_namespace_not_marked(self) -> None:
        from ai_council_shared.testness import test_only_namespaces

        decls = [
            ("src/App/Handler.cs", "App.Core"),
            ("tests/AppTests/HandlerTests.cs", "App.Core"),
        ]
        assert test_only_namespaces(decls) == set()


class TestIsTestNode:
    """The ONE rule the write path marks by (`node_row`) and L9 judges packages by.

    Two copies drifted before they were one: L9 read only the in-memory marks, the graph also
    marks by path and FQN, so a package the graph calls test code was judged as production.
    """

    def test_an_explicit_mark_decides(self) -> None:
        assert is_test_node("p::php_namespace/Shop.Models", {"is_test": True})
        assert is_test_node("p::php_namespace/Shop.Models", {"is_test": "true"})
        assert not is_test_node("p::python_package/tests.unit", {"is_test": False})

    def test_without_a_mark_the_path_or_the_fqn_decides(self) -> None:
        assert is_test_node("p::python_package/tests.unit.helpers", {})
        assert is_test_node("p::java_package/org.acme", {"file_path": "src/test/java/org/acme/A.java"})
        assert not is_test_node("p::java_package/org.acme", {"file_path": "src/main/java/org/acme/A.java"})


class TestTestHarnessDirectories:
    """A directory whose FIRST word is a test word marks test code (ADR-155).

    Measured on the stand, 2026-09-23: Keycloak keeps its test harness in `testsuite/` and
    `test-framework/`, most of it under `src/main/java` — 588 and 382 files the exact-name rule
    called production, and with them 87 packages (`org.keycloak.testsuite.*`,
    `org.keycloak.testframework.*`) that became a subsystem and architecture groups of their own.
    Every directory name the first-word rule newly marks across the stand's projects is test code or
    a test fixture; the names beside it that merely CONTAIN a test word are not.
    """

    def test_a_test_harness_directory_marks_its_code(self) -> None:
        assert is_test_path("keycloak/testsuite/utils/src/main/java/org/keycloak/testsuite/util/OAuthClient.java")
        assert is_test_path("keycloak/test-framework/core/src/main/java/org/keycloak/testframework/Foo.java")
        assert is_test_path("keycloak/testsuite/integration-arquillian/servers/auth-server/services/"
                            "testsuite-providers/pom.xml")
        assert is_test_path("northwind/ee-addons/test_l10n_ch_hr_payroll_account/__init__.py"), "an Odoo test addon"
        assert is_test_path("big-crm/extensions/k3crmLib/app/src/testing-utils/mocks/angular/cdk/index.ts")

    def test_a_name_that_only_contains_a_test_word_is_not_test_code(self) -> None:
        assert not is_test_path("git_test/src/app/main.py"), "a project named git_test, not its tests"
        assert not is_test_path("app/testografsdk/Client.cs"), "an SDK for the Testograf service"
        assert not is_test_path("services/attestation/verify.py")
        assert not is_test_path("crypto/e2e-encryption/session.ts"), "e2e names test code only as a whole name"

    def test_a_package_name_is_read_by_the_same_rule(self) -> None:
        assert is_test_fqn("p::java_package/org.keycloak.testsuite.util")
        assert is_test_fqn("p::java_package/org.keycloak.testframework")
        assert is_test_fqn("p::ts_module/app.src.testing-utils.mocks")
        assert not is_test_fqn("p::java_package/org.keycloak.services.attestation")
        assert not is_test_fqn("p::java_package/com.testograf.sdk")
