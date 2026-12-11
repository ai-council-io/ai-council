"""Reading Rust items off a tree-sitter tree — the facts every Rust layer asks the same way.

## What it does not do

It does not evaluate `cfg`: an item under `#[cfg(test)]` (or `#[cfg(all(test, …))]`) is test code,
and any other predicate — `not(test)`, a feature, a target — leaves the item as ordinary code, read
whatever the build would select. A module's `#[path = "…"]` is not read (see `rust_crates`).

## What it does

In tree-sitter's Rust grammar an attribute (`#[…]`) and a doc comment (`///`) are SIBLINGS standing
before the item, not children of it. `leading_attributes` collects the attributes of an item from
there; `first_row` is the row a declaration starts on with its attributes — the `start_line`
contract of every L3 (ADR-152). `inline_modules` walks the modules a file declares with a body
(`mod x { … }`); a `mod x;` declares a file module, which the file's path names.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ai_council_plugins.l3_metrics._treesitter_base import node_text

if TYPE_CHECKING:
    from collections.abc import Iterator

    from tree_sitter import Node

_COMMENT_TYPES = frozenset({"line_comment", "block_comment"})
_CFG_TEST = re.compile(r"^#\[\s*cfg\s*\(\s*(?:all\s*\(\s*)?test\b")


def leading_attributes(item: Node) -> list[Node]:
    """The `attribute_item`s directly before `item`, nearest last; comments between them are skipped."""
    found: list[Node] = []
    sibling = item.prev_sibling
    while sibling is not None and (sibling.type == "attribute_item" or sibling.type in _COMMENT_TYPES):
        if sibling.type == "attribute_item":
            found.append(sibling)
        sibling = sibling.prev_sibling
    found.reverse()
    return found


def first_row(item: Node) -> int:
    """The 0-based row the declaration starts on, its attributes included."""
    attributes = leading_attributes(item)
    return attributes[0].start_point[0] if attributes else item.start_point[0]


def attribute_paths(item: Node) -> list[str]:
    """The path each leading attribute names: `#[derive(Debug)]` → `derive`, `#[tokio::test]` → `tokio::test`."""
    paths: list[str] = []
    for attribute_item in leading_attributes(item):
        for child in attribute_item.children:
            if child.type == "attribute" and child.children:
                paths.append(node_text(child.children[0]))
    return paths


def is_cfg_test(item: Node) -> bool:
    """Whether `item` is compiled only for tests: `#[cfg(test)]` or `#[cfg(all(test, …))]`."""
    return any(_CFG_TEST.match(" ".join(node_text(a).split())) for a in leading_attributes(item))


def is_test_function(item: Node) -> bool:
    """Whether `item` is a test: an attribute whose path ends in `test` (`#[test]`, `#[tokio::test]`)."""
    return any(path.rsplit("::", 1)[-1] == "test" for path in attribute_paths(item))


def field_text(node: Node, field: str) -> str:
    """The text of `node`'s `field`, or "" where the grammar left the field out (a node it recovered)."""
    child = node.child_by_field_name(field)
    return node_text(child) if child is not None else ""


def item_name(item: Node) -> str:
    return field_text(item, "name")


def inline_modules(container: Node, module: str, *, test: bool = False) -> Iterator[tuple[str, Node, bool]]:
    """Each `mod x { … }` under `container`, as (dotted module, its body, whether it is test code).

    A module nested in a test module is test code too.
    """
    for child in container.children:
        if child.type != "mod_item":
            continue
        body = child.child_by_field_name("body")
        if body is None:
            continue
        dotted = f"{module}.{item_name(child)}"
        is_test = test or is_cfg_test(child)
        yield dotted, body, is_test
        yield from inline_modules(body, dotted, test=is_test)
