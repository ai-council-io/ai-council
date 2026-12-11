from __future__ import annotations

from parser_service.parsers.treesitter import TreeSitterParser


class CParser(TreeSitterParser):
    """C source parser built on tree-sitter (parse-API node extraction)."""

    EXTRACT_NODE_TYPES: set[str] = {
        "struct_specifier",
        "union_specifier",
        "enum_specifier",
        "function_definition",
        "preproc_include",
    }
