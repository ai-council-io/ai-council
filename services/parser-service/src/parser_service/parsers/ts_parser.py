from __future__ import annotations

from typing import Any

from tree_sitter import Node, Tree

from parser_service.parsers.treesitter import TreeSitterParser


class TypeScriptParser(TreeSitterParser):
    """TypeScript/JavaScript source code parser built on tree-sitter.

    Extracts classes, functions, interfaces, types,
    imports, and exports from TS/JS files.
    """

    EXTRACT_NODE_TYPES: set[str] = {
        "class_declaration",
        "function_declaration",
        "method_definition",
        "arrow_function",
        "interface_declaration",
        "type_alias_declaration",
        "import_statement",
        "export_statement",
        "lexical_declaration",
        "variable_declaration",
    }

    def extract_nodes(self, tree: Tree) -> list[dict[str, Any]]:
        """Extract nodes with TypeScript-specific information."""
        results: list[dict[str, Any]] = []
        self._walk_ts_tree(tree.root_node, results, parent_class=None)
        return results

    def _walk_ts_tree(
        self,
        node: Node,
        results: list[dict[str, Any]],
        parent_class: str | None,
    ) -> None:
        """Recursively walk the TypeScript AST."""
        current_class = parent_class

        if node.type == "class_declaration":
            name = self._extract_name(node)
            current_class = name
            results.append(
                {
                    "type": "class",
                    "name": name,
                    "start_line": node.start_point[0] + 1,
                    "end_line": node.end_point[0] + 1,
                    "is_exported": self._is_exported(node),
                }
            )

        elif node.type == "interface_declaration":
            name = self._extract_name(node)
            results.append(
                {
                    "type": "interface",
                    "name": name,
                    "start_line": node.start_point[0] + 1,
                    "end_line": node.end_point[0] + 1,
                    "is_exported": self._is_exported(node),
                }
            )

        elif node.type == "type_alias_declaration":
            name = self._extract_name(node)
            results.append(
                {
                    "type": "type_alias",
                    "name": name,
                    "start_line": node.start_point[0] + 1,
                    "end_line": node.end_point[0] + 1,
                }
            )

        elif node.type in ("function_declaration", "method_definition"):
            name = self._extract_name(node)
            node_type = "method" if parent_class else "function"
            results.append(
                {
                    "type": node_type,
                    "name": name,
                    "fqn_suffix": f"{parent_class}.{name}" if parent_class else name,
                    "start_line": node.start_point[0] + 1,
                    "end_line": node.end_point[0] + 1,
                    "is_async": self._is_async_ts(node),
                    "is_exported": self._is_exported(node),
                }
            )

        elif node.type == "import_statement":
            results.append(
                {
                    "type": "import",
                    "text": node.text.decode("utf-8", errors="replace") if node.text else "",
                    "start_line": node.start_point[0] + 1,
                }
            )

        elif node.type == "export_statement":
            results.append(
                {
                    "type": "export",
                    "text": node.text.decode("utf-8", errors="replace") if node.text else "",
                    "start_line": node.start_point[0] + 1,
                }
            )

        for child in node.children:
            self._walk_ts_tree(child, results, parent_class=current_class)

    def _is_exported(self, node: Node) -> bool:
        """Check whether the node has an export modifier."""
        parent = node.parent
        return bool(parent and parent.type == "export_statement")

    def _is_async_ts(self, node: Node) -> bool:
        """Check whether the function is async."""
        return any(child.type == "async" for child in node.children)
