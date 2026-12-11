from __future__ import annotations

import logging
from typing import Any

import tree_sitter_language_pack as ts_pack
from tree_sitter import Node, Parser, Tree

logger = logging.getLogger(__name__)

# Mapping of language names to tree-sitter identifiers
# (tree-sitter-language-pack keys: note C# is "csharp", not "c_sharp").
LANGUAGE_MAP: dict[str, str] = {
    "python": "python",
    "php": "php",
    "typescript": "typescript",
    "javascript": "javascript",
    "csharp": "csharp",
    "cpp": "cpp",
    "c": "c",
    "java": "java",
    "kotlin": "kotlin",
    "rust": "rust",
}


class TreeSitterParser:
    """Base parser built on tree-sitter.

    Loads a grammar by language name, parses source code,
    and extracts structural nodes (functions, classes, imports).
    """

    # Node types to extract from the parse tree
    EXTRACT_NODE_TYPES: set[str] = {
        "function_definition",
        "class_definition",
        "import_statement",
        "import_from_statement",
        "method_definition",
        "class_declaration",
        "function_declaration",
    }

    def __init__(self) -> None:
        self._parsers: dict[str, Parser] = {}

    def _get_parser(self, language: str) -> Parser:
        """Get or create a parser for the given language."""
        if language not in self._parsers:
            ts_lang_name = LANGUAGE_MAP.get(language, language)
            # ``tree_sitter_language_pack.get_language`` is typed against
            # a ``SupportedLanguage`` Literal union; we validate at the
            # mapping above and accept the string here.
            lang = ts_pack.get_language(ts_lang_name)  # pyright: ignore[reportArgumentType]
            parser = Parser(lang)
            self._parsers[language] = parser
        return self._parsers[language]

    def parse_file(self, source: bytes, language: str) -> Tree:
        """Parse source code into an AST.

        Args:
            source: byte content of the file
            language: programming language name

        Returns:
            tree-sitter parse tree
        """
        parser = self._get_parser(language)
        tree = parser.parse(source)
        return tree

    def extract_nodes(self, tree: Tree) -> list[dict[str, Any]]:
        """Extract structural nodes from the parse tree.

        Recursively walks the AST and collects functions, classes, and imports.

        Args:
            tree: tree-sitter parse tree

        Returns:
            List of dicts with information about each node
        """
        results: list[dict[str, Any]] = []
        self._walk_tree(tree.root_node, results)
        return results

    def _walk_tree(self, node: Node, results: list[dict[str, Any]]) -> None:
        """Recursively walk the tree."""
        if node.type in self.EXTRACT_NODE_TYPES:
            name = self._extract_name(node)
            results.append(
                {
                    "type": node.type,
                    "name": name,
                    "start_line": node.start_point[0] + 1,
                    "end_line": node.end_point[0] + 1,
                    "start_byte": node.start_byte,
                    "end_byte": node.end_byte,
                    "text": node.text.decode("utf-8", errors="replace") if node.text else "",
                }
            )

        for child in node.children:
            self._walk_tree(child, results)

    def _extract_name(self, node: Node) -> str:
        """The declaration's name: its `name` field, which every grammar here gives a named
        declaration, else the first identifier-like child. Scanning for `identifier` alone named
        every TypeScript class, interface and type alias `<anonymous>` — they are named by a
        `type_identifier`."""
        named = node.child_by_field_name("name")
        if named is not None and named.text:
            return named.text.decode("utf-8")
        for child in node.children:
            if child.type in ("identifier", "name", "property_identifier"):
                return child.text.decode("utf-8") if child.text else ""
        return "<anonymous>"
