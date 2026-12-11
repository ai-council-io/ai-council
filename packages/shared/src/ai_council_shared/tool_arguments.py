"""How a model's tool-call arguments are read — list arguments, and call markup inside a value.

## What this does NOT do

It does not decide what to do about what it reads. Two kinds of caller act on call markup, and
they act differently on purpose: the write path (mcp-server, `strict_arguments`) REFUSES a glued
call and cuts a leaked tail before anything is stored (ADR-135); the stored-data repairs
(graph-service for knowledge, state-service for impediment reports) decide every row they can
read — a value that disagrees with the row's own field is set aside into the audit row — and name
in their log only what no decision can keep (ADR-144). Both read the markup here, so "what glued
markup is" has one definition, and so does "what a list argument is".

It does not read quoted markup. A value that OPENS its own tag before the close is quoting XML,
and the close belongs to the quote. A close inside Markdown code — an inline code span or a CLOSED
fenced block — is quoted too: that is how a note about this defect writes the shape, and on
2026-09-23 two such notes on the local stand were named by the repair on every start while the
write path refused the same text outright (`_code_ranges` says what counts as code, and what does
not). It does not guess at a close in the MIDDLE of a value: text after a close that is not
another parameter is the author's, or a later edit's, and stays.

A parameter's value ends at its own close (`</parameter>` or `</name>`, both seen), at the next
`<parameter name="…">` (unambiguous markup), or — with neither — at the END of the text, unless
the caller declares its values one paragraph long (`one_paragraph_values`): then at the first
blank line. It is never cut at a bare `<x>`: prose inside a value names `<project>`, and a boundary
guessed there would invent a parameter. A value that swallowed text it should not have therefore
fails to parse downstream, which is the side a repair must fail on.

## What the markup looks like — measured on production, 2026-09-22/23, read-only

    </content>\\n                                  the call's own close, nothing after it
    </content>\\n</invoke>\\n                      ... then only further closes
    </content>\\n<parameter name="type">decision   a parameter written INSIDE the value
    </content>\\n<tags>[…]</tags>\\n<affected_patterns>[…]</affected_patterns>   the bare form
    </could_not>\\n<parameter name="worked_around">…</worked_around>\\n<parameter name="would_unblock">…
    </worked_around>\\n<parameter name="would_unblock">…</parameter>\\n<parameter name="reported_by">…

The model closed a parameter with its own name and wrote the rest of the call inside the value.
Every such string is a valid `str`, so nothing refused it: 28 knowledge bodies in five projects and
6 of 14 impediment reports on production carried it on 2026-09-23. The shapes, with neutral values,
are pinned in `tests/unit/test_shared/test_a_glued_call_is_read_the_way_it_was_written.py`.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass

__all__ = [
    "GluedCall",
    "glued_parameter",
    "own_closing_tail",
    "split_glued_call",
    "to_list",
]

#: What may follow a leaked close for it to count as the call's tail: whitespace and more closes.
_CLOSERS_TO_THE_END = re.compile(r"(?:\s*</[A-Za-z_][\w:.-]*>)*\s*")
#: The same, anchored at the end of a value, to strip what trails a value that has no close.
_TRAILING_CLOSERS = re.compile(r"(?:\s*</[A-Za-z_][\w:.-]*>)*\s*\Z")
#: One opener of a parameter, in either form a model writes: `<parameter name="x">` or `<x>`.
_OPENER = re.compile(r'<parameter name="(?P<named>[A-Za-z_]\w*)">|<(?P<bare>[A-Za-z_]\w*)>')
_NAMED_OPENER_PREFIX = '<parameter name="'

#: The opening line of a fenced code block: up to three spaces, then three or more ` or ~.
_FENCE_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})", re.MULTILINE)
_BACKTICK_RUN = re.compile(r"`+")
#: A paragraph break. An inline code span never crosses one.
_BLANK_LINE = re.compile(r"\n[ \t]*\n")

#: A newline is the one character none of the list values can contain (AF-211).
#:
#: `to_list` feeds four kinds of argument — `affected_patterns`, `tags`, `cited_files`,
#: `source_fqns` — and every one of them is an identifier: an FQN, a module path, a class
#: name, a glob, a tag, a repository path. FQNs have no newlines, so a pattern matching one
#: cannot need a literal newline either; a regex that wants one writes the escape `\n`, which
#: is two characters and passes this check untouched.
#:
#: Length is not a discriminator (a real FQN is long), nor is a space (a file path may hold
#: one). This is the only sign that separates "a list the caller typed" from "a body that
#: landed in the wrong argument".
#:
#: Measured on a live entry: 17 `affected_patterns` that were fragments of prose —
#: `'C# mis-routes to `cli` → 0 findings).\n2. Step 2.8 ...'` — produced by one paragraph
#: meeting `val.split(",")`.
_NOT_A_LIST = "\n"


#: What the newline refusal tells a WRITER happens when the argument is left out.
ANCHORS_INFERRED = "anchors are then inferred from the title and body"
#: The same clause for a READ filter (`tags`, `kinds`, `rels`): leaving it out widens the read.
FILTER_NOT_APPLIED = "the filter is then not applied"


def to_list(val: object, *, if_omitted: str = ANCHORS_INFERRED) -> list[str]:
    """Coerce a list argument — tags, patterns — to a list. Accepts JSON string, list, or None.

    `if_omitted` is the refusal's last clause, so a read filter can say "the filter is not
    applied" instead of promising anchors a read never infers.

    Raises `ValueError` on a bare string carrying a newline. Refusing rather than splitting is
    the point: seventeen fragments of a paragraph are stored, delivered and counted as dead
    anchors forever, while a refusal reaches an agent that can fix it in the same turn — which
    is the whole reason the MCP surface answers in text.

    Nothing is discarded by the refusal. The body is still in the caller's hands, and dropping
    the argument entirely is a supported way to store the entry: with no anchors given, the
    write infers them from the title and body.
    """
    if val is None:
        return []
    if isinstance(val, list):
        return [str(v) for v in val]
    if not isinstance(val, str):
        return []
    val = val.strip()
    if not val:
        return []
    if val.startswith("["):
        # `str(v)`, like the list branch above. Without it `'[1, 2]'` returned `[1, 2]` while
        # `[1, 2]` returned `['1', '2']` — one logical input, two spellings, two output types,
        # under an annotation that promises `list[str]`.
        try:
            parsed = json.loads(val)
        except json.JSONDecodeError as exc:
            # Spoken in the same language as the refusal below. `JSONDecodeError` IS a
            # `ValueError`, so nothing downstream changes shape — but "Expecting ',' delimiter:
            # line 1 column 5" describes the parser's frustration, not the caller's mistake.
            raise ValueError(
                f"this argument opens with '[' so it was read as JSON, and the JSON is "
                f"malformed ({exc.msg} at position {exc.pos}): {val[:80]!r}…. Pass a valid "
                "JSON array, a comma-separated string, or omit the argument.",
            ) from exc
        if not isinstance(parsed, list):
            raise ValueError(
                f"this argument parsed as JSON but is not a list: {type(parsed).__name__}. "
                f"Pass an array (['a', 'b']), not {val[:60]!r}.",
            )
        return [str(v) for v in parsed]
    if _NOT_A_LIST in val:
        preview = val[:80].replace("\n", "\\n")
        raise ValueError(
            f"this argument holds a newline, so it is a body rather than a list of "
            f"identifiers: {preview!r}… Splitting it on commas would read each fragment as "
            "its own value. Pass a JSON array (['a', 'b']), or omit the argument entirely — "
            f"{if_omitted}.",
        )
    return [item.strip() for item in val.split(",") if item.strip()]


def glued_parameter(field: str, value: str, siblings: Iterable[str]) -> tuple[str, int] | None:
    """The sibling parameter written inside ``value``, and where ``field`` was closed — or None.

    Glued means: ``</field>`` followed, after whitespace only, by ``<sibling>`` or
    ``<parameter name="sibling"`` for a parameter of the same tool. The WRITE path's question:
    it knows the tool's parameters, and a name the tool does not have is prose about markup.
    """
    names = [s for s in siblings if s and s != field]
    close = f"</{field}>"
    code = _code_ranges(value) if close in value else ()
    start = 0
    while (at := value.find(close, start)) != -1:
        start = at + 1
        if _inside(at, code):
            continue
        rest = value[at + len(close):].lstrip()
        for sibling in names:
            if rest.startswith((f"<{sibling}>", f'<parameter name="{sibling}"')):
                return sibling, at
    return None


def own_closing_tail(field: str, value: str) -> int | None:
    """Where the call's own closing markup starts at the END of ``value`` — or None.

    That is ``</field>`` followed only by whitespace and further closing tags, in a value that
    never opens ``<field>`` itself. The index also takes in the whitespace before the tag, so
    ``value[:index]`` is what the author wrote. A doubled close is cut whole.
    """
    close = f"</{field}>"
    end = len(value)
    while (at := value.rfind(close, 0, end)) != -1:
        if _CLOSERS_TO_THE_END.fullmatch(value, at + len(close), end) is None:
            break
        end = at
    if end == len(value):
        return None
    head = value[:end]
    if _opens(field, head):
        return None
    return len(head.rstrip())


@dataclass(frozen=True)
class GluedCall:
    """A value split where the call's own markup begins.

    ``own`` is what the author wrote for the field. ``parameters`` are the ones written INSIDE it,
    in order, each value as written (stripped, its own close removed). ``rest`` is text after them
    that is not markup — empty when every character after the glue point is accounted for.

    ``rest_after_blank_line`` says whether a blank line stands right in front of ``rest``: the one
    fact that tells an edit appended later from words that run on from the markup. Knowledge
    appends are joined with a blank line whatever the stored body ended with (`update_knowledge`,
    `_compose_append`), so an appended paragraph always has one; a quotation in prose does not.
    """

    own: str
    parameters: tuple[tuple[str, str], ...]
    rest: str
    rest_after_blank_line: bool = False


def split_glued_call(field: str, value: str, *, one_paragraph_values: bool = False) -> GluedCall | None:
    """``value`` read as ``own`` + the parameters written inside it — or None when it is not glued.

    The STORED-data question, so unlike :func:`glued_parameter` it takes any parameter name: a
    repair meets rows written by tools it does not know, and a name it cannot apply is one it has
    to set aside, which it can only record if it has read the name.

    ``one_paragraph_values`` is the caller declaring that none of its parameters' values spans a
    blank line — true of a knowledge entry's type, title and lists, false of a report's prose. With
    it, a value that never closes ends at its first blank line and what follows is ``rest``; that is
    how a later edit appended under unclosed markup reads (production, bf316c49…, 2026-09-23).
    Without it the unclosed value runs to the end of the text, paragraphs and all.
    """
    close = f"</{field}>"
    code = _code_ranges(value) if close in value else ()
    start = 0
    while (at := value.find(close, start)) != -1:
        start = at + 1
        if _inside(at, code):
            continue
        opener = _OPENER.match(value, _skip_space(value, at + len(close)))
        if opener is not None:
            head = value[:at]
            if _opens(field, head):
                return None
            parameters, rest, after_blank = _read_parameters(value, opener.start(), one_paragraph_values)
            return GluedCall(
                own=head.rstrip(), parameters=tuple(parameters), rest=rest,
                rest_after_blank_line=after_blank,
            )
    return None


def _opens(field: str, head: str) -> bool:
    """Whether ``head`` opens ``field`` itself — which makes a later close a quotation's."""
    return f"<{field}>" in head or f"<{field} " in head


