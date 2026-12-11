"""Snapshot test: L1-L10 analysis on the Rust workspace reference project (a library crate and a binary).

The answers are Rust's own: a module per file and per `mod {}` block, a crate per `Cargo.toml` with
`-` read as `_`, calls named only where Rust's path and type rules name one function. Calls inside a
macro's tokens (`println!`, `format!`, `assert_eq!`, `vec!`) are not seen; a `for` loop's variable
has no written type, so a call on it is not an edge.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from ai_council_plugins.runner import run_analysis

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisResult

REFERENCE_PROJECT = Path(__file__).parent / "projects" / "rust_workspace"
PROJECT_ID = "shop_rust"


@cache
def _results() -> dict[str, AnalysisResult]:
    """One full analysis for the module, run when the first test asks — a failure is that test's."""
    return run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["rust"])


def _layer(name: str) -> AnalysisResult:
    results = _results()
    assert name in results, f"no {name} result: {sorted(results)}"
    return results[name]


def _short(fqn: str) -> str:
    """`shop_rust::rust_function/shop_cli.main` → `shop_cli.main`; a trait impl's `@suffix` dropped."""
    return fqn.split("/", 1)[1].split("@", 1)[0]


class TestL1Structure:
    def test_a_module_per_file_and_per_inline_block(self) -> None:
        modules = {n.properties["name"] for n in _layer("L1_structure").nodes if n.label == "RustModule"}
        assert modules == {
            "shop_core", "shop_core.entities", "shop_core.entities.category", "shop_core.entities.product",
            "shop_core.model", "shop_core.schema", "shop_core.store", "shop_core.store.tests", "shop_cli",
        }

    def test_every_source_file_is_a_rust_file(self) -> None:
        assert len([n for n in _layer("L1_structure").nodes if n.label == "RustFile"]) == 8


class TestL2Dependencies:
    def test_uses_between_crates_and_modules(self) -> None:
        prefix = f"{PROJECT_ID}::rust_module/"
        depends = {
            (e.source_fqn.removeprefix(prefix), e.target_fqn.removeprefix(prefix))
            for e in _layer("L2_dependencies").edges if e.edge_type == "DEPENDS_ON"
        }
        assert depends == {
            ("shop_cli", "shop_core.model"), ("shop_cli", "shop_core.store"),
            ("shop_core.store", "shop_core.model"), ("shop_core.store.tests", "shop_core.store"),
        }


class TestL3Metrics:
    def _function(self, short: str) -> dict[str, object]:
        functions = [n for n in _layer("L3_metrics").nodes if n.label == "Function"]
        return next(n.properties for n in functions if _short(n.fqn) == short)

    def test_types_and_traits_are_classes(self) -> None:
        names = sorted(n.properties["name"] for n in _layer("L3_metrics").nodes if n.label == "Class")
        assert names == sorted([
            "Named", "Priced", "User", "Order", "Status", "Store", "MemoryStore",
            "Model", "Relation", "Model", "Relation",
        ])
        classes = [n for n in _layer("L3_metrics").nodes if n.label == "Class"]
        traits = {n.properties["name"] for n in classes if n.properties.get("is_interface")}
        assert traits == {"Named", "Priced", "Store"}

    def test_supertraits_and_impls(self) -> None:
        edges = {
            (e.edge_type, _short(e.source_fqn), _short(e.target_fqn))
            for e in _layer("L3_metrics").edges if e.edge_type in ("INHERITS", "IMPLEMENTS")
        }
        assert edges == {
            ("INHERITS", "shop_core.model.Priced", "shop_core.model.Named"),
            ("IMPLEMENTS", "shop_core.model.User", "shop_core.model.Named"),
            ("IMPLEMENTS", "shop_core.model.Order", "shop_core.model.Named"),
            ("IMPLEMENTS", "shop_core.model.Order", "shop_core.model.Priced"),
            ("IMPLEMENTS", "shop_core.store.MemoryStore", "shop_core.store.Store"),
        }

    def test_a_free_function_a_test_and_the_complexity_of_a_loop(self) -> None:
        assert self._function("shop_cli.main")["is_method"] is False
        assert self._function("shop_core.store.tests.an_empty_store_totals_zero")["is_test"] is True
        assert self._function("shop_core.store.fill")["cyclomatic_complexity"] == 2

    def test_calls_are_the_ones_rust_names(self) -> None:
        edges = _layer("L3_metrics").edges
        calls = {(_short(e.source_fqn), _short(e.target_fqn)) for e in edges if e.edge_type == "CALLS"}
        assert calls == {
            ("shop_cli.main", "shop_core.model.User.new"),
            ("shop_cli.main", "shop_core.store.MemoryStore.new"),
            ("shop_cli.main", "shop_core.store.fill"),
            ("shop_cli.main", "shop_core.model.User.name"),
            ("shop_cli.main", "shop_cli.report"),
            ("shop_cli.report", "shop_core.store.MemoryStore.total"),
            ("shop_core.store.fill", "shop_core.store.Store.add"),
            ("shop_core.store.fill", "shop_core.store.Store.total"),
            ("shop_core.store.tests.an_empty_store_totals_zero", "shop_core.store.MemoryStore.new"),
        }

    def test_every_function_says_its_calls_are_exact(self) -> None:
        coverage = {n.properties.get("call_coverage") for n in _layer("L3_metrics").nodes if n.label == "Function"}
        assert coverage == {"exact"}


class TestDataLayer:
    def test_diesel_and_sea_orm_tables(self) -> None:
        tables = {n.properties["name"] for n in _layer("data_layer").nodes if n.label == "Table"}
        assert tables == {"users", "orders", "categories", "products"}

    def test_models_map_to_their_tables_and_keys_reference_theirs(self) -> None:
        edges = _layer("data_layer").edges
        maps_to = {(_short(e.source_fqn), e.target_fqn.rsplit("/", 1)[-1]) for e in edges if e.edge_type == "MAPS_TO"}
        assert maps_to == {
            ("shop_core.model.User", "users"), ("shop_core.model.Order", "orders"),
            ("shop_core.entities.category.Model", "categories"), ("shop_core.entities.product.Model", "products"),
        }
        assert len([e for e in _layer("data_layer").edges if e.edge_type == "REFERENCES"]) == 2


def test_every_layer_runs_without_an_error() -> None:
    assert {layer: result.errors for layer, result in _results().items() if result.errors} == {}
