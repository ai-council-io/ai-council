"""Unit tests for L2 Python Dependency Plugin."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language, NodeData
from ai_council_plugins.l1_structure.python import PythonStructurePlugin
from ai_council_plugins.l2_dependencies.python import PythonDependencyPlugin


@pytest.fixture
def l1_plugin() -> PythonStructurePlugin:
    return PythonStructurePlugin()


@pytest.fixture
def l2_plugin() -> PythonDependencyPlugin:
    return PythonDependencyPlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


def _run_l1_l2(
    l1_plugin: PythonStructurePlugin,
    l2_plugin: PythonDependencyPlugin,
    tmp_path: Path,
    files: dict[str, str],
    project_id: str = "proj1",
) -> tuple[AnalysisResult, AnalysisResult]:
    project_path, file_list = _make_project(tmp_path, files)
    ctx_l1 = AnalysisContext(project_id, project_path, Language.PYTHON, file_list)
    l1_result = l1_plugin.analyze_structure(context=ctx_l1)
    assert l1_result is not None

    ctx_l2 = AnalysisContext(
        project_id, project_path, Language.PYTHON, file_list,
        previous_results={"L1_structure": l1_result},
    )
    l2_result = l2_plugin.analyze_dependencies(context=ctx_l2)
    assert l2_result is not None
    return l1_result, l2_result


class TestImportExtraction:
    def test_import_statement(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/a.py": "x = 1",
            "pkg/b.py": "import pkg.a",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        assert len(imports) == 1
        assert imports[0].source_fqn == "proj1::python_module/pkg.b"
        assert imports[0].target_fqn == "proj1::python_module/pkg.a"
        assert imports[0].properties["is_external"] is False

    def test_from_import_statement(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/models.py": "class User: pass",
            "pkg/service.py": "from pkg.models import User",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        assert len(imports) == 1
        assert imports[0].properties["names"] == ["User"]
        assert imports[0].properties["is_external"] is False


class TestRelativeImports:
    def test_relative_import_level_1(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/models.py": "class User: pass",
            "pkg/service.py": "from .models import User",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        assert len(imports) == 1
        assert imports[0].target_fqn == "proj1::python_module/pkg.models"
        assert imports[0].properties["is_external"] is False

    def test_relative_import_level_2(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "app/__init__.py": "",
            "app/sub/__init__.py": "",
            "app/models.py": "class User: pass",
            "app/sub/handler.py": "from ..models import User",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        assert len(imports) == 1
        assert imports[0].target_fqn == "proj1::python_module/app.models"


class TestExternalImports:
    def test_stdlib_marked_external(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/main.py": "import os\nimport json",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        assert len(imports) == 2
        assert all(e.properties["is_external"] is True for e in imports)

    def test_third_party_marked_external(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/main.py": "from pydantic import BaseModel",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        assert len(imports) == 1
        assert imports[0].properties["is_external"] is True
        assert "external::" in imports[0].target_fqn


class TestDependsOnAggregation:
    def test_depends_on_between_packages(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "app/__init__.py": "",
            "app/domain/__init__.py": "",
            "app/domain/models.py": "class User: pass",
            "app/service/__init__.py": "",
            "app/service/handler.py": "from app.domain.models import User",
        })
        depends = [e for e in l2.edges if e.edge_type == "DEPENDS_ON"]
        assert len(depends) == 1
        assert depends[0].source_fqn == "proj1::python_package/app.service"
        assert depends[0].target_fqn == "proj1::python_package/app.domain"
        assert depends[0].properties["import_count"] == 1

    def test_no_self_dependency(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/a.py": "x = 1",
            "pkg/b.py": "from pkg.a import x",
        })
        depends = [e for e in l2.edges if e.edge_type == "DEPENDS_ON"]
        assert len(depends) == 0  # Same package, no DEPENDS_ON


class TestCouplingMetrics:
    def test_coupling_values(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin, tmp_path: Path,
    ) -> None:
        """A depends on B (A→B). So A has Ce=1, B has Ca=1."""
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "root/__init__.py": "",
            "root/a/__init__.py": "",
            "root/a/mod.py": "from root.b.mod import x",
            "root/b/__init__.py": "",
            "root/b/mod.py": "x = 1",
        })

        def _get_pkg(fqn_suffix: str) -> NodeData | None:
            return next(
                (n for n in l2.nodes if n.label == "PythonPackage" and n.fqn.endswith(fqn_suffix)),
                None,
            )

        # Package 'root.a' depends on 'root.b' → Ce=1
        node_a = _get_pkg("/root.a")
        assert node_a is not None
        assert node_a.properties["efferent_coupling"] == 1
        assert node_a.properties["afferent_coupling"] == 0
        assert node_a.properties["instability"] == 1.0

        # Package 'root.b' is depended upon → Ca=1
        node_b = _get_pkg("/root.b")
        assert node_b is not None
        assert node_b.properties["afferent_coupling"] == 1
        assert node_b.properties["efferent_coupling"] == 0
        assert node_b.properties["instability"] == 0.0

    def test_instability_calculation(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin, tmp_path: Path,
    ) -> None:
        """Package with both Ca and Ce has instability = Ce/(Ca+Ce)."""
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "a/__init__.py": "",
            "a/mod.py": "from b.mod import x",
            "b/__init__.py": "",
            "b/mod.py": "from a.mod import y\ny = 1",
            "c/__init__.py": "",
            "c/mod.py": "from b.mod import x",
        })

        def _get_pkg(fqn_suffix: str) -> NodeData | None:
            return next(
                (n for n in l2.nodes if n.label == "PythonPackage" and n.fqn.endswith(fqn_suffix)),
                None,
            )

        # b has: Ca=2 (a and c depend on it), Ce=1 (depends on a)
        node_b = _get_pkg("/b")
        assert node_b is not None
        assert node_b.properties["afferent_coupling"] == 2
        assert node_b.properties["efferent_coupling"] == 1
        assert node_b.properties["instability"] == round(1 / 3, 3)


class TestFQNConsistency:
    def test_import_fqns_match_l1(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin, tmp_path: Path,
    ) -> None:
        """L2 IMPORTS edges should reference FQNs that exist in L1 results."""
        l1, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/a.py": "x = 1",
            "pkg/b.py": "from pkg.a import x",
        })
        l1_fqns = {n.fqn for n in l1.nodes}
        internal_imports = [e for e in l2.edges if e.edge_type == "IMPORTS" and not e.properties.get("is_external")]

        for edge in internal_imports:
            assert edge.source_fqn in l1_fqns or edge.source_fqn.startswith("proj1::python_module/")
            assert edge.target_fqn in l1_fqns or edge.target_fqn.startswith("proj1::python_module/")


class TestMonorepoSrcLayout:
    """Tests for monorepo structures with nested src/ directories."""

    def test_nested_src_layout_imports_resolved(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin, tmp_path: Path,
    ) -> None:
        """In monorepo, services/X/src/pkg/ imports should resolve as internal."""
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "services/svc-a/src/svc_a/__init__.py": "",
            "services/svc-a/src/svc_a/config.py": "SECRET = 42",
            "services/svc-a/src/svc_a/main.py": "from svc_a.config import SECRET",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        assert len(imports) == 1
        assert imports[0].properties["is_external"] is False

    def test_nested_src_cross_package_depends_on(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin, tmp_path: Path,
    ) -> None:
        """Cross-package imports in monorepo create DEPENDS_ON edges."""
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "services/svc-a/src/svc_a/__init__.py": "",
            "services/svc-a/src/svc_a/routes/__init__.py": "",
            "services/svc-a/src/svc_a/routes/handler.py": "from svc_a.config import SECRET",
            "services/svc-a/src/svc_a/config.py": "SECRET = 42",
            "packages/shared/src/shared_lib/__init__.py": "",
            "packages/shared/src/shared_lib/utils.py": "def helper(): pass",
            "services/svc-b/src/svc_b/__init__.py": "",
            "services/svc-b/src/svc_b/main.py": "from shared_lib.utils import helper",
        })
        depends = [e for e in l2.edges if e.edge_type == "DEPENDS_ON"]
        # svc_b → shared_lib cross-package dependency
        cross_pkg = [
            e for e in depends
            if "svc_b" in e.source_fqn and "shared_lib" in e.target_fqn
        ]
        assert len(cross_pkg) == 1

    def test_nested_src_coupling_metrics(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin, tmp_path: Path,
    ) -> None:
        """Coupling metrics are non-zero in monorepo with cross-package deps."""
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "packages/core/src/core_lib/__init__.py": "",
            "packages/core/src/core_lib/base.py": "class Base: pass",
            "services/api/src/api_svc/__init__.py": "",
            "services/api/src/api_svc/handler.py": "from core_lib.base import Base",
        })

        def _get_pkg(name_part: str) -> NodeData | None:
            return next(
                (n for n in l2.nodes if n.label == "PythonPackage" and name_part in n.fqn),
                None,
            )

        # api_svc depends on core_lib → Ce=1
        api_pkg = _get_pkg("api_svc")
        assert api_pkg is not None
        assert api_pkg.properties["efferent_coupling"] == 1

        # core_lib is depended upon → Ca=1
        core_pkg = _get_pkg("core_lib")
        assert core_pkg is not None
        assert core_pkg.properties["afferent_coupling"] == 1


class TestExtractImportableName:
    """Tests for _extract_importable_name helper.

    The boundary between the sys.path roots and the importable name is the
    topmost PACKAGE, read off the set L1 built from ``__init__.py`` — so each
    case states the packages its tree contains rather than relying on a
    directory being spelled ``src`` (AF-302).
    """

    def test_a_repo_directory_is_stripped_like_any_other_root(self) -> None:
        # The case the `src`-only rule could not see, and the one every project
        # has: the repository's own directory above its packages.
        from ai_council_plugins.l2_dependencies.python import _extract_importable_name
        assert _extract_importable_name(
            "myrepo.inventory.models", {"myrepo.inventory"},
        ) == "inventory.models"

    def test_simple_src_prefix(self) -> None:
        from ai_council_plugins.l2_dependencies.python import _extract_importable_name
        assert _extract_importable_name(
            "src.bookshop.config", {"src.bookshop"},
        ) == "bookshop.config"

    def test_nested_src_in_services(self) -> None:
        from ai_council_plugins.l2_dependencies.python import _extract_importable_name
        assert _extract_importable_name(
            "services.api-gateway.src.api_gateway.config",
            {"services.api-gateway.src.api_gateway"},
        ) == "api_gateway.config"

    def test_nested_src_in_packages(self) -> None:
        from ai_council_plugins.l2_dependencies.python import _extract_importable_name
        assert _extract_importable_name(
            "packages.shared.src.ai_council_shared.config",
            {"packages.shared.src.ai_council_shared"},
        ) == "ai_council_shared.config"

    def test_no_package_ancestor_returns_none(self) -> None:
        # A tree of loose files: nothing is importable under a shorter name, and
        # inventing an alias here would let unrelated modules resolve into each
        # other.
        from ai_council_plugins.l2_dependencies.python import _extract_importable_name
        assert _extract_importable_name("tests.unit.test_parser", set()) is None

    def test_a_name_already_at_the_root_gets_no_alias(self) -> None:
        # The control for the case above: the package IS the first segment, so
        # the importable name equals the dotted path and there is nothing to
        # alias. Without this, "strip the leading segments" could strip them all.
        from ai_council_plugins.l2_dependencies.python import _extract_importable_name
        assert _extract_importable_name("inventory.models", {"inventory"}) is None

    def test_double_src_uses_the_innermost_package(self) -> None:
        from ai_council_plugins.l2_dependencies.python import _extract_importable_name
        assert _extract_importable_name(
            "a.src.b.src.real_pkg.mod", {"a.src.b.src.real_pkg"},
        ) == "real_pkg.mod"

    def test_a_bare_module_on_a_src_root_still_resolves(self) -> None:
        # The residual the package rule cannot decide: `src/config.py` has no
        # package to anchor on, so the root's NAME is the only evidence left.
        from ai_council_plugins.l2_dependencies.python import _extract_importable_name
        assert _extract_importable_name("src.config", set()) == "config"


class TestServiceAliasCollision:
    """Regression: identically-named packages in different services must not
    create false cross-service DEPENDS_ON edges.

    Real-world case from aishka project:
    - billing/src/stt/models.py  (billing-internal STT billing logic)
    - stt_nvidia/src/stt/models.py  (nvidia STT service core)

    ``from stt.models import X`` inside billing must resolve to billing's
    own ``stt`` package, NOT to stt_nvidia's.
    """

    def test_same_name_packages_resolve_to_own_service(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin, tmp_path: Path,
    ) -> None:
        """billing/src/ui_billing imports 'stt.models' → billing.src.stt, not stt_nvidia.src.stt."""
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            # billing service
            "billing/src/stt/__init__.py": "",
            "billing/src/stt/models.py": "stt_vendor_table = 'billing_stt_data'",
            "billing/src/ui_billing/__init__.py": "",
            "billing/src/ui_billing/router.py": "from stt.models import stt_vendor_table",
            # stt_nvidia service
            "stt_nvidia/src/stt/__init__.py": "",
            "stt_nvidia/src/stt/models.py": "stt_model = 'nvidia_stt'",
            "stt_nvidia/src/transcriber/__init__.py": "",
            "stt_nvidia/src/transcriber/worker.py": "from stt.models import stt_model",
        })
        depends = [e for e in l2.edges if e.edge_type == "DEPENDS_ON"]
        # billing → stt_nvidia must NOT exist
        cross_svc = [
            e for e in depends
            if "billing" in e.source_fqn and "stt_nvidia" in e.target_fqn
        ]
        assert cross_svc == [], (
            f"False cross-service DEPENDS_ON: {[(e.source_fqn, e.target_fqn) for e in cross_svc]}"
        )
        # billing.ui_billing → billing.stt (same service) SHOULD exist
        within_billing = [
            e for e in depends
            if "billing" in e.source_fqn and "billing" in e.target_fqn
        ]
        assert len(within_billing) == 1
        assert "ui_billing" in within_billing[0].source_fqn
        assert "billing" in within_billing[0].target_fqn and "stt" in within_billing[0].target_fqn

    def test_three_way_collision(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin, tmp_path: Path,
    ) -> None:
        """Three services with 'processing' package: each resolves to its own."""
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            # stt_vendor service
            "stt_vendor/src/processing/__init__.py": "",
            "stt_vendor/src/processing/pipeline.py": "def run(): pass",
            "stt_vendor/src/records/__init__.py": "",
            "stt_vendor/src/records/handler.py": "from processing.pipeline import run",
            # stt_salute service
            "stt_salute/src/processing/__init__.py": "",
            "stt_salute/src/processing/pipeline.py": "def execute(): pass",
            "stt_salute/src/records/__init__.py": "",
            "stt_salute/src/records/handler.py": "from processing.pipeline import execute",
            # file_collector service
            "file_collector/src/processing/__init__.py": "",
            "file_collector/src/processing/pipeline.py": "def collect(): pass",
            "file_collector/src/files/__init__.py": "",
            "file_collector/src/files/handler.py": "from processing.pipeline import collect",
        })
        depends = [e for e in l2.edges if e.edge_type == "DEPENDS_ON"]
        # NO cross-service dependencies should exist
        for dep in depends:
            src_svc = dep.source_fqn.split("/")[1].split(".")[0] if "/" in dep.source_fqn else ""
            tgt_svc = dep.target_fqn.split("/")[1].split(".")[0] if "/" in dep.target_fqn else ""
            assert src_svc == tgt_svc, (
                f"Cross-service DEPENDS_ON: {dep.source_fqn} → {dep.target_fqn}"
            )
        # Each service should have within-service deps
        assert len(depends) == 3  # one per service

    def test_imports_edges_resolve_correctly(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin, tmp_path: Path,
    ) -> None:
        """IMPORTS edges target the same-service module, not the other service's."""
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "svc_a/src/shared/__init__.py": "",
            "svc_a/src/shared/utils.py": "helper = 1",
            "svc_a/src/core/__init__.py": "",
            "svc_a/src/core/main.py": "from shared.utils import helper",
            "svc_b/src/shared/__init__.py": "",
            "svc_b/src/shared/utils.py": "other = 2",
            "svc_b/src/core/__init__.py": "",
            "svc_b/src/core/main.py": "from shared.utils import other",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS" and not e.properties.get("is_external")]
        for imp in imports:
            # Source and target should be in the same service
            src_svc = imp.source_fqn.split("/")[1].split(".")[0] if "/" in imp.source_fqn else ""
            tgt_svc = imp.target_fqn.split("/")[1].split(".")[0] if "/" in imp.target_fqn else ""
            assert src_svc == tgt_svc, (
                f"Cross-service IMPORTS: {imp.source_fqn} → {imp.target_fqn}"
            )


