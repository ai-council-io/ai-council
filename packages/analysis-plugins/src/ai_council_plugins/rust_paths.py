"""Rust paths — as written in a `use` or in code, and where they lead — one rule for L2 and L3.

## What it does not do

It resolves a path's FIRST segment the way rustc does for the cases a reader can see in one file and
the project's module list: `crate`, `self`, `super`, a global `::name`, a child module, an item the
module itself declares, a crate of the project. A first segment that names something the module
IMPORTED (`use a::config; config::load()`) is not followed: such a path is read as leading outside
the project. Macros are not expanded, so a path a macro produces is not seen. A qualified path
(`<T as Tr>::m`) has no segments here.

## What it does

`use_paths` flattens a `use` tree into one `UsePath` per name it brings in (lists, `self`, `as`,
globs). `absolute` turns written segments into segments from a crate's root, given where the path
stands (`Scope`); `module_prefix` names the longest project module such a path passes through — the
module that declares the item, or the module itself for a glob.
"""

from __future__ import annotations

from collections.abc import Callable
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ai_council_plugins.l3_metrics._treesitter_base import node_text

if TYPE_CHECKING:
    from tree_sitter import Node

_NAME_TYPES = frozenset({"identifier", "type_identifier", "crate", "self", "super"})
_SCOPED_TYPES = frozenset({"scoped_identifier", "scoped_type_identifier"})


@dataclass(frozen=True)
class UsePath:
    """One name a `use` brings in. `segments` start with "" for a global path (`::a`)."""

    segments: tuple[str, ...]
    alias: str | None = None
    glob: bool = False
    public: bool = False

    @property
    def written(self) -> str:
        return "::".join(self.segments) + ("::*" if self.glob else "")


@dataclass(frozen=True)
class Scope:
    """Where a path stands: its module, the root `crate::` means there, and what it can see."""

    module: str
    crate_root: str
    modules: AbstractSet[str]
    crate_names: AbstractSet[str]
    local_items: AbstractSet[str] = frozenset()


def path_segments(node: Node | None) -> tuple[str, ...] | None:
    """`a::b::C` → ("a", "b", "C"); `::a` → ("", "a"); a turbofish is passed over; None otherwise."""
    if node is None:
        return None
    if node.type in _NAME_TYPES:
        return (node_text(node),)
    if node.type == "generic_type":
        return path_segments(node.child_by_field_name("type"))
    if node.type in _SCOPED_TYPES:
        name = node.child_by_field_name("name")
        if name is None:
            return None
        path = node.child_by_field_name("path")
        head = path_segments(path) if path is not None else ("",)
        return None if head is None else (*head, node_text(name))
    return None


def use_paths(declaration: Node) -> list[UsePath]:
    """Every name a `use_declaration` brings in."""
    public = any(c.type == "visibility_modifier" for c in declaration.children)
    found: list[UsePath] = []
    argument = declaration.child_by_field_name("argument")
    if argument is not None:
        _flatten(argument, (), found, public)
    return found


def _flatten(node: Node, prefix: tuple[str, ...], found: list[UsePath], public: bool) -> None:
    form = _USE_FORMS.get(node.type)
    if form is not None:
        form(node, prefix, found, public)
    elif node.type in _NAME_TYPES or node.type in _SCOPED_TYPES:
        _use_name(node, prefix, found, public)


def _use_name(node: Node, prefix: tuple[str, ...], found: list[UsePath], public: bool) -> None:
    segments = path_segments(node)
    if segments is not None:
        found.append(UsePath((*prefix, *segments), public=public))


def _use_self(node: Node, prefix: tuple[str, ...], found: list[UsePath], public: bool) -> None:
    """`use a::{self}` imports the module `a` itself; a bare `self` is a path like any other."""
    if prefix:
        found.append(UsePath(prefix, public=public))
    else:
        _use_name(node, prefix, found, public)


def _use_alias(node: Node, prefix: tuple[str, ...], found: list[UsePath], public: bool) -> None:
    segments = path_segments(node.child_by_field_name("path"))
    alias = node.child_by_field_name("alias")
    if segments is not None:
        found.append(UsePath((*prefix, *segments), alias=node_text(alias) if alias else None, public=public))


def _use_glob(node: Node, prefix: tuple[str, ...], found: list[UsePath], public: bool) -> None:
    path = next((c for c in node.children if c.type in _NAME_TYPES or c.type in _SCOPED_TYPES), None)
    segments = path_segments(path) if path is not None else ()
    if segments is not None:
        found.append(UsePath((*prefix, *segments), glob=True, public=public))


def _use_scoped_list(node: Node, prefix: tuple[str, ...], found: list[UsePath], public: bool) -> None:
    path = node.child_by_field_name("path")
    segments = path_segments(path) if path is not None else ()
    listing = node.child_by_field_name("list")
    if segments is not None and listing is not None:
        for item in listing.named_children:
            _flatten(item, (*prefix, *segments), found, public)


def _use_list(node: Node, prefix: tuple[str, ...], found: list[UsePath], public: bool) -> None:
    for item in node.named_children:
        _flatten(item, prefix, found, public)


_USE_FORMS: dict[str, Callable[[Node, tuple[str, ...], list[UsePath], bool], None]] = {
    "self": _use_self,
    "use_as_clause": _use_alias,
    "use_wildcard": _use_glob,
    "scoped_use_list": _use_scoped_list,
    "use_list": _use_list,
}


def absolute(segments: tuple[str, ...], scope: Scope) -> tuple[str, ...] | None:
    """`segments` read from a crate's root, or None when they lead outside the project (or above a
    crate root, which rustc refuses)."""
    if not segments:
        return None
    first, rest = segments[0], segments[1:]
    if first == "":
        return rest if rest and rest[0] in scope.crate_names else None
    if first == "crate":
        return (*scope.crate_root.split("."), *rest)
    if first in ("self", "super"):
        return _relative(segments, scope)
    if f"{scope.module}.{first}" in scope.modules or first in scope.local_items:
        return (*scope.module.split("."), *segments)
    if first in scope.crate_names:
        return segments
    return None


def _relative(segments: tuple[str, ...], scope: Scope) -> tuple[str, ...] | None:
    base = scope.module.split(".")
    root_length = len(scope.crate_root.split("."))
    index = 1 if segments[0] == "self" else 0
    while index < len(segments) and segments[index] == "super":
        if len(base) <= root_length:
            return None
        base = base[:-1]
        index += 1
    return (*base, *segments[index:])


def module_prefix(path: tuple[str, ...], modules: AbstractSet[str]) -> str | None:
    """The longest project module `path` passes through, or None."""
    for end in range(len(path), 0, -1):
        dotted = ".".join(path[:end])
        if dotted in modules:
            return dotted
    return None
