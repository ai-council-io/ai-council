"""The body of a knowledge entry assembled from files on the agent's machine.

What it does not do, first. It reads nothing: the files arrive as text the stdio bridge read on the
agent's machine (`council-hooks mcp-bridge`), and this module only arranges them. It does not
judge whether a file may be published — the bridge refused secrets and forbidden paths before anything
left the machine. It does not make a binary file readable. A control byte is written as `\\xHH` and
named in the file's line, but a literal `\\xHH` already in the file looks the same: the note says which
bytes were escaped, not where.

The format is the one the raw-data entries of 2026-11-12 were typed in
(knowledge/note/75d0195a2980492e8a8da414fde8c949), with its words in English: those entries, and every
entry this module wrote before 2026-11-30, carry the same lines in Russian, and `listed_file_digests`
reads both. `tests/unit/test_mcp_server/
test_a_files_entry_reads_as_the_raw_data_entries_were_written.py` holds it against the assembler of that
day, kept as an oracle with only its words translated, and names the three places this one departs from
it.
"""

from __future__ import annotations

import difflib
import posixpath
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

FileMode = Literal["raw", "diff"]

#: The fence language by file extension; anything else is `text`. The first fifteen are the assembler's
#: own and decide the known answers; the rest only name a block a reader would otherwise see as text.
LANG: Mapping[str, str] = {
    ".json": "json", ".jsonl": "json", ".md": "markdown", ".py": "python", ".sh": "bash", ".java": "java",
    ".patch": "diff", ".diff": "diff", ".log": "text", ".txt": "text", ".out": "text", ".err": "text",
    ".env": "text", ".rc": "text", ".started": "text",
    ".yml": "yaml", ".yaml": "yaml", ".toml": "toml", ".ini": "ini", ".cfg": "ini", ".properties": "properties",
    ".ts": "typescript", ".tsx": "tsx", ".js": "javascript", ".sql": "sql", ".xml": "xml", ".html": "html",
    ".css": "css", ".go": "go", ".rs": "rust", ".kt": "kotlin", ".csv": "csv",
}

#: Bytes a reader cannot see in a code block. `\t`, `\n` and `\r` are not among them.
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_BACKTICK_RUN = re.compile(r"`{3,}")


class RenderRefusedError(ValueError):
    """The parts asked for cannot be assembled as asked; the message says why, to the agent."""


@dataclass(frozen=True)
class ReadFile:
    """One file as the bridge read it: the path as a person reads it (`~/…`), its text, its sha256."""

    shown: str
    text: str
    sha256: str


@dataclass(frozen=True)
class FilePart:
    """One part of the entry: a file whole, a range of its lines, or its difference from `against`.

    `lines` is `(first, last)`, both counted from 1; a `last` of 0 means the end of the file.
    """

    path: str
    mode: FileMode = "raw"
    against: str = ""
    lines: tuple[int, int] | None = None
    what: str = ""
    lang: str = ""


@dataclass(frozen=True)
class EntryHead:
    """The quoted header: the lead in bold, what the files are, a remark, and where they are analysed."""

    lead: str
    about: str
    refs: str
    also: str = ""


def render_entry(head: EntryHead, parts: Sequence[FilePart], read: Mapping[str, ReadFile]) -> str:
    """The whole body: the header, then each part, parts divided by a rule."""
    if not parts:
        raise RenderRefusedError("no files were given: name at least one in `files`")
    return _header(head, parts, read) + "\n---\n\n".join(_part(part, read) for part in parts)


def short(digest: str) -> str:
    """A sha256 as the entries print it: the first and last eight digits."""
    return f"{digest[:8]}…{digest[-8:]}"


#: The header's file line as `_header` writes it ("Files:"), as this module wrote it in Russian before
#: 2026-11-30, and as the entries typed by hand before it existed wrote it for one file — those entries
#: stay in the base as written. A digest is printed by `short`.
_FILES_LINE = re.compile(r"^> (?:Files?|Файлы?): (.+)$")
_LISTED_DIGEST = re.compile(r"\(sha256 ([0-9a-f]{8}…[0-9a-f]{8})\)")


def listed_file_digests(body: str) -> frozenset[str] | None:
    """The files a raw-data entry records, by the digest its header prints; ``None`` when the body
    does not open with that header.

    Only the quoted block the body OPENS with is read, so an entry quoting another's header further
    down records nothing by it. The duplicate check reads it: two entries recording no file in
    common are two records (`mcp_server.tools.duplicate_check`).
    """
    for line in body.splitlines():
        if not line.startswith(">"):
            return None
        match = _FILES_LINE.match(line)
        if match:
            return frozenset(_LISTED_DIGEST.findall(match.group(1))) or None
    return None


