"""Which Rust crate a file belongs to, and which module it is — one rule for every layer.

## What it does not do

It does not follow `mod` declarations. A file is the module its PATH names under Cargo's
conventional layout — `src/a/b.rs` is `crate::a::b` — whether or not a `mod b;` reaches it, and a
`#[path = "…"]` attribute that moves a module elsewhere is not read. Of a manifest's targets only
`[lib]` is read (its `name` and `path`); a `[[bin]]`, `[[test]]`, `[[example]]` or `[[bench]]` with a
custom `path` is not, so such a file gets the module its path names. A manifest that does not parse
is passed over (with a warning) for the next one up. Two packages of one name are one crate.

## What it does

The nearest `Cargo.toml` with a `[package]` above a file owns it; a `[workspace]`-only manifest owns
nothing. The crate is the package's library name (`[lib] name`, else `[package] name`, `-` read as
`_`, as Cargo does). Under that package:

- `src/lib.rs`, `src/main.rs` and the `[lib] path` file are the crate root;
- `src/a.rs` and `src/a/mod.rs` are `a`; `src/a/b.rs` is `a::b`;
- `src/bin/x.rs` and `src/bin/x/main.rs` are the binary crate `bin::x`;
- `tests/x.rs`, `examples/x.rs` and `benches/x.rs` are crates of their own, named under their
  directory (`tests::x`) so two packages' `tests/integration.rs` stay two modules;
- `build.rs` is `build_rs`.

A file with no manifest above it belongs to a crate named after the project directory, its path
read from the project root with a leading `src/` dropped. A module's FQN form is dotted
(`crate.a.b`), because `::` already separates a project from its entity in every FQN;
`rust_path` gives the Rust spelling.
"""

from __future__ import annotations

import logging
import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

logger = logging.getLogger(__name__)

_MANIFEST = "Cargo.toml"
_OWN_CRATE_DIRS = frozenset({"tests", "examples", "benches"})
_CRATE_ROOT_STEMS = frozenset({"lib", "main"})
_NOT_IDENTIFIER = re.compile(r"\W")


@dataclass(frozen=True)
class _Package:
    directory: Path
    crate: str
    lib_root: Path | None = None
    has_manifest: bool = True


def _identifier(name: str) -> str:
    return _NOT_IDENTIFIER.sub("_", name)


def _read_manifest(directory: Path) -> _Package | None:
    manifest = directory / _MANIFEST
    if not manifest.is_file():
        return None
    try:
        data = tomllib.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        logger.warning("Unreadable %s passed over for the next one up", manifest, exc_info=True)
        return None
    package = data.get("package")
    if not isinstance(package, dict) or not isinstance(package.get("name"), str):
        return None
    lib = data.get("lib")
    lib = lib if isinstance(lib, dict) else {}
    lib_name = lib.get("name")
    name = lib_name if isinstance(lib_name, str) else package["name"]
    lib_path = lib.get("path")
    lib_root = Path(os.path.normpath(directory / lib_path)) if isinstance(lib_path, str) else None
    return _Package(directory=directory, crate=_identifier(name), lib_root=lib_root)


class RustCrates:
    """The crates of one project's Rust files, and the module each file is."""

    def __init__(self, project_path: Path, files: Iterable[Path]) -> None:
        self._project = project_path
        self._packages: dict[Path, _Package | None] = {}
        self._fallback = _Package(
            directory=project_path, crate=_identifier(project_path.name) or "crate", has_manifest=False,
        )
        self.crate_names: frozenset[str] = frozenset(self._owner(f).crate for f in files)

    def crate_of(self, file: Path) -> str:
        return self._owner(file).crate

    def module_of(self, file: Path) -> str:
        """The dotted module path of `file`: its crate, then the modules its path names."""
        segments, _ = self._segments_of(file)
        return ".".join(segments)

    def crate_root_of(self, file: Path) -> str:
        """The dotted module `crate::` means inside `file`: the package's crate for `src/`, the
        target's own root for a binary, an integration test, an example, a bench or `build.rs`."""
        segments, root_length = self._segments_of(file)
        return ".".join(segments[:root_length])

    def _segments_of(self, file: Path) -> tuple[list[str], int]:
        package = self._owner(file)
        if package.lib_root is not None and file == package.lib_root:
            return [package.crate], 1
        parts = PurePosixPath(file.relative_to(package.directory).as_posix()).parts
        names, target_length = _segments(parts, package)
        return [package.crate, *(_identifier(p) for p in names)], 1 + target_length

    @staticmethod
    def rust_path(dotted: str) -> str:
        """`a.b.c` → `a::b::c`."""
        return dotted.replace(".", "::")

    def _owner(self, file: Path) -> _Package:
        directory = file.parent
        while directory.is_relative_to(self._project):
            package = self._package_at(directory)
            if package is not None:
                return package
            if directory == self._project:
                break
            directory = directory.parent
        return self._fallback

    def _package_at(self, directory: Path) -> _Package | None:
        if directory not in self._packages:
            self._packages[directory] = _read_manifest(directory)
        return self._packages[directory]


def _segments(parts: tuple[str, ...], package: _Package) -> tuple[list[str], int]:
    """The module names a path under its package stands for (the crate itself excluded), and how
    many of them name the target's own crate root (0 for the package's library or binary)."""
    if package.has_manifest and parts == ("build.rs",):
        return ["build_rs"], 1
    head = parts[0] if len(parts) > 1 else ""
    if head == "src":
        return _src_segments(parts[1:])
    if package.has_manifest and head in _OWN_CRATE_DIRS:
        return [head, *_target_segments(parts[1:])], 2
    return _module_segments(parts), 0


def _src_segments(rest: tuple[str, ...]) -> tuple[list[str], int]:
    if len(rest) > 1 and rest[0] == "bin":
        return ["bin", *_target_segments(rest[1:])], 2
    if len(rest) == 1 and PurePosixPath(rest[0]).stem in _CRATE_ROOT_STEMS:
        return [], 0
    return _module_segments(rest), 0


def _target_segments(rest: tuple[str, ...]) -> list[str]:
    """Under `src/bin/`, `tests/`, `examples/` or `benches/`: a file, or a directory's `main.rs`, is a crate."""
    if len(rest) == 2 and rest[1] == "main.rs":
        return [rest[0]]
    return _module_segments(rest)


def _module_segments(parts: tuple[str, ...]) -> list[str]:
    *directories, file_name = parts
    stem = PurePosixPath(file_name).stem
    return [*directories] if stem == "mod" else [*directories, stem]
