from __future__ import annotations

from parser_service.parsers.treesitter import TreeSitterParser


class KotlinParser(TreeSitterParser):
    """Kotlin source parser built on tree-sitter (parse-API node extraction)."""

    EXTRACT_NODE_TYPES: set[str] = {
        "class_declaration",
        "object_declaration",
        "function_declaration",
        "import_header",
        "package_header",
    }
