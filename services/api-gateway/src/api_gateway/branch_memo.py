"""What branch a session's working tree was on, remembered per session (AF-345).

A knowledge entry carries a branch anchor, and that anchor is **set when the entry
is created and never moved by an edit** — re-storing a live entry under the same title
overwrites the body while leaving the anchor where it was. Since ADR-116 its author or a
project admin can move it deliberately, but nothing notices a wrong one: a branch filled
in wrongly still looks healthy from every side until somebody goes looking.

Until now the only source of that value was the caller: every knowledge tool takes a
``branch`` argument and every docstring says *"`git rev-parse --abbrev-ref HEAD`"*,
which is a request for the agent to go and look. Nothing checked, and nothing could —
mcp-server runs in a container and cannot see anyone's working tree. Measured on
2026-08-25: with the tree on ``fix/agent-memory-adoption-defects`` and the argument
omitted, the entry landed on ``stable`` and the receipt reported that as if it were
an observation.

## Where the value actually comes from

The context hook (`council-hooks context`) already runs `git rev-parse --abbrev-ref HEAD` **in the working
tree** and already sends it here, on every Write/Edit:

    GET /projects/{pid}/context-for-path?path=…&branch=fix/foo&session_id=abc

So the fact exists, arrives from the right place, and is thrown away on arrival. This
module is the missing half: it remembers the last thing the tree said, per session,
so a later knowledge write in the same session can be anchored by measurement instead
of by recollection.

## Why Redis, and why that is not a policy violation

Redis is cache-only in this project, and this is exactly a cache: the value can vanish
without harming anything, because a miss is answered with a REFUSAL rather than a
guess. Losing the memo costs a caller one explicit ``branch=`` argument; guessing would
cost a permanently misfiled entry. The gateway already owns Redis state of this shape
for refresh tokens (`token_store`), and this follows that idiom.

The gateway REMEMBERS; it does not RESOLVE. Turning a branch name into anchors stays in
mcp-server (`tools/branch_anchors.py`), which argues its own case for living there — so
this module holds no domain rule and the thin-proxy line is not crossed.

## What is deliberately not here

The observation is not written to telemetry. `client_hook_event` and the identifiers
that ride on it refuse repository paths and branch names outright rather than hashing
them (`ai_council_shared.telemetry.identifiers`), and a branch name routinely carries a
ticket id or a person's name. This memo is operational state with a short life, not a
measurement anybody aggregates.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, cast

import redis.asyncio as redis

from api_gateway.config import settings
from api_gateway.reader_at import ReaderAt

logger = logging.getLogger(__name__)

#: How long an observation stays usable.
#:
#: The number is a staleness budget, not a session length. The context hook refreshes it on
#: every Write/Edit, so an actively working session re-stamps it constantly; the window
#: only matters for the gap between the last edit and a later knowledge write. Twelve
#: hours covers a working day's gap while still expiring an abandoned session before the
#: next one could inherit a branch nobody is on any more.
#:
#: Expiry is not the only guard: `recall` returns the age too, so a reader can refuse a
#: value that is technically alive but older than it is comfortable with.
BRANCH_MEMO_TTL_SECONDS = 12 * 60 * 60

_pool: redis.Redis | None = None


def _key(session_id: str, project_id: str, user_id: str) -> str:
    """Keyed by ALL THREE ids, because one session can touch two projects.

    Keying by session alone would let a knowledge write about project A be anchored to
    the branch last seen while editing project B — the same class of misfiling this
    module exists to prevent, arrived at from a different direction.

    The account is in the key for the reason spelled out in `_project_key`: a reading
    describes ONE person's checkout, and every key in this module carries the account
    so that no read path can serve it to anybody else by forgetting a filter.
    """
    return f"session_branch:{user_id}:{session_id}:{project_id}"


def _project_key(project_id: str, user_id: str) -> str:
    """The key a caller who cannot name a session CAN name.

    ## The account is part of the key, and leaving it out was a live defect

    Measured 2026-09-10 from a user report. Keyed by project ALONE, this hash is one
    bucket for the whole TEAM: every developer's context hook writes into it and every
    knowledge write reads from it. A person whose own tree had never reported — an
    older hook that sends no branch, a client that names no session, a first write of
    the day — got the single reading that happened to be in the bucket, and that
    reading belonged to a COLLEAGUE. Two entries were filed on
    `verify/PROJ-10756-with-fe-10454`, a branch that existed only on another developer's
    laptop, while the author's tree sat on `PROJ-10519`. The receipt reported the value
    as measured, because it was — just not from a tree the author has ever had.

    Nothing downstream could catch it: a branch anchor is set at creation and never
    revised, so the misfiling is permanent and reads as healthy from every surface.

    The old shape was not careless — it was written for a single-developer install,
    where "the project's working tree" and "my working tree" are the same thing. They
    stop being the same thing the moment a second person opens the project, which is
    the ordinary state of the product.

    A reading therefore never crosses an account: with the account in the key it
    cannot, and no future read path has to remember a filter to keep it that way.

    ## The field is the TREE, and the first version got that wrong

    The session key above is the finer answer and stays the preferred one. It is also
    unreachable for the primary client: measured 2026-08-26, a Claude Code process mints
    `CLAUDE_CODE_SESSION_ID` and exports it to its CHILDREN — hooks and shells — while the
    MCP header `${CLAUDE_CODE_SESSION_ID:-}` expands against the client's OWN environment,
    where the variable never appears. So the hook reports under a key the knowledge write
    can never quote (AF-347), and a mechanism correct at every hop delivers nothing.

    The project is the finest identifier both sides genuinely hold. It is EXACT while a
    project has one working tree and AMBIGUOUS the moment two trees sit on different
    branches — which is why this is a HASH rather than one value.

    ## The field is the TREE, and the first version got that wrong

    Keyed by BRANCH NAME, a `git checkout` left both names alive for the whole window:
    one tree switching branches was indistinguishable from two trees disagreeing, so an
    ordinary switch refused every knowledge write for twelve hours and blamed a second
    working tree that did not exist. Measured 2026-08-26, found by a peer reading the
    refusal's own wording — it claimed to observe TREES while observing VALUES.

    Keyed by tree, a switch overwrites that tree's own field and two trees keep two.
    No threshold, no recency heuristic: the information was already on hand.
    """
    return f"branch_by_project:{user_id}:{project_id}"


def _session_tree_key(session_id: str, project_id: str, user_id: str) -> str:
    """Which working tree a SESSION works in, as its hooks last saw it.

    The hook reads it off its payload's ``cwd`` on every call, including calls about a file in a
    SIBLING checkout — which is exactly when it matters: such a call must not move the session's
    reading, and yet it is the only evidence of where the session is. The session bridge names a
    tree too (`X-AI-Council-Tree`), but only the one the client was STARTED in; a session that
    moved to another worktree since keeps naming the old one, so this key wins over the header.
    Keyed like the session index, account included.
    """
    return f"session_tree:{user_id}:{session_id}:{project_id}"


def _projects_by_session_key(session_id: str, user_id: str) -> str:
    """Projects reported by the session's prompt and file hooks."""
    return f"projects_by_session:{user_id}:{session_id}"


