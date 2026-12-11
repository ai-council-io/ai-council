"""Which tree-sitter grammar parses a source file — one answer for every parser in the repository.

A language is not always one grammar: `.tsx` is TypeScript WITH JSX, and the plain `typescript`
grammar reads `<Button …>` as a type assertion and recovers into fragments. Measured 2026-09-23 on
Keycloak's 627 `.tsx` files: 624 did not parse; the L3 plugin gave 478 real components no node and
hoisted 528 nested helpers to module level. The analysis plugins and parser-service each chose the
grammar from the language name, so the answer lives in `file_discovery.tree_sitter_grammar` now.
"""

from __future__ import annotations

import pytest
import tree_sitter_language_pack as ts_pack
from ai_council_shared.file_discovery import LANGUAGE_EXTENSIONS, tree_sitter_grammar
from tree_sitter import Parser

_JSX = b"""const Link = ({ title }) => (
  <>
    <Dropdown popperProps={{ position: "right" }} onOpenChange={(open) => setOpen(open)}>
      <Item>{title}</Item>
    </Dropdown>
  </>
);

export const Page = () => <Link title="x" />;
"""


def _parses(source: bytes, grammar: str) -> bool:
    parser = Parser(ts_pack.get_language(grammar))  # pyright: ignore[reportArgumentType]
    return not parser.parse(source).root_node.has_error


@pytest.mark.parametrize(
    ("language", "suffix"),
    [(language, suffix) for language, suffixes in LANGUAGE_EXTENSIONS.items() for suffix in suffixes],
)
def test_every_source_suffix_has_a_grammar_that_loads(language: str, suffix: str) -> None:
    ts_pack.get_language(tree_sitter_grammar(suffix, language))  # pyright: ignore[reportArgumentType]


def test_tsx_is_read_by_the_grammar_that_has_jsx() -> None:
    assert not _parses(_JSX, "typescript"), "control: the language's own grammar cannot read this file"
    assert _parses(_JSX, tree_sitter_grammar(".tsx", "typescript"))


def test_jsx_needs_no_second_grammar() -> None:
    assert tree_sitter_grammar(".jsx", "javascript") == "javascript"
    assert _parses(_JSX, "javascript")


def test_the_suffix_is_read_case_blind() -> None:
    assert tree_sitter_grammar(".TSX", "typescript") == tree_sitter_grammar(".tsx", "typescript")
