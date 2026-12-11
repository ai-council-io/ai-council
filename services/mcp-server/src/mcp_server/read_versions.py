"""Which version of a knowledge entry THIS session last read or wrote — the guard on a whole-field write.

What it cannot do, first:
- It lives on the MCP connection (``incoming_connection()``), so it dies with it: after mcp-server
  restarts, or on a transport with no session (MCP 2026-07-28 over HTTP), nothing is remembered and
  a write goes out unchecked — the receipt says so (`checked_against="nothing"` and why).
- It counts as "read" only what reached this connection: ``get_knowledge`` and this session's own
  successful ``update_knowledge``. Hook deliveries go to the agent by another road and excerpts from
  ``brief_me_on`` are not the entry, so neither counts.
- It guards MCP ``update_knowledge``, ``store_knowledge_files`` and ``store_knowledge``'s rewrite by
  title (the last one keyed by (type, title), since that write names no address). REST and UI writers
  reach the graph without it.

A write that replaces a field whole (``content``, ``title``, ``tags``, ``affected_patterns``,
``format``) is sent with the hash this session read as ``expected_content_hash`` when the caller gave
none, so graph-service's compare-and-set refuses it if anybody wrote since — the hash covers every
one of those fields (``ai_council_shared.content_hash.knowledge_content_hash``). A refusal does NOT
count as a read: the confirmation is a repeat carrying the current hash, which is a deliberate act.
Defect and owner's requirement: ``knowledge/note/bf68d547d1864a81b6a9ad360f004b32``.
"""

from __future__ import annotations

import weakref
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal

from mcp_server.incoming import incoming_connection
from mcp_server.tools.formatters import assembled_badge
from mcp_server.xml_text import xml_attr, xml_text

if TYPE_CHECKING:
    import httpx

    from mcp_server.gateway_client import AsyncHTTPClient

#: What a write was checked against, as its receipt names it.
Basis = Literal["your_hash", "your_read", "this_call_read", "nothing"]

#: The fields whose write replaces the stored value whole.
WHOLE_FIELDS = ("content", "title", "tags", "affected_patterns", "format")


@dataclass(frozen=True)
class Seen:
    """The version of one entry a session holds, and what it knew of its fields (None = unknown)."""

    content_hash: str
    title: str | None = None
    tags: tuple[str, ...] | None = None
    patterns: tuple[str, ...] | None = None
    fmt: str | None = None
    chars: int | None = None
    written_here: bool = False


@dataclass(frozen=True)
class Guard:
    """The expectation one update carries, and why."""

    expected: str
    basis: Basis
    #: For ``basis == "nothing"`` on a whole-field write: why nothing was compared.
    unchecked: str = ""
    #: The version this session held when the guard was chosen — for the refusal's comparison.
    seen: Seen | None = None
    #: The version THIS CALL'S read composed the body over, when the caller gave no expectation
    #: (HK-7.31). It holds the compare-and-set and nothing else: it is not proof that the caller read
    #: the entry, so it never promotes a provisional draft.
    composed: str = ""
    #: The entry this expectation is about, when the call named no address (a store by title): the
    #: refusal is rendered from this entry, so the reader is told what moved (HK-7.31).
    entry_fqn: str = ""


def _key(project_id: str, fqn: str) -> tuple[str, str]:
    return project_id, fqn.rsplit("::", 1)[-1]


def _title_key(project_id: str, entry_type: str, title: str) -> tuple[str, str, str]:
    """What a title-matched write matches on: the slot the upsert branches by (AF-111, HK-7.31)."""
    return project_id, entry_type.casefold(), title


def _tuple(value: object) -> tuple[str, ...] | None:
    return tuple(str(v) for v in value) if isinstance(value, list) else None


def seen_from_entry(data: dict[str, Any]) -> Seen | None:
    """What a ``get_knowledge`` answer shows of the entry; None without a stored hash."""
    content_hash = str(data.get("content_hash") or "")
    if not content_hash:
        return None
    return Seen(
        content_hash=content_hash,
        title=str(data.get("title", "")),
        tags=_tuple(data.get("tags")),
        patterns=_tuple(data.get("affected_patterns")),
        fmt=str(data.get("format") or "markdown"),
        chars=len(str(data.get("content", ""))),
    )


