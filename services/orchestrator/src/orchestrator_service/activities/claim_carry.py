"""The halves of the sweep that read the clone: are a verdict's quotes still in the code (KR-12), and
which files changed between the commit a verdict was checked on and the one its line stands on (KR-14)?

## What it does not do

- It judges no verdict and writes nothing: graph-service decides which shift is a candidate and
  writes the carry (`CarryClaimReviews`); this module only says, per candidate, whether every quote of
  its ``code`` and ``diff`` grounds is at the commit the carry would stand on, and if not, which one.
- It forgives what `ground_found` forgives — a source's format, never its words (R-KR-16). A quote
  re-wrapped across a moved line break is found; one the code no longer holds word for word is not. A
  ``diff`` quote is looked for in the FILE, so a quote of a line the diff removed is never found, and
  such a verdict is asked again rather than carried — the cautious side.
- It reads no working tree: a file is read at the candidate's commit, from the clone's object store.
  A commit the clone does not hold reads nothing, and the candidate is refused, never guessed.
- It reads no file over `CARRY_FILE_MAX_BYTES`: a quote there is not looked for, and the candidate
  is refused with the reason.

## What it does

`changed_paths` answers the completion of a check the line outran (KR-14) with ONE ``git diff
--name-only --no-renames`` per pair of commits: a rename is both of its paths, since a symbol in a moved
file is not the code it was. A commit the clone does not hold is unreadable, with git's words — never
«nothing changed», which would measure every symbol on code nobody compared.

`files_at` reads every ``(commit, path)`` the candidates of one repository need with ONE
``git cat-file --batch`` — a pass carries up to 2 500 candidates, and a process per file would be
thousands of processes an hour. `quotes_found` then looks for each quote where the ground says: a
``code`` ground in the file its ref names; a ``diff`` ground in the file its ref names, or, with no
file named, in any of the files the verdict's checked symbols live in (`CarryCandidate.files`).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from ai_council_shared.git_branches.clones import repo_tree
from ai_council_shared.git_branches.runner import spawn_git
from ai_council_shared.knowledge_review import code_ref_path, diff_content, ground_found
from ai_council_shared.subprocess_reap import reaped
from ai_council_shared.work_allowance import bounded_timeout

from orchestrator_service.config import settings
from orchestrator_service.coordinates import repo_relative

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from ai_council_proto.ai_council.graph.v1 import CarryCandidate, CarryGround

logger = logging.getLogger(__name__)

#: The largest file a quote is looked for in. A carried verdict quotes source files; one over two
#: megabytes is generated or vendored, and reading it on every pass would cost more than asking.
CARRY_FILE_MAX_BYTES = 2_000_000
#: What one repository's ``git cat-file --batch`` may take — inside what is left of the sweep's own
#: allowance (`bounded_timeout`, case 5 of the budget convention).
CARRY_GIT_SECONDS = 120
#: How many characters of a quote a refusal names.
QUOTE_SHOWN = 60
#: What one ``git diff --name-only`` between two commits may take — inside what is left of the sweep's
#: own allowance (`bounded_timeout`), as `CARRY_GIT_SECONDS` is for the carry.
CHECK_GIT_SECONDS = 120


@dataclass(frozen=True)
class Blobs:
    """Files read at their commits: their text, and why each one asked for was not read."""

    texts: Mapping[tuple[str, str], str] = field(default_factory=dict)
    missing: Mapping[tuple[str, str], str] = field(default_factory=dict)


def repo_dir_for(project_id: str, repo_id: str, repo_names: Mapping[str, str]) -> tuple[Path | None, str]:
    """Where the clone of one of the project's repositories is, or why it cannot be read."""
    name = repo_names.get(repo_id)
    if name is None:
        return None, f"the project has no repository {repo_id}"
    tree, reason = repo_tree(Path(settings.clones_dir), project_id, name)
    return (None, reason) if reason else (tree, "")


async def changed_paths(repo_dir: Path, from_sha: str, to_sha: str) -> tuple[tuple[str, ...], str]:
    """The paths that changed between ``from_sha`` and ``to_sha`` in ``repo_dir``, as the checkout holds
    them, sorted — or nothing and why git could not say."""
    if from_sha == to_sha:
        return (), ""
    proc = await spawn_git(
        "-C", str(repo_dir), "diff", "--name-only", "--no-renames", "-z", from_sha, to_sha,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    async with reaped(proc):
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=bounded_timeout(CHECK_GIT_SECONDS))
        except TimeoutError:
            return (), f"git diff {from_sha[:12]}..{to_sha[:12]} did not finish in {CHECK_GIT_SECONDS} s"
    if proc.returncode:
        said = err.decode("utf-8", "replace").strip() or f"exit {proc.returncode}"
        return (), f"git diff {from_sha[:12]}..{to_sha[:12]} failed: {said}"
    return tuple(sorted(p for p in out.decode("utf-8", "replace").split("\0") if p)), ""


