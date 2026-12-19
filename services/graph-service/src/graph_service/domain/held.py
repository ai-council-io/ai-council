"""The held state of a knowledge entry: saved, but not knowledge until its line is established (HK-D25).

Council never refuses a new entry and never takes a branch from another session. When the writing
session's line was not measured and the entry is tied to code, written by a person who codes elsewhere,
the system cannot tell which line the claim is true on. The entry is then HELD: written, kept, never
deleted — and not delivered by hooks nor counted as knowledge by a listing, until the system establishes
its line (a measured rewrite, or the knowledge review).

Its own name, deliberately. Draft Mode (`is_draft`) is "a person authoring privately"; the provisional
layer (`provisional_until`) is "a machine wrote this and nobody checked it"; held is "the line is not
established". One name for two of these would make one state's exit clear the other.

The reason is the state: the PRESENCE of `held_reason` marks an entry held, so there is no second
boolean to fall out of step with it, and an entry that is held always says why.

A hold can be CONDITIONAL: "hold it if it turns out tied to code". Whether it is tied is the graph's answer and
only the write has it, so the write settles the hold (`settled_hold`): stamped before the links are written,
released when the entry bound no code and named no file.

A hold BETWEEN LINES carries the lines Council offered (`held_lines`): what the session read pulled the entry to
branches neither of which sees the other, and its agent may choose one of them — only one of them (HK-D25, third
amendment; the move with `chosen_line` judges it). Only such a hold has lines; it is lifted by the choice.

A hold by the TABLE (the writer's line unmeasured, the person coding elsewhere) carries the lines that person's working
trees reported on (`held_author_lines`): HK-D25 resolves it by the knowledge review — on the default line first, then
on «one of the person's measured lines» — and the gateway's memo of readings is long gone by then. They are not lines
an agent may choose: this hold is the system's to resolve. Every release takes them away with the hold.

Beside the hold lives one more fact from the same rule: `line_unmeasured`, why the writer's line was not measured.
It is a mark, not a layer — the entry is delivered as usual — and readers show it (HK-D25 rule 8).

A held entry is also lifted by the same title written again from a session whose line IS established
(`line_established`): its parking place is no claim about a line, so the write places it on the writer's branch and
lifts the hold and the mark together (`RELEASE_BY_LINE_CYPHER`; the write road is `entries._write_over_found`).

What this module does NOT decide: WHEN an entry is held (that is the writer's rule — mcp-server, HK-D25's
table), nor the knowledge review's verdict on one. It also has no expiry: holding is not a lapse, and nothing here
or in the expired-draft archival removes a held entry.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from graph_service.domain.knowledge.project_scope import PlacementEvidence
from graph_service.domain.provenance import BASIS_CITED, Citation
from graph_service.domain.provisional import provisional_stamp

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

__all__ = [
    "HELD_AT", "HELD_AUTHOR_LINES", "HELD_COLUMNS", "HELD_LINES", "HELD_REASON", "HOLD_RELEASED", "LINE_UNMEASURED",
    "RELEASED_FROM",
    "RELEASE_BY_LINE_CYPHER", "RELEASE_HELD_CYPHER", "EntryLayer", "held_filter", "held_lines", "held_props",
    "held_stamp", "line_established", "settled_hold", "tied_to_code",
]

#: Why the entry is held, in words a person reads. Its presence is what marks the entry held.
HELD_REASON = "held_reason"

#: When the entry was held (ISO-8601).
HELD_AT = "held_at"

#: The lines a hold between lines offers its agent to choose from (a JSON list); absent on every other hold.
HELD_LINES = "held_lines"

#: The lines the writer's working trees reported on, kept with a hold by the table for the review (a JSON list).
HELD_AUTHOR_LINES = "held_author_lines"

#: The columns a read of ``k`` returns about holding — what `held_props` reads back; each absent on an entry not held.
HELD_COLUMNS = (
    f"k.{HELD_REASON} AS {HELD_REASON}, k.{HELD_AT} AS {HELD_AT}, k.{HELD_LINES} AS {HELD_LINES}, "
    f"k.{HELD_AUTHOR_LINES} AS {HELD_AUTHOR_LINES}, "
)

#: Why the writer's line was not measured, in words a person reads. Its presence is the mark.
LINE_UNMEASURED = "line_unmeasured"

#: Releases a conditional hold the write found unneeded. Only the hold: the mark stays.
RELEASE_HELD_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn}) REMOVE k.held_reason, k.held_at, k.held_lines, k.held_author_lines"
)

#: Releases a hold a write from an established line resolved — and the mark: the body is now that writer's.
RELEASE_BY_LINE_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn}) "
    "REMOVE k.held_reason, k.held_at, k.held_lines, k.held_author_lines, k.line_unmeasured"
)

#: The write's answer: a write from an established line released the held entry it found by title.
HOLD_RELEASED = "hold_released"

#: The write's answer: the branches the released entry was parked on before the write placed it.
RELEASED_FROM = "released_from"


def held_stamp(
    reason: str, at: str, lines: tuple[str, ...] = (), author_lines: tuple[str, ...] = (),
) -> dict[str, str]:
    """Properties marking a new entry held for ``reason``, with the ``lines`` it offers and the ``author_lines`` the
    review checks it on; none for a blank reason.

    A blank reason writes nothing rather than an empty property: presence is the state, and a held entry
    that cannot say why would be a state nobody can act on. Lines without a hold are not written either.
    """
    reason = reason.strip()
    if not reason:
        return {}
    stamp = {HELD_REASON: reason, HELD_AT: at}
    for key, names in ((HELD_LINES, lines), (HELD_AUTHOR_LINES, author_lines)):
        kept = [name for name in names if name]
        if kept:
            stamp[key] = json.dumps(kept)
    return stamp


def held_lines(value: object) -> list[str]:
    """A list of lines as a stored property holds it (a JSON list in a string, or a list); none when absent."""
    if isinstance(value, str) and value:
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return []
    return [str(line) for line in value if line] if isinstance(value, list) else []


def held_filter(include_held: bool) -> str:
    """Cypher predicate keeping held entries out of a read, or ``""`` when the caller asked for them.

    Asking widens the result rather than inverting it, as `provisional_filter` does. No parameter to bind.
    """
    return "" if include_held else f"k.{HELD_REASON} IS NULL"


def held_props(row: Mapping[str, object]) -> dict[str, object]:
    """What a read of ``row`` tells its reader about holding: the reason, its moment, the offered lines and the
    author's lines, or nothing.

    An entry that is not held carries no key, so an empty reason never reads as one; a hold without either list
    carries no key for it.
    """
    reason = row.get(HELD_REASON)
    if not reason:
        return {}
    props: dict[str, object] = {HELD_REASON: str(reason), HELD_AT: str(row.get(HELD_AT) or "")}
    for key in (HELD_LINES, HELD_AUTHOR_LINES):
        names = held_lines(row.get(key))
        if names:
            props[key] = names
    return props


@dataclass(frozen=True)
class EntryLayer:
    """Which layer outside trusted knowledge a NEW entry is written into — none by default.

    ``provisional``: a machine wrote it and nobody checked it (AM-6.1). ``held_reason``: its line is not
    established, and why (HK-D25). A write into either layer never takes the upsert-by-title road: it must not
    change an entry that is already knowledge.
    """

    provisional: bool = False
    held_reason: str = ""
    #: Hold only if the new entry turns out tied to code — a pattern bound an entity, or it names files.
    hold_only_if_bound: bool = False
    #: Why the writer's line was not measured — a mark on the entry, not a layer; "" when it was.
    line_unmeasured: str = ""
    #: The lines a hold between lines offers its agent to choose from; written only with ``held_reason``.
    held_lines: tuple[str, ...] = ()
    #: The lines the writer's working trees reported on — the review's to check, not the agent's to choose; written
    #: only with ``held_reason``.
    held_author_lines: tuple[str, ...] = ()

    @property
    def outside_trusted(self) -> bool:
        """Whether this write must stay beside existing knowledge rather than write over it.

        A conditional hold does not: a rewrite by title edits an entry that is already there, and the writer's line
        judges that edit (HK-D25 rule 6), not the hold a NEW entry would have taken.
        """
        held = bool(self.held_reason.strip()) and not self.hold_only_if_bound
        return self.provisional or held

    def stamp(self, at: str) -> dict[str, str]:
        """The properties this layer puts on a new entry's node, written at ``at`` (ISO-8601)."""
        stamp = provisional_stamp(datetime.fromisoformat(at)) if self.provisional else {}
        mark = self.line_unmeasured.strip()
        held = held_stamp(self.held_reason, at, self.held_lines, self.held_author_lines)
        return {**stamp, **held, **({LINE_UNMEASURED: mark} if mark else {})}