class TestGetServiceRoot:
    """Tests for _get_service_root helper.

    The service root is what an alias is SCOPED to, so that two services of one
    project sharing a package name do not resolve into each other. A ``src``
    segment names it directly; without one, the directories above the topmost
    package play the same part (AF-302).
    """

    def test_simple_service(self) -> None:
        from ai_council_plugins.l2_dependencies.python import _get_service_root
        assert _get_service_root("billing.src.stt.models", {"billing.src.stt"}) == "billing"

    def test_nested_service(self) -> None:
        from ai_council_plugins.l2_dependencies.python import _get_service_root
        assert _get_service_root(
            "services.api.src.api_svc.main", {"services.api.src.api_svc"},
        ) == "services.api"

    def test_the_repo_directory_scopes_an_alias_without_a_src_segment(self) -> None:
        # Two repositories of one project each holding a package called `utils`
        # must keep their aliases apart; before AF-302 this shape produced no
        # alias at all, so there was nothing to scope.
        from ai_council_plugins.l2_dependencies.python import _get_service_root
        assert _get_service_root("myrepo.utils.text", {"myrepo.utils"}) == "myrepo"

    def test_no_service_root(self) -> None:
        from ai_council_plugins.l2_dependencies.python import _get_service_root
        assert _get_service_root("src.config", set()) is None

    def test_plain_path(self) -> None:
        # The package is already at the root, so there is nothing above it.
        from ai_council_plugins.l2_dependencies.python import _get_service_root
        assert _get_service_root("pkg.models", {"pkg"}) is None


