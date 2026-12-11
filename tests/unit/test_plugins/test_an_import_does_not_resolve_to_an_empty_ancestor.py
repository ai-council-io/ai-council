"""A library import is not a dependency on the project package it shares a root with.

L2 resolved an import it could not match exactly to the LONGEST known package prefix. Every
`org.*` library import in a project under `org.keycloak` therefore became a dependency on the
project's own package `org` — a node with no files, only children. Measured on the stand,
2026-09-24: Keycloak 979 such edges into `org`, `com` and `org.freedesktop` (`God component: org
(Ca=698)`, and `org` sitting inside the `models` subsystem); spring-petclinic and its Kotlin twin
12 each into `org.springframework`; big-crm 589 into `Symfony`, `Symfony.Component` and
`Symfony.Component.DependencyInjection`, ancestors of two vendored files.

The prefix fallback exists for one legitimate case each: a nested type in Java and Kotlin
(`a.b.Outer.Inner` imports from package `a.b`), a function or constant in PHP
(`use function App\\Helpers\\format`). The fixture keeps both working — the controls — and asks
the REAL L1 and L2 of each language for the rest.
"""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.context import AnalysisResult, Language
from ai_council_plugins.runner import run_analysis


def _l2(tmp_path: Path, language: Language, files: dict[str, str]) -> AnalysisResult:
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return run_analysis(tmp_path, "p", [language], layers=["L1", "L2"])["L2_dependencies"]


def _depends_on(result: AnalysisResult) -> set[tuple[str, str]]:
    def short(fqn: str) -> str:
        return fqn.split("/", 1)[1]

    return {
        (short(e.source_fqn), short(e.target_fqn)) for e in result.edges if e.edge_type == "DEPENDS_ON"
    }


def _internal_imports(result: AnalysisResult) -> set[str]:
    """What each IMPORTS edge says it imports, for the imports L2 calls the project's own."""
    return {
        str(e.properties["import_name"]) for e in result.edges
        if e.edge_type == "IMPORTS" and not e.properties.get("is_external")
    }


_JAVA = {
    "src/org/keycloak/models/RealmModel.java": (
        "package org.keycloak.models;\n"
        "public interface RealmModel {\n    enum SearchableFields { ID }\n}\n"
    ),
    "src/org/keycloak/util/ldap/LdapUtil.java": (
        "package org.keycloak.util.ldap;\n"
        "import org.apache.directory.api.ldap.model.name.Dn;\n"
        "import com.google.common.base.Preconditions;\n"
        "import org.keycloak.models.RealmModel;\n"
        "import org.keycloak.models.RealmModel.SearchableFields;\n"
        "public class LdapUtil {}\n"
    ),
    "src/com/acme/Provider.java": "package com.acme;\npublic class Provider {}\n",
}


def test_a_java_library_import_depends_on_nothing_in_the_project(tmp_path: Path) -> None:
    result = _l2(tmp_path, Language.JAVA, _JAVA)

    assert _depends_on(result) == {("org.keycloak.util.ldap", "org.keycloak.models")}, _depends_on(result)
    assert _internal_imports(result) == {
        "org.keycloak.models.RealmModel", "org.keycloak.models.RealmModel.SearchableFields",
    }


def test_a_java_nested_type_still_resolves_to_its_package(tmp_path: Path) -> None:
    """The control: the only import left is the nested type, and it must still land."""
    files = dict(_JAVA)
    files["src/org/keycloak/util/ldap/LdapUtil.java"] = (
        "package org.keycloak.util.ldap;\n"
        "import org.keycloak.models.RealmModel.SearchableFields;\n"
        "public class LdapUtil {}\n"
    )

    assert _depends_on(_l2(tmp_path, Language.JAVA, files)) == {
        ("org.keycloak.util.ldap", "org.keycloak.models"),
    }


def test_a_kotlin_library_function_import_is_not_a_project_dependency(tmp_path: Path) -> None:
    """The control is `vet`: its only import is a lower-case top-level function of the project's own
    `system` package, and it must still land — the capital-letter rule reads the segment AFTER a
    package prefix, never the imported symbol."""
    result = _l2(tmp_path, Language.KOTLIN, {
        "src/org/springframework/samples/petclinic/owner/Owner.kt": (
            "package org.springframework.samples.petclinic.owner\n\nclass Owner\n"
        ),
        "src/org/springframework/samples/petclinic/system/Cache.kt": (
            "package org.springframework.samples.petclinic.system\n\nfun cached() {}\n"
        ),
        "src/org/springframework/samples/petclinic/vet/Vets.kt": (
            "package org.springframework.samples.petclinic.vet\n\n"
            "import org.springframework.samples.petclinic.system.cached\n\n"
            "class Vets\n"
        ),
        "src/org/springframework/samples/petclinic/PetClinicApplication.kt": (
            "package org.springframework.samples.petclinic\n\n"
            "import org.springframework.boot.runApplication\n"
            "import org.springframework.boot.autoconfigure.SpringBootApplication\n"
            "import org.springframework.samples.petclinic.owner.Owner\n\n"
            "class PetClinicApplication\n"
        ),
    })

    assert _depends_on(result) == {
        ("org.springframework.samples.petclinic", "org.springframework.samples.petclinic.owner"),
        ("org.springframework.samples.petclinic.vet", "org.springframework.samples.petclinic.system"),
    }, _depends_on(result)
    assert _internal_imports(result) == {
        "org.springframework.samples.petclinic.owner.Owner",
        "org.springframework.samples.petclinic.system.cached",
    }


def test_a_php_library_class_is_not_a_dependency_on_a_vendored_ancestor(tmp_path: Path) -> None:
    result = _l2(tmp_path, Language.PHP, {
        "src/Symfony/Component/DependencyInjection/Loader/Configurator/Fixture.php": (
            "<?php\nnamespace Symfony\\Component\\DependencyInjection\\Loader\\Configurator;\nclass Fixture {}\n"
        ),
        "src/App/Helpers/Formatter.php": "<?php\nnamespace App\\Helpers;\nclass Formatter {}\n",
        "src/App/Service/Report.php": (
            "<?php\nnamespace App\\Service;\n"
            "use Symfony\\Component\\DependencyInjection\\ContainerBuilder;\n"
            "use Symfony\\Component\\HttpFoundation\\Request;\n"
            "use function App\\Helpers\\format;\n"
            "class Report {}\n"
        ),
    })

    assert _depends_on(result) == {("App.Service", "App.Helpers")}, _depends_on(result)
    assert _internal_imports(result) == {"App\\Helpers\\format"}, _internal_imports(result)
