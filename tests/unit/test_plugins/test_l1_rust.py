"""L1 for Rust: crates and modules as `RustModule`, files as `RustFile`, by Cargo's own layout."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.l1_structure.rust import RustStructurePlugin

if TYPE_CHECKING:
    from pathlib import Path


def _run(tmp_path: Path, files: dict[str, str]) -> AnalysisResult:
    paths = []
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if path.suffix == ".rs":
            paths.append(path)
    result = RustStructurePlugin().analyze_structure(
        context=AnalysisContext("p", tmp_path, Language.RUST, sorted(paths)),
    )
    assert result is not None
    return result


def _modules(result: AnalysisResult) -> dict[str, dict]:
    return {n.fqn: n.properties for n in result.nodes if n.label == "RustModule"}


def _edges(result: AnalysisResult, edge_type: str) -> set[tuple[str, str]]:
    return {(e.source_fqn, e.target_fqn) for e in result.edges if e.edge_type == edge_type}


_PACKAGE = {
    "Cargo.toml": '[package]\nname = "council-hooks"\n',
    "src/lib.rs": "pub mod claude_code;\n",
    "src/main.rs": "fn main() {}\n",
    "src/claude_code/mod.rs": "pub mod read;\n",
    "src/claude_code/read.rs": "pub fn read() {}\n",
}


def test_every_module_a_path_names_is_a_node_with_its_ancestors(tmp_path: Path) -> None:
    modules = _modules(_run(tmp_path, _PACKAGE))

    assert set(modules) == {
        "p::rust_module/council_hooks",
        "p::rust_module/council_hooks.claude_code",
        "p::rust_module/council_hooks.claude_code.read",
    }
    read = modules["p::rust_module/council_hooks.claude_code.read"]
    assert read["qualified_name"] == "council_hooks::claude_code::read"
    assert read["name"] == "council_hooks.claude_code.read"
    assert read["crate"] == "council_hooks"


def test_a_file_is_named_by_its_path_and_belongs_to_its_module(tmp_path: Path) -> None:
    result = _run(tmp_path, _PACKAGE)

    files = {n.fqn: n.properties for n in result.nodes if n.label == "RustFile"}
    assert set(files) == {
        "p::rust_file/src/lib.rs", "p::rust_file/src/main.rs",
        "p::rust_file/src/claude_code/mod.rs", "p::rust_file/src/claude_code/read.rs",
    }
    assert files["p::rust_file/src/claude_code/read.rs"]["module"] == "council_hooks.claude_code.read"
    assert ("p::rust_file/src/main.rs", "p::file/src/main.rs") in _edges(result, "MAPPED_TO")
    contains = _edges(result, "CONTAINS")
    # The crate root is two files: the library and the binary target.
    assert ("p::rust_module/council_hooks", "p::rust_file/src/lib.rs") in contains
    assert ("p::rust_module/council_hooks", "p::rust_file/src/main.rs") in contains
    assert ("p::rust_module/council_hooks", "p::rust_module/council_hooks.claude_code") in contains
    assert ("p::rust_module/council_hooks.claude_code", "p::rust_module/council_hooks.claude_code.read") in contains


def test_files_and_directories_are_written_for_the_code_tree(tmp_path: Path) -> None:
    result = _run(tmp_path, _PACKAGE)

    files = {n.fqn: n.properties for n in result.nodes if n.label == "File"}
    assert files["p::file/src/claude_code/read.rs"]["language"] == "rust"
    assert ("p::directory/src", "p::directory/src/claude_code") in _edges(result, "CONTAINS")


def test_an_inline_module_is_a_module_and_a_cfg_test_one_is_test_code(tmp_path: Path) -> None:
    result = _run(tmp_path, {
        "Cargo.toml": '[package]\nname = "app"\n',
        "src/lib.rs": (
            "pub mod outer {\n    pub mod inner {\n        pub fn f() {}\n    }\n}\n\n"
            "mod declared_elsewhere;\n\n"
            "#[cfg(test)]\nmod tests {\n    #[test]\n    fn it_works() {}\n}\n"
        ),
    })
    modules = _modules(result)

    assert set(modules) == {
        "p::rust_module/app", "p::rust_module/app.outer", "p::rust_module/app.outer.inner",
        "p::rust_module/app.tests",
    }, "a `mod x;` without a body is a file module, named by the file that holds it, not here"
    assert modules["p::rust_module/app.tests"].get("is_test") is True
    assert modules["p::rust_module/app.outer"].get("is_test") is None
    assert ("p::rust_module/app.outer", "p::rust_module/app.outer.inner") in _edges(result, "CONTAINS")
    assert set(result.metadata["declared_modules"]) == set(m.removeprefix("p::rust_module/") for m in modules), (
        "an inline module is declared by the file that holds it"
    )


def test_a_module_only_test_files_declare_is_test_code(tmp_path: Path) -> None:
    modules = _modules(_run(tmp_path, {
        "Cargo.toml": '[package]\nname = "app"\n',
        "src/lib.rs": "",
        "tests/it_works.rs": "#[test]\nfn works() {}\n",
    }))

    assert modules["p::rust_module/app.tests.it_works"].get("is_test") is True
    assert modules["p::rust_module/app"].get("is_test") is None


def test_the_metadata_names_each_file_s_module_and_each_crate(tmp_path: Path) -> None:
    result = _run(tmp_path, {
        "Cargo.toml": '[workspace]\nmembers = ["a", "b"]\n',
        "a/Cargo.toml": '[package]\nname = "a"\n', "a/src/lib.rs": "",
        "b/Cargo.toml": '[package]\nname = "b-cli"\n', "b/src/main.rs": "",
    })

    assert result.metadata["file_modules"] == {"a/src/lib.rs": "a", "b/src/main.rs": "b_cli"}
    assert result.metadata["declared_modules"] == {"a": "a/src/lib.rs", "b_cli": "b/src/main.rs"}
    assert result.metadata["file_fqns"] == {
        "a/src/lib.rs": "p::rust_file/a/src/lib.rs", "b/src/main.rs": "p::rust_file/b/src/main.rs",
    }
    assert result.metadata["crate_fqns"] == {"a": "p::rust_module/a", "b_cli": "p::rust_module/b_cli"}
    assert result.metadata["package_fqns"] == {"a": "p::rust_module/a", "b_cli": "p::rust_module/b_cli"}
    assert not any(
        s.endswith("/a") and t.endswith("/b_cli") for s, t in _edges(result, "CONTAINS")
    ), "two crates are two roots"


def test_other_languages_are_not_answered(tmp_path: Path) -> None:
    ctx = AnalysisContext("p", tmp_path, Language.KOTLIN, [])
    assert RustStructurePlugin().analyze_structure(context=ctx) is None