def _code_ranges(value: str) -> tuple[tuple[int, int], ...]:
    """The ``[start, end)`` stretches of ``value`` that Markdown renders as code.

    A fenced block counts only when it is CLOSED: an unclosed fence is Markdown's code to the end
    of the text, and it is also exactly what a body looks like when the model forgot its fence and
    then glued the call — the failure this module exists to read. An inline span is a run of
    backticks matched by the next run of the same length within the same paragraph; an unmatched
    run is literal text, as in CommonMark. Not recognised: indented code blocks and backslash-
    escaped backticks — neither was met in a stored body.
    """
    ranges: list[tuple[int, int]] = []
    gap_start = 0
    pos = 0
    while (opening := _FENCE_OPEN.search(value, pos)) is not None:
        fence = opening.group(1)
        line_end = value.find("\n", opening.end())
        closing = None if line_end == -1 else re.compile(
            rf"^ {{0,3}}{re.escape(fence[0])}{{{len(fence)},}}[ \t]*$", re.MULTILINE,
        ).search(value, line_end + 1)
        if closing is None:
            break
        ranges.extend(_inline_code(value, gap_start, opening.start()))
        ranges.append((opening.start(), closing.end()))
        gap_start = pos = closing.end()
    ranges.extend(_inline_code(value, gap_start, len(value)))
    return tuple(ranges)


