from __future__ import annotations

from typing import TYPE_CHECKING

from parser_service.parsers.treesitter import TreeSitterParser

if TYPE_CHECKING:
    from tree_sitter import Node


class RustParser(TreeSitterParser):
    """Rust source parser built on tree-sitter (parse-API node extraction)."""

    EXTRACT_NODE_TYPES: set[str] = {
        "use_declaration",
        "mod_item",
        "struct_item",
        "enum_item",
        "union_item",
        "trait_item",
        "impl_item",
        "function_item",
        "function_signature_item",
    }

    def _extract_name(self, node: Node) -> str:
        """An `impl` has no name of its own: it is named by what it implements for which type
        (`Named for User`, or `User`). A `use` is named by the path it imports."""
        if node.type == "impl_item":
            implemented, for_type = node.child_by_field_name("trait"), node.child_by_field_name("type")
            names = [n.text.decode("utf-8") for n in (implemented, for_type) if n is not None and n.text]
            return " for ".join(names) if names else "<anonymous>"
        if node.type == "use_declaration":
            argument = node.child_by_field_name("argument")
            return argument.text.decode("utf-8") if argument is not None and argument.text else "<anonymous>"
        return super()._extract_name(node)
