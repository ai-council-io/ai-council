"""A project's summary answers, kept until the store confirms a write that names the project.

What it does NOT do, first. It does not see a write that reaches Neo4j outside this process — a
hand-run cypher-shell, a second graph-service replica: such a write is caught only by the TTL,
:data:`CACHE_TTL_SECONDS` later. It does not know which answers a write can change: any confirmed
write naming a project drops every answer of that project, a knowledge entry's included, although
the health score reads no knowledge. It attributes a write to the projects its PARAMETERS name
(:func:`write_scopes`), so a write that names project A and changes project B through the graph
leaves B's answers standing until the TTL. It keeps nothing for a project id no write can name (not
a UUID), and it is empty after a restart.

What it keeps: the serialized answer of a read that is a pure function of one project's graph —
stats, health score, quality scores, measures, smells, findings (`project_summary_rpcs`). Measured
2026-11-16 on the dev stand, each took 1-3.6 s on every call, and the project list asks one of them
per project. The writer is :class:`graph_service.observed_session.ObservedSession`: every
write-access session of the repository goes through it, so a new writer cannot forget to tell this
cache — the guarantee sits in the code that opens the session, not in a list of writers.

A read that straddles a write keeps nothing. Each confirmed write advances its projects'
generation; a read notes the generation before it computes and does not keep an answer whose
generation moved meanwhile, so the answer read before the write cannot outlive it. The generation
advances after the commit, never before (`ObservedTransaction.commit`): advanced before, a read
between the two would keep the old graph under the new generation for a whole TTL.

Design and measurements: ADR-228 in the knowledge base.
"""

from __future__ import annotations

import logging
import re
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass

from prometheus_client import Counter, Gauge

logger = logging.getLogger(__name__)

#: Backstop for a write this process did not make. An hour: the answers are a project's summary,
#: and the only writer outside this process is a person at a Cypher shell.
CACHE_TTL_SECONDS = 3600.0

#: Bound on the kept answers' size, in characters of their JSON. The largest answer measured is
#: 4.6 MB (`tests/scale_profile.py`, ``LARGEST_SUMMARY_PAYLOAD_BYTES``); the bound holds every
#: project's small summaries and the big lists of the projects being looked at. Oldest goes first.
CACHE_MAX_BYTES = 64 * 1024 * 1024

#: A project id, at the start of a value that names one: the id itself, an overlay scope
#: ``<pid>::overlay/...`` or an fqn ``<pid>::...``. Project ids are UUIDs (state-service mints them).
_PROJECT_HEAD = re.compile(
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?:$|::)",
)

#: (rpc, project id, request key)
_Key = tuple[str, str, str]

#: (writes that named no project, writes that named this project) — both at the moment of reading.
_Generation = tuple[int, int]

read_cache_requests = Counter(
    "ai_council_graph_read_cache_requests",
    "Project summary reads graph-service answered, by how: hit (kept answer), miss (computed and "
    "kept), written_meanwhile (computed, not kept: a write landed during the read), not_kept "
    "(computed, not kept: id not a project's, or larger than the bound)",
    ["rpc", "outcome"],
)
write_generations = Counter(
    "ai_council_graph_write_generations",
    "Writes the store confirmed, as they reach the summary cache: project (named its projects) or "
    "every_project (named none, so every kept answer was dropped)",
    ["reach"],
)
read_cache_bytes = Gauge(
    "ai_council_graph_read_cache_bytes",
    "Characters of JSON held by the project summary cache",
)


def write_scopes(params: Mapping[str, object]) -> frozenset[str] | None:
    """The projects a write's parameters name, or ``None`` when they name none.

    Read off every string value, at any depth — a batch's rows, a node's properties, a list of
    ids — that starts with a project id (:data:`_PROJECT_HEAD`). Naming too many is harmless: a
    project recomputes once. ``None`` makes the caller drop every project's answers.
    """
    found: set[str] = set()
    _collect(params.values(), found)
    return frozenset(found) or None


