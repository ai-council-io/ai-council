"""Knowledge bodies that still carry the markup of the call that wrote them (ADR-144).

## What this does NOT do

It never empties a body. An entry whose body is nothing but the call's markup stays exactly as it
is and is named in a WARNING on every start: no decision can keep content that is not there, and
clearing it would destroy the entry's only text. Measured 2026-09-23: 0 such entries on
production, 0 on the local stand.

It never lets a value written inside the body overwrite a field the entry already carries. The
field arrived through its own channel, so the entry's field wins and the value is set aside —
listed in the audit row as `discarded`, as written — whether it is a `type` (part of the entry's
identity, its FQN), a `title`, a `format`, anchors that differ from the entry's own, a parameter
this pass does not apply, or a list it cannot read. That is the owner's decision (2026-09-23): the
pass used to leave such an entry "for a person", and a person never came. Tags are the one field
where the values written inside are ADDED to the entry's own rather than set aside: a label changes
no delivery, and on the local stand every such entry's own tags were a strict subset of the glued
list — the author's own labels, which setting aside would have dropped.

It does not treat everything that looks like markup as a glued call. A close quoted in Markdown code
(an inline span or a CLOSED fence) is a quotation, and so are words that run on from the markup
without a blank line in front of them: every later edit of an entry is appended after a blank line
(`update_knowledge`, `_compose_append`), so text in that position without one is prose quoting a
call. A lone `</content>` followed by prose is not a candidate either — the write path lets that
through too. Nothing in the characters tells a quotation in bare prose that happens to be a
paragraph of its own from a glued call with an edit under it; the pass reads it as the latter, and
the audit row holds the body as it was.

It repairs heads only. A revision (ADR-233) is never rewritten — later texts name its hash in `based_on`
— and revisions are written behind the refusal of a glued call (ADR-135); one copied from a head that still
carried markup keeps it.

It does not re-embed: the next curation pass rebuilds the vector of every entry whose
`content_hash` moved (`KnowledgeIndexer.reindex`). It does not move `updated_at`: removing a call's
markup is not an edit, and the listing orders by that stamp. The audit row carries the body as it
was (`audit.emit_knowledge_repairs`), which is what makes every decision here reversible.

## What it does

The call's own close at the end of a body is cut. A body with parameters written inside it is cut
at the glue point; each parameter fills its field when the entry's is empty, confirms it when they
agree, is added to the tags, or is set aside as above. A paragraph edited in below the markup stays
in the body, joined to it by a blank line. A knowledge entry's parameters besides its body are one
paragraph each, so an unclosed one ends at its first blank line (`one_paragraph_values`).

## Why here, at startup

The data is on installs nobody can log in to — production's, and a customer's. graph-service owns
the store and already runs lossless startup passes beside this one (`normalise_stored_tags`). The
write path has refused new glued calls since ADR-135, so the population only shrinks; a start with
nothing to repair reads one empty scan and writes nothing.

## What production held (read-only Cypher)

    MATCH (k:KnowledgeEntry) WHERE k.deleted_at IS NULL AND k.content CONTAINS '</content>'
    RETURN count(k)                                                          -> 27 (2026-09-23 12:40Z)

19 end with the call's own close; 1 has glued tags that fill an empty field; 2 carry the close
mid-body followed by prose and are not candidates. The other 5 were the ones left to a person, now
decided: a glued `type` (decision over the entry's note), three anchor lists that barely meet the
entry's own (shared spellings 0 of 8, 2 of 6, 0 of 4), and bf316c49… — `tags` glued without a
close, a later update appended under them after a blank line. Measured by running this planner
itself over the rows `CANDIDATES_CYPHER` returns there (verdicts and set sizes printed, no values).
Production writes through the pre-ADR-135 path until the release, so these numbers are a floor.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ai_council_shared.tool_arguments import own_closing_tail, split_glued_call, to_list

from graph_service.domain.knowledge.linking import _link_and_record
from graph_service.domain.knowledge.node_props import body_params
from graph_service.domain.knowledge.rows import _knowledge_hash_from_row, _parse_tags, tags_json

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

#: Live entries only: an archived or deleted one is out of circulation and must not gain delivery
#: edges from a repair. It is looked at again on the first start after it comes back.
CANDIDATES_CYPHER = (
    "MATCH (k:KnowledgeEntry) "
    "WHERE k.content CONTAINS '</content>' AND k.deleted_at IS NULL AND k.archived_at IS NULL "
    "RETURN k.fqn AS fqn, k.project_id AS project_id, k.type AS type, k.title AS title, "
    "k.format AS format, k.content AS content, k.tags AS tags, "
    "k.affected_patterns AS affected_patterns"
)

#: Fields a glued value may only CONFIRM: each already says what the entry is.
_FIXED_FIELDS = ("type", "title", "format")


@dataclass(frozen=True)
class KnowledgeRepair:
    """What one entry becomes. ``was`` is the stored body, the guard the write compares against."""

    fqn: str
    project_id: str
    was: str
    content: str
    removed: str
    tags: list[str] | None = None
    affected_patterns: list[str] | None = None
    #: The entry's own values of the list fields this repair rewrites — the audit row's "before".
    was_fields: dict[str, list[str]] = field(default_factory=dict)
    #: Parameters written inside the body that were NOT applied, each as written.
    discarded: tuple[tuple[str, str], ...] = ()
    #: A paragraph edited in below the markup, which stays in the body.
    kept_below: str = ""


@dataclass(frozen=True)
class LeftAlone:
    """An entry carrying the markup that this pass does not change, and why."""

    fqn: str
    project_id: str
    reason: str


@dataclass(frozen=True)
class MarkupRepairOutcome:
    repaired: tuple[KnowledgeRepair, ...]
    left: tuple[LeftAlone, ...]


@dataclass
class _Decided:
    tags: list[str] | None = None
    affected_patterns: list[str] | None = None
    was_fields: dict[str, list[str]] = field(default_factory=dict)
    discarded: list[tuple[str, str]] = field(default_factory=list)


def plan_knowledge_repair(row: dict[str, Any]) -> KnowledgeRepair | LeftAlone | None:
    """What to do with one candidate row; None when its markup is not the call's."""
    fqn = str(row.get("fqn") or "")
    pid = str(row.get("project_id") or "")
    content = str(row.get("content") or "")

    cut = own_closing_tail("content", content)
    if cut is not None:
        return KnowledgeRepair(fqn, pid, was=content, content=content[:cut], removed=content[cut:])

    call = split_glued_call("content", content, one_paragraph_values=True)
    if call is None:
        return None
    if call.rest and not call.rest_after_blank_line:
        # Words run on from the markup with no blank line in front of them. Every later edit is
        # appended after one, so this is prose quoting a call — not a glued one.
        return None
    if not call.own and not call.rest:
        return LeftAlone(fqn, pid, (
            "nothing but markup would remain of the body, and emptying it would destroy the "
            "entry's only content"
        ))

    decided = _decide(row, call.parameters)
    rest_at = len(content.rstrip()) - len(call.rest) if call.rest else len(content)
    return KnowledgeRepair(
        fqn, pid, was=content,
        content="\n\n".join(part for part in (call.own, call.rest) if part),
        removed=content[len(call.own):rest_at],
        tags=decided.tags, affected_patterns=decided.affected_patterns,
        was_fields=decided.was_fields, discarded=tuple(decided.discarded), kept_below=call.rest,
    )


