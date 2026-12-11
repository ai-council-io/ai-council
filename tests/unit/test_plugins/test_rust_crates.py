"""Which crate a Rust file belongs to, and which module it is — known answers from Cargo's own layout.

Every layer that names a Rust entity (L1 modules, L2 dependencies, L3 classes and functions, the ORM
reader) reads the module path from `ai_council_plugins.rust_crates`, so two layers cannot disagree
about the FQN of one module. The answers below are what Cargo and rustc decide for the layout: the
target a file is the root of, and the module path `mod` declarations give it by convention.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ai_council_plugins.rust_crates import RustCrates

if TYPE_CHECKING:
    from pathlib import Path


def _tree(root: Path, files: dict[str, str]) -> list[Path]:
    paths = []
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if path.suffix == ".rs":
            paths.append(path)
    return paths


def _modules(root: Path, files: dict[str, str]) -> dict[str, str]:
    paths = _tree(root, files)
    crates = RustCrates(root, paths)
    return {str(p.relative_to(root)): crates.module_of(p) for p in paths}


def test_a_package_s_source_tree_is_its_crate_s_module_tree(tmp_path: Path) -> None:
    assert _modules(tmp_path, {
        "Cargo.toml": '[package]\nname = "council-hooks"\nversion = "0.1.0"\n',
        "src/lib.rs": "", "src/main.rs": "",
        "src/claude_code/mod.rs": "", "src/claude_code/read.rs": "", "src/places.rs": "",
    }) == {
        "src/lib.rs": "council_hooks",
        "src/main.rs": "council_hooks",
        "src/claude_code/mod.rs": "council_hooks.claude_code",
        "src/claude_code/read.rs": "council_hooks.claude_code.read",
        "src/places.rs": "council_hooks.places",
    }


def test_each_binary_test_example_bench_and_build_script_is_a_crate_of_its_own(tmp_path: Path) -> None:
    assert _modules(tmp_path, {
        "Cargo.toml": '[package]\nname = "app"\n',
        "src/bin/tool.rs": "", "src/bin/server/main.rs": "", "src/bin/server/conn.rs": "",
        "tests/it_works.rs": "", "tests/common/mod.rs": "", "tests/my-suite/main.rs": "",
        "examples/demo.rs": "", "benches/speed.rs": "", "build.rs": "",
    }) == {
        "src/bin/tool.rs": "app.bin.tool",
        "src/bin/server/main.rs": "app.bin.server",
        "src/bin/server/conn.rs": "app.bin.server.conn",
        "tests/it_works.rs": "app.tests.it_works",
        "tests/common/mod.rs": "app.tests.common",
        "tests/my-suite/main.rs": "app.tests.my_suite",
        "examples/demo.rs": "app.examples.demo",
        "benches/speed.rs": "app.benches.speed",
        "build.rs": "app.build_rs",
    }


def test_a_workspace_member_is_named_by_its_own_package(tmp_path: Path) -> None:
    files = {
        "Cargo.toml": '[workspace]\nmembers = ["crates/*"]\n',
        "crates/core/Cargo.toml": '[package]\nname = "my-core"\n',
        "crates/core/src/lib.rs": "", "crates/core/src/model.rs": "",
        "crates/cli/Cargo.toml": '[package]\nname = "cli"\n',
        "crates/cli/src/main.rs": "",
    }
    paths = _tree(tmp_path, files)
    crates = RustCrates(tmp_path, paths)

    assert {str(p.relative_to(tmp_path)): crates.module_of(p) for p in paths} == {
        "crates/core/src/lib.rs": "my_core",
        "crates/core/src/model.rs": "my_core.model",
        "crates/cli/src/main.rs": "cli",
    }
    assert crates.crate_names == frozenset({"my_core", "cli"})


def test_the_library_target_s_own_name_and_path_win(tmp_path: Path) -> None:
    """`[lib] name` is the name other crates `use`; `[lib] path` is the file that is the crate root."""
    assert _modules(tmp_path, {
        "Cargo.toml": '[package]\nname = "tokio-util-pkg"\n\n[lib]\nname = "tokio_util"\npath = "lib.rs"\n',
        "lib.rs": "", "codec.rs": "",
    }) == {"lib.rs": "tokio_util", "codec.rs": "tokio_util.codec"}


def test_the_nearest_package_owns_a_file(tmp_path: Path) -> None:
    assert _modules(tmp_path, {
        "Cargo.toml": '[package]\nname = "outer"\n',
        "src/lib.rs": "",
        "vendor/inner/Cargo.toml": '[package]\nname = "inner"\n',
        "vendor/inner/src/lib.rs": "",
    }) == {"src/lib.rs": "outer", "vendor/inner/src/lib.rs": "inner"}


def test_a_manifest_that_does_not_parse_is_passed_over_for_the_next_one_up(tmp_path: Path) -> None:
    assert _modules(tmp_path, {
        "Cargo.toml": '[package]\nname = "outer"\n',
        "sub/Cargo.toml": "[package\nname = broken",
        "sub/src/lib.rs": "",
    }) == {"sub/src/lib.rs": "outer.sub.src.lib"}


def test_without_any_manifest_the_project_directory_names_the_crate(tmp_path: Path) -> None:
    root = tmp_path / "my-scripts"
    assert _modules(root, {"src/lib.rs": "", "src/util.rs": "", "tools/gen.rs": ""}) == {
        "src/lib.rs": "my_scripts",
        "src/util.rs": "my_scripts.util",
        "tools/gen.rs": "my_scripts.tools.gen",
    }


def test_crate_means_the_root_of_the_target_the_file_is_compiled_in(tmp_path: Path) -> None:
    files = {
        "Cargo.toml": '[package]\nname = "app"\n',
        "src/lib.rs": "", "src/a/b.rs": "", "src/bin/tool.rs": "", "src/bin/server/conn.rs": "",
        "tests/it.rs": "", "build.rs": "",
    }
    paths = _tree(tmp_path, files)
    crates = RustCrates(tmp_path, paths)

    assert {str(p.relative_to(tmp_path)): crates.crate_root_of(p) for p in paths} == {
        "src/lib.rs": "app", "src/a/b.rs": "app",
        "src/bin/tool.rs": "app.bin.tool", "src/bin/server/conn.rs": "app.bin.server",
        "tests/it.rs": "app.tests.it", "build.rs": "app.build_rs",
    }


def test_the_module_path_reads_in_rust_s_own_spelling(tmp_path: Path) -> None:
    paths = _tree(tmp_path, {"Cargo.toml": '[package]\nname = "a"\n', "src/b/c.rs": ""})
    crates = RustCrates(tmp_path, paths)

    assert crates.rust_path(crates.module_of(paths[0])) == "a::b::c"
    assert crates.crate_of(paths[0]) == "a"
