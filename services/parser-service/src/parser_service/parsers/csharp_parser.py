from __future__ import annotations

from parser_service.parsers.treesitter import TreeSitterParser


class CSharpParser(TreeSitterParser):
    """C# source parser built on tree-sitter (parse-API node extraction)."""

    EXTRACT_NODE_TYPES: set[str] = {
        "class_declaration",
        "interface_declaration",
        "struct_declaration",
        "record_declaration",
        "enum_declaration",
        "method_declaration",
        "constructor_declaration",
        "using_directive",
    }