def _decide(row: dict[str, Any], parameters: tuple[tuple[str, str], ...]) -> _Decided:
    """Each parameter written inside the body: fills, confirms, is added to the tags, or is set aside."""
    decided = _Decided()
    own_tags = _parse_tags(row.get("tags"))
    own_anchors = _parse_tags(row.get("affected_patterns"))
    tags = list(own_tags)
    for name, raw in parameters:
        if name in ("tags", "affected_patterns"):
            try:
                value = to_list(raw)
            except ValueError:
                decided.discarded.append((name, raw))
                continue
            if not value:
                continue
            if name == "tags":
                tags += [tag for tag in value if tag not in tags]
            elif own_anchors:
                if set(value) != set(own_anchors):
                    decided.discarded.append((name, raw))
            elif decided.affected_patterns is None:
                decided.affected_patterns = value
                decided.was_fields["affected_patterns"] = []
            elif set(value) != set(decided.affected_patterns):
                decided.discarded.append((name, raw))
        elif name in _FIXED_FIELDS:
            if raw.strip() != str(row.get(name) or ""):
                decided.discarded.append((name, raw))
        else:
            decided.discarded.append((name, raw))
    if tags != own_tags:
        decided.tags = tags
        decided.was_fields["tags"] = own_tags
    return decided


async def repair_knowledge_call_markup(repo: Neo4jRepository) -> MarkupRepairOutcome:
    """Repair every live entry whose body carries its call's markup.

    Each write is a compare-and-set on the body read a moment before, so an edit landing in
    between wins and the entry is looked at again on the next start.
    """
    repaired: list[KnowledgeRepair] = []
    left: list[LeftAlone] = []
    for row in await repo.query(CANDIDATES_CYPHER):
        plan = plan_knowledge_repair(row)
        if plan is None:
            continue
        if isinstance(plan, LeftAlone):
            left.append(plan)
            continue
        if await _write(repo, row, plan):
            repaired.append(plan)
        else:
            left.append(LeftAlone(
                plan.fqn, plan.project_id, "the body changed while the repair ran; the next start looks again",
            ))
    return MarkupRepairOutcome(repaired=tuple(repaired), left=tuple(left))


async def _write(repo: Neo4jRepository, row: dict[str, Any], plan: KnowledgeRepair) -> bool:
    set_parts = [
        "k.content = $content, k.content_chars = $content_chars, k.requirements_named = $requirements_named, "
        "k.requirements_named_rule = $requirements_named_rule",
        "k.content_hash = $content_hash",
    ]
    params: dict[str, Any] = {
        "fqn": plan.fqn, "pid": plan.project_id, "was": plan.was, **body_params(plan.content),
        "content_hash": _knowledge_hash_from_row(
            row, content=plan.content, tags=plan.tags, affected_patterns=plan.affected_patterns,
        ),
    }
    if plan.tags is not None:
        set_parts.append("k.tags = $tags")
        params["tags"] = tags_json(plan.tags)
    if plan.affected_patterns is not None:
        set_parts.append("k.affected_patterns = $affected_patterns")
        # The same serialisation `update_knowledge` writes, so a later read parses it the same way.
        params["affected_patterns"] = json.dumps(plan.affected_patterns)
    rows = await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) WHERE k.content = $was "
        f"SET {', '.join(set_parts)} RETURN count(k) AS repaired",
        **params,
    )
    if not rows or not int(rows[0].get("repaired") or 0):
        return False
    if plan.affected_patterns is not None:
        # Anchors that arrived only inside the body never linked anything: link them now, through
        # the one entry point the write paths use, so the decision is recorded beside the edges.
        await _link_and_record(repo, plan.project_id, plan.fqn, plan.affected_patterns)
    return True
