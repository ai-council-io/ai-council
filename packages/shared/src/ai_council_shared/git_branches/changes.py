"""What changed between two commits: paths, files with their operation, and hunks."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from ai_council_shared.git_branches.diff_text import ChangedFile, DiffHunk, parse_hunks
from ai_council_shared.git_branches.runner import run_git

logger = logging.getLogger(__name__)


async def changed_paths(
    repo_dir: Path, *, base: str, head: str,
) -> list[str]:
    """Files differing between two commits, as repository-relative paths.

    Two DIFFERENT questions are asked of this during an overlay recompute, and
    conflating them corrupts the overlay:

    * **what the branch differs by** — ``base`` = the base branch's tip. This is
      the overlay's whole content, and the set the prune keeps (B4.4.c).
    * **what changed since the last recompute** — ``base`` = the overlay's
      watermark. This is only the scope to re-analyse.

    Using the second as the prune's keep-set would delete everything the branch
    changed BEFORE this push — the overlay would shrink to the last commit and
    silently forget the rest of the branch's work.

    Renames are reported as both paths (``--name-status`` would hide the old one
    behind an R-status): the old path's nodes must leave the overlay and the new
    path's must enter it.

    Empty on any failure, and that is a deliberate dead end for the caller: an
    empty diff read as "nothing changed" is a no-op recompute, while an empty
    diff read as a prune keep-set would wipe the overlay. The prune's caller is
    told to pass the current difference, never a failure result.
    """
    if not base or not head:
        return []
    rc, out, _ = await run_git(
        repo_dir, "diff", "--name-only", "--no-renames", f"{base}..{head}",
    )
    if rc != 0:
        logger.warning(
            "could not diff %s..%s in %s", base, head, repo_dir,
        )
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]


@dataclass(frozen=True)
class ChangedFiles:
    """The files of a diff, or the reason git could not be asked.

    An EMPTY ``unreadable_reason`` means git answered — this module's own
    precedent (`BranchReport.unreadable_reason`), and it is load-bearing here for a sharper reason
    than there. An empty list alone cannot separate "the branch differs by
    nothing" from "the range could not be read", and for review those are
    opposite: the first is a legitimate run covering zero units, the second would
    report a failed diff as a clean review of an empty change.

    `changed_paths` returns a bare list because the overlay's caller is told to
    pass a computed difference and never a failure result. Review has no such
    caller yet, so the distinction is carried rather than assumed away.
    """

    files: tuple[ChangedFile, ...] = ()
    unreadable_reason: str = ""


#: git's status letters, as the review side names them. `R` and `C` carry two
#: paths in the record; everything else carries one.
_STATUS_OPERATIONS = {
    "A": "added", "M": "modified", "D": "deleted",
    "T": "modified", "R": "modified", "C": "added",
}


async def changed_files(
    repo_dir: Path, *, base: str, head: str,
) -> ChangedFiles:
    """Files that differ between two commits, WITH rename detection.

    Deliberately not `changed_paths`, and the two must not be merged. That one
    passes ``--no-renames`` because the overlay needs BOTH sides of a rename in a
    flat list — the old path's nodes have to leave and the new path's to enter.
    Review needs the opposite: one file that moved, so that a pure rename lands in
    "reused" rather than costing a re-review.

    ``-M`` is not redundant with git's default. A repository may carry
    ``diff.renames = false`` in its own config, and then rename detection is OFF
    for every diff in it — review would silently see a delete and an add, and the
    unit key it builds from them would re-review content nobody touched. The flag
    overrides the config; a test sets that config to prove it.

    ``-z`` rather than line splitting: a path may legally contain a space, a tab
    or a newline, and without ``-z`` git QUOTES such a path, so the separator
    between fields becomes a character the path itself can hold. The file is then
    read under a mangled name and every later lookup misses it in silence.

    ``--raw`` rather than ``--name-status``, and it is one command rather than
    two. The raw record carries the same status letter AND both sides' blob shas
    and modes, so the file's content identity comes out of the read that was
    already happening. Asking twice would be two answers to one question, taken a
    moment apart, from a tree another process may have moved underneath.

    ``--numstat`` rides on the SAME invocation rather than being a second call.
    It is what answers `has_material`: git counts the lines it moved, marks a
    binary change ``-``/``-``, and reports ``0``/``0`` for a change that moved
    none. Two commands would be two answers to one question, taken a moment
    apart from a tree another process may have moved underneath — and the two
    sections could then disagree about which files exist at all.

    ``--no-abbrev`` because git shortens a raw record's shas to whatever length
    the repository's object count currently makes unambiguous. An identity built
    on that width changes as the repository grows, and every stored result signed
    with the old one stops matching — a whole project re-reviewed because somebody
    pushed enough commits.

    Empty on any failure, matching `changed_paths`: an unreadable range must not
    become a confident empty diff at the caller, and the caller is told to pass a
    computed difference rather than a failure result.
    """
    if not base or not head:
        return ChangedFiles(unreadable_reason="the range names no base or no head")
    rc, out, err = await run_git(
        repo_dir, "diff", "--raw", "--no-abbrev", "-M", "-z", "--numstat",
        f"{base}..{head}",
    )
    if rc != 0:
        logger.warning("could not diff %s..%s in %s", base, head, repo_dir)
        return ChangedFiles(
            unreadable_reason=err.strip().splitlines()[0]
            if err.strip() else f"git could not diff {base}..{head}",
        )
    return _parse_diff(out)


#: git's "there is no file on this side" blob. Mapped to an empty string rather
#: than carried: it is a valid-looking 40-character constant that equals itself,
#: so signing a deletion with it would make every deletion one reviewed content.
_ABSENT_BLOB = "0" * 40


#: The same, for a mode.
_ABSENT_MODE = "000000"


def _parse_diff(out: str) -> ChangedFiles:
    """Read both sections of one ``--raw --numstat -z`` diff, or refuse.

    The sections arrive in that order and describe the same files, so the second
    is found POSITIONALLY — the raw read consumes its records whole, and whatever
    is left is numstat by construction. It is not found by the shape of a field,
    which would be wrong on this repository's own test corpus: a numstat record
    reads ``<added>\t<deleted>\t<path>``, and a PATH may legally contain a tab,
    so "the first field with a tab in it" takes an ordinary file for the section
    boundary and reads every file after it under the wrong answer.

    **Residue is the refusal, and it is exact rather than approximate.** Both
    parsers walk the SAME flat field stream and stop on a record they cannot
    express — correctly; they promise not to guess. What was wrong was the shape
    of that stop: the fields read so far came back under an empty
    ``unreadable_reason``, which is this contract's words for "git answered", and
    every file after the bad record was simply absent. An absence presented as a
    fact, and for review the expensive direction: a run over half a branch reports
    a clean review of the half nobody looked at.

    Because the walk is positional and chained, healthy output is consumed to the
    END — measured over nine record shapes on 2026-09-08, residue 0 on every one
    and 33 on a truncated control (`test_a_diff_the_reader_could_not_finish_is_not
    _a_clean_one.py`). So leftover fields mean a `break` fired, and nothing else
    does.

    The refusal carries no files, matching the ``rc != 0`` path above: a caller
    that reads the list first would otherwise see a short, confident diff.
    """
    fields = [field for field in out.split("\0") if field]
    files, index = _parse_raw(fields)
    material, index = _parse_numstat(fields, index)
    if index != len(fields):
        return ChangedFiles(unreadable_reason=(
            f"git's diff output stopped being readable at field {index} of "
            f"{len(fields)}: {fields[index][:80]!r}"
        ))
    return ChangedFiles(files=tuple(
        replace(f, has_material=material[f.path]) if f.path in material else f
        for f in files
    ))


def _parse_raw(fields: list[str]) -> tuple[list[ChangedFile], int]:
    """Read git's NUL-separated ``--raw`` records, and say where they end.

    A record is ``:<srcmode> <dstmode> <srcsha> <dstsha> <status>NUL<path>`` —
    except ``R``/``C``, whose status carries a similarity score and which are
    followed by TWO path fields, old then new. The fields are consumed
    positionally because that is how git emits them; counting NULs per record
    would be a second, weaker description of the same format.

    A record git cannot express this way stops the read rather than being
    guessed at. The only shape that reaches here is a two-tree diff, so the
    COMBINED format a merge commit produces (``::`` and one mode per parent)
    cannot occur — and if it ever did, its five-field split fails and the read
    stops, which is what an unreadable record deserves.

    The returned index is where reading stopped: normally the first numstat
    record, and on a record this cannot read, that record. `_parse_diff` reads
    that index as its refusal — a stop short of the stream's end is the only way
    fields can be left over — so an unreadable record costs the whole answer
    rather than silently shortening the file list.
    """
    files: list[ChangedFile] = []
    index = 0
    while index < len(fields):
        info = fields[index]
        if not info.startswith(":"):
            break
        parts = info[1:].split(" ")
        if len(parts) != 5:
            break
        _src_mode, dst_mode, _src_sha, dst_sha, status = parts
        letter = status[:1]
        operation = _STATUS_OPERATIONS.get(letter)
        if operation is None or index + 1 >= len(fields):
            break
        blob_sha = "" if dst_sha == _ABSENT_BLOB else dst_sha
        mode = "" if dst_mode == _ABSENT_MODE else dst_mode
        if letter in {"R", "C"}:
            # The bound is checked INSIDE the branch, never as part of choosing it.
            # Folded into the condition, a truncated rename fails the test and falls
            # through to the two-field append below — which reads `fields[index + 1]`,
            # the OLD path, and files the change under a name the head tree may not
            # contain, with the rename erased. That is a guess, and this function
            # promises not to guess. Measured on a real record, 2026-09-08:
            # `[':… R100', 'old.py']` parsed as ('modified', 'old.py', '').
            if index + 2 >= len(fields):
                break
            files.append(ChangedFile(
                operation=operation, path=fields[index + 2],
                previous_path=fields[index + 1],
                blob_sha=blob_sha, mode=mode))
            index += 3
            continue
        files.append(ChangedFile(
            operation=operation, path=fields[index + 1],
            blob_sha=blob_sha, mode=mode))
        index += 2
    return files, index


def _parse_numstat(fields: list[str], index: int) -> tuple[dict[str, bool], int]:
    """``{path: did git move any line}`` from the ``--numstat`` section, and where
    the read stopped.

    A record is ``<added>\t<deleted>\t<path>``, with the path EMPTY for a rename
    or a copy — those are followed by two path fields, old then new, exactly like
    the raw section. A binary change carries ``-`` on both counts, which is git
    saying it has no lines to offer rather than that it found none.

    Keyed by the path under review (the NEW one for a rename), which is the same
    key the raw section identifies a file by. Order is not relied on: git emits
    both sections in one order today, and a lookup that silently depended on it
    would answer about the wrong file if that ever stopped being true.

    The index is returned for the same reason `_parse_raw` returns one: this is
    the LAST reader of the stream, so `_parse_diff` can only tell a complete read
    from an abandoned one by whether it finished. Cutting this half alone is the
    easy one to wave through — the raw section is whole, so every file is known —
    and it must not be: `has_material` decides whether a unit is waived, and a
    file whose count was never read keeps the default `True` indistinguishably
    from a file git answered about.
    """
    material: dict[str, bool] = {}
    while index < len(fields):
        parts = fields[index].split("\t", 2)
        if len(parts) != 3:
            break
        added, deleted, path = parts
        moved = _moved_lines(added, deleted)
        if moved is None:
            break
        if not path:
            # A rename or a copy: the two path fields follow, old then new.
            if index + 2 >= len(fields):
                break
            material[fields[index + 2]] = moved
            index += 3
            continue
        material[path] = moved
        index += 1
    return material, index


def _moved_lines(added: str, deleted: str) -> bool | None:
    """Did this record move any line? ``None`` when it is not a count at all.

    ``-``/``-`` is git's answer for a binary file, and it is a real answer: there
    are no lines, so nothing can be shown. Anything else that is not a number is
    a record this reader does not understand, and it stops the read instead of
    being rounded to either verdict.
    """
    if added == "-" and deleted == "-":
        return False
    if not added.isdigit() or not deleted.isdigit():
        return None
    return int(added) + int(deleted) > 0


@dataclass(frozen=True)
class DiffHunks:
    """The hunks of a diff, or the reason git could not be asked.

    Same tri-state as `ChangedFiles`, for the same reason and with sharper teeth:
    an empty tuple alone cannot separate "these files differ by nothing readable"
    — a binary change, a pure rename — from "the range could not be read". For
    review the second must never look like the first, because a run with no hunks
    judges nothing and would report a clean review of an unread change.
    """

    hunks: tuple[DiffHunk, ...] = ()
    unreadable_reason: str = ""

    def by_path(self) -> dict[str, tuple[DiffHunk, ...]]:
        """Hunks grouped by file, in the order git emitted them."""
        grouped: dict[str, list[DiffHunk]] = {}
        for hunk in self.hunks:
            grouped.setdefault(hunk.file_path, []).append(hunk)
        return {path: tuple(items) for path, items in grouped.items()}


async def diff_hunks(
    repo_dir: Path, *, base: str, head: str, context_lines: int = 3,
    files: Sequence[ChangedFile] | None = None,
) -> DiffHunks:
    """The MATERIAL a review judges: every hunk between two commits.

    **What it does NOT return, and both are by construction.** A BINARY change
    produces no hunks at all — git prints `Binary files a/x and b/x differ` and
    nothing else — so a binary file that `changed_files` reports as modified is
    simply absent here, with an EMPTY reason, because git answered. Measured on a
    real repository, and it is the caller's to handle: `review_service.domain.run`
    waives a unit whose material is empty rather than sending an empty prompt and
    storing the answer as a review. And the output is unbounded — a large range
    comes back whole, in memory, with no cap and no streaming.

    Separate from `changed_files` deliberately, and the pair is not a candidate
    for merging. `changed_files` answers "which files, and which of them moved" —
    the denominator and the identity. This answers "what changed inside them" —
    the evidence. They are asked at different moments (identity before planning,
    material only for units the plan still owes) and a run that asked for both at
    once would fetch the bodies of every unit it was about to reuse.

    ``core.quotePath=false`` because a NON-ASCII path is otherwise emitted as a
    C-quoted, octal-escaped string, and the reader would file the hunk under a
    mangled name that every later lookup misses in silence. Measured rather than
    assumed, and the first version of this claim was too wide — a space does NOT
    trigger quoting, so a test using ``a file.py`` proved nothing:

        without the flag   +++ "b/caf\\303\\251.py"
        with the flag      +++ b/café.py
        either way         +++ b/a file.py\t      <- a space is never quoted

    That measurement also turned up the trailing TAB git pads the header with,
    which `_diff_side_path` strips — a parser taking the rest of the line verbatim
    would file every path with an invisible character on the end.

    The same hazard `changed_files` answers with ``-z``; this output cannot use
    ``-z`` at all, since the format is line-oriented by construction.

    Empty on failure would be a confident lie here, so failure is a REASON.

    ## ``files`` limits the read, and takes FILES rather than paths on purpose

    ``None`` reads the whole range; a sequence reads only those files. The branch
    road asks twice — every file first, to plan the run, then the material of the
    few groups whose replies produced findings — and the second ask is the reason
    the hunks of five hundred files never have to cross a hop.

    A pathspec is built from BOTH of a file's ends, which is why this takes
    `ChangedFile` and not `str`. ``-M`` detects a rename by comparing the two
    sides, so a read limited to the new path alone leaves the old one outside what
    git may look at: the rename cannot be matched and the file comes back as a
    fresh ADDITION, every line prefixed ``+``. That is not a cosmetic difference —
    a reviewer would be handed a whole file as new work and would raise findings
    against lines nobody touched, and each of them would ANCHOR, because the lines
    really are in the new file. Building the pathspec here rather than at the call
    site means no caller can forget the second end.

    An EMPTY sequence reads nothing and says so, rather than falling back to the
    whole range: git treats ``--`` with nothing after it as no limit at all, and
    the caller's list is derived — a run where no group found anything produces an
    empty one, so the collapse would fetch the entire diff at precisely the moment
    none of it is wanted.

    Each end is passed as ``:(literal)``. A pathspec is a GLOB by default, so a
    file whose name contains ``*``, ``?`` or ``[`` would otherwise select by
    pattern: the read would answer about files nobody asked for, or — when the
    pattern happens to match nothing — about none at all, with an empty reason.
    """
    if not base or not head:
        return DiffHunks(unreadable_reason="the range names no base or no head")
    if files is not None and not files:
        return DiffHunks()
    limit: list[str] = []
    if files is not None:
        ends = {end for f in files for end in (f.path, f.previous_path) if end}
        limit = ["--", *(f":(literal){end}" for end in sorted(ends))]
    rc, out, err = await run_git(
        repo_dir, "-c", "core.quotePath=false", "diff", "-M",
        f"-U{max(context_lines, 0)}", f"{base}..{head}", *limit,
    )
    if rc != 0:
        logger.warning("could not read hunks of %s..%s in %s", base, head, repo_dir)
        return DiffHunks(
            unreadable_reason=err.strip().splitlines()[0]
            if err.strip() else f"git could not diff {base}..{head}",
        )
    return DiffHunks(hunks=tuple(parse_hunks(out)))


@dataclass(frozen=True)
class ChangeBase:
    """Where the last change of some files made at or before a commit starts (`last_change_base`)."""

    #: The parent the change was made on — what a diff of that change runs from; "" — none known.
    base: str = ""
    #: The commit that made the change; "" — no commit found.
    change: str = ""
    unreadable_reason: str = ""


async def last_change_base(repo_dir: Path, *, before: str, paths: Sequence[str]) -> ChangeBase:
    """The first parent of the last commit at or before ``before`` that touched any of ``paths``.

    A diff from it to any later commit at which those files are as ``before`` left them shows that
    change and nothing made after it — what a knowledge-review probe asks an entry known to hold
    about (KC-2.30, R-KR-08): the change its writer's tree already held.

    **What it does not do.** Follow a rename: a path is read as itself (``:(literal)``), so a file
    renamed before ``before`` answers with the commit that renamed it, or none. See past a shallow
    clone's boundary: a boundary commit has no parent there, and the answer is a reason rather than
    the boundary posing as the start of history. A merge is taken by its first parent — its diff then
    holds every change the merged line brought to the files.
    """
    wanted = sorted({p for p in paths if p})
    if not before or not wanted:
        return ChangeBase(unreadable_reason="no commit or no file was named")
    rc, out, err = await run_git(
        repo_dir, "-c", "core.quotePath=false", "log", "-1", "--format=%H %P", before, "--",
        *(f":(literal){path}" for path in wanted),
    )
    if rc != 0:
        logger.warning("could not read the last change of %d file(s) before %s in %s", len(wanted), before, repo_dir)
        return ChangeBase(
            unreadable_reason=err.strip().splitlines()[0] if err.strip() else f"git could not read the log of {before}",
        )
    found = out.split()
    if not found:
        return ChangeBase(unreadable_reason=f"no commit at or before {before[:12]} changed these files")
    change, parents = found[0], found[1:]
    if not parents:
        return ChangeBase(change=change, unreadable_reason=(
            f"{change[:12]} has no parent in this clone — the first commit, or the clone's shallow boundary"
        ))
    return ChangeBase(base=parents[0], change=change)