@dataclass
class ReadVersions:
    """Per connection: entry → the version this session holds. Keyed by the SDK ``Connection``."""

    _by_connection: weakref.WeakKeyDictionary[Any, dict[tuple[str, str], Seen]] = field(
        default_factory=weakref.WeakKeyDictionary,
    )
    #: The same, by what `store_knowledge` keys on — (project, type, title) → (fqn, the version read).
    #: A title match is an edit, and this is the only way to know which version of which entry the
    #: session read before the write picks the entry by its title (HK-7.31). The fqn rides along so a
    #: refusal can say what moved, since the call never named an address.
    _by_title: weakref.WeakKeyDictionary[Any, dict[tuple[str, str, str], tuple[str, Seen]]] = field(
        default_factory=weakref.WeakKeyDictionary,
    )

    def remember(self, project_id: str, fqn: str, seen: Seen | None) -> None:
        connection = incoming_connection()
        if connection is None or seen is None:
            return
        self._by_connection.setdefault(connection, {})[_key(project_id, fqn)] = seen

    def remember_by_title(
        self, project_id: str, entry_type: str, title: str, fqn: str, seen: Seen | None,
    ) -> None:
        """The read of one entry, also under the (type, title) a title-matched write is found by."""
        self.remember(project_id, fqn, seen)
        connection = incoming_connection()
        if connection is None or seen is None or not entry_type or not title:
            return
        self._by_title.setdefault(connection, {})[_title_key(project_id, entry_type, title)] = (fqn, seen)

    def held(self, project_id: str, fqn: str) -> Seen | None:
        connection = incoming_connection()
        if connection is None:
            return None
        return self._by_connection.get(connection, {}).get(_key(project_id, fqn))

    def held_by_title(self, project_id: str, entry_type: str, title: str) -> tuple[str, Seen] | None:
        connection = incoming_connection()
        if connection is None:
            return None
        return self._by_title.get(connection, {}).get(_title_key(project_id, entry_type, title))


#: One per process, holding nothing of its own: every value sits under the connection that put it.
READ_VERSIONS = ReadVersions()


def choose_guard(
    project_id: str, fqn: str, *, sent: dict[str, object], caller_hash: str, read_hash: str,
) -> Guard:
    """The ``expected_content_hash`` this update carries (``""`` for none) and what it rests on.

    A write that replaces a field whole is checked against, in order: the caller's own hash, the
    version this session holds, the read this call made to compose the body. A write that only
    composes the body (``append_content`` / ``old_text``) is checked against that read alone: it
    was built over the current body, and a caller's older hash would refuse a write that loses
    nothing (decision ``knowledge/decision/07df752b741446399523d91c3483e2a5``).
    """
    whole = any(name in sent for name in WHOLE_FIELDS) and not (read_hash and _only_body(sent))
    if not whole:
        # HK-7.31, AF-111: the body was composed over the read this call made, so that read holds the
        # compare-and-set. It may NOT stand as the caller's expectation — the caller never saw those
        # bytes, and a provisional draft promoted on them is a draft nobody reviewed. When the session
        # HELD exactly this version, the same hash is both: it proves the read and loses nothing.
        held = READ_VERSIONS.held(project_id, fqn)
        if read_hash and held is not None and held.content_hash == read_hash:
            return Guard(read_hash, "your_read", seen=held)
        return Guard("", "this_call_read" if read_hash else "nothing", composed=read_hash)
    held = READ_VERSIONS.held(project_id, fqn)
    if caller_hash:
        return Guard(caller_hash, "your_hash", seen=held)
    if held is not None:
        return Guard(held.content_hash, "your_read", seen=held)
    if read_hash:
        return Guard(read_hash, "this_call_read")
    reason = (
        "this connection has no MCP session, so no read of the entry can be remembered"
        if incoming_connection() is None
        else "this session did not read the entry before writing it"
    )
    return Guard("", "nothing", unchecked=reason)


def _only_body(sent: dict[str, object]) -> bool:
    """The only whole field sent is a body this call composed itself."""
    return [name for name in WHOLE_FIELDS if name in sent] == ["content"]


def guard_for_a_store_by_title(
    project_id: str, entry_type: str, title: str, *, caller_hash: str,
) -> Guard | None:
    """The expectation a ``store_knowledge`` carries for the entry its title would rewrite (HK-7.31).

    ``None`` when there is nothing to compare with — the caller named no version and this session read
    no entry under that (type, title) — so the write goes out unguarded, exactly as before, and a
    create is unaffected either way: the expectation is about an entry that exists.
    """
    held = READ_VERSIONS.held_by_title(project_id, entry_type, title)
    if caller_hash:
        return Guard(caller_hash, "your_hash", seen=held[1] if held else None,
                     entry_fqn=held[0] if held else "")
    if held is not None:
        return Guard(held[1].content_hash, "your_read", seen=held[1], entry_fqn=held[0])
    return None


def remember_write(
    project_id: str, fqn: str, guard: Guard, sent: dict[str, object], result: dict[str, Any],
) -> None:
    """After a write the store confirmed: the session holds the version it just wrote."""
    content_hash = str(result.get("content_hash") or "")
    if not content_hash:
        return
    before = READ_VERSIONS.held(project_id, fqn) or guard.seen or Seen(content_hash)
    content = sent.get("content")
    patterns = sent.get("affected_patterns")
    READ_VERSIONS.remember(project_id, fqn, replace(
        before,
        content_hash=content_hash,
        title=str(result.get("title", before.title or "")),
        tags=_tuple(result.get("tags")) or before.tags,
        patterns=_tuple(patterns) if patterns is not None else before.patterns,
        fmt=str(result.get("format") or before.fmt or "markdown"),
        chars=len(content) if isinstance(content, str) else before.chars,
        written_here=True,
    ))


