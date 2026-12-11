"""Why X was chosen, as graph data rather than prose (AM-9.3.a).

A decision's rationale lives in entry bodies today, which means it cannot be asked for. This
makes it edge context, in the roadmap's own words:

    (KnowledgeEntry)-[:CHOSE    {reason, valid_from, valid_until}]->(Option {name})
    (KnowledgeEntry)-[:REJECTED {reason, valid_from, valid_until}]->(Option {name})

An `Option` gets its own label because the road not taken has no code by definition — pointing
at an entity that does not exist would be the wrong shape for the common case.

## This block is first because supersession here is explicit (ADR-063)

`valid_until` is exercised on edges whose retirement is something the AUTHOR states. Nothing is
inferred from a diff, so none of AM-9.2's machinery is needed yet. Failure is safe: not
recording that you supersede leaves "no data", never "wrong data".

Per ADR-063(a) these edges carry no branch dimension — their history is the history of one line.

## Two absences that must stay distinguishable

* A **choice** without a reason is refused. The reason is the entire point; without it this is
  prose with extra steps.
* A **rejected option** without a reason is accepted, because demanding one for every rejection
  invites junk reasons — but it renders as `NO_REASON_RECORDED` rather than as a blank. Same
  lesson as AM-10.1's `recorded`: "said nothing" and "nothing to say" are different facts, and a
  blank in an answer reads as the second when it is the first.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from ai_council_shared.graph_labels import base_entity_mark

from graph_service.domain.drafts import delivery_visibility_filter
from graph_service.domain.knowledge.revision_select import TEXT_BY_ADDRESS
from graph_service.domain.visibility import ReadScope

if TYPE_CHECKING:
    from graph_service.repository import GraphQuery

__all__ = [
    "NO_REASON_RECORDED",
    "DecisionRationale",
    "OptionChoice",
    "RationaleError",
    "build_rationale",
    "explain_choice",
    "explain_option",
    "parse_rationale_payload",
    "summarise_option_rows",
    "supersede_choice",
]

#: Rendered in place of a blank reason. A blank would read as "no reason applies"; this says
#: "nobody wrote one down", which is what actually happened.
NO_REASON_RECORDED = "(no reason recorded)"


class RationaleError(Exception):
    """A rationale that would answer questions wrongly if stored."""


def _key(name: str) -> str:
    """Comparison key for an option name: `Temporal` and ` temporal ` are one option."""
    return name.strip().lower()


@dataclass(frozen=True)
class OptionChoice:
    """One end of the rationale: an option, why, and when that was true."""

    name: str
    reason: str
    valid_from: str
    valid_until: str | None = None

    def edge_properties(self) -> dict[str, Any]:
        """Exactly what the writer persists on the edge.

        An OPEN interval stores no `valid_until` at all rather than a null: a stored null and
        an absent property read the same in Cypher, and keeping the property absent means a
        query for "currently valid" can test existence instead of comparing to null.
        """
        props: dict[str, Any] = {
            "reason": self.reason,
            "valid_from": self.valid_from,
        }
        if self.valid_until is not None:
            props["valid_until"] = self.valid_until
        return props

    @property
    def displayed_reason(self) -> str:
        return self.reason.strip() or NO_REASON_RECORDED


@dataclass(frozen=True)
class DecisionRationale:
    """A chosen option, the alternatives rejected alongside it, and whether it still holds."""

    chosen: OptionChoice
    rejected: tuple[OptionChoice, ...] = ()
    superseded_by: str | None = None

    @property
    def is_current(self) -> bool:
        return self.chosen.valid_until is None


def build_rationale(
    chosen: str,
    reason: str,
    rejected: Sequence[tuple[str, str]],
    at: str,
) -> DecisionRationale:
    """Validate and assemble a rationale, or raise `RationaleError` naming the problem.

    ``rejected`` is a sequence of ``(name, reason)``. The result is sorted by option name so a
    stored answer is stable between runs — an explanation that reorders is one nobody can diff.
    """
    if not chosen.strip():
        raise RationaleError("the chosen option has no name")
    if not reason.strip():
        raise RationaleError(
            f"the choice of {chosen.strip()!r} has no reason — the reason is the point of "
            "recording it at all",
        )

    chosen_key = _key(chosen)
    seen: dict[str, str] = {}
    entries: list[OptionChoice] = []
    for name, why in rejected:
        if not name.strip():
            raise RationaleError("a rejected option has no name")
        key = _key(name)
        if key == chosen_key:
            raise RationaleError(
                f"{name.strip()!r} is listed as both chosen and rejected — stored as data "
                "that contradiction would be answered back as one",
            )
        if key in seen:
            raise RationaleError(
                f"{name.strip()!r} is rejected twice, with different reasons "
                f"({seen[key]!r} and {why!r}) — merging them silently would drop one",
            )
        seen[key] = why
        entries.append(OptionChoice(name=name.strip(), reason=why.strip(), valid_from=at))

    return DecisionRationale(
        chosen=OptionChoice(name=chosen.strip(), reason=reason.strip(), valid_from=at),
        rejected=tuple(sorted(entries, key=lambda entry: _key(entry.name))),
    )


def supersede_choice(
    rationale: DecisionRationale, at: str, by: str,
) -> DecisionRationale:
    """Close the rationale's validity interval. Idempotent; never rewrites history.

    ``valid_from`` is left untouched — a superseded decision was still made when it was made,
    and moving that would destroy the only record of it.

    A second call is a no-op: supersession happened once, and letting a later call move the
    instant would make the record depend on how many times someone asked.
    """
    if not rationale.is_current:
        return rationale
    if at < rationale.chosen.valid_from:
        raise RationaleError(
            f"cannot supersede at {at} — that is before the choice was made "
            f"({rationale.chosen.valid_from}), which would invert the interval",
        )
    return DecisionRationale(
        chosen=replace(rationale.chosen, valid_until=at),
        rejected=tuple(replace(entry, valid_until=at) for entry in rationale.rejected),
        superseded_by=by,
    )


def explain_choice(rationale: DecisionRationale) -> str:
    """The human-readable answer to "why X".

    A superseded rationale says so first. Presenting a retired decision as the current one is
    the most damaging thing this function could do — the reader would act on it.
    """
    lines: list[str] = []
    if not rationale.is_current:
        lines.append(
            f"This choice is no longer current (superseded "
            f"{rationale.superseded_by or 'without a named successor'} "
            f"at {rationale.chosen.valid_until}).",
        )
    lines.append(f"Chose {rationale.chosen.name}: {rationale.chosen.displayed_reason}")
    for entry in rationale.rejected:
        lines.append(f"Rejected {entry.name}: {entry.displayed_reason}")
    return "\n".join(lines)


def parse_rationale_payload(payload: str, at: str) -> DecisionRationale | None:
    """Parse the wire form of a rationale, or ``None`` when there is none.

    Shape (JSON, following `cited_files`' idiom on the same request rather than inventing a
    second convention)::

        {"chosen": {"name": "...", "reason": "..."},
         "rejected": [{"name": "...", "reason": "..."}]}

    Absence is the cheap default — almost every entry has no rationale — but a MALFORMED
    payload is REFUSED. The author meant to record something; dropping it silently loses their
    work and they discover it months later, when the graph cannot answer a question they
    believe they already answered.

    ``at`` is stamped by the SERVER. A caller-supplied `valid_from` would let anyone backdate
    history, so any such key in the payload is ignored.
    """
    text = (payload or "").strip()
    if not text or text == "null":
        return None
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise RationaleError(f"the rationale is not valid JSON: {exc}") from exc
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise RationaleError(
            f"the rationale must be a JSON object, got {type(raw).__name__}",
        )
    if not raw:
        return None

    chosen = raw.get("chosen")
    rejected_raw = raw.get("rejected") or []
    if not isinstance(chosen, dict) or not str(chosen.get("name") or "").strip():
        raise RationaleError(
            "the rationale names no chosen option — \"we rejected these\" with nothing "
            "chosen cannot answer \"why X\"",
        )
    if not isinstance(rejected_raw, list):
        raise RationaleError("`rejected` must be a JSON array")

    rejected: list[tuple[str, str]] = []
    for item in rejected_raw:
        if not isinstance(item, dict):
            raise RationaleError(
                f"each rejected alternative must be an object with a name, got "
                f"{type(item).__name__}",
            )
        rejected.append((str(item.get("name") or ""), str(item.get("reason") or "")))

    # Straight through `build_rationale` so parsing cannot become a second, laxer door into
    # the same data.
    return build_rationale(
        chosen=str(chosen.get("name") or ""),
        reason=str(chosen.get("reason") or ""),
        rejected=rejected,
        at=at,
    )


#: Writes the rationale as edges. `MERGE` on the option so the same name is one node per
#: project — two decisions weighing `Temporal` point at the same option, which is what makes
#: "what else was Temporal considered for" answerable later.
#:
#: The edges are REPLACED, not appended: an entry has one current rationale, and re-storing it
#: must not accumulate contradictory choices. History lives in `valid_until` on superseded
#: edges, which supersession writes deliberately (AM-9.3.a) — not in leftovers from a rewrite.
#:
#: Replaced in ONE statement (ADR-193): the current edges go and the new ones are written in the
#: same transaction, so `why_was_chosen` answers with the old rationale or the new one, never
#: with none — and a write that fails halfway leaves the old one whole. Until 2026-10-01 it was a
#: clear, then one statement per option.
#:
#: bare-write: `:Option` has no fqn and nothing looks one up by it: found by (project_id, name), and a
#: project holds a handful, so no fqn index would serve it.
WRITE_RATIONALE_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn}) "
    "CALL (k) { MATCH (k)-[old:CHOSE|REJECTED]->() WHERE old.valid_until IS NULL DELETE old } "
    "UNWIND $options AS option "
    "MERGE (o:Option {project_id: $pid, name: option.name}) "
    # Born with :Entity: project reads and the purge reach nodes through Entity(project_id).
    "SET o:Entity "
    + base_entity_mark("o")
    + "FOREACH (_ IN CASE WHEN option.kind = 'CHOSE' THEN [1] ELSE [] END | "
    "CREATE (k)-[r:CHOSE]->(o) SET r += option.props) "
    "FOREACH (_ IN CASE WHEN option.kind = 'REJECTED' THEN [1] ELSE [] END | "
    "CREATE (k)-[r:REJECTED]->(o) SET r += option.props) "
    "RETURN count(o) AS written"
)

READ_RATIONALE_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn})-[r:CHOSE|REJECTED]->(o:Option) "
    "RETURN type(r) AS kind, o.name AS name, r.reason AS reason, "
    "r.valid_from AS valid_from, r.valid_until AS valid_until "
    "ORDER BY kind, o.name"
)


async def write_rationale(
    repo: GraphQuery, entry_fqn: str, project_id: str, rationale: DecisionRationale,
) -> None:
    """Persist a rationale's edges, replacing any current ones for this entry, in one statement."""
    options = [
        {"kind": "CHOSE", "name": rationale.chosen.name, "props": rationale.chosen.edge_properties()},
        *(
            {"kind": "REJECTED", "name": entry.name, "props": entry.edge_properties()}
            for entry in rationale.rejected
        ),
    ]
    await repo.query(WRITE_RATIONALE_CYPHER, fqn=entry_fqn, pid=project_id, options=options)


