"""parser-service parses every language the analysis reads, and names what it extracts in Rust.

The language set is derived from `ai_council_plugins.context.Language`, so a language added to the
analysis and not to this service fails here instead of answering `Unsupported language` to a caller.
"""

from __future__ import annotations

import pytest
from ai_council_plugins.context import Language
from parser_service.parsers.rust_parser import RustParser
from parser_service.servicer import ParserServiceImpl


@pytest.mark.parametrize("language", sorted(lang.value for lang in Language))
def test_the_service_parses_every_analysed_language(language: str) -> None:
    parser = ParserServiceImpl()._get_parser(language)  # noqa: SLF001

    assert parser.parse_file(b"", language).root_node is not None


def test_rust_items_are_named_by_what_they_declare() -> None:
    source = (
        "use crate::store::Store;\n"
        "mod inner { pub fn helper() {} }\n"
        "pub struct User { id: u32 }\n"
        "pub enum Role { Admin }\n"
        "pub trait Named { fn name(&self) -> String; }\n"
        "impl Named for User { fn name(&self) -> String { String::new() } }\n"
        "impl User { pub fn new() -> Self { User { id: 0 } } }\n"
        "fn main() {}\n"
    )
    parser = RustParser()

    named = [(n["type"], n["name"]) for n in parser.extract_nodes(parser.parse_file(source.encode(), "rust"))]

    assert named == [
        ("use_declaration", "crate::store::Store"),
        ("mod_item", "inner"), ("function_item", "helper"),
        ("struct_item", "User"), ("enum_item", "Role"),
        ("trait_item", "Named"), ("function_signature_item", "name"),
        ("impl_item", "Named for User"), ("function_item", "name"),
        ("impl_item", "User"), ("function_item", "new"),
        ("function_item", "main"),
    ]