class TestClientConventionDeps:
    """Tests for convention-based HTTP client dependency detection."""

    def test_clients_package_creates_cross_service_edge(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin, tmp_path: Path,
    ) -> None:
        """Monorepo with logic/src/clients/billing/ → DEPENDS_ON edge with source='client_convention'."""
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            # logic service with a client for billing
            "logic/src/__init__.py": "",
            "logic/src/clients/__init__.py": "",
            "logic/src/clients/billing/__init__.py": "",
            "logic/src/clients/billing/client.py": "def get_invoice(): pass",
            "logic/src/handlers/__init__.py": "",
            "logic/src/handlers/main.py": "x = 1",
            # billing service
            "billing/src/__init__.py": "",
            "billing/src/api/__init__.py": "",
            "billing/src/api/routes.py": "def create_invoice(): pass",
        })
        convention_deps = [
            e for e in l2.edges
            if e.edge_type == "DEPENDS_ON" and e.properties.get("source") == "client_convention"
        ]
        assert len(convention_deps) == 1
        assert "logic" in convention_deps[0].source_fqn
        assert "billing" in convention_deps[0].target_fqn
        assert convention_deps[0].properties["import_count"] == 0

    def test_no_false_positive_for_unknown_target(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin, tmp_path: Path,
    ) -> None:
        """logic/src/clients/unknown/ where 'unknown' is not a service → no edge."""
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "logic/src/__init__.py": "",
            "logic/src/clients/__init__.py": "",
            "logic/src/clients/unknown/__init__.py": "",
            "logic/src/clients/unknown/client.py": "def call_api(): pass",
            "logic/src/handlers/__init__.py": "",
            "logic/src/handlers/main.py": "x = 1",
        })
        convention_deps = [
            e for e in l2.edges
            if e.edge_type == "DEPENDS_ON" and e.properties.get("source") == "client_convention"
        ]
        assert convention_deps == []

    def test_convention_and_import_deps_coexist(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin, tmp_path: Path,
    ) -> None:
        """Both convention-based and import-based DEPENDS_ON edges can exist between same services."""
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            # logic service
            "logic/src/__init__.py": "",
            "logic/src/clients/__init__.py": "",
            "logic/src/clients/billing/__init__.py": "",
            "logic/src/clients/billing/client.py": "from billing.src.api.schemas import Invoice",
            # logic also imports from billing directly
            "logic/src/handlers/__init__.py": "",
            "logic/src/handlers/main.py": "from billing.src.api.schemas import Invoice",
            # billing service
            "billing/src/__init__.py": "",
            "billing/src/api/__init__.py": "",
            "billing/src/api/schemas.py": "class Invoice: pass",
        })
        all_deps = [e for e in l2.edges if e.edge_type == "DEPENDS_ON"]
        convention_deps = [e for e in all_deps if e.properties.get("source") == "client_convention"]
        import_deps = [e for e in all_deps if "source" not in e.properties]
        # Both types should exist
        assert len(convention_deps) >= 1
        assert len(import_deps) >= 1