async def read_rationale(repo: GraphQuery, entry_fqn: str) -> dict[str, Any] | None:
    """Read an entry's rationale back, or ``None`` when it has none.

    Returns the CURRENT choice plus its rejected siblings, and reports superseded edges
    separately under ``history`` — a retired choice presented as the current one is the answer
    a reader would act on wrongly.
    """
    rows = await repo.query(READ_RATIONALE_CYPHER, fqn=entry_fqn)
    if not rows:
        return None

    current_chosen: dict[str, Any] | None = None
    current_rejected: list[dict[str, Any]] = []
    history: list[dict[str, Any]] = []
    for row in rows:
        item = {
            "name": str(row.get("name") or ""),
            "reason": str(row.get("reason") or ""),
            "valid_from": row.get("valid_from"),
            "valid_until": row.get("valid_until"),
        }
        if row.get("valid_until"):
            history.append({**item, "kind": str(row.get("kind") or "").lower()})
        elif str(row.get("kind") or "") == "CHOSE":
            current_chosen = item
        else:
            current_rejected.append(item)

    return {
        "chosen": current_chosen,
        "rejected": current_rejected,
        "history": history,
        "is_current": current_chosen is not None,
    }


#: Every visibility term, not the two that happened to be remembered. This query
#: carried `deleted_at` and `archived_at` and neither the provisional expiry nor
#: the draft filter, so "why was Temporal chosen" could answer out of an unadopted
#: machine draft or another user's private one — while `ExplainOptionRequest.
#: caller_user_id`, the field that decides it, sat on the request unused.
_DELIVERY_FILTER = delivery_visibility_filter("k")

