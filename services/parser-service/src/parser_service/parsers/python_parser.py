from __future__ import annotations

from typing import Any

from tree_sitter import Node, Tree

from parser_service.parsers.treesitter import TreeSitterParser


def _strip_python_string_quotes(text: str) -> str:
    """Remove surrounding Python string quotes (triple or single).

    Handles the common docstring forms: ``\"\"\"...\"\"\"``, ``'''...'''``,
    ``"..."``, ``'...'``. Leading string-prefix characters (``r``, ``b``,
    ``u``, ``f`` and their combinations, case-insensitive) are also stripped
    before the quote pair is detected.
    """
    stripped = text.lstrip()
    prefix_chars = set("rRbBuUfF")
    idx = 0
    while idx < len(stripped) and stripped[idx] in prefix_chars and idx < 2:
        idx += 1
    body = stripped[idx:]
    for quote in ('"""', "'''", '"', "'"):
        if body.startswith(quote) and body.endswith(quote) and len(body) >= 2 * len(quote):
            return body[len(quote):-len(quote)].strip()
    return body.strip()


class PythonParser(TreeSitterParser):
    """Python source code parser built on tree-sitter.

    Extends the base parser with additional node types
    and extraction of Python-specific constructs (decorators,
    docstrings, type hints).
    """

    EXTRACT_NODE_TYPES: set[str] = {
        "function_definition",
        "class_definition",
        "import_statement",
        "import_from_statement",
        "decorated_definition",
        "assignment",
        "global_statement",
    }

    def extract_nodes(self, tree: Tree) -> list[dict[str, Any]]:
        """Extract nodes with Python-specific information."""
        results: list[dict[str, Any]] = []
        self._walk_python_tree(tree.root_node, results, parent_class=None)
        return results

    def _walk_python_tree(
        self,
        node: Node,
        results: list[dict[str, Any]],
        parent_class: str | None,
    ) -> None:
        """Recursively walk the tree, tracking class nesting."""
        current_class = parent_class

        if node.type == "class_definition":
            name = self._extract_name(node)
            current_class = name
            results.append(
                {
                    "type": "class",
                    "name": name,
                    "fqn_suffix": name,
                    "start_line": node.start_point[0] + 1,
                    "end_line": node.end_point[0] + 1,
                    "bases": self._extract_bases(node),
                    "docstring": self._extract_docstring(node),
                    "decorators": self._extract_decorators(node),
                }
            )

        elif node.type == "function_definition":
            name = self._extract_name(node)
            fqn_suffix = f"{parent_class}.{name}" if parent_class else name
            results.append(
                {
                    "type": "method" if parent_class else "function",
                    "name": name,
                    "fqn_suffix": fqn_suffix,
                    "start_line": node.start_point[0] + 1,
                    "end_line": node.end_point[0] + 1,
                    "parameters": self._extract_parameters(node),
                    "return_type": self._extract_return_type(node),
                    "docstring": self._extract_docstring(node),
                    "decorators": self._extract_decorators(node),
                    "is_async": self._is_async(node),
                }
            )

        elif node.type in ("import_statement", "import_from_statement"):
            results.append(
                {
                    "type": "import",
                    "text": node.text.decode("utf-8", errors="replace") if node.text else "",
                    "start_line": node.start_point[0] + 1,
                    "end_line": node.end_point[0] + 1,
                }
            )

        for child in node.children:
            self._walk_python_tree(child, results, parent_class=current_class)

    def _extract_bases(self, class_node: Node) -> list[str]:
        """Extract base classes."""
        bases: list[str] = []
        for child in class_node.children:
            if child.type == "argument_list":
                for arg in child.children:
                    if arg.type == "identifier" and arg.text:
                        bases.append(arg.text.decode("utf-8"))
        return bases

    def _extract_docstring(self, node: Node) -> str | None:
        """Extract docstring from a function/class body."""
        for child in node.children:
            if child.type == "block":
                for stmt in child.children:
                    if stmt.type == "expression_statement":
                        for expr in stmt.children:
                            if expr.type == "string" and expr.text:
                                text = expr.text.decode("utf-8", errors="replace")
                                return _strip_python_string_quotes(text)
                break
        return None

    def _extract_decorators(self, node: Node) -> list[str]:
        """Extract decorators."""
        decorators: list[str] = []
        # Decorators appear as preceding sibling nodes or inside decorated_definition
        parent = node.parent
        if parent and parent.type == "decorated_definition":
            for child in parent.children:
                if child.type == "decorator" and child.text:
                    decorators.append(child.text.decode("utf-8", errors="replace"))
        return decorators

    def _extract_parameters(self, func_node: Node) -> list[str]:
        """Extract function parameters."""
        params: list[str] = []
        for child in func_node.children:
            if child.type == "parameters":
                for param in child.children:
                    if (
                        param.type in ("identifier", "typed_parameter", "default_parameter")
                        and param.text
                    ):
                        params.append(param.text.decode("utf-8", errors="replace"))
        return params

    def _extract_return_type(self, func_node: Node) -> str | None:
        """Extract return type annotation."""
        for child in func_node.children:
            if child.type == "type":
                return child.text.decode("utf-8", errors="replace") if child.text else None
        return None

    def _is_async(self, node: Node) -> bool:
        """Check whether the function is async."""
        # Async functions are wrapped in async_function_definition in tree-sitter
        parent = node.parent
        return parent is not None and parent.type == "async_function_definition"