def _header(head: EntryHead, parts: Sequence[FilePart], read: Mapping[str, ReadFile]) -> str:
    listed: dict[str, str] = {}
    for part in parts:
        file = read[part.path]
        listed.setdefault(file.shown, f"`{file.shown}` (sha256 {short(file.sha256)})")
    text = f"> **{head.lead}** {head.about}\n>\n> Files: {'; '.join(listed.values())}.\n"
    if head.also:
        text += f">\n> {head.also}\n"
    return text + f">\n> Analysis: {head.refs}.\n\n---\n\n"


def _part(part: FilePart, read: Mapping[str, ReadFile]) -> str:
    file = read[part.path]
    if part.mode == "diff":
        if part.lines is not None:
            raise RenderRefusedError(
                f"{file.shown}: `lines` and mode `diff` together are not supported — a range of one file "
                "against the whole of another restores nothing; give the range as its own part",
            )
        if not part.against:
            raise RenderRefusedError(f"{file.shown}: mode `diff` needs `against`, the file it differs from")
        return _diff_part(file, read[part.against])
    return _raw_part(part, file)


def _raw_part(part: FilePart, file: ReadFile) -> str:
    text, notes = file.text, []
    if part.lines is not None:
        text, note = _cut(file, part.lines, part.what)
        notes.append(note)
    if text and not text.endswith("\n"):
        notes.append("no newline at end of file")
    found = sorted({f"\\x{ord(c):02x}" for c in _CONTROL.findall(text)})
    if found:
        text = _CONTROL.sub(lambda m: f"\\x{ord(m.group(0)):02x}", text)
        notes.append("control bytes written as " + ", ".join(f"`{x}`" for x in found))
    if not text:
        notes.append("the file is empty")
    lang = part.lang or LANG.get(posixpath.splitext(part.path)[1], "text")
    note = f" ({'; '.join(notes)})" if notes else ""
    return f"File `{file.shown}`{note}:\n\n" + _block(lang, text)


def _cut(file: ReadFile, lines: tuple[int, int], what: str) -> tuple[str, str]:
    """The range and its note. Lines end at "\\n" only — what an editor and `sed -n` call a line."""
    all_lines = _lines_of(file.text)
    first, last = lines[0], lines[1] or len(all_lines)
    if not 1 <= first <= last <= len(all_lines):
        raise RenderRefusedError(
            f"{file.shown}: `lines` {list(lines)} is outside the file, which has {len(all_lines)} lines "
            "(first counts from 1; last 0 means the end)",
        )
    note = f"lines {first}–{last} of {len(all_lines)}" + (f", {what}" if what else "")
    return "".join(all_lines[first - 1:last]), note + f"; sha256 of the whole file {short(file.sha256)}"


def _diff_part(file: ReadFile, base: ReadFile) -> str:
    if _CONTROL.search(file.text) or _CONTROL.search(base.text):
        raise RenderRefusedError(
            f"{file.shown}: one of the two files holds control bytes, which a diff block cannot show and "
            "`patch` would not get back — give the file in mode `raw`",
        )
    lines = list(difflib.unified_diff(
        _lines_of(base.text), _lines_of(file.text), fromfile=base.shown, tofile=file.shown, n=3,
    ))
    diff_text = "".join(ln if ln.endswith("\n") else ln + "\n\\ No newline at end of file\n" for ln in lines)
    same = "" if lines else "; the files are the same, there is no difference"
    head = (f"File `{file.shown}` — as a diff against `{base.shown}` (unified diff; `patch` restores the file "
            f"from it{same}; sha256 of the file {short(file.sha256)}):\n\n")
    return head + _block("diff", diff_text)


def _lines_of(text: str) -> list[str]:
    """Lines with their endings, cut at "\\n" only; the last one may have none."""
    pieces = text.split("\n")
    lines = [piece + "\n" for piece in pieces[:-1]]
    return lines + [pieces[-1]] if pieces[-1] else lines


def _block(lang: str, text: str) -> str:
    """A fenced block whose fence is longer than any run of backticks inside it."""
    runs = [len(m.group(0)) for m in _BACKTICK_RUN.finditer(text)]
    fence = "`" * max(3, max(runs) + 1 if runs else 3)
    body = text if text.endswith("\n") or not text else text + "\n"
    return f"{fence}{lang}\n{body}{fence}\n"