#: Finds every decision that weighed an option, by NAME. Case-insensitive, because `Temporal`
#: and `temporal` are one option to a reader — the same normalisation `build_rationale` uses
#: when refusing chosen-and-rejected.
EXPLAIN_OPTION_CYPHER = (
    # The edge is ``weighed``, not ``r``: the text's choice binds ``r`` inside (``revision_select``), and Neo4j
    # refuses a name a nested subquery shadows.
    "MATCH (k:KnowledgeEntry {project_id: $pid})-[weighed:CHOSE|REJECTED]->(o:Option) "
    "WHERE toLower(o.name) = toLower($option) "
    f"AND {_DELIVERY_FILTER} "
    f"WITH k, weighed, o, {TEXT_BY_ADDRESS} AS text "
    "RETURN k.fqn AS entry_fqn, text.title AS title, type(weighed) AS kind, "
    "weighed.reason AS reason, weighed.valid_from AS valid_from, weighed.valid_until AS valid_until, "
    "o.name AS stored_name "
    "ORDER BY weighed.valid_from DESC, text.title"
)

#: The decision is named by the text :data:`EXPLAIN_OPTION_CYPHER` chooses for this scope — the head: the request
#: (``ExplainOptionRequest``) carries no reader's line, and a decision's CHOSE/REJECTED edges have no branch
#: dimension (ADR-063(a)), so nothing here narrows by branch either.
_NO_LINE = ReadScope(unfiltered_reason="why_was_chosen carries no reader's line (ADR-063(a))")