class TestSkipsNonPython:
    def test_skips_non_python_language(
        self, l2_plugin: PythonDependencyPlugin, tmp_path: Path,
    ) -> None:
        project_path, files = _make_project(tmp_path, {"main.py": "import os"})
        ctx = AnalysisContext("proj1", project_path, Language.TYPESCRIPT, files)
        result = l2_plugin.analyze_dependencies(context=ctx)
        assert result is None

    def test_works_without_l1_results(
        self, l2_plugin: PythonDependencyPlugin, tmp_path: Path,
    ) -> None:
        """L2 reconstructs module_fqns from files when L1 not in memory."""
        project_path, files = _make_project(tmp_path, {"main.py": "import os"})
        ctx = AnalysisContext("proj1", project_path, Language.PYTHON, files)
        result = l2_plugin.analyze_dependencies(context=ctx)
        assert result is not None
        assert len(result.errors) == 0
        # Should still produce IMPORTS edge
        imports = [e for e in result.edges if e.edge_type == "IMPORTS"]
        assert len(imports) >= 1


class TestPartialScopeCoupling:
    """M15: a partial-scope run (per-file reanalysis) must not emit
    project-wide coupling nodes — storing counts computed over one file's
    edges zeroes every other package's afferent/efferent coupling."""

    def test_full_run_emits_coupling_nodes(self, tmp_path: Path) -> None:
        _, l2 = _run_l1_l2(
            PythonStructurePlugin(), PythonDependencyPlugin(), tmp_path,
            {
                "pkg_a/__init__.py": "",
                "pkg_a/mod.py": "import pkg_b.mod\n",
                "pkg_b/__init__.py": "",
                "pkg_b/mod.py": "x = 1\n",
            },
        )
        assert any(
            "afferent_coupling" in n.properties for n in l2.nodes
        )

    def test_partial_scope_emits_no_coupling_nodes(self, tmp_path: Path) -> None:
        from ai_council_plugins.context import AffectedScope

        (tmp_path / "pkg_a").mkdir()
        (tmp_path / "pkg_a" / "__init__.py").write_text("")
        (tmp_path / "pkg_a" / "mod.py").write_text("import pkg_b.mod\n")
        (tmp_path / "pkg_b").mkdir()
        (tmp_path / "pkg_b" / "__init__.py").write_text("")
        (tmp_path / "pkg_b" / "mod.py").write_text("x = 1\n")

        l1_plugin = PythonStructurePlugin()
        l2_plugin = PythonDependencyPlugin()
        files = sorted(tmp_path.rglob("*.py"))
        ctx_l1 = AnalysisContext("proj1", tmp_path, Language.PYTHON, files)
        l1_result = l1_plugin.analyze_structure(context=ctx_l1)
        assert l1_result is not None

        scope = AffectedScope(
            changed_file_paths=frozenset({"pkg_a/mod.py"}),
            changed_module_fqns=frozenset(),
            changed_package_fqns=frozenset(),
            affected_class_fqns=frozenset(),
            affected_function_fqns=frozenset(),
            structural_change=False,
        )
        ctx_l2 = AnalysisContext(
            "proj1", tmp_path, Language.PYTHON,
            [tmp_path / "pkg_a" / "mod.py"],
            previous_results={"L1_structure": l1_result},
            affected_scope=scope,
        )
        l2 = l2_plugin.analyze_dependencies(context=ctx_l2)
        assert l2 is not None
        # IMPORTS/DEPENDS_ON edges still refresh; coupling nodes must not.
        assert l2.nodes == []
        assert any(e.edge_type == "IMPORTS" for e in l2.edges)


