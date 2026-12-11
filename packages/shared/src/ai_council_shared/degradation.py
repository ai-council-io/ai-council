"""Declared degradation: a read that failed says so, instead of returning nothing (AM-1.6.b-1).

The mechanism was built for the enforcement handlers (`brief_me_on`,
`check_conventions_before_editing`) and lived inside `enforcement.py`. The knowledge curator
made it a second reader (AF-32), which moved it beside them; task-workspace-service made it a
THIRD, in another service (AF-75), which moved it here. A mechanism that lives inside one of
its callers is how a second copy gets written — and the copy is never quite the same rule.
`rag_service.enforcement` re-exports these names, so every existing import and the
class-derived gate that policies them are untouched.

This is infrastructure, not domain: the wire shape it produces is
`ai_council.common.v1.DegradedSource`, and the words a reader finally sees are minted once in
`mcp_server.tools.formatters.fmt_degraded`.

The rule this encodes, in one sentence: **an empty section and an unread section must never
look the same to whoever consumes the answer.** This base's own default convention tells an
agent to read an empty result as a fact, so a swallowed outage is not a missing answer — it is
a false one.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import Any, Generic, TypeVar, cast

__all__ = [
    "Fetched",
    "degraded_marker",
    "gather_sections",
]

# Keeps a reason short enough to sit in an agent's context and a UI cell.
_MAX_DEGRADED_DETAIL = 200

_T = TypeVar("_T")


def degraded_marker(kind: str, target: str, exc: BaseException) -> dict[str, str]:
    """Describe a failed read. Message only — never a trace, never a secret.

    The single place a marker is minted, so the length cap and the no-trace rule cannot
    drift between sections. Sections whose payload is not a list (an arch group, a
    resolved entity) use this directly; list sections get it via `Fetched.failed`.
    """
    detail = " ".join(str(exc).split())[:_MAX_DEGRADED_DETAIL] or exc.__class__.__name__
    return {"kind": kind, "target": target, "detail": detail}


@dataclass(frozen=True)
class Fetched(Generic[_T]):
    """A section of an answer plus, if it failed, the fact that it failed.

    Every fetch here is deliberately non-fatal: one unreachable section must not
    take the whole answer down. The price used to be invisible — `return []` on
    error made "could not read the conventions" identical to "no conventions
    apply", which is the inverse of this project's own rule that an empty result
    is a fact. Returning both halves together means a caller cannot read the
    entries without also being handed the reason they may be incomplete.

    This is ADR-054's `unvalidated` stamp applied to reads: the answer still
    goes out, and it says plainly what it is.

    Generic in the payload because not every section is a list: the arch group is a
    single record and target resolution is one entity or nothing. Those degrade exactly
    like the lists do, and giving them a second mechanism would mean two places to forget.
    """

    entries: _T
    degraded: dict[str, str] | None = None

    @classmethod
    def ok(cls, entries: _T) -> Fetched[_T]:
        return cls(entries=entries)

    @classmethod
    def failed(
        cls, kind: str, target: str, exc: BaseException,
    ) -> Fetched[list[dict[str, Any]]]:
        """Record a failed read of a list section."""
        return Fetched(entries=[], degraded=degraded_marker(kind, target, exc))


async def gather_sections(
    **sections: Awaitable[Fetched[Any]],
) -> tuple[dict[str, Fetched[Any]], list[dict[str, str]]]:
    """Await every section concurrently AND return the markers already collected.

    The collection point and the await point are the same call, so a section that reaches
    the answer cannot skip the declaration. That is deliberate: the previous shape awaited
    eight sections and unwrapped one, which is how seven of them kept swallowing outages
    long after the mechanism to declare them existed (AF-6…AF-8).

    The annotation carries the other half of the guarantee — pyright rejects a reader that
    still returns a bare list at the argument, before any test runs.
    """
    names = list(sections)
    results = await asyncio.gather(*(sections[name] for name in names))
    fetched = {name: cast("Fetched[Any]", result) for name, result in zip(names, results, strict=True)}
    return fetched, [f.degraded for f in fetched.values() if f.degraded]
