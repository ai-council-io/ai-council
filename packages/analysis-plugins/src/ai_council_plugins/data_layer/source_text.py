"""Reading annotated source without a parser: comments and strings masked, brackets balanced.

What this does NOT do: parse a language. It knows where comments and string literals of the
C family end (``//``, ``/* */``, ``"…"``, ``'…'``, ``\"\"\"…\"\"\"``, and ``` `…` ``` when asked)
and, separately, PHP's (`masked_php`), and nothing else — no grammar, no nesting of ``${…}``
inside a template literal (its whole body is masked). A C-family literal left open is masked to the
end of its line; a PHP string may span lines, so one left open is masked to the end of the text.

Why it exists (ADR-204): the ORM parsers read an annotation's argument with ``\\([^)]*\\)`` — up
to its FIRST ``)``. keycloak's ``@NamedQueries({ @NamedQuery(…) })`` broke the annotation chain
of 27 entities that way, and each silently stopped being a table. Here a bracket closes only its
own opener, and a bracket inside a string or a comment closes nothing. PHP got the same reading
later: its ``#`` comment collides with the ``#[`` that opens an attribute, so it has its own mask.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_CLOSERS = {"(": ")", "{": "}", "[": "]", "<": ">"}


def masked(source: str, *, backticks: bool = False) -> str:
    """``source`` with the CONTENTS of every comment and string literal replaced by spaces.

    Same length and the same newlines, so an index into the mask is an index into the source; the
    delimiters of a string stay, so a reader still sees that a literal stood there. One regular
    expression finds every literal, so the scan runs in the regex engine rather than a loop per
    character (2.0 s over 2 000 of keycloak's Java files as a character loop, 2026-10-13).
    """
    pattern = _LITERALS_WITH_BACKTICKS if backticks else _LITERALS
    return pattern.sub(_blank_literal, source)


# One alternative per literal kind, longest opener first (a text block before a plain string).
# A plain string ends at its closing quote or, unterminated, at the end of its line; an escape
# consumes the character after it, a newline included, as a compiler would.
_LITERAL_ALTERNATIVES = r"""
    (?P<comment>//[^\n]*|/\*.*?(?:\*/|\Z))
  | \"\"\"(?P<text>.*?)(?:\"\"\"|\Z)
  | "(?P<double>(?:\\.|[^"\\\n])*)"?
  | '(?P<single>(?:\\.|[^'\\\n])*)'?
