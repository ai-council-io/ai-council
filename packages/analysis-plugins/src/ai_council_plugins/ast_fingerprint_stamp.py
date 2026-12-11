"""Every Function and Class an L3 run writes carries a fingerprint of its own code (ADR-195, R-KR-02).

## What it does not do

- It does not parse. The fingerprint is taken from the symbol's line span — `start_line`…`end_line`,
  which every language's L3 already writes — not from its syntax tree. So a comment edited inside the
  symbol moves it, and so does re-indenting the symbol: both err toward one review too many, the safe
  side for a trigger. Python decorators lie outside the span (`start_line` is the `def`/`class` line,
  ADR-152), so a changed decorator does not move a Python fingerprint.
- It does not measure a symbol whose span is unknown, empty or outside the file it names. Such a node
  carries no fingerprint, and the absent property means "not measured" — never a hash of nothing, which
  would equal every other hash of nothing.
- It stamps only what runs through `create_plugin_manager()`. The full analysis, the branch overlay and
  the hook's per-file run all do; a plugin manager put together by hand stamps nothing.
- It says nothing about a graph written before it existed. Such nodes carry no fingerprint, and a reader
  must take that absence as "not measured", never as "unchanged": the first analysis after the stamp is
  the baseline every later change is compared with.

## What it does

Knowledge review asks again whether a claim holds once the code it is anchored to has changed. A change
read off the file is unusable as that signal: on ai_council a day of commits touches files that 665 to
1 454 of the 2 108 live entries are anchored to (KC-2.0). The fingerprint of a symbol moves when its own
lines move, and not when its neighbour in the same file is edited or when lines are inserted above it.

The rule, in one place (`span_fingerprint`): the span's lines with trailing blanks stripped and blank
lines dropped, joined by a newline, SHA-256, the first 32 hex digits. Leading indentation stays — in
Python it is code: a line moved out of a block keeps its words and changes its meaning.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING

from ai_council_plugins.hookspecs import hookimpl

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping, Sequence

    from ai_council_plugins.context import AnalysisContext, AnalysisResult

#: The node property knowledge review reads (ADR-195); documented in `knowledge/note/1149a495468347efa78da9a106d06e8a`.
AST_FINGERPRINT_PROPERTY = "ast_fingerprint"
#: The labels whose span is one symbol's own code.
FINGERPRINTED_LABELS = frozenset({"Function", "Class"})
_DIGEST_DIGITS = 32


def span_fingerprint(lines: Sequence[bytes], start_line: int, end_line: int) -> str | None:
    """The fingerprint of lines `start_line`…`end_line` (1-based, inclusive), or None when not measurable."""
    if start_line < 1 or end_line < start_line or end_line > len(lines):
        return None
    kept = [line.rstrip() for line in lines[start_line - 1:end_line] if line.strip()]
    if not kept:
        return None
    return hashlib.sha256(b"\n".join(kept)).hexdigest()[:_DIGEST_DIGITS]


class AstFingerprintStamp:
    """Wraps every L3 plugin: stamps the functions and classes each one returns."""

    @hookimpl(wrapper=True)
    def compute_metrics(
        self, context: AnalysisContext,
    ) -> Generator[None, list[AnalysisResult | None], list[AnalysisResult | None]]:
        results = yield
        files: dict[str, tuple[bytes, ...] | None] = {}
        for result in results:
            if result is None:
                continue
            for node in result.nodes:
                if node.label not in FINGERPRINTED_LABELS:
                    continue
                fingerprint = _fingerprint_of(node.properties, context.project_path, files)
                if fingerprint is not None:
                    node.properties[AST_FINGERPRINT_PROPERTY] = fingerprint
        return results


def _fingerprint_of(
    properties: Mapping[str, object], project_path: Path, files: dict[str, tuple[bytes, ...] | None],
) -> str | None:
    file_path = str(properties.get("file_path") or "")
    start, end = _line_number(properties.get("start_line")), _line_number(properties.get("end_line"))
    if not file_path or start is None or end is None:
        return None
    if file_path not in files:
        files[file_path] = _read_lines(project_path, file_path)
    lines = files[file_path]
    return None if lines is None else span_fingerprint(lines, start, end)


def _line_number(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _read_lines(project_path: Path, file_path: str) -> tuple[bytes, ...] | None:
    path = Path(file_path)
    if not path.is_absolute():
        path = project_path / path
    try:
        return tuple(path.read_bytes().splitlines())
    except OSError:
        return None