async def files_at(repo_dir: Path, wanted: Collection[tuple[str, str]]) -> Blobs:
    """Every ``(commit, path)`` of ``wanted`` read from ``repo_dir``'s object store in one command.

    The batch is one line per object asked, and a ground's ref comes from the model's answer: a line
    break in it would ask git for two objects in one line's place and shift every later answer onto
    the wrong file. Such a path is not asked; it is missing, with why."""
    unaskable = {key for key in set(wanted) if any(c in "\r\n" for c in key[0] + key[1])}
    asked = sorted(set(wanted) - unaskable)
    refused = dict.fromkeys(unaskable, "a path with a line break cannot be asked of git cat-file")
    if not asked:
        return Blobs(missing=refused)
    blobs = await _batch(repo_dir, asked)
    return Blobs(texts=blobs.texts, missing={**blobs.missing, **refused})


async def _batch(repo_dir: Path, asked: list[tuple[str, str]]) -> Blobs:
    proc = await spawn_git(
        "-C", str(repo_dir), "cat-file", "--batch",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    batch = "".join(f"{sha}:{path}\n" for sha, path in asked).encode("utf-8")
    async with reaped(proc):
        try:
            out, err = await asyncio.wait_for(proc.communicate(input=batch), timeout=bounded_timeout(CARRY_GIT_SECONDS))
        except TimeoutError:
            return Blobs(missing=dict.fromkeys(asked, f"git cat-file did not finish in {CARRY_GIT_SECONDS} s"))
    if proc.returncode:
        why = f"git cat-file failed: {err.decode('utf-8', 'replace').strip() or proc.returncode}"
        return Blobs(missing=dict.fromkeys(asked, why))
    return _read_batch(out, asked)


def _read_batch(out: bytes, asked: list[tuple[str, str]]) -> Blobs:
    """``git cat-file --batch``'s answer, one object per line asked, in order: ``<oid> <type> <size>``
    and the content, or ``<name> missing``."""
    texts: dict[tuple[str, str], str] = {}
    missing: dict[tuple[str, str], str] = {}
    at = 0
    for key in asked:
        end = out.index(b"\n", at)
        header = out[at:end].decode("utf-8", "replace").split()
        at = end + 1
        if len(header) != 3 or not header[2].isdigit():  # noqa: PLR2004 — oid, type, size
            missing[key] = f"not at {key[0][:12]}"
            continue
        size = int(header[2])
        body, at = out[at:at + size], at + size + 1
        if header[1] != "blob":
            missing[key] = f"a {header[1]}, not a file, at {key[0][:12]}"
        elif size > CARRY_FILE_MAX_BYTES:
            missing[key] = f"larger than {CARRY_FILE_MAX_BYTES} bytes"
        else:
            texts[key] = body.decode("utf-8", "replace")
    return Blobs(texts=texts, missing=missing)


def wanted_files(candidate: CarryCandidate, repo_name: str) -> set[str]:
    """The files a candidate's quotes are looked for in, as its repository's checkout holds them."""
    files = {repo_relative(path, repo_name) for path in candidate.files}
    named = {_ground_file(g.ref, repo_name) for g in candidate.grounds if g.ref.strip()}
    unnamed = any(g.source == "diff" and not g.ref.strip() for g in candidate.grounds)
    return named | (files if unnamed else set())


def _ground_file(ref: str, repo_name: str) -> str:
    return repo_relative(code_ref_path(ref), repo_name)


def _in_file(ground: CarryGround, text: str) -> bool:
    """A quote of the code is looked for in a FILE: a ``diff`` quote without the marker its lines open
    with (`diff_content`) — the file holds the line, not the diff's ``+``; a removed line is not there."""
    if ground.source == "diff":
        return ground_found("code", diff_content(ground.quote), text)
    return ground_found(ground.source, ground.quote, text)


def quotes_found(candidate: CarryCandidate, blobs: Blobs, repo_name: str) -> tuple[bool, str]:
    """Whether every quote of the candidate is at its commit — and, if not, the first that is not:
    its source, its file and the start of its words."""
    if not candidate.grounds:
        return False, "the verdict has no quote of the code to read again"
    for ground in candidate.grounds:
        where = [_ground_file(ground.ref, repo_name)] if ground.ref.strip() else sorted(
            repo_relative(path, repo_name) for path in candidate.files
        )
        shown = ground.quote.strip()[:QUOTE_SHOWN]
        if not where:
            return False, f"{ground.source}: `{shown}` names no file, and the verdict read no symbol's file"
        texts = [blobs.texts.get((candidate.sha, path)) for path in where]
        if any(text is not None and _in_file(ground, text) for text in texts):
            continue
        unread = [blobs.missing.get((candidate.sha, path), "") for path in where]
        reason = next((u for u in unread if u), "is not there")
        return False, f"{ground.source} '{', '.join(where)}': `{shown}` {reason}"
    return True, ""