class TestRepoDirectoryIsNotAnImportRoot:
    """A repo cloned one level below the project root must still resolve its own imports.

    Every analysed repository is laid out as ``<project root>/<repo name>/…`` — the
    directory tree in the live graph reads ``directory/.`` then ``directory/<repo>``,
    on every project on the install. So every dotted module path carries the repo
    directory as its first segment, while the source imports itself WITHOUT it.

    The alias that strips such a non-importable prefix used to fire only on a path
    containing a ``src`` segment, so a repository whose packages sit at its root — the
    commonest Python layout there is, and the shape of the smoke fixture — had every
    absolute intra-repo import resolved as EXTERNAL: no internal IMPORTS edge and no
    DEPENDS_ON at all (AF-302).

    Relative imports were never affected: they are built from the source module's own
    dotted name, which carries the same prefix.
    """

    def test_absolute_intra_repo_import_resolves_under_a_repo_directory(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin,
        tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "myrepo/inventory/__init__.py": "",
            "myrepo/inventory/models.py": "class Item:\n    pass\n",
            "myrepo/reporting/__init__.py": "",
            "myrepo/reporting/service.py": "from inventory.models import Item\n",
        })

        internal = [
            e for e in l2.edges
            if e.edge_type == "IMPORTS"
            and str(e.properties.get("is_external", "")).lower() != "true"
        ]
        depends = [e for e in l2.edges if e.edge_type == "DEPENDS_ON"]

        assert internal, "the intra-repo import was resolved as external"
        assert len(depends) == 1, f"expected one package dependency, got {depends}"

    def test_the_same_tree_without_the_repo_directory_still_resolves(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin,
        tmp_path: Path,
    ) -> None:
        # The positive control. Without it the case above cannot tell "the alias now
        # reaches this shape" from "any nesting resolves"; this arm passed BEFORE the
        # change, so a fix that broke it would be a regression the pair catches.
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "inventory/__init__.py": "",
            "inventory/models.py": "class Item:\n    pass\n",
            "reporting/__init__.py": "",
            "reporting/service.py": "from inventory.models import Item\n",
        })

        assert len([e for e in l2.edges if e.edge_type == "DEPENDS_ON"]) == 1

    def test_two_repositories_with_identical_inner_paths_do_not_collapse(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin,
        tmp_path: Path,
    ) -> None:
        """A multi-repo project is where the repo directory is LOAD-BEARING.

        Five of this install's projects hold several repositories, and there the
        leading segment is not an artefact — it is the only thing telling two
        modules apart. Stripping it without scoping the alias would give two inputs
        one slot, and a collision inside an alias map is invisible by construction:
        nothing errors, the graph simply grows edges between modules of different
        repositories, or loses one.

        The discriminating input was supplied by a peer session and is kept here
        rather than in anyone's scratch file: identical inner paths, different
        repositories, no ``src`` segment to scope on.

        The FIRST version of this input imported WITHIN one package and produced no
        DEPENDS_ON in either arm — including the control — because a package does
        not depend on itself. It could not have answered the question either way,
        so the import is cross-package here and the single-repo control below
        proves an edge is producible at all.
        """
        tree = {}
        for repo in ("repo-api", "repo-web"):
            tree[f"{repo}/inv/__init__.py"] = ""
            tree[f"{repo}/inv/models.py"] = "class Item:\n    pass\n"
            tree[f"{repo}/rep/__init__.py"] = ""
            tree[f"{repo}/rep/svc.py"] = "from inv.models import Item\n"
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, tree)

        edges = {
            (e.source_fqn.split("/")[-1], e.target_fqn.split("/")[-1])
            for e in l2.edges if e.edge_type == "DEPENDS_ON"
        }
        assert edges == {
            ("repo-api.rep", "repo-api.inv"),
            ("repo-web.rep", "repo-web.inv"),
        }, f"an alias leaked across repositories: {edges}"

    def test_one_repository_of_that_shape_does_produce_an_edge(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin,
        tmp_path: Path,
    ) -> None:
        # The positive control for the case above. Without it, "no cross-repo edge"
        # is satisfied by a tree that produces no edges at all — which is exactly
        # what the first version of that input did.
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "solo/inv/__init__.py": "",
            "solo/inv/models.py": "class Item:\n    pass\n",
            "solo/rep/__init__.py": "",
            "solo/rep/svc.py": "from inv.models import Item\n",
        })

        assert len([e for e in l2.edges if e.edge_type == "DEPENDS_ON"]) == 1

    def test_a_tree_with_no_package_ancestor_gains_no_alias(
        self, l1_plugin: PythonStructurePlugin, l2_plugin: PythonDependencyPlugin,
        tmp_path: Path,
    ) -> None:
        # The other direction, and the reason stripping stops at the first real
        # package rather than at the first segment: a tree with no package ancestor
        # must produce no alias, or unrelated top-level scripts resolve into each
        # other and the graph grows dependencies nobody wrote.
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "scripts/one/thing.py": "class A:\n    pass\n",
            "scripts/two/other.py": "from thing import A\n",
        })

        internal = [
            e for e in l2.edges
            if e.edge_type == "IMPORTS"
            and str(e.properties.get("is_external", "")).lower() != "true"
        ]
        assert not internal, f"a package-less tree resolved an import: {internal}"
