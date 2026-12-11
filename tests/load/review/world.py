"""The project a review load run is driven on: ten times big-crm's largest review (ADR-169).

Every volume is read off `tests.scale_profile` and multiplied by the headroom, so the run grows
with the profile rather than with anyone's idea of "big":

    files the branch changes    review_files x HEADROOM             2 700
    their diff                  review_diff_bytes x HEADROOM        10.1 MB, 23.5 % non-ASCII
    one file's diff, at most    largest_file_diff_bytes x HEADROOM  796 060 B
    the base after the cut      base_commits_after_cut x HEADROOM   930 commits over
                                base_files_after_cut x HEADROOM     2 940 files the branch never touched
    rules                       entity_rules x HEADROOM             1 190, less one per block (below)
                                project_rules x HEADROOM            230; 52 % of all rule text Cyrillic

Paths follow `world_path` and the entity rules `entity_rule_conditions` — the same scheme the
Neo4j volume test binds — so every entity rule reaches the files of one `mod<a>/pkg<b>/`.

**What it does NOT reproduce.** A real codebase: every file is one small Python module with
generated lines, so what the analysis and a reviewer would make of it says nothing about real code.
The one entity rule per block that big-crm carries with NO conditions cannot be written through the
product any more (ADR-140), so the rulebook holds ten rules fewer than ten times big-crm's. And the
repository is built with `git fast-import` in one go: its history has the right SHAPE (a fork, a
base that moved) and none of a real history's merges.
"""

from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tests.scale_profile import (
    ProjectScale,
    cyrillic_share,
    diff_lines,
    entity_rule_conditions,
    rule_text,
    world_path,
)

#: The line of work under review. Committed "now", inside the activity window, so the branch pass
#: after the analysis builds its overlay and a review can start on it.
BRANCH = "load/review-x10"

_IDENT = "AI Council review load <load@ai-council.local>"


@dataclass(frozen=True)
class RepositoryFacts:
    """What was built, as git will answer it — the numbers a run's report is read against."""

    fork_sha: str
    branch_sha: str
    base_sha: str
    reviewed_paths: tuple[str, ...]
    moved_paths: tuple[str, ...]
    base_commits_after_cut: int


#: Lines between the two functions a branch changes: more than git's two contexts of three, so
#: the change is two hunks a file — big-crm's run carried 507 over 270 files.
_BETWEEN = "".join(f"# the load world keeps these two functions apart ({n})\n" for n in range(8))


def _module(i: int) -> str:
    return f'"""Module {i} of the review load world."""\n'


def _before(i: int) -> str:
    return (
        f"{_module(i)}\n\n"
        "def step(позиция, position, cache):\n    return None\n\n\n" + _BETWEEN
        + "def settle(позиция, position, cache):\n    return None\n"
    )


def _after(i: int, lines: tuple[str, ...]) -> str:
    """File ``i`` with the branch's lines: two hunks, as big-crm's run carried about two a file."""
    body = [line[1:] for line in lines]  # `diff_lines` writes them as a diff shows them
    half = (len(body) + 1) // 2
    first, second = body[:half], body[half:]
    return (
        f"{_module(i)}\n\n"
        "def step(позиция, position, cache):\n" + "".join(f"{line}\n" for line in first)
        + "    return None\n\n\n" + _BETWEEN
        + "def settle(позиция, position, cache):\n" + "".join(f"{line}\n" for line in second)
        + "    return None\n"
    )


def _moved_path(j: int) -> str:
    return f"base/lib{j % 29}/Util{j}.py"


def _data(text: str) -> bytes:
    raw = text.encode("utf-8")
    return b"data %d\n" % len(raw) + raw + b"\n"


