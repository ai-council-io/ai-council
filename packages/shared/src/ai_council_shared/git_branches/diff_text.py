"""Reading the text of a diff: hunks, files and quoted paths. No git runs here.

It reads both the output of Council's own git and a patch produced elsewhere
(``review_supplied_diff``), where none of Council's git flags were applied.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass


@dataclass(frozen=True)
class ChangedFile:
    """One FILE of a diff, with the other side of a rename when there is one.

    ``previous_path`` is empty for everything except a rename or a copy. It is
    kept beside the path rather than folded into it because a review unit IS a
    file: a renamed file is one file that moved, and splitting it into two would
    make a pure rename cost a re-review of content nobody touched.

    ``blob_sha`` and ``mode`` are the file's identity on the side under review —
    git's own answer, never a digest computed here. Two files with identical
    bytes carry one sha because git is content-addressed, which is exactly the
    property a repeated review needs: the same content is the same unit and its
    stored result can be reused instead of paying for a second model pass.

    The MODE travels with the sha because `chmod +x` moves no bytes. A change
    that flips a file to executable has an identical blob on both sides, and an
    identity built on the sha alone would file it as "already reviewed" — the one
    kind of change where that silence is most expensive.

    Both are EMPTY when the side under review has no file: a deletion. Never
    git's all-zero sha, which is a valid-looking constant that equals itself
    forever, so every deletion in a project would sign as one reviewed content.

    ``has_material`` answers the one question the file list cannot otherwise
    carry: is there anything here a reviewer could READ? Two shapes come back
    from `diff_hunks` as an absence with no reason, and neither is derivable from
    the shas — a binary file's differ exactly like a text file's:

    * a BINARY change, where git prints ``Binary files a/x and b/x differ``
      rather than lines;
    * a change that moved no lines at all — a pure rename, a ``chmod +x``.

    It is TRUE by default, and that direction is deliberate. A caller that
    supplies its own hunks decides the question from those hunks and never asks
    this field; a measurement that could not be read must show the file rather
    than silently drop it from the run, because a waiver is invisible in the
    result and an empty model pass is merely wasteful.

    A DELETION has material: the removed lines are what a reviewer reads, and
    `review_service.domain.anchoring` has a whole verdict (``ONLY_REMOVED``) for
    a finding that quotes one.
    """

    operation: str
    path: str
    previous_path: str = ""
    blob_sha: str = ""
    mode: str = ""
    has_material: bool = True


@dataclass(frozen=True)
class DiffHunk:
    """One hunk of one file's diff, as a reviewer is shown it.

    ``lines`` are RAW diff lines with their leading ``+``, ``-`` or space, and
    ``new_start`` is the line number the first NEW-side line has in the new file —
    a removed line consumes none. Both halves are needed downstream and neither is
    derivable from the other: `review_service.domain.anchoring` matches a model's
    quote against the NEW side to place a finding, and against the REMOVED side to
    tell "the finding is probably right, there is just no line to attach it to"
    from "the finding is probably wrong".

    Carried rather than reconstructed from `path` + a re-read of the file: the
    file on disk is the head commit, and a hunk is a statement about a RANGE.
    """

    file_path: str
    new_start: int
    lines: tuple[str, ...] = ()


#: ``@@ -<old>[,<n>] +<new>[,<n>] @@``. The NEW start is what a reader downstream
#: asks for; the two COUNTS are what tells `parse_hunks` where the hunk ends, and
#: they are the whole reason a deleted ``-- comment`` cannot be read as a ``--- ``
#: header. An omitted count means one line, which is git's own shorthand.
_HUNK_HEADER = re.compile(
    r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def walk_diff(text: str) -> Iterator[tuple[str, str]]:
    """Split a unified diff into markup and hunk content, once, for every reader.

    Yields ``(kind, line)`` where *kind* is:

    ``"file"``   a line outside every hunk — a file header, an extended header,
                 anything git prints between files. Only here may a ``--- ``
                 or ``+++ `` prefix be read as markup.
    ``"hunk"``   the ``@@`` header itself.
    ``"line"``   a content line inside a hunk, prefix included.
    ``"note"``   ``\\ No newline at end of file`` — inside a hunk and on neither
                 side of the change, so it is neither markup nor content.

    **Why this exists at all.** A diff QUOTES content behind a prefix, so content
    can wear markup's shape: a deleted SQL comment ``-- create the index`` arrives
    as ``--- create the index``. Both readers used to ask "does this line look
    like a header?" before "can a header appear here?", and both got the order
    wrong in their own way — `parse_hunks` closed the hunk on it and dropped the
    rest, `parse_patch_files` recorded the comment's text as the file's previous
    path. One walker means one answer.

    The boundary comes from where the format DECLARES it: ``@@ -a,b +c,d @@`` says
    how many old-side and new-side lines the hunk holds. Inside those counts
    nothing is markup; outside them nothing is content. An omitted count means one
    line, which is git's own shorthand.

    The one shape the counts cannot survive is a patch whose empty context lines
    lost their leading space in transit — the counters then never run out. An
    unprefixed ``@@`` or ``diff --git`` cannot be content in a well-formed patch
    (git prefixes every content line), so either one re-synchronises the walker
    rather than being swallowed.
    """
    old_left = 0
    new_left = 0
    for line in text.split("\n"):
        header = _HUNK_HEADER.match(line)
        inside = old_left > 0 or new_left > 0
        if inside and header is None and not line.startswith("diff --git "):
            if line.startswith("\\"):
                yield ("note", line)
                continue
            if line.startswith("-"):
                old_left -= 1
            elif line.startswith("+"):
                new_left -= 1
            else:
                # A context line: " " as git writes it, or "" from a patch whose
                # trailing whitespace was stripped on the way here.
                old_left -= 1
                new_left -= 1
            yield ("line", line)
            continue
        if header is not None:
            old_left = int(header.group(1) or 1)
            new_left = int(header.group(3) or 1)
            yield ("hunk", line)
            continue
        old_left = new_left = 0
        yield ("file", line)


def parse_hunks(out: str) -> list[DiffHunk]:
    """Read a unified diff into hunks, keyed by the NEW path.

    The path is taken from the ``+++ b/<path>`` line rather than from
    ``diff --git a/X b/Y``: that header is ambiguous by construction — a path may
    contain ``" b/"`` — while ``+++`` carries exactly one path per file. For a
    DELETION ``+++`` is ``/dev/null``, so the ``---`` side supplies the name; the
    hunks are kept, because a finding quoting a deleted line is the case
    `Unplaceable.ONLY_REMOVED` exists to report rather than to discard.

    Where a hunk ENDS is `walk_diff`'s answer, not this function's. Measured
    2026-09-08 with a control that differed only in one deleted line's text:
    reading the line's shape first gave 1 hunk with ZERO content lines for
    ``-- create the index`` where ``## create the index`` gave all seven, and the
    vanished pair was the edit the hunk existed to show.
    """
    hunks: list[DiffHunk] = []
    path = ""
    old_path = ""
    current: list[str] | None = None
    start = 0

    def flush() -> None:
        nonlocal current
        if current is not None and path:
            hunks.append(DiffHunk(
                file_path=path, new_start=start, lines=tuple(current)))
        current = None

    for kind, line in walk_diff(out):
        if kind == "note":
            continue
        if kind == "line":
            if current is not None:
                current.append(line)
            continue
        if kind == "hunk":
            flush()
            header = _HUNK_HEADER.match(line)
            start = int(header.group(2)) if header is not None else 0
            current = []
            continue
        if line.startswith("diff --git "):
            flush()
            path = old_path = ""
        elif line.startswith("--- "):
            flush()
            old_path = _diff_side_path(line[4:])
        elif line.startswith("+++ "):
            flush()
            # A deletion has no new side; its hunks still belong to the file that
            # was deleted, and dropping them would hide every finding about it.
            path = _diff_side_path(line[4:]) or old_path
    flush()
    return hunks


def parse_patch_files(patch: str) -> list[ChangedFile]:
    """Read a unified diff into one :class:`ChangedFile` per file.

    The sibling of `parse_hunks`, which reads the same text for its LINES. This
    one answers the question the supplied roads (`ReviewSuppliedDiff`, `RunReview`)
    could not ask anywhere else: they hold a patch and no repository, so git
    cannot be asked and `changed_files` is unavailable. Before this existed both
    of them sent every file as ``{"operation": "modified"}`` hardcoded, and
    `review_service.domain.run._absent_from_the_base` — which reads that operation
    — could not return True on any input they produced.

    ## What it cannot do

    A file whose section carries no content at all (an empty new file, a binary
    change, a bare ``chmod``, a 100%-similarity rename) has no ``---``/``+++``
    pair, and for the first three the ONLY path in the section is the one in
    ``diff --git a/X b/Y`` — a header that is ambiguous by construction, because a
    path may contain ``" b/"``. Such a path is read from the b-side anyway,
    because the alternative is to drop the file, and a file silently missing from
    a review is worse than a file named wrongly and refused downstream. A rename
    escapes this: ``rename from`` / ``rename to`` carry one path each.

    It also says nothing about CONTENT. `has_material` is left at its default,
    because on these roads the caller's own hunks answer that question and
    `review_service.domain.unit_identity.supplied_files` is the single place that
    derivation lives.

    ## Three operations, not four

    A rename is ``modified`` with a ``previous_path``, matching what
    `changed_files` does with git's ``R`` status, so the two producers of
    `ChangedFile` cannot disagree about what a moved file is. `run.py` leans on
    that: it reads the empty/non-empty ``previous_path``, never a fourth operation
    name that only one of the two producers would ever emit.
    """
    files: list[ChangedFile] = []
    section: _PatchSection | None = None

    def flush() -> None:
        nonlocal section
        if section is not None:
            resolved = section.resolve()
            if resolved is not None:
                files.append(resolved)
        section = None

    for kind, line in walk_diff(patch):
        if kind != "file":
            continue
        if line.startswith("diff --git "):
            flush()
            # The b-side, kept ONLY as the last resort for a section that turns
            # out to carry no other path — an empty new file, a binary, a chmod.
            section = _PatchSection(header_path=_header_b_side(line[11:]))
            continue
        if line.startswith("--- "):
            # A patch that never says `diff --git` — `diff -u`, a mail attachment,
            # anything not made by git — opens its files here and nowhere else.
            # `saw_sides` marks a section that already has its pair, so the next
            # `---` starts the next file rather than overwriting this one.
            if section is None or section.saw_sides:
                flush()
                section = _PatchSection(header_path="")
            section.old_side = _diff_side_path(line[4:])
            section.saw_sides = True
            continue
        if section is None:
            continue
        if line.startswith("+++ "):
            section.new_side = _diff_side_path(line[4:])
            section.saw_sides = True
        elif line.startswith("rename from ") or line.startswith("copy from "):
            # No `a/` here — git writes these two bare — but the C-quoting is the
            # same, and a 100%-similarity rename has no other source of a name.
            section.moved_from = unquote_patch_path(line.partition(" from ")[2].strip())
        elif line.startswith("rename to ") or line.startswith("copy to "):
            section.moved_to = unquote_patch_path(line.partition(" to ")[2].strip())
        elif line.startswith("new file mode "):
            section.is_new = True
        elif line.startswith("deleted file mode "):
            section.is_gone = True
    flush()
    return files


@dataclass
class _PatchSection:
    """One ``diff --git`` section's headers, before they are read as a file.

    Mutable and private: it exists so the reader accumulates in ONE place and
    decides in one place, rather than deciding per line — a per-line decision is
    how state survives a file boundary, which is the exact defect
    `parse_hunks` was fixed for.
    """

    header_path: str
    old_side: str = ""
    new_side: str = ""
    moved_from: str = ""
    moved_to: str = ""
    is_new: bool = False
    is_gone: bool = False
    #: Whether a ``---``/``+++`` pair was seen at all. Distinct from both sides
    #: being empty, which is what a `/dev/null`-to-`/dev/null` section would give
    #: and which no git output produces.
    saw_sides: bool = False

    def resolve(self) -> ChangedFile | None:
        """The file this section describes, or None when it names none."""
        path = self.new_side or self.moved_to or self.old_side or self.header_path
        if not path:
            return None
        # The mode markers win over the sides. They are git's own statement, while
        # `--- /dev/null` is an inference — and for a section with no sides at all
        # the markers are the only thing there is.
        if self.is_gone or (self.saw_sides and not self.new_side):
            # A deletion is filed under the name of the file that was deleted:
            # `+++ /dev/null` names nothing, and taking it verbatim would give
            # every deletion in a project one shared empty path.
            return ChangedFile(operation="deleted", path=self.old_side or path)
        if self.is_new or (self.saw_sides and not self.old_side):
            return ChangedFile(operation="added", path=path)
        previous = self.moved_from or self.old_side
        return ChangedFile(
            operation="modified", path=path,
            previous_path=previous if previous and previous != path else "",
        )


#: The one-letter escapes ``quote_c_style`` emits, mapped to the byte each stands
#: for. Everything else it escapes goes out as three octal digits.
_C_ESCAPES = {
    "a": 7, "b": 8, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11,
    "\\": 92, '"': 34,
}


def unquote_patch_path(raw: str) -> str:
    """A path as a patch line carries it — C-quoted or not — as the name on disk.

    **What it does NOT do: decide whether an unquoted path was meant to be one.**
    A patch from POSIX ``diff`` never quotes, so a file whose name genuinely
    starts and ends with ``"`` is unquoted here wrongly. git has the same
    ambiguity and settles it the same way — a name containing a quote is ALWAYS
    quoted — so the reading below is git's own, and it is wrong only for a
    non-git patch naming a file nobody has.

    Why it is needed at all: ``core.quotePath`` defaults to ``true``, so git
    writes a non-ASCII name as octal escapes of its UTF-8 bytes —
    ``"b/\\321\\204\\320\\260.py"``. `diff_hunks` turns that off at the
    GENERATOR, which is a mitigation the supplied-diff road cannot use: the patch
    it reads was made by someone else's git, and there is nobody to pass a flag
    to. Measured 2026-09-08 with the two settings side by side on a file named in
    Cyrillic — the sender's default produced the name as quoted octal escapes
    where ``core.quotePath=false`` produced the name itself, and only the second
    exists on disk.

    A space is NOT quoted, so this is about non-ASCII (and control) bytes alone.

    Decoded with ``surrogateescape`` rather than ``replace``: a path is bytes, a
    Linux filename need not be valid UTF-8, and the surrogate form is what
    ``os.fsdecode`` produces — so the result compares equal to the same file
    reached through `Path`. ``replace`` would hand back a name that resolves to
    nothing while looking readable.
    """
    if len(raw) < 2 or not raw.startswith('"') or not raw.endswith('"'):
        return raw
    body = raw[1:-1]
    out = bytearray()
    i = 0
    while i < len(body):
        char = body[i]
        if char != "\\":
            out.extend(char.encode("utf-8", "surrogateescape"))
            i += 1
            continue
        i += 1
        if i >= len(body):
            # A trailing backslash cannot be an escape; keep it rather than guess.
            out.append(92)
            break
        nxt = body[i]
        if nxt.isdigit() and nxt < "8":
            out.append(int(body[i:i + 3], 8))
            i += 3
        else:
            out.append(_C_ESCAPES.get(nxt, ord(nxt)))
            i += 1
    return out.decode("utf-8", "surrogateescape")


def _diff_side_path(side: str) -> str:
    """``a/x`` or ``b/x`` -> ``x``; ``/dev/null`` -> empty.

    POSIX ``diff`` writes the file's mtime after a TAB — ``old/x.py\t2026-09-08
    19:10:19.172297188 +0300`` — and that field is not part of the path.

    **The mtime is cut BEFORE the quoting comes off, and the order is the whole
    point.** Inside a C-quoted run git escapes a real TAB as the two characters
    ``\t``, so no raw TAB can appear there; outside one there is no escape
    mechanism at all, so a raw TAB can only be the POSIX separator. Cutting
    first therefore reads both forms correctly. Unquoting first turns ``\t``
    into a real TAB and the cut then eats the name at it — measured 2026-09-08,
    a file named ``tab<TAB>here.py`` arrived as ``tab``, which is not an obvious
    failure but a plausible path that matches nothing for ever. The five other
    names git must quote (a quote, a backslash, a newline, non-ASCII, and a
    space that it does not quote) round-tripped in both orders, so only this one
    case separates them. Found by `ai-council-4f`, reproduced here with the
    POSIX control that keeps the cut honest.

    The quoting comes off BEFORE the prefix, because git puts the ``a/``/``b/``
    INSIDE the quotes — ``--- "a/\\321\\204.py"`` — so a reader that strips
    first sees a line beginning with ``"``, matches neither prefix, and files the
    file under a name carrying the prefix, the quotes and the escapes at once.

    **What it does NOT do: guess a strip level.** Only git's own ``a/``/``b/``
    come off. A patch from ``diff -r dirA dirB`` carries the sender's directory
    names, and no reader can tell those from a repository-relative ``src/x.py``
    that must be kept — so the path is taken as written and the caller owns the
    ``-p<n>`` decision.
    """
    side = unquote_patch_path(side.strip().split("\t", 1)[0].strip())
    if side == "/dev/null":
        return ""
    return side[2:] if side[:2] in {"a/", "b/"} else side


def _header_b_side(rest: str) -> str:
    """The b-side of ``diff --git <a-side> <b-side>``, quoted or not.

    Ambiguous by construction when neither side is quoted: a path may contain
    ``" b/"``. Split on the FIRST occurrence — git writes ``a/<path> b/<path>``,
    so an earlier one belongs to the a-side's own name and a later one to the
    b-side's, and the first split keeps a b-side containing ``" b/"`` intact.

    When either path needs quoting git quotes BOTH sides, and then there is no
    ambiguity left to manage: the b-side is the second quoted run. Without this
    branch the partition finds no ``" b/"`` at all and the header names nothing —
    which for an empty new file, a binary or a ``chmod`` is the ONLY name there
    is, so the file disappears from the patch entirely rather than arriving
    misnamed.
    """
    if rest.startswith('"'):
        closing = _closing_quote(rest)
        if closing > 0:
            return _diff_side_path(rest[closing + 1:].strip())
    return rest.partition(" b/")[2].strip()


def _closing_quote(text: str) -> int:
    """Index of the quote that ends the C-quoted run starting at 0, or -1."""
    i = 1
    while i < len(text):
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == '"':
            return i
        i += 1
    return -1
