"""Redis cache layer for task-workspace-service (ADR-034).

Diff bodies + enrichment payloads live here under content-hash keys
so multiple consumers (UI, MCP, rag-service) sharing the same diff
identity hit the cache instead of re-dispatching the agent.
"""

from __future__ import annotations

from ai_council_proto.ai_council.task_workspace.v1 import (
    EnrichTaskDiffResponse,
    GetTaskDiffResponse,
    TaskAnalysisReport,
)
from redis.asyncio import Redis


def diff_cache_key(
    task_id: str,
    head_sha: str,
    working_tree_hash: str,
    *,
    staged_only: bool = False,
    paths: tuple[str, ...] = (),
    commit_sha: str = "",
    working_tree_only: bool = False,
) -> str:
    """Cache key for the raw diff body (ADR-034 §Service shape).

    Format ``task_workspace:{task_id}:{head_sha}:{wt_hash}`` (working-
    tree, no path filter).  Suffixes added when modifiers narrow the
    view:
      * ``:staged`` for ``git diff --cached``
      * ``:p:{hash}`` for a path filter (short blake2b digest of the
        sorted path list — keeps the key bounded for large
        selections).
      * ``:c:{sha}`` for a single-commit view (``git show``).  Without it
        the commit view and the working-tree view of the same task would
        SHARE a key: ``head_sha`` and ``wt_hash`` do not move when the
        operator opens a past commit, so one would be served as the other.
      * ``:wt`` for a HEAD-anchored view (``git diff HEAD``).  Same reason
        as ``:c``: the identity does not move when the caller merely
        changes which RANGE it asks about, so the working-tree view and
        the task-anchored view would otherwise collide.
      All of them can combine.

    Different (staged_only, paths) combinations MUST hash differently
    or SuggestCommitMessage would intermittently serve a cached blob
    from a different scope — the bug fixed in the 2026-05-27/28 E2E.

    The ETag surfaced in ``GetTaskDiffResponse`` is a verbatim copy of
    this string so clients can ``If-None-Match`` without knowing our
    schema.
    """
    base = f"task_workspace:{task_id}:{head_sha}:{working_tree_hash}"
    suffix = ""
    if staged_only:
        suffix += ":staged"
    if commit_sha:
        suffix += f":c:{commit_sha}"
    if working_tree_only:
        suffix += ":wt"
    if paths:
        import hashlib

        canonical = "\n".join(sorted(paths)).encode("utf-8")
        digest = hashlib.blake2b(canonical, digest_size=8).hexdigest()
        suffix += f":p:{digest}"
    return base + suffix


def enrichment_cache_key(task_id: str, head_sha: str, working_tree_hash: str) -> str:
    """Cache key for the enrichment payload.

    Suffixed ``:enrichment`` rather than living in a sibling key prefix
    so a single ``KEYS task_workspace:{task_id}:*`` sweep on task
    deletion / abandon can drop everything in one round-trip.
    Enrichment is identity-only (no staged/working split) — the
    structural analysis of the diff doesn't care which subset was
    snapshotted.
    """
    return f"{diff_cache_key(task_id, head_sha, working_tree_hash)}:enrichment"


def analysis_cache_key(task_id: str, head_sha: str) -> str:
    """Cache key for the task-local analysis report + delta (T11.5.c.2.b).

    Keyed by ``head_sha`` only (no working-tree-hash): the analysis is
    re-triggered on demand and we serve the latest result for the task at this
    HEAD — a fresh trigger overwrites. Sits under the ``task_workspace:{task_id}:*``
    prefix so the per-task eviction sweep drops it alongside diffs/enrichment.

    Working-tree-hash keying (so an uncommitted-edit-only change yields a
    distinct entry) is moot for the read surface (T11.5.c.2.c): the read RPC
    always serves the latest analysis via ``analysis_latest_cache_key`` rather
    than addressing a specific tree state, so per-HEAD/per-tree addressing buys
    nothing for consumers. The head_sha-keyed entry remains for provenance and
    a same-HEAD re-trigger overwrite.
    """
    return f"task_workspace:{task_id}:{head_sha}:analysis"


