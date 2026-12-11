"""The cache of branch reachability: which lines a reader on a branch draws from, and how far each is.

What it does NOT do, first. It does not notice that the branch graph changed — it is TOLD, by
:mod:`graph_service.domain.branches`, every write of which goes through one helper that drops
the project's answers once the transaction is over. A write that reaches Neo4j any other way —
another process, a hand-run Cypher — is caught only by the TTL, :data:`CACHE_TTL_SECONDS` later.
And it caches only the lines, never the entries anchored to them (see
:mod:`graph_service.domain.visibility` for why), nor which of the lines' overlays hold anything:
an overlay is written by analysis, not through the branch graph, so nothing here would hear of it.

What is kept is the traversal itself, each line with its distance (:class:`ReachableLine`). The
set of a reader's branches, the layers a layered read stacks and the lines a nearest-position
read ranks are three views of that one answer, and until 2026-10-06 only the set was kept: the
two others walked the graph on every call — 288–320 ms on a base line with 2 444 merged
branches, on every Read and Edit the hook delivers for.

Why a module of its own: the reader (:mod:`visibility`) imports :mod:`branches`, and the writers
live in :mod:`branches`. The cache is the state both touch, so it sits below both — the one
place neither import direction forbids. It was inside :mod:`visibility` until 2026-09-21, which
is how only the sweep's servicer could reach it and a branch recorded by a write (ADR-116) never
dropped anything.

The invalidation key is NOT (branch, tip sha). ADR-061 proposed that, and it is not sufficient:
**a merge into an ancestor changes what I can see without moving my tip.** Reading on ``feat/x``
cut from ``stable``, when someone merges ``feat/y`` into ``stable`` my visible set gains
``feat/y`` while ``feat/x`` has not moved at all. So invalidation is by PROJECT, on every write of
its branch graph: working out which answers one new edge changes costs more than rebuilding them.

A read that straddles a write keeps nothing. A traversal awaits Neo4j, and a write can commit
and drop the project's answers in that window; storing the answer read before it would serve the
pre-write graph for a whole TTL, which is the defect this module exists to prevent, arriving by
a race instead of by omission. Each drop advances the project's generation, a read notes the
generation before it asks, and :func:`put` refuses an answer whose generation has moved.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

logger = logging.getLogger(__name__)

#: Backstop for a branch graph written by a process other than this one. Short enough that such
#: a write becomes visible in seconds, long enough that a turn's worth of hook calls shares one
#: traversal.
CACHE_TTL_SECONDS = 30.0

#: Bounded so a long-lived process cannot accumulate an entry per branch of every project it has
#: ever served. Eviction is oldest-first, which is right here: entries are cheap to rebuild and
#: the active reader keeps re-warming its own.
CACHE_MAX_ENTRIES = 512

#: ``(project_id, repo_id, branch, base)``. ``base`` is ``""`` for the lines as the branch graph holds them, and
#: otherwise names the default line's cutoff a reader's measured base gave (``visibility.BaseCut.key``): the
#: same graph read against another number. It comes from the reader, so its resolution is never kept here —
#: only the lines cut by it, which change with the branch graph like any others.
CacheKey = tuple[str, str, str, str]


@dataclass(frozen=True)
class Cutoff:
    """Where the reader left an ancestor line: the first observation of that line holding the fork
    (``FORKED_AT.seq``) and whether the fork IS that observation's tip (ADR-233, BR-D2).

    Data only — what an anchor's point is compared with lives in :mod:`visibility`.
    """

    seq: int
    is_tip: bool


@dataclass(frozen=True)
class ReachableLine:
    """One line a reader draws from: the branch, how many ``BRANCHED_FROM`` hops away it is, and
    whether it reached the reader only by a merge — knowledge, not a layer of code.

    Frozen, and kept in a tuple: the cached answer is handed to every caller, and none may change
    it for the next.

    The cutoff fields are written by the branch sweep (``FORKED_AT``, ``MERGED_INTO.merge_seq``)
    through the same writes that drop this cache, so they are cached with the line.
    """

    fqn: str
    name: str
    repo_id: str
    hops: int
    #: Reached only through ``MERGED_INTO`` — not on the reader's own line of ``BRANCHED_FROM``.
    merged: bool
    #: An ancestor line whose fork is known: only anchors seen before it count. ``None`` on the
    #: reader's own line, on a line merged into it, and when the fork is not known.
    cutoff: Cutoff | None = None
    #: Why a cutoff this line should have could not be applied — the line reads as before.
    cutoff_unknown: str = ""
    #: A line merged into an ancestor only after the reader left that ancestor: none of its
    #: knowledge reached the reader.
    after_fork: bool = False
    #: The repository's default branch — the line a reader's measured base is a cutoff of.
    is_default: bool = False


#: The lines, farthest first, as the traversal orders them.
Lines = tuple[ReachableLine, ...]

_cache: dict[CacheKey, tuple[float, Lines]] = {}
_generations: dict[str, int] = {}


def generation(project_id: str) -> int:
    """How many times this project's answers have been dropped. Taken BEFORE a read, handed to
    :func:`put` after it."""
    return _generations.get(project_id, 0)


def get(key: CacheKey) -> Lines | None:
    """The cached lines, or ``None`` when there are none or they have outlived the TTL.

    An EMPTY tuple is an answer, not a miss: "this branch is not in the graph". It is exactly the
    answer a write recording that branch makes wrong — which is why the write drops it.
    """
    hit = _cache.get(key)
    if hit is None:
        return None
    stamped_at, value = hit
    if time.monotonic() - stamped_at > CACHE_TTL_SECONDS:
        _cache.pop(key, None)
        return None
    return value


def put(key: CacheKey, value: Lines, *, generation_at_read: int) -> bool:
    """Keep ``value`` unless the project's branch graph was written while it was being read.

    Returns whether it was kept.
    """
    if generation(key[0]) != generation_at_read:
        logger.debug(
            "reachability cache: not keeping %s — the branch graph was written during the read",
            key,
        )
        return False
    if key not in _cache and len(_cache) >= CACHE_MAX_ENTRIES:
        oldest = min(_cache, key=lambda k: _cache[k][0])
        _cache.pop(oldest, None)
    _cache[key] = (time.monotonic(), value)
    return True


def invalidate_project(project_id: str) -> int:
    """Drop every cached answer of one project, and fence off reads already in flight.

    Returns how many answers were dropped. Called by :mod:`branches` after each write of the
    project's branch graph.
    """
    _generations[project_id] = generation(project_id) + 1
    doomed = [key for key in _cache if key[0] == project_id]
    for key in doomed:
        _cache.pop(key, None)
    if doomed:
        logger.debug(
            "reachability cache: dropped %d answer(s) for project %s", len(doomed), project_id,
        )
    return len(doomed)


def clear() -> None:
    """Drop everything. For tests and for a process that wants a clean slate."""
    _cache.clear()
    _generations.clear()


def size() -> int:
    """How many answers are held. Exposed for tests and metrics."""
    return len(_cache)
