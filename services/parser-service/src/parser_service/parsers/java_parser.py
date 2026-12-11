from __future__ import annotations

from parser_service.parsers.treesitter import TreeSitterParser


class JavaParser(TreeSitterParser):
    """Java source parser built on tree-sitter (parse-API node extraction)."""

    EXTRACT_NODE_TYPES: set[str] = {
        "class_declaration",
        "interface_declaration",
        "enum_declaration",
        "record_declaration",
        "annotation_type_declaration",
        "method_declaration",
        "constructor_declaration",
        "import_declaration",
        "package_declaration",
    }
