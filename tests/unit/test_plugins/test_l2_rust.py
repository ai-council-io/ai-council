"""L2 for Rust: `use` paths and qualified paths resolved by Rust's own path rules, through the real L1."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ai_council_plugins.context import AffectedScope, AnalysisContext, AnalysisResult, Language
from ai_council_plugins.l1_structure.rust import RustStructurePlugin
from ai_council_plugins.l2_dependencies.rust import RustDependencyPlugin

if TYPE_CHECKING:
    from pathlib import Path


def _run(tmp_path: Path, files: dict[str, str], *, scope: AffectedScope | None = None) -> AnalysisResult:
    paths = []
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if path.suffix == ".rs":
            paths.append(path)
    paths.sort()
    l1 = RustStructurePlugin().analyze_structure(
        context=AnalysisContext("p", tmp_path, Language.RUST, paths),
    )
    assert l1 is not None
    result = RustDependencyPlugin().analyze_dependencies(context=AnalysisContext(
        "p", tmp_path, Language.RUST, paths, previous_results={"L1_structure": l1}, affected_scope=scope,
    ))
    assert result is not None
    return result


def _depends(result: AnalysisResult) -> set[tuple[str, str]]:
    prefix = "p::rust_module/"
    return {
        (e.source_fqn.removeprefix(prefix), e.target_fqn.removeprefix(prefix))
        for e in result.edges if e.edge_type == "DEPENDS_ON"
    }


def _imports(result: AnalysisResult) -> dict[str, tuple[str, bool]]:
    return {
        e.properties["import_name"]: (e.target_fqn, e.properties["is_external"])
        for e in result.edges if e.edge_type == "IMPORTS"
    }


_CRATE = {"Cargo.toml": '[package]\nname = "app"\n'}
_LAYOUT = {
    **_CRATE,
    "src/lib.rs": "pub mod a;\npub mod b;\n",
    "src/a/mod.rs": "pub mod deep;\npub fn f() {}\npub struct C;\n",
    "src/a/deep.rs": "pub struct D;\n",
    "src/b.rs": "",
}


def test_a_crate_path_names_the_module_that_declares_the_item(tmp_path: Path) -> None:
    result = _run(tmp_path, {**_LAYOUT, "src/b.rs": "use crate::a::deep::D;\nuse crate::a::f;\n"})

    assert _depends(result) == {("app.b", "app.a.deep"), ("app.b", "app.a")}
    assert _imports(result)["crate::a::deep::D"] == ("p::rust_module/app.a.deep", False)


def test_a_use_list_and_a_glob_are_each_an_import(tmp_path: Path) -> None:
    result = _run(tmp_path, {**_LAYOUT, "src/b.rs": "use crate::{a::C, a::deep::*};\n"})

    imports = _imports(result)
    assert set(imports) == {"crate::a::C", "crate::a::deep::*"}
    assert [e.properties["is_wildcard"] for e in result.edges
            if e.edge_type == "IMPORTS" and e.properties["import_name"].endswith("*")] == [True]
    assert _depends(result) == {("app.b", "app.a"), ("app.b", "app.a.deep")}


def test_super_self_and_a_child_module_are_read_from_where_the_use_stands(tmp_path: Path) -> None:
    result = _run(tmp_path, {
        **_LAYOUT,
        "src/a/deep.rs": "use super::C;\npub struct D;\n",
        "src/a/mod.rs": "pub mod deep;\nuse self::deep::D;\nuse deep::D as Same;\npub struct C;\n",
    })

    assert _depends(result) == {("app.a.deep", "app.a"), ("app.a", "app.a.deep")}


def test_a_child_module_a_macro_declares_is_still_a_child(tmp_path: Path) -> None:
    """tokio declares its modules inside `cfg_rt! { mod … }`: the declaration is a macro's token, but
    the module is the file its path names, and a `use` of it from its parent is relative."""
    result = _run(tmp_path, {
        **_LAYOUT,
        "src/a/mod.rs": "macro_rules! cfg_x { ($($i:item)*) => { $($i)* } }\ncfg_x! { pub mod deep; }\nuse deep::D;\n",
    })

    assert _depends(result) == {("app.a", "app.a.deep")}


def test_the_standard_library_and_other_crates_are_imports_without_a_dependency(tmp_path: Path) -> None:
    result = _run(tmp_path, {**_LAYOUT, "src/b.rs": "use std::fmt;\nuse serde::Serialize;\n"})

    assert _imports(result) == {
        "std::fmt": ("external::rust_module/std.fmt", True),
        "serde::Serialize": ("external::rust_module/serde.Serialize", True),
    }
    assert _depends(result) == set()


def test_a_workspace_crate_is_a_dependency_by_its_name_and_by_a_global_path(tmp_path: Path) -> None:
    result = _run(tmp_path, {
        "Cargo.toml": '[workspace]\nmembers = ["core", "cli"]\n',
        "core/Cargo.toml": '[package]\nname = "my-core"\n',
        "core/src/lib.rs": "pub mod model;\n",
        "core/src/model.rs": "pub struct User;\n",
        "cli/Cargo.toml": '[package]\nname = "cli"\n',
        "cli/src/main.rs": "use my_core::model::User;\nuse ::my_core as core_crate;\nextern crate my_core;\n",
    })

    assert _depends(result) == {("cli", "my_core.model"), ("cli", "my_core")}


def test_a_path_written_in_code_is_a_dependency_and_not_an_import(tmp_path: Path) -> None:
    result = _run(tmp_path, {
        **_LAYOUT,
        "src/b.rs": "pub fn g() -> crate::a::C { crate::a::f(); crate::a::C }\n",
    })

    assert _depends(result) == {("app.b", "app.a")}
    assert _imports(result) == {}


def test_a_use_inside_an_inline_module_belongs_to_that_module(tmp_path: Path) -> None:
    result = _run(tmp_path, {
        **_LAYOUT,
        "src/b.rs": "mod inner {\n    use crate::a::f;\n    pub fn g() { f() }\n}\n",
    })

    assert _depends(result) == {("app.b.inner", "app.a")}


def test_a_re_export_is_a_dependency_too(tmp_path: Path) -> None:
    result = _run(tmp_path, {**_LAYOUT, "src/lib.rs": "pub mod a;\npub mod b;\npub use a::deep::D;\n"})

    assert _depends(result) == {("app", "app.a.deep")}


def test_an_item_of_the_same_module_is_no_dependency(tmp_path: Path) -> None:
    result = _run(tmp_path, {**_LAYOUT, "src/a/mod.rs": "pub mod deep;\nuse self::C as Alias;\npub struct C;\n"})

    assert _depends(result) == set()


def test_coupling_is_written_on_modules_by_a_full_run_only(tmp_path: Path) -> None:
    files = {**_LAYOUT, "src/b.rs": "use crate::a::f;\n"}
    full = _run(tmp_path, files)

    coupling = {n.fqn: n.properties for n in full.nodes if n.label == "RustModule"}
    assert coupling["p::rust_module/app.a"]["afferent_coupling"] == 1
    assert coupling["p::rust_module/app.b"]["efferent_coupling"] == 1

    partial = _run(tmp_path, files, scope=AffectedScope(
        changed_file_paths=frozenset({"src/b.rs"}),
        changed_module_fqns=frozenset({"p::rust_file/src/b.rs"}),
        changed_package_fqns=frozenset({"p::rust_module/app.b"}),
        affected_class_fqns=frozenset(), affected_function_fqns=frozenset(), structural_change=False,
    ))
    assert [n for n in partial.nodes if n.label == "RustModule"] == []
