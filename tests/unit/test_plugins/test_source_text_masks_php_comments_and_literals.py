"""`source_text.masked_php` blanks PHP's comments and literals and nothing else (ADR-204).

PHP is not the C family: `#` opens a comment to the end of the line — except `#[`, which opens an
attribute and is the one thing the Doctrine reader is looking for; a string may run across lines; and
a heredoc or nowdoc carries any text at all until its closing label. The C mask knows none of that.
Every index into the mask must be an index into the source, so the length and the newlines stay.
"""

from __future__ import annotations

import pytest
from ai_council_plugins.data_layer.source_text import masked_php, php_argument, read_php_attributes

CASES = [
    # (source, mask)
    ("#[A(1)] # ) note\nx", "#[A(1)]         \nx"),
    ("#comment\n#[A]", "        \n#[A]"),
    ("a // ) x\nb", "a       \nb"),
    ("a /* ( \n ) */ b", "a      \n      b"),
    ("f('a\nb)')", "f(' \n  ')"),
    ('f("x)\ny")', 'f("  \n ")'),
    ("x = 'it\\'s (';", "x = '       ';"),
    ("$s = <<<SQL\nSELECT (1)\nSQL;\nf(", "$s = <<<SQL\n          \nSQL;\nf("),
    ("$s = <<<'EOT'\n it's (\n  EOT;\n", "$s = <<<'EOT'\n       \n  EOT;\n"),
    ("`ls (`", "`    `"),
    ('"" . "("', '"" . " "'),
    # A PHP string may span lines, so one left open runs to the end of the text; valid PHP has none.
    ("f('open (\nnext(", "f('      \n     "),
]


@pytest.mark.parametrize(("source", "expected"), CASES)
def test_a_php_literal_or_comment_is_blanked_and_its_length_kept(source: str, expected: str) -> None:
    out = masked_php(source)
    assert out == expected
    assert len(out) == len(source)


def test_an_attribute_group_is_read_whole() -> None:
    text = "#[ORM\\Id, \\Doctrine\\ORM\\Mapping\\Column(options: ['c' => 'a (b)'])]\n#[Assert\\NotBlank]\nprivate"
    attributes, end = read_php_attributes(text, masked_php(text), 0)
    assert [a.name for a in attributes] == ["Id", "Column", "NotBlank"]
    assert attributes[1].args == "options: ['c' => 'a (b)']"
    assert text[end:] == "\nprivate"


def test_an_argument_is_found_by_its_name_or_its_position() -> None:
    text = "#[ORM\\Table('legacy')] #[ORM\\Column(Types::STRING, name: 'code', nullable: true)]"
    attributes, _ = read_php_attributes(text, masked_php(text), 0)
    assert php_argument(attributes, "Table", "name", position=0) == "'legacy'"
    assert php_argument(attributes, "Table", "name") is None, "positional only where the caller says"
    assert php_argument(attributes, "Column", "name", position=0) == "'code'"
    assert php_argument(attributes, "Column", "type", position=1) is None
    assert php_argument(attributes, "Column", "length") is None
    # `Types::STRING` is a class constant, not an argument named `Types`.
    assert php_argument(attributes, "Column", "Types") is None