def checked_attr(guard: Guard) -> str:
    """The receipt's account of what the write was compared with."""
    attr = f' checked_against="{guard.basis}"'
    if guard.unchecked:
        attr += f' unchecked="{xml_attr(guard.unchecked)}"'
    return attr


async def stale_read_report(
    client: AsyncHTTPClient, project_id: str, fqn: str, guard: Guard, exc: httpx.HTTPStatusError,
) -> str | None:
    """The refusal of a write checked against this session's read, or None for any other refusal.

    Only a stale compare-and-set (409 ``aborted``) on a ``your_read`` guard is this session's
    case; everything else keeps the tool's ordinary rendering. The entry is read again here to say
    what moved — that read is NOT remembered, so a plain repeat is refused again.
    """
    if guard.basis != "your_read" or not _is_stale_write(exc):
        return None
    current = await client.get_knowledge(project_id, fqn)
    if current.get("error"):
        return None
    return changed_since_read(fqn, guard, current)


def _is_stale_write(exc: httpx.HTTPStatusError) -> bool:
    if exc.response.status_code != 409:  # noqa: PLR2004
        return False
    try:
        detail = exc.response.json().get("detail")
    except ValueError:
        return False
    return isinstance(detail, dict) and detail.get("error") == "aborted"


def changed_since_read(fqn: str, guard: Guard, current: dict[str, Any]) -> str:
    """The refusal a session reads when the entry moved after the version it holds.

    ``current`` is the entry as it stands now, read after the store refused.
    """
    seen = guard.seen
    now = seen_from_entry(current) or Seen("")
    by_self = seen is not None and seen.written_here
    when = str(current.get("updated_at") or "")
    lines = [
        f'<knowledge_conflict kind="changed_since_your_read" fqn="{xml_attr(fqn)}" '
        f'your_version="{xml_attr(seen.content_hash if seen else "")}" '
        f'current_version="{xml_attr(now.content_hash)}"'
        + (f' last_written="{xml_attr(when)}"' if when else "") + ">",
        "  This entry was changed after the version this session "
        + ("last wrote" if by_self else "read")
        + (f" — last written {xml_text(when)}" if when else "") + ". Nothing was written.",
    ]
    lines.extend(f"  {xml_text(line)}" for line in _differences(seen, now, assembled_badge(current)))
    lines.extend([
        "  Read it again with get_knowledge to see the other change, and redo your edit over it. "
        "To overwrite it anyway, repeat this call with "
        f'expected_content_hash="{xml_attr(now.content_hash)}" — that is the confirmation.',
        "</knowledge_conflict>",
    ])
    return "\n".join(lines)


def _differences(seen: Seen | None, now: Seen, badge: str) -> list[str]:
    """What moved between the held version and the current one, for the fields both sides know."""
    if seen is None:
        return ["Your expected_content_hash is not the entry's current version."]
    found: list[str] = []
    if seen.chars is not None and now.chars is not None and seen.chars != now.chars:
        found.append(f"Body: {seen.chars} → {now.chars} characters.")
    if seen.title is not None and seen.title != now.title:
        # AF-232: a printed title carries the mark that a merge built the entry.
        found.append(f"Title: now «{now.title}»{badge}.")
    found.extend(_set_change("Tags", seen.tags, now.tags))
    found.extend(_set_change("Anchors (affected_patterns)", seen.patterns, now.patterns))
    if seen.fmt is not None and seen.fmt != now.fmt:
        found.append(f"Format: {seen.fmt} → {now.fmt}.")
    if not found:
        found.append("The body changed in place (same length, same title, tags and anchors).")
    return found


def _set_change(name: str, before: tuple[str, ...] | None, after: tuple[str, ...] | None) -> list[str]:
    if before is None or after is None:
        return []
    added = [t for t in after if t not in before]
    removed = [t for t in before if t not in after]
    if not added and not removed:
        return []
    parts = ([f"added {', '.join(added)}"] if added else []) + (
        [f"removed {', '.join(removed)}"] if removed else []
    )
    return [f"{name}: {'; '.join(parts)}."]


__all__ = [
    "READ_VERSIONS",
    "WHOLE_FIELDS",
    "Guard",
    "ReadVersions",
    "Seen",
    "changed_since_read",
    "checked_attr",
    "choose_guard",
    "guard_for_a_store_by_title",
    "remember_write",
    "seen_from_entry",
    "stale_read_report",
]