def line_established(layer: EntryLayer, anchors: Sequence[object] | None) -> bool:
    """Whether a write states an established line: anchors from the writer rule, and no "not measured" mark.

    Anchors without the mark come from a measured line or from the one line of what the session read (HK-D25's
    order of evidence). A held or provisional write establishes nothing, whatever it carries.
    """
    unestablished = layer.line_unmeasured.strip() or layer.held_reason.strip() or layer.provisional
    return bool(anchors) and not unestablished


def tied_to_code(linked: int, citation: Citation) -> bool:
    """Whether a new entry is tied to code (HK-D25): a pattern bound an entity, or its author named files."""
    return linked > 0 or (bool(citation) and citation.basis == BASIS_CITED)


async def settled_hold(repo: Neo4jRepository, fqn: str, layer: EntryLayer, props: Mapping[str, object], *,
                       evidence: PlacementEvidence) -> dict[str, object]:
    """Settle a new entry's hold and scope once its ties to code are known.

    ``props`` are the ones the node was written with. A conditional hold on an entry tied to nothing is released in
    its own statement — the window before it is "held", the side on which nobody is served a claim too early.
    """
    held = held_props(props)
    if held and layer.hold_only_if_bound and not evidence.code_bound:
        await repo.query(RELEASE_HELD_CYPHER, fqn=fqn)
        held = {}
    mark = props.get(LINE_UNMEASURED)
    if mark and not held and not layer.provisional and not props.get("is_draft") and evidence.allows_project_scope:
        await repo.query("MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.project_knowledge = true", fqn=fqn)
    return {**held, **({LINE_UNMEASURED: str(mark)} if mark else {})}


#: A trusted write: no layer outside knowledge.
TRUSTED = EntryLayer()