def make_repository(target: Path, *, scale: ProjectScale, headroom: int) -> RepositoryFacts:
    """Build the load world's repository at *target* and return what git says about it.

    One commit on ``main`` holding every file; the branch cut from it, changing the reviewed
    files; then the base moving on without it, over files the branch never touched — the
    shape that made a review from the base's tip carry another line's work (ADR-169).
    """
    files = scale.review_files * headroom
    total = scale.review_diff_bytes * headroom
    largest = scale.largest_file_diff_bytes * headroom
    share = scale.review_diff_nonascii_bytes / scale.review_diff_bytes
    each = (total - largest) // max(files - 1, 1)
    moved = scale.base_files_after_cut * headroom
    commits = scale.base_commits_after_cut * headroom
    reviewed = tuple(world_path(i, "py") for i in range(files))
    moved_paths = tuple(_moved_path(j) for j in range(moved))

    target.mkdir(parents=True)
    subprocess.run(["git", "-c", "init.defaultBranch=main", "init", "-q", str(target)], check=True)
    now = int(time.time())
    stream = bytearray()

    def commit(ref: str, mark: int, when: int, message: str, parent: int | None,
               changes: list[tuple[str, str]]) -> None:
        stream.extend(f"commit {ref}\nmark :{mark}\ncommitter {_IDENT} {when} +0000\n".encode())
        stream.extend(_data(message))
        if parent is not None:
            stream.extend(f"from :{parent}\n".encode())
        for path, text in changes:
            stream.extend(f"M 100644 inline {path}\n".encode())
            stream.extend(_data(text))

    commit("refs/heads/main", 1, now - 3_600, "the load world before the cut", None, [
        *((path, _before(i)) for i, path in enumerate(reviewed)),
        *((path, f'"""Base module {j}."""\n\nVERSION = 0\n') for j, path in enumerate(moved_paths)),
    ])
    commit(f"refs/heads/{BRANCH}", 2, now - 1_800, "the change under review", 1, [
        (path, _after(i, diff_lines(largest if i == 0 else each, nonascii=share, seed=i)))
        for i, path in enumerate(reviewed)
    ])
    for k in range(commits):
        touched = [j for j in range(moved) if j % commits == k]
        commit("refs/heads/main", 3 + k, now - 1_700 + k, f"the base moves on ({k + 1})",
               2 + k if k else 1, [
                   (_moved_path(j), f'"""Base module {j}."""\n\nVERSION = {k + 1}\n')
                   for j in touched
               ])
    subprocess.run(["git", "-C", str(target), "fast-import", "--quiet"], input=bytes(stream),
                   check=True)
    subprocess.run(["git", "-C", str(target), "checkout", "-q", "-f", "main"], check=True)

    def rev(ref: str) -> str:
        return subprocess.run(["git", "-C", str(target), "rev-parse", ref], check=True,
                              capture_output=True, text=True).stdout.strip()

    return RepositoryFacts(
        fork_sha=rev(f"main~{commits}") if commits else rev("main"),
        branch_sha=rev(BRANCH),
        base_sha=rev("main"),
        reviewed_paths=reviewed,
        moved_paths=moved_paths,
        base_commits_after_cut=commits,
    )


def rulebook(scale: ProjectScale, *, headroom: int) -> list[dict[str, Any]]:
    """The rules, as bodies of ``POST /api/v1/projects/{id}/conventions``.

    ``audience=both`` so a reviewer is handed every one of them — the load the review road
    carries — and each name is unique, because the product refuses a second rule under a name.
    """
    chars = scale.rule_chars // (scale.entity_rules + scale.project_rules)
    share = cyrillic_share(scale)
    bodies: list[dict[str, Any]] = []
    for i in range(scale.entity_rules * headroom):
        conditions = entity_rule_conditions(i, scale)
        if conditions is None:
            continue
        bodies.append({
            "name": f"load-entity-{i:05d}", "description": rule_text(i, chars=chars, cyrillic=share),
            "severity": "should", "category": "architecture", "scope": "entity",
            "audience": "both", "binding_conditions": conditions,
        })
    for j in range(scale.project_rules * headroom):
        bodies.append({
            "name": f"load-project-{j:05d}",
            "description": rule_text(100_000 + j, chars=chars, cyrillic=share),
            "severity": "should", "category": "architecture", "scope": "project",
            "audience": "both",
        })
    return bodies
