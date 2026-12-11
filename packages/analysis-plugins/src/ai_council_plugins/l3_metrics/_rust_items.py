"""What one Rust file declares, read once from its tree — for L3's nodes and for the name index.

## What it does not do

Items declared inside a function body (a nested `fn`, an `impl` or a type local to a block) are not
read: they have no node, and a call to a nested function is known only as a local name
(`_rust_calls`). Associated constants and types of an `impl` or a trait are not read. A macro that
expands to items (`macro_rules!` invoked at module level, a derive) declares nothing here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ai_council_plugins.l3_metrics._treesitter_base import find_child, node_text
from ai_council_plugins.rust_paths import UsePath, use_paths
from ai_council_plugins.rust_syntax import is_cfg_test, is_test_function, item_name

if TYPE_CHECKING:
    from tree_sitter import Node

_TYPE_KINDS = {"struct_item": "struct", "enum_item": "enum", "union_item": "union", "trait_item": "trait"}
_NAMED_ITEMS = frozenset({
    *_TYPE_KINDS, "type_item", "function_item", "const_item", "static_item", "mod_item", "macro_definition",
})
_FUNCTION_TYPES = frozenset({"function_item", "function_signature_item"})


@dataclass(eq=False)
class RsFunction:
    """A function, a method in an `impl`, or a method a trait declares."""

    node: Node
    name: str
    module: str
    is_test: bool
    owner: RsImpl | RsType | None = None
    fqn: str = ""

    @property
    def has_self(self) -> bool:
        params = self.node.child_by_field_name("parameters")
        return params is not None and find_child(params, "self_parameter") is not None


@dataclass(eq=False)
class RsType:
    """A struct, an enum, a union or a trait."""

    node: Node
    name: str
    module: str
    kind: str
    is_test: bool
    file: str
    methods: list[RsFunction] = field(default_factory=list)

    @property
    def dotted(self) -> str:
        return f"{self.module}.{self.name}"

    def fields(self) -> dict[str, Node]:
        """Named fields and their written types (a tuple struct has none by name)."""
        body = self.node.child_by_field_name("body")
        if body is None or body.type != "field_declaration_list":
            return {}
        found: dict[str, Node] = {}
        for declaration in body.named_children:
            name, written = declaration.child_by_field_name("name"), declaration.child_by_field_name("type")
            if declaration.type == "field_declaration" and name is not None and written is not None:
                found[node_text(name)] = written
        return found

    def variants(self) -> frozenset[str]:
        body = self.node.child_by_field_name("body")
        if self.kind != "enum" or body is None:
            return frozenset()
        return frozenset(item_name(v) for v in body.named_children if v.type == "enum_variant")


@dataclass(eq=False)
class RsImpl:
    """An `impl T` or `impl Trait for T` block."""

    node: Node
    module: str
    file: str
    methods: list[RsFunction] = field(default_factory=list)

    @property
    def self_type(self) -> Node | None:
        return self.node.child_by_field_name("type")

    @property
    def trait(self) -> Node | None:
        return self.node.child_by_field_name("trait")


@dataclass
class RsFile:
    rel: str
    module: str
    crate_root: str
    root: Node
    types: list[RsType] = field(default_factory=list)
    impls: list[RsImpl] = field(default_factory=list)
    functions: list[RsFunction] = field(default_factory=list)
    uses: dict[str, list[UsePath]] = field(default_factory=dict)
    items: dict[str, set[str]] = field(default_factory=dict)
    modules: set[str] = field(default_factory=set)


def read_file(rel: str, module: str, crate_root: str, root: Node) -> RsFile:
    """Every item a file declares at module level, its inline modules' included."""
    rs_file = RsFile(rel=rel, module=module, crate_root=crate_root, root=root)
    _read_container(root, module, rs_file, test=False)
    return rs_file


def _read_container(container: Node, module: str, rs_file: RsFile, *, test: bool) -> None:
    rs_file.modules.add(module)
    items = rs_file.items.setdefault(module, set())
    for child in container.children:
        if child.type in _NAMED_ITEMS and item_name(child):
            items.add(item_name(child))
        _read_item(child, module, rs_file, test=test)


def _read_item(child: Node, module: str, rs_file: RsFile, *, test: bool) -> None:
    if child.type in _TYPE_KINDS:
        rs_file.types.append(_read_type(child, module, rs_file.rel, test=test))
    elif child.type == "impl_item":
        rs_file.impls.append(_read_impl(child, module, rs_file.rel, test=test))
    elif child.type == "function_item":
        rs_file.functions.append(_function(child, module, test=test, owner=None))
    elif child.type == "use_declaration":
        rs_file.uses.setdefault(module, []).extend(use_paths(child))
    elif child.type == "mod_item":
        body = child.child_by_field_name("body")
        if body is not None:
            inner = f"{module}.{item_name(child)}"
            _read_container(body, inner, rs_file, test=test or is_cfg_test(child))


def _function(node: Node, module: str, *, test: bool, owner: RsImpl | RsType | None) -> RsFunction:
    return RsFunction(
        node=node, name=item_name(node), module=module, owner=owner,
        is_test=test or is_cfg_test(node) or is_test_function(node),
    )


def _read_type(node: Node, module: str, rel: str, *, test: bool) -> RsType:
    kind = _TYPE_KINDS[node.type]
    rs_type = RsType(node=node, name=item_name(node), module=module, kind=kind, file=rel,
                     is_test=test or is_cfg_test(node))
    body = node.child_by_field_name("body")
    if kind == "trait" and body is not None:
        rs_type.methods = [
            _function(m, module, test=rs_type.is_test, owner=rs_type)
            for m in body.named_children if m.type in _FUNCTION_TYPES
        ]
    return rs_type


def _read_impl(node: Node, module: str, rel: str, *, test: bool) -> RsImpl:
    impl = RsImpl(node=node, module=module, file=rel)
    body = node.child_by_field_name("body")
    test = test or is_cfg_test(node)
    if body is not None:
        impl.methods = [
            _function(m, module, test=test, owner=impl) for m in body.named_children if m.type == "function_item"
        ]
    return impl
