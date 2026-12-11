from __future__ import annotations

from typing import Any

from tree_sitter import Node, Tree

from parser_service.parsers.treesitter import TreeSitterParser


class PHPParser(TreeSitterParser):
    """PHP source code parser built on tree-sitter.

    Extracts classes, methods, functions, namespaces,
    and use-imports from PHP files.
    """

    EXTRACT_NODE_TYPES: set[str] = {
        "class_declaration",
        "interface_declaration",
        "trait_declaration",
        "method_declaration",
        "function_definition",
        "namespace_definition",
        "namespace_use_declaration",
    }

    def extract_nodes(self, tree: Tree) -> list[dict[str, Any]]:
        """Extract nodes with PHP-specific information."""
        results: list[dict[str, Any]] = []
        self._walk_php_tree(tree.root_node, results, namespace=None, parent_class=None)
        return results

    def _walk_php_tree(
        self,
        node: Node,
        results: list[dict[str, Any]],
        namespace: str | None,
        parent_class: str | None,
    ) -> None:
        """Recursively walk the PHP AST."""
        current_ns = namespace
        current_class = parent_class

        if node.type == "namespace_definition":
            ns_name = self._extract_namespace_name(node)
            current_ns = ns_name
            results.append(
                {
                    "type": "namespace",
                    "name": ns_name,
                    "start_line": node.start_point[0] + 1,
                    "end_line": node.end_point[0] + 1,
                }
            )

        elif node.type in ("class_declaration", "interface_declaration", "trait_declaration"):
            name = self._extract_name(node)
            fqn = f"{current_ns}\\{name}" if current_ns else name
            current_class = name
            results.append(
                {
                    "type": node.type.replace("_declaration", ""),
                    "name": name,
                    "fqn": fqn,
                    "start_line": node.start_point[0] + 1,
                    "end_line": node.end_point[0] + 1,
                }
            )

        elif node.type == "method_declaration":
            name = self._extract_name(node)
            fqn_suffix = f"{parent_class}::{name}" if parent_class else name
            results.append(
                {
                    "type": "method",
                    "name": name,
                    "fqn_suffix": fqn_suffix,
                    "start_line": node.start_point[0] + 1,
                    "end_line": node.end_point[0] + 1,
                    "visibility": self._extract_visibility(node),
                }
            )

        elif node.type == "function_definition":
            name = self._extract_name(node)
            results.append(
                {
                    "type": "function",
                    "name": name,
                    "start_line": node.start_point[0] + 1,
                    "end_line": node.end_point[0] + 1,
                }
            )

        elif node.type == "namespace_use_declaration":
            results.append(
                {
                    "type": "use",
                    "text": node.text.decode("utf-8", errors="replace") if node.text else "",
                    "start_line": node.start_point[0] + 1,
                }
            )

        for child in node.children:
            self._walk_php_tree(child, results, namespace=current_ns, parent_class=current_class)

    def _extract_namespace_name(self, node: Node) -> str:
        """Extract the namespace name."""
        for child in node.children:
            if child.type == "namespace_name" and child.text:
                return child.text.decode("utf-8")
        return ""

    def _extract_visibility(self, node: Node) -> str:
        """Extract the method visibility modifier."""
        for child in node.children:
            if child.type in ("visibility_modifier", "static_modifier") and child.text:
                return child.text.decode("utf-8")
        return "public"