def _projects_by_tree_key(tree_id: str, user_id: str) -> str:
    """Which projects a working tree has reported readings for — see `recall_session_projects`."""
    return f"projects_by_tree:{user_id}:{tree_id}"


# Three indexes, one measurement. `remember` writes all of them; `recall` reads the session key,
# `recall_tree` one field of the hash, `recall_project` the whole hash and `recall_session_tree`
# where the session works. Nothing else may write any of them — a second producer is how they
# would start disagreeing about what the tree said, silently and in the direction of whichever
# wrote last.


async def _get_redis() -> redis.Redis:
    global _pool  # noqa: PLW0603 — module-level pool, the token_store idiom
    if _pool is None:
        _pool = redis.from_url(settings.redis_url, decode_responses=True)
    return _pool


async def close_redis() -> None:
    """Close the pool on shutdown."""
    global _pool  # noqa: PLW0603 — module-level pool, the token_store idiom
    if _pool is not None:
        await _pool.aclose()
        _pool = None


def _tree_field(tree_id: str, session_id: str) -> str:
    """Which tree reported this, as the hash field.

    Layered, and the order is the order of precision: the working tree is the thing
    that HAS a branch, the session is a usable stand-in (one session edits one tree at
    a time, so a switch still overwrites its own field), and there is no third rung —
    `remember` refuses a call carrying neither.
    """
    return tree_id or session_id