def analysis_latest_cache_key(task_id: str) -> str:
    """Pointer to the most recent task-local analysis report (T11.5.c.2.c).

    ``StoreTaskAnalysisReport`` writes the report under BOTH the head_sha-keyed
    key (provenance / same-HEAD overwrite) and this stable per-task key, so the
    read RPC ``GetTaskAnalysisReport(task_id)`` can return the latest result
    without the caller having to know which HEAD it ran against. A fresh trigger
    overwrites it. Sits under the ``task_workspace:{task_id}:*`` prefix so the
    per-task eviction sweep drops it alongside diffs/enrichment.
    """
    return f"task_workspace:{task_id}:analysis:latest"


def make_redis_client(url: str) -> Redis:
    """Construct an async Redis client.

    ``decode_responses`` stays False because cached payloads are
    betterproto binary blobs — consumers parse them via the typed
    ``parse(bytes)`` constructor.
    """
    return Redis.from_url(url, decode_responses=False)


class DiffCache:
    """Get/set helpers for cached ``GetTaskDiffResponse`` bytes.

    Wraps the raw Redis client so the servicer doesn't repeat
    serialise/deserialise plumbing.  Binary betterproto encoding
    over JSON: ~3-5× smaller for typical diffs, lossless on every
    field, no datetime / bytes ambiguity.
    """

    def __init__(self, redis_client: Redis, default_ttl_seconds: int = 3600) -> None:
        self._redis = redis_client
        self._default_ttl = default_ttl_seconds

    async def get_diff(self, key: str) -> GetTaskDiffResponse | None:
        """Fetch + decode a cached response, or ``None`` on miss."""
        raw = await self._redis.get(key)
        if raw is None:
            return None
        return GetTaskDiffResponse().parse(raw)

    async def set_diff(
        self,
        key: str,
        response: GetTaskDiffResponse,
        ttl_seconds: int | None = None,
    ) -> None:
        """Store a response under ``key`` with the configured TTL."""
        await self._redis.set(
            key, bytes(response), ex=ttl_seconds or self._default_ttl,
        )

    async def get_enrichment(self, key: str) -> EnrichTaskDiffResponse | None:
        """Fetch + decode a cached enrichment payload, or ``None`` on miss."""
        raw = await self._redis.get(key)
        if raw is None:
            return None
        return EnrichTaskDiffResponse().parse(raw)

    async def set_enrichment(
        self,
        key: str,
        response: EnrichTaskDiffResponse,
        ttl_seconds: int | None = None,
    ) -> None:
        """Store an enrichment response under ``key`` with the configured TTL."""
        await self._redis.set(
            key, bytes(response), ex=ttl_seconds or self._default_ttl,
        )

    async def get_analysis(self, key: str) -> TaskAnalysisReport | None:
        """Fetch + decode a cached task-local analysis report, or ``None``."""
        raw = await self._redis.get(key)
        if raw is None:
            return None
        return TaskAnalysisReport().parse(raw)

    async def set_analysis(
        self,
        key: str,
        report: TaskAnalysisReport,
        ttl_seconds: int | None = None,
    ) -> None:
        """Store a task-local analysis report under ``key`` with the TTL."""
        await self._redis.set(
            key, bytes(report), ex=ttl_seconds or self._default_ttl,
        )

    async def evict_for_task(self, task_id: str) -> int:
        """Drop every cache key associated with ``task_id``.

        Uses ``SCAN`` (cursor-based) so we don't block Redis on a
        large keyset.  Returns the number of keys actually removed.
        """
        pattern = f"task_workspace:{task_id}:*"
        deleted = 0
        cursor = 0
        while True:
            cursor, keys = await self._redis.scan(
                cursor=cursor, match=pattern, count=100,
            )
            if keys:
                deleted += await self._redis.delete(*keys)
            if cursor == 0:
                break
        return deleted