def summarise_option_rows(
    rows: Sequence[dict[str, Any]], option: str,
) -> dict[str, Any]:
    """Turn edge rows into the answer to "why was X chosen".

    Splits three ways rather than two. `chosen_by` and `rejected_by` are both wanted — "why NOT
    Kafka" is the question people actually ask as often as "why Temporal" — and a SUPERSEDED
    edge goes to `history`, never to either, because a retired choice presented as current is
    the answer a reader would act on wrongly.

    An empty result is a STATED absence: "nobody recorded a decision about X" and "X was never
    considered" read alike as silence, so the summary says which it is.
    """
    chosen_by: list[dict[str, Any]] = []
    rejected_by: list[dict[str, Any]] = []
    history: list[dict[str, Any]] = []

    for row in rows:
        item = {
            "entry_fqn": str(row.get("entry_fqn") or ""),
            "title": str(row.get("title") or ""),
            "reason": str(row.get("reason") or "").strip() or NO_REASON_RECORDED,
            "valid_from": row.get("valid_from"),
        }
        if row.get("valid_until"):
            history.append({
                **item,
                "kind": str(row.get("kind") or "").lower(),
                "valid_until": row.get("valid_until"),
            })
        elif str(row.get("kind") or "") == "CHOSE":
            chosen_by.append(item)
        else:
            rejected_by.append(item)

    found = bool(chosen_by or rejected_by or history)
    if not found:
        summary = (
            f"No decision in this project records choosing or rejecting {option!r}. "
            "That means nobody wrote one down — not that it was never considered."
        )
    else:
        parts = []
        if chosen_by:
            parts.append(f"chosen by {len(chosen_by)}")
        if rejected_by:
            parts.append(f"rejected by {len(rejected_by)}")
        if history:
            parts.append(f"{len(history)} superseded")
        summary = f"{option}: " + ", ".join(parts) + "."

    return {
        "option": option,
        "found": found,
        "summary": summary,
        "chosen_by": chosen_by,
        "rejected_by": rejected_by,
        "history": history,
    }


async def explain_option(
    repo: GraphQuery, project_id: str, option: str, caller_user_id: str = "",
) -> dict[str, Any]:
    """Answer "why was X chosen" for one option name.

    ``caller_user_id`` decides which drafts count as visible. Empty is
    fail-closed (non-drafts only), which is the honest default for a machine
    path — never a reason to widen the answer.
    """
    name = (option or "").strip()
    if not name:
        return summarise_option_rows([], option="")
    rows = await repo.query(
        EXPLAIN_OPTION_CYPHER, pid=project_id, option=name, uid=caller_user_id, **_NO_LINE.params(),
    )
    return summarise_option_rows(rows, option=name)