def _inline_code(value: str, lo: int, hi: int) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    bounds = [m.end() for m in _BLANK_LINE.finditer(value, lo, hi)]
    for para_lo, para_hi in zip([lo, *bounds], [*bounds, hi], strict=True):
        runs = [(m.start(), m.end()) for m in _BACKTICK_RUN.finditer(value, para_lo, para_hi)]
        i = 0
        while i < len(runs):
            width = runs[i][1] - runs[i][0]
            match = next((j for j in range(i + 1, len(runs)) if runs[j][1] - runs[j][0] == width), None)
            if match is None:
                i += 1
                continue
            spans.append((runs[i][0], runs[match][1]))
            i = match + 1
    return spans


def _inside(pos: int, ranges: Iterable[tuple[int, int]]) -> bool:
    return any(lo <= pos < hi for lo, hi in ranges)


def _skip_space(value: str, pos: int) -> int:
    while pos < len(value) and value[pos].isspace():
        pos += 1
    return pos


def _read_parameters(
    value: str, pos: int, one_paragraph: bool,
) -> tuple[list[tuple[str, str]], str, bool]:
    parameters: list[tuple[str, str]] = []
    while True:
        closers = _CLOSERS_TO_THE_END.match(value, pos)
        pos = closers.end() if closers is not None else pos
        if pos >= len(value):
            return parameters, "", False
        opener = _OPENER.match(value, pos)
        if opener is None:
            return parameters, value[pos:].strip(), _after_blank_line(value, pos)
        name = opener.group("named") or opener.group("bare")
        body = opener.end()
        ends = [
            (at, len(tag))
            for tag in ("</parameter>", f"</{name}>")
            if (at := value.find(tag, body)) != -1
        ]
        # The NAMED opener is unambiguous markup, so a value without a close still ends where the
        # next one begins — otherwise it would run on to a later parameter's `</parameter>` and
        # carry that parameter inside it. A bare `<x>` is not a boundary: prose names those.
        if (following := value.find(_NAMED_OPENER_PREFIX, body)) != -1:
            ends.append((following, 0))
        # Only a value that never said where it ends: a close is the call's own word, and wins.
        if not ends and one_paragraph and (blank := _BLANK_LINE.search(value, body)) is not None:
            ends.append((blank.start(), 0))
        if ends:
            end, width = min(ends)
            parameters.append((name, _TRAILING_CLOSERS.sub("", value[body:end]).strip()))
            pos = end + width
        else:
            parameters.append((name, _TRAILING_CLOSERS.sub("", value[body:]).strip()))
            return parameters, "", False


def _after_blank_line(value: str, pos: int) -> bool:
    """Whether the whitespace right in front of ``pos`` holds a blank line.

    Right in front, not anywhere after the markup: an append is joined at the very end of the stored
    body, so a blank line further up (between a close and an `</invoke>`) says nothing about it.
    """
    start = pos
    while start > 0 and value[start - 1].isspace():
        start -= 1
    return _BLANK_LINE.search(value, start, pos) is not None