async def remember_prompt_project(session_id: str, project_id: str, *, user_id: str) -> None:
    """Finish before the first tool call. A prompt measures neither a branch nor a tree."""
    if not session_id or not project_id or not user_id:
        return
    key = _projects_by_session_key(session_id, user_id)
    try:
        # A slow cache must not hold up the prompt. Commit membership and expiry together.
        async with asyncio.timeout(1):
            client = await _get_redis()
            pipe = client.pipeline(transaction=True)
            pipe.sadd(key, project_id)
            pipe.expire(key, BRANCH_MEMO_TTL_SECONDS)
            await pipe.execute()
    except Exception:  # noqa: BLE001 — project discovery is optional, rule delivery is not
        logger.warning("could not cache the prompt project for session %r", session_id, exc_info=True)


async def remember(
    session_id: str,
    project_id: str,
    at: ReaderAt,
    tree_id: str = "",
    *,
    user_id: str,
    session_tree: str = "",
    spawner_session: str = "",
) -> None:
    """Record that the tree ``tree_id`` was on ``at.branch``, and — if it is the session's own — so is the session.

    ``at`` is the reader as the hook sent it. Its ``base`` (``git merge-base HEAD <default branch>``, ADR-233)
    is kept INSIDE the same reading as the branch, never beside it: a base read back apart from its branch
    could be answered next to another tree's branch. ``repo_id`` is not kept — the memo answers which line a
    tree is on, and the repository is the caller's to name.

    ``tree_id`` is the tree of the FILE the hook measured beside; ``session_tree`` is the tree the
    session works in (the hook payload's ``cwd``). When both are known and differ, the file lives in
    a sibling checkout: its branch is kept for its own tree and the session's reading is left
    alone. Writing it to the session was a misfiling in waiting — a session in a worktree that
    glanced at a file in the main checkout would have its next knowledge entry anchored on the main
    checkout's branch, permanently. When either is unknown (an older hook) the session is written as
    before.

    ``spawner_session`` is the session a SPAWNER names its MCP calls with (the chat bridge's
    ``ws_id``), passed down to the child's hooks by environment. The child's hooks report under the
    CLI's own session id, which no MCP call of that dialog carries; the reading is kept under both.

    Best-effort by construction: the caller sits on the hook's critical path for every
    edit, so a Redis hiccup must not add latency to editing, let alone fail it. A lost
    observation degrades to "the next knowledge write asks for the branch", which is
    the behaviour a caller can act on.

    ``user_id`` is keyword-only and has no default on purpose: an observation that
    cannot name whose checkout it describes is the defect `_project_key` documents,
    and a parameter with a default is how it would come back — one call site at a
    time, silently, and only on an install with more than one developer.
    """
    if not session_id or not project_id or not at.branch:
        return
    if not user_id:
        # Dropped rather than stored unattributed. An unattributed reading has no
        # rightful reader: served to anyone it is a guess wearing a measurement's
        # clothes, and served to no one it is dead weight. The caller degrades to
        # "the branch was not measured", which is a refusal a person can act on.
        logger.warning(
            "refusing to remember a branch with no account behind it: project=%s "
            "session=%r — a reading describes one person's checkout",
            project_id, session_id,
        )
        return
    in_the_session_s_own_tree = not session_tree or not tree_id or tree_id == session_tree
    try:
        client = await _get_redis()
        now = int(time.time())
        reading = json.dumps({"branch": at.branch, "observed_at": now, "base": at.base})
        for sid in dict.fromkeys(s for s in (session_id, spawner_session) if s):
            if in_the_session_s_own_tree:
                await client.set(_key(sid, project_id, user_id), reading, ex=BRANCH_MEMO_TTL_SECONDS)
            if session_tree:
                await client.set(
                    _session_tree_key(sid, project_id, user_id), session_tree,
                    ex=BRANCH_MEMO_TTL_SECONDS,
                )
        # The same observation under the key a knowledge write can quote. Written here
        # rather than in a second call site so the two can never disagree about what the
        # tree said: one measurement, two indexes, one moment.
        project_key = _project_key(project_id, user_id)
        # Cast, and the reason is worth one line: `redis.asyncio.Redis` re-declares
        # `set`/`get` as coroutines but inherits the HASH commands from the SYNCHRONOUS
        # mixin, so pyright reads `hset`/`hgetall`/`hdel`/`expire` as returning their
        # value rather than an awaitable of it. They are awaitable at runtime — this is
        # a stub gap, not a call that needs changing.
        await cast("Any", client.hset(project_key, _tree_field(tree_id, session_id), reading))
        await cast("Any", client.expire(project_key, BRANCH_MEMO_TTL_SECONDS))
        # And which project this was, per session and per tree, so a tool called without a
        # project can be told the one its caller works in (`recall_session_projects`).
        project_index = [_projects_by_session_key(sid, user_id) for sid in (session_id, spawner_session) if sid]
        project_index += [_projects_by_tree_key(tree, user_id) for tree in (tree_id, session_tree) if tree]
        for index_key in dict.fromkeys(project_index):
            await cast("Any", client.sadd(index_key, project_id))
            await cast("Any", client.expire(index_key, BRANCH_MEMO_TTL_SECONDS))
    except Exception:  # noqa: BLE001 — never fail an edit over a memo
        logger.warning(
            "could not remember the branch of session %s; a later knowledge "
            "write will have to be told it explicitly",
            session_id, exc_info=True,
        )