"""
_LITERALS = re.compile(_LITERAL_ALTERNATIVES, re.DOTALL | re.VERBOSE)
_LITERALS_WITH_BACKTICKS = re.compile(
    _LITERAL_ALTERNATIVES + r"  | `(?P<template>(?:\\.|[^`\\])*)`?",
    re.DOTALL | re.VERBOSE,
)
_NOT_NEWLINE = re.compile(r"[^\n]")


def _blank_literal(match: re.Match[str]) -> str:
    """The match with what the literal holds blanked: a comment whole, a string between its quotes."""
    whole = match.group()
    kind = match.lastgroup or "comment"
    if kind == "comment":
        return _NOT_NEWLINE.sub(" ", whole)
    offset = match.start()
    start, end = match.start(kind) - offset, match.end(kind) - offset
    return whole[:start] + _NOT_NEWLINE.sub(" ", whole[start:end]) + whole[end:]


def closing(text: str, open_at: int) -> int:
    """Index just past the bracket closing the one at ``open_at``, read on a MASKED text.

    ``len(text)`` when it never closes — a truncated file reads to its end rather than failing.
    """
    opener = text[open_at]
    closer = _CLOSERS[opener]
    depth = 0
    for i in range(open_at, len(text)):
        ch = text[i]
        if ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
            if depth == 0:
                return i + 1
    return len(text)


def opening(text: str, close_at: int) -> int:
    """Index of the bracket opening the one closing at ``close_at`` on a MASKED text, or -1."""
    closer = text[close_at]
    opener = next(o for o, c in _CLOSERS.items() if c == closer)
    depth = 0
    for i in range(close_at, -1, -1):
        ch = text[i]
        if ch == closer:
            depth += 1
        elif ch == opener:
            depth -= 1
            if depth == 0:
                return i
    return -1


def _is_name_char(ch: str) -> bool:
    return ch.isalnum() or ch in "_."


@dataclass(frozen=True)
class Annotation:
    """One annotation or decorator: its simple name and the source text inside its parentheses."""

    name: str
    args: str = ""


def read_annotations(text: str, mask: str, start: int) -> tuple[list[Annotation], int]:
    """The annotations standing at ``start`` of ``text`` (``mask`` is its masked copy), and the
    index just past them.

    Reads ``@Name`` / ``@pkg.Name`` / ``@site:Name`` with an optional balanced argument, any
    number of them, across lines and comments; stops at the first token that is not one. An
    argument that never closes runs to the end of the text.
    """
    found: list[Annotation] = []
    i = start
    n = len(text)
    while True:
        while i < n and mask[i].isspace():
            i += 1
        if i >= n or text[i] != "@":
            return found, i
        j = i + 1
        while j < n and (_is_name_char(mask[j]) or mask[j] == ":"):
            j += 1
        name = text[i + 1:j].rsplit(":", 1)[-1].rsplit(".", 1)[-1]
        k = j
        while k < n and mask[k].isspace():
            k += 1
        if k < n and mask[k] == "(":
            end = closing(mask, k)
            found.append(Annotation(name=name, args=text[k + 1:end - 1]))
            i = end
        else:
            found.append(Annotation(name=name))
            i = j


def leading_annotations(text: str, *, backticks: bool = False) -> tuple[list[Annotation], str]:
    """The annotations that open ``text``, and what follows them (see `read_annotations`)."""
    found, end = read_annotations(text, masked(text, backticks=backticks), 0)
    return found, text[end:]


def declaration_start(mask: str, keyword_at: int, modifiers: frozenset[str]) -> int:
    """Where the declaration whose keyword stands at ``keyword_at`` begins, on masked text.

    Walks back over ``modifiers`` and over annotations — ``@Name`` alone or with a balanced
    argument — and stops at the first token that is neither. Walking back rather than matching
    forward is what makes the annotations' own shape irrelevant: whatever an argument holds, its
    brackets close.
    """
    i = keyword_at
    while True:
        j = i
        while j > 0 and mask[j - 1].isspace():
            j -= 1
        if j > 0 and mask[j - 1] == ")":
            open_at = opening(mask, j - 1)
            if open_at < 0:
                return i
            e = open_at
            while e > 0 and mask[e - 1].isspace():
                e -= 1
            b = _word_start(mask, e)
            if 0 < b < e and mask[b - 1] == "@":
                i = b - 1
                continue
            return i
        b = _word_start(mask, j)
        word = mask[b:j]
        if word and b > 0 and mask[b - 1] == "@":
            i = b - 1
            continue
        if word in modifiers:
            i = b
            continue
        return i


def _word_start(mask: str, end: int) -> int:
    b = end
    while b > 0 and (_is_name_char(mask[b - 1]) or mask[b - 1] == ":"):
        b -= 1
    return b


def annotations_in(text: str, *, backticks: bool = False) -> list[Annotation]:
    """Every annotation standing at the top level of ``text`` — not the ones nested in arguments.

    ``@NamedQueries({ @NamedQuery(…) })`` is ONE annotation here: its argument is jumped over
    whole, so a ``@NamedQuery`` inside it is not mistaken for an annotation of the class.
    """
    mask = masked(text, backticks=backticks)
    found: list[Annotation] = []
    i = 0
    n = len(text)
    while i < n:
        if mask[i] != "@":
            i += 1
            continue
        j = i + 1
        while j < n and (_is_name_char(mask[j]) or mask[j] == ":"):
            j += 1
        if j == i + 1:
            i += 1
            continue
        name = text[i + 1:j].rsplit(":", 1)[-1].rsplit(".", 1)[-1]
        k = j
        while k < n and mask[k].isspace():
            k += 1
        if k < n and mask[k] == "(":
            end = closing(mask, k)
            found.append(Annotation(name=name, args=text[k + 1:end - 1]))
            i = end
        else:
            found.append(Annotation(name=name))
            i = j
    return found


def top_level_split(text: str, separator: str = ",", *, backticks: bool = False) -> list[str]:
    """``text`` cut at every ``separator`` that stands outside any bracket and any literal."""
    mask = masked(text, backticks=backticks)
    return [text[a:b] for a, b in top_level_spans(mask, 0, len(mask), separator)]


def top_level_spans(mask: str, start: int, end: int, separator: str = ",") -> list[tuple[int, int]]:
    """The spans of ``mask[start:end]`` between the ``separator``s standing outside any bracket.

    Read on a mask so a separator inside a literal or a comment cuts nothing; the spans index the
    source the mask was made from. A bracket that never closes runs the last span to ``end``.
    """
    spans: list[tuple[int, int]] = []
    begin = start
    i = start
    while i < end:
        ch = mask[i]
        if ch in "([{":
            i = closing(mask, i)
            continue
        if ch == separator:
            spans.append((begin, i))
            begin = i + 1
        i += 1
    spans.append((begin, end))
    return spans


def string_literal(text: str) -> str | None:
    """The value of ``text`` when it is one string literal, else ``None``."""
    stripped = text.strip()
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in "\"'`":
        return stripped[1:-1]
    return None


def argument(annotations: list[Annotation], name: str, key: str) -> str | None:
    """The string value of ``key`` in the first annotation called ``name``.

    ``@Table(name = "REALM", uniqueConstraints = {…})`` → ``"REALM"`` for ``("Table", "name")``.
    A lone string argument counts as the value of any key — ``@Table("users")`` reads as
    ``name = "users"`` — because that is the shape every annotation of this kind takes when it
    is given one value. A key whose value is not one string literal answers ``None``.
    """
    for annotation in annotations:
        if annotation.name != name:
            continue
        parts = [p for p in top_level_split(annotation.args) if p.strip()]
        for part in parts:
            if "=" in masked(part):
                k, _, value = part.partition("=")
                if k.strip() == key:
                    return string_literal(value)
        if len(parts) == 1 and "=" not in masked(parts[0]):
            return string_literal(parts[0])
        return None
    return None


# ---------------------------------------------------------------------------
# PHP: its own comments and literals, and attributes ``#[…]``
# ---------------------------------------------------------------------------

# One alternative per PHP literal kind. ``#`` opens a comment unless it opens an attribute ``#[``. A
# quoted string may span lines, as PHP's do. A heredoc or nowdoc body runs to the line that starts
# with its label (indented, as PHP 7.3 allows). ``?>`` does not end a ``//`` comment here: an
# entity or a model is PHP from its first line to its last.
_PHP_LITERALS = re.compile(
    r"""
    (?P<comment>//[^\n]*|\#(?!\[)[^\n]*|/\*.*?(?:\*/|\Z))
  | <<<[ \t]*(?P<hq>["']?)(?P<hid>[A-Za-z_]\w*)(?P=hq)(?P<heredoc>.*?)(?=\n[ \t]*(?P=hid)\b|\Z)
  | "(?P<double>(?:\\.|[^"\\])*)"?
  | '(?P<single>(?:\\.|[^'\\])*)'?
  | `(?P<shell>(?:\\.|[^`\\])*)`?
    """,
    re.DOTALL | re.VERBOSE,
)
_PHP_ATTRIBUTE_NAME = re.compile(r"\s*\\?([A-Za-z_][\w\\]*)\s*")
_PHP_NAMED_ARGUMENT = re.compile(r"\s*([A-Za-z_]\w*)\s*:(?!:)")


def masked_php(source: str) -> str:
    """``source`` read as PHP, with the CONTENTS of every comment and literal replaced by spaces.

    The same contract as `masked` — same length, same newlines, a string's delimiters kept — for
    PHP's own literals: ``#`` comments (never ``#[``, which opens an attribute), strings across
    lines, heredoc and nowdoc bodies, and the backtick shell string.
    """
    return _PHP_LITERALS.sub(_blank_literal, source)


def read_php_attributes(text: str, mask: str, start: int) -> tuple[list[Annotation], int]:
    """The PHP attributes standing at ``start`` of ``text`` (``mask`` is its `masked_php` copy), and
    the index just past the last of them — ``start`` when there are none.

    Reads attribute groups ``#[A(…), \\B\\C]``, any number of them, across lines and comments. A group
    holds one attribute or several, separated by commas. An attribute's name is the last segment of
    the name as written (``ORM\\Column`` and ``\\Doctrine\\ORM\\Mapping\\Column`` are both ``Column``);
    its argument is read by balanced brackets, so whatever it holds, it ends where its ``)`` does.
    """
    found: list[Annotation] = []
    end = start
    i = _skip_space(mask, start)
    while mask.startswith("#[", i):
        group_end = closing(mask, i + 1)
        for a, b in top_level_spans(mask, i + 2, group_end - 1):
            attribute = _php_attribute(text, mask, a, b)
            if attribute is not None:
                found.append(attribute)
        end = group_end
        i = _skip_space(mask, group_end)
    return found, end


def _skip_space(mask: str, i: int) -> int:
    while i < len(mask) and mask[i].isspace():
        i += 1
    return i


def _php_attribute(text: str, mask: str, start: int, end: int) -> Annotation | None:
    """One attribute of a group, ``Name`` or ``Name(…)``, from its span; ``None`` for an empty one."""
    match = _PHP_ATTRIBUTE_NAME.match(mask, start, end)
    if match is None:
        return None
    name = match.group(1).rsplit("\\", 1)[-1]
    k = match.end()
    if k < end and mask[k] == "(":
        close = closing(mask, k)
        return Annotation(name=name, args=text[k + 1:close - 1])
    return Annotation(name=name)


def php_declaration_start(mask: str, keyword_at: int, modifiers: frozenset[str]) -> int:
    """Where the PHP declaration whose keyword stands at ``keyword_at`` begins, on masked text.

    Walks back over ``modifiers`` and over attribute groups ``#[…]`` — `declaration_start` for PHP,
    whose attributes are bracketed rather than ``@``-named — and stops at the first token that is
    neither. Walking back rather than matching forward is what makes an attribute's shape
    irrelevant: whatever its argument holds, its brackets close.
    """
    i = keyword_at
    while True:
        j = i
        while j > 0 and mask[j - 1].isspace():
            j -= 1
        if j > 0 and mask[j - 1] == "]":
            open_at = opening(mask, j - 1)
            if open_at > 0 and mask[open_at - 1] == "#":
                i = open_at - 1
                continue
            return i
        b = j
        while b > 0 and (mask[b - 1].isalnum() or mask[b - 1] == "_"):
            b -= 1
        if b < j and mask[b:j] in modifiers:
            i = b
            continue
        return i


def php_argument(
    attributes: list[Annotation], name: str, key: str, position: int | None = None,
) -> str | None:
    """The source text of argument ``key`` of the first attribute called ``name``, stripped.

    Found by name (``key: …`` — a class constant ``Types::STRING`` names nothing) or, when no
    argument carries that name and the caller gives the parameter's ``position`` in the attribute's
    constructor, as the positional argument there (PHP puts positional arguments first). ``None``
    when the attribute or the argument is absent. The value is an expression as written:
    `string_literal` reads it when it is a string.
    """
    for attribute in attributes:
        if attribute.name != name:
            continue
        args = attribute.args
        mask = masked_php(args)
        positional: list[str] = []
        for a, b in top_level_spans(mask, 0, len(mask)):
            if not mask[a:b].strip():
                continue
            named = _PHP_NAMED_ARGUMENT.match(mask, a, b)
            if named is None:
                positional.append(args[a:b].strip())
            elif named.group(1) == key:
                return args[named.end():b].strip()
        return positional[position] if position is not None and position < len(positional) else None
    return None
