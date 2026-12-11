"""parser-service's tree-sitter extractors name what they extract.

These replaced three empty tests skipped "until Phase 1" since the first commit, long after the
parsers existed. The TypeScript case found a real defect: a class, an interface and a type alias are
named by a `type_identifier`, and the shared name reader looked for `identifier` only, so every one
of them came out as `<anonymous>`.
"""

from __future__ import annotations

from parser_service.parsers.php_parser import PHPParser
from parser_service.parsers.python_parser import PythonParser
from parser_service.parsers.ts_parser import TypeScriptParser


def _named(parser: PythonParser | PHPParser | TypeScriptParser, source: str, grammar: str) -> list[tuple[str, str]]:
    return [
        (node["type"], node["name"])
        for node in parser.extract_nodes(parser.parse_file(source.encode(), grammar))
        if node.get("name")
    ]


def test_python_classes_methods_and_functions() -> None:
    source = "import os\n\nclass A:\n    def m(self):\n        return 1\n\ndef f():\n    pass\n"

    assert _named(PythonParser(), source, "python") == [("class", "A"), ("method", "m"), ("function", "f")]


def test_php_namespace_classes_methods_and_functions() -> None:
    source = "<?php\nnamespace App;\nclass A { public function m() { return 1; } }\nfunction f() {}\n"

    assert _named(PHPParser(), source, "php") == [
        ("namespace", "App"), ("class", "A"), ("method", "m"), ("function", "f"),
    ]


def test_typescript_names_a_class_an_interface_and_a_type_by_their_type_identifier() -> None:
    source = (
        "export class A { m(): number { return 1; } }\n"
        "interface I { x: number }\n"
        "type T = string;\n"
        "export function f() {}\n"
    )

    named = _named(TypeScriptParser(), source, "typescript")

    assert ("class", "A") in named
    assert ("interface", "I") in named
    assert ("type_alias", "T") in named
    assert ("method", "m") in named
    assert ("function", "f") in named
    assert not any(name == "<anonymous>" for _, name in named)
