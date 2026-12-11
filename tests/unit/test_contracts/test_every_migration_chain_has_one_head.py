"""A migration chain that forks does not fail here — it fails at somebody's deploy.

Alembic's `upgrade head` refuses when a chain has two heads, and two heads are
produced by the most ordinary thing that happens in this repository: two sessions
adding the next revision at the same time, each pointing at the head they saw.
Neither diff looks wrong, both files are valid, every other test stays green, and
the first person to find out is whoever runs the deployment.

**Why the chains are DISCOVERED rather than listed.** A list of four directories
is exactly the registry this project forbids: the author who adds a fifth service
is the author who does not open this file. The walk starts at the repository root
and takes every `migrations/versions` directory it finds.

**Why an unparsed file is a FAILURE and never a skip.** This gate was written
after its own author's throwaway probe answered "two heads" with total confidence
— because its regex only matched `revision = "060"` and silently skipped the 42
files written as `revision: str = "060"`. A parser that skips what it does not
understand reports a chain assembled from the fraction it could read, and that
answer is indistinguishable from a real one. So every discovered file must yield
a revision, by name, or this gate goes red.

What it does NOT do: it says nothing about whether a migration is CORRECT, nor
whether the database has actually been upgraded to the head. The second gap is
real and was met live on 2026-09-11 — `060` sat on disk, inside the container,
unapplied for hours because state-service had not been restarted — but answering
it needs a running database and belongs in the e2e smoke, not here.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]

#: Both spellings alembic's templates have produced here: the bare assignment and
#: the annotated one. Anchored at the start of a line so a mention inside a
#: docstring or a comment cannot be mistaken for the declaration.
_REVISION = re.compile(r'^revision(?:\s*:\s*[^=]+)?\s*=\s*["\']([^"\']+)["\']', re.M)
_DOWN = re.compile(
    r'^down_revision(?:\s*:\s*[^=]+)?\s*=\s*(?:["\']([^"\']+)["\']|None)', re.M,
)


def _chains() -> list[Path]:
    """Every `migrations/versions` directory in the repository, found by walking."""
    return sorted(
        p for p in _ROOT.glob("services/*/src/*/migrations/versions") if p.is_dir()
    )


_CHAINS = _chains()


def test_the_walk_found_chains_at_all() -> None:
    """The floor without which every assertion below holds vacuously.

    A glob that stops matching — a service layout that changes, a rename — turns
    this whole file into a green no-op, and a green no-op reads exactly like a
    clean bill.
    """
    assert len(_CHAINS) >= 4, (  # noqa: PLR2004 — four chains exist today
        f"the walk found {len(_CHAINS)} migration directories; it used to find "
        f"four. Either a service moved, or this glob no longer matches the layout"
    )


@pytest.mark.parametrize("chain", _CHAINS, ids=lambda p: p.parts[-4])
def test_every_file_declares_a_revision(chain: Path) -> None:
    """No silent skipping: a file this gate cannot read fails BY NAME."""
    unreadable = [
        f.name for f in sorted(chain.glob("*.py"))
        if f.name != "__init__.py" and not _REVISION.search(f.read_text("utf-8"))
    ]

    assert not unreadable, (
        f"{chain}: no `revision = ...` found in {unreadable}. Either the file is "
        f"not a migration, or it spells the declaration a third way — teach the "
        f"pattern rather than letting the chain be assembled from what parsed"
    )


@pytest.mark.parametrize("chain", _CHAINS, ids=lambda p: p.parts[-4])
def test_the_chain_is_a_single_line_from_one_root_to_one_head(chain: Path) -> None:
    """One root, one head, and every named parent present.

    Three failures in one test on purpose: they are three readings of the same
    broken graph, and a fork usually produces two of them at once.
    """
    revisions: dict[str, str] = {}
    parents: dict[str, str | None] = {}
    for f in sorted(chain.glob("*.py")):
        if f.name == "__init__.py":
            continue
        text = f.read_text("utf-8")
        found = _REVISION.search(text)
        if not found:  # named by the test above; nothing to add here
            continue
        down = _DOWN.search(text)
        revisions[found.group(1)] = f.name
        parents[found.group(1)] = down.group(1) if down and down.group(1) else None

    assert revisions, f"{chain} holds no migrations"

    named_parents = {p for p in parents.values() if p}
    heads = sorted(set(revisions) - named_parents)
    roots = sorted(rev for rev, parent in parents.items() if parent is None)
    dangling = sorted(p for p in named_parents if p not in revisions)

    assert dangling == [], (
        f"{chain}: {dangling} named as `down_revision` but no file declares them. "
        f"`upgrade head` cannot resolve the chain"
    )
    assert len(heads) == 1, (
        f"{chain}: {len(heads)} heads {[f'{h} ({revisions[h]})' for h in heads]}. "
        f"`alembic upgrade head` REFUSES a forked chain — two sessions adding the "
        f"next revision against the same parent is how this happens, and neither "
        f"diff looks wrong on its own. Give one of them the other as its parent"
    )
    assert len(roots) == 1, (
        f"{chain}: {len(roots)} revisions declare `down_revision = None` "
        f"{[f'{r} ({revisions[r]})' for r in roots]}. A second root is a second "
        f"chain sharing a directory"
    )