async def recall(
    session_id: str, project_id: str, *, user_id: str,
) -> dict[str, object] | None:
    """The last branch this session's tree reported, with how old the reading is.

    Returns ``None`` when nothing was ever recorded, when the record has expired, or
    when Redis cannot be reached. All three mean the same thing to a caller — *nobody
    measured this* — and none of them may be answered with a default: that is the
    defect this module exists to remove, not a case to be lenient about.

    A missing ``user_id`` is a fourth way of meaning the same thing: a caller the
    gateway could not name cannot be handed somebody else's reading.
    """
    if not session_id or not project_id or not user_id:
        return None
    try:
        client = await _get_redis()
        raw = await client.get(_key(session_id, project_id, user_id))
    except Exception:  # noqa: BLE001 — a miss and an outage read the same
        logger.warning(
            "could not recall the branch of session %s", session_id, exc_info=True,
        )
        return None
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return None
    branch = str(payload.get("branch") or "")
    if not branch:
        return None
    observed_at = int(payload.get("observed_at") or 0)
    return {
        "branch": branch,
        "base": str(payload.get("base") or ""),
        "observed_at": observed_at,
        # Age is returned, not judged. What counts as too old depends on what the
        # reader is about to do with it, and this module does not know that.
        "age_seconds": max(0, int(time.time()) - observed_at) if observed_at else None,
    }


async def recall_session_projects(
    session_id: str, tree_id: str, *, user_id: str,
) -> tuple[list[str], str]:
    """The projects this caller's session — else its tree — reported, and which key answered.

    The session first: it is the finer answer, and a session that edits one project while its
    client started in the checkout of another is working in the first. The tree answers only when
    the session has reported nothing (a fresh session, a session whose hooks predate this index).
    Sorted, so the same set always prints in the same order. ``([], "")`` for nothing recorded or
    Redis unreachable: "nobody said", which mcp-server answers with the full list, never a guess.
    """
    if not user_id:
        return [], ""
    keys = []
    if session_id:
        keys.append((_projects_by_session_key(session_id, user_id), "session"))
    if tree_id:
        keys.append((_projects_by_tree_key(tree_id, user_id), "tree"))
    try:
        client = await _get_redis()
        for key, source in keys:
            members = await cast("Any", client.smembers(key))
            projects = sorted(str(m) for m in (members or ()) if m)
            if projects:
                return projects, source
    except Exception:  # noqa: BLE001 — a miss and an outage read the same
        logger.warning("could not recall the projects of session %s", session_id, exc_info=True)
    return [], ""


def _reading(raw: object, now: int) -> dict[str, object] | None:
    """One stored reading, or None when it is malformed or older than the window.

    ``base`` is empty for a reading stored before the memo kept one, and for a hook that measured none.
    """
    if not isinstance(raw, str) or not raw:
        return None
    try:
        record = json.loads(raw)
        branch = str(record["branch"])
        observed_at = int(record["observed_at"])
    except (TypeError, ValueError, KeyError):
        return None
    if not branch or now - observed_at > BRANCH_MEMO_TTL_SECONDS:
        return None
    base = str(record.get("base") or "") if isinstance(record, dict) else ""
    return {"branch": branch, "base": base, "observed_at": observed_at, "age_seconds": max(0, now - observed_at)}