def _collect(values: Iterable[object], found: set[str]) -> None:
    for value in values:
        if isinstance(value, str):
            match = _PROJECT_HEAD.match(value)
            if match:
                found.add(match.group(1))
        elif isinstance(value, Mapping):
            _collect(value.values(), found)
        elif isinstance(value, (list, tuple, set, frozenset)):
            _collect(value, found)


def keeps_answers_for(project_id: str) -> bool:
    """Whether a write can name this id — only then may its answers be kept."""
    return _PROJECT_HEAD.fullmatch(project_id) is not None


@dataclass(frozen=True)
class _Kept:
    stamped_at: float
    generation: _Generation
    payload: str


class ProjectReadCache:
    """Serialized summary answers per (rpc, project, request), and the generations that expire them.

    One per :class:`graph_service.repository.Neo4jRepository`: the repository's write sessions call
    :meth:`note_write`, its servicer calls :meth:`read`, so the two cannot be wired to different
    objects. Not shared across processes.
    """

    def __init__(
        self,
        *,
        ttl_seconds: float = CACHE_TTL_SECONDS,
        max_bytes: int = CACHE_MAX_BYTES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = ttl_seconds
        self._max_bytes = max_bytes
        self._clock = clock
        self._everything = 0
        self._projects: dict[str, int] = {}
        self._kept: OrderedDict[_Key, _Kept] = OrderedDict()
        self._bytes = 0

    def note_write(self, scopes: frozenset[str] | None) -> None:
        """A write the store confirmed: drop the answers it can have changed, fence reads in flight."""
        if scopes is None:
            self._everything += 1
            self._kept.clear()
            self._set_bytes(0)
            write_generations.labels(reach="every_project").inc()
            return
        for project_id in scopes:
            self._projects[project_id] = self._projects.get(project_id, 0) + 1
        for key in [k for k in self._kept if k[1] in scopes]:
            self._drop(key)
        write_generations.labels(reach="project").inc()

    async def read(
        self, rpc: str, project_id: str, request_key: str, compute: Callable[[], Awaitable[str]],
    ) -> str:
        """The kept answer, or ``compute()``'s — kept unless the project was written meanwhile."""
        if not keeps_answers_for(project_id):
            read_cache_requests.labels(rpc=rpc, outcome="not_kept").inc()
            return await compute()
        key = (rpc, project_id, request_key)
        generation = self._generation(project_id)
        kept = self._kept.get(key)
        if kept is not None and kept.generation == generation and not self._expired(kept):
            self._kept.move_to_end(key)
            read_cache_requests.labels(rpc=rpc, outcome="hit").inc()
            return kept.payload
        payload = await compute()
        read_cache_requests.labels(rpc=rpc, outcome=self._keep(key, generation, payload)).inc()
        return payload

    def size_bytes(self) -> int:
        """Characters of JSON held."""
        return self._bytes

    def _generation(self, project_id: str) -> _Generation:
        return (self._everything, self._projects.get(project_id, 0))

    def _expired(self, kept: _Kept) -> bool:
        return self._clock() - kept.stamped_at > self._ttl

    def _keep(self, key: _Key, generation: _Generation, payload: str) -> str:
        if self._generation(key[1]) != generation:
            return "written_meanwhile"
        if len(payload) > self._max_bytes:
            self._drop(key)
            return "not_kept"
        self._drop(key)
        while self._kept and self._bytes + len(payload) > self._max_bytes:
            self._drop(next(iter(self._kept)))
        self._kept[key] = _Kept(self._clock(), generation, payload)
        self._set_bytes(self._bytes + len(payload))
        return "miss"

    def _drop(self, key: _Key) -> None:
        kept = self._kept.pop(key, None)
        if kept is not None:
            self._set_bytes(self._bytes - len(kept.payload))

    def _set_bytes(self, value: int) -> None:
        self._bytes = value
        read_cache_bytes.set(value)