async def recall_tree(
    project_id: str, tree_id: str, *, user_id: str,
) -> dict[str, object] | None:
    """What ONE working tree of this caller last reported, or None.

    One field of the per-project hash, so the answer is about that checkout and no other. None
    for nothing recorded, a reading past the window, or Redis unreachable — "nobody measured this
    tree", which the route turns into a refusal rather than into another tree's branch.
    """
    if not project_id or not tree_id or not user_id:
        return None
    try:
        client = await _get_redis()
        raw = await cast("Any", client.hget(_project_key(project_id, user_id), tree_id))
    except Exception:  # noqa: BLE001 — a miss and an outage read the same
        logger.warning(
            "could not recall the branch of a tree of project %s", project_id, exc_info=True,
        )
        return None
    return _reading(raw, int(time.time()))


async def recall_session_tree(session_id: str, project_id: str, *, user_id: str) -> str:
    """The tree this session's hooks last saw it working in, or "" — see `_session_tree_key`."""
    if not session_id or not project_id or not user_id:
        return ""
    try:
        client = await _get_redis()
        raw = await client.get(_session_tree_key(session_id, project_id, user_id))
    except Exception:  # noqa: BLE001 — a miss and an outage read the same
        logger.warning(
            "could not recall the tree of session %s", session_id, exc_info=True,
        )
        return ""
    return raw if isinstance(raw, str) else ""


async def recall_project(
    project_id: str, *, user_id: str,
) -> list[dict[str, object]]:
    """Every branch THIS CALLER's working trees reported for the project, in window.

    Not the project's trees — the caller's. A colleague's checkout is never a
    candidate here, because the answer becomes a permanent branch anchor on the
    asker's knowledge and nothing downstream would ever report it as wrong. See
    `_project_key` for the report that established this.

    Returns one entry per DISTINCT branch, newest first. One entry is an unambiguous
    answer; two or more mean two of this person's trees disagree and the caller must
    refuse rather than choose. An empty list means nobody measured, which is the same
    fact as a gateway that could not answer and must not become a default either.

    Stale fields are pruned on read rather than by a per-field TTL, which Redis hashes do
    not have. Pruning here also keeps the ambiguity honest: a tree abandoned yesterday
    would otherwise make every write today look contested.
    """
    if not project_id or not user_id:
        return []
    key = _project_key(project_id, user_id)
    try:
        client = await _get_redis()
        raw = await cast("Any", client.hgetall(key))  # stub gap, see remember()
    except Exception:  # noqa: BLE001 — a miss and an outage read the same
        logger.warning(
            "could not recall the branches of project %s", project_id, exc_info=True,
        )
        return []
    if not raw:
        return []

    now = int(time.time())
    # Keyed by BRANCH, not by field: two trees on one branch are one candidate, and the
    # count of candidates is what decides whether a write is refused. Newest reading of a
    # branch wins, so the age a caller judges is the freshest evidence for that branch — and
    # the base it carries is that reading's own.
    by_branch: dict[str, dict[str, object]] = {}
    stale: list[str] = []
    for field, payload in raw.items():
        # Unreadable or out of the window: pruned. "Unreadable" includes the pre-2026-08-26
        # shape, where the field WAS the branch and the value a bare timestamp — dropped rather
        # than migrated, because that shape is what made a switch look like a conflict.
        reading = _reading(payload, now)
        if reading is None:
            stale.append(field)
            continue
        branch, seen_at = str(reading["branch"]), int(str(reading["observed_at"]))
        if seen_at > int(str(by_branch.get(branch, {}).get("observed_at", 0))):
            by_branch[branch] = reading

    fresh: list[dict[str, object]] = list(by_branch.values())

    if stale:
        try:
            await cast("Any", client.hdel(key, *stale))  # stub gap, see remember()
        except Exception:  # noqa: BLE001 — pruning is housekeeping, never the answer
            logger.warning("could not prune stale branches of %s", project_id, exc_info=True)

    fresh.sort(key=lambda c: c["observed_at"], reverse=True)  # type: ignore[arg-type,return-value]
    return fresh
